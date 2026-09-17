#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Advanced CONUS Weather Map Generator
Surface Maps: Blended HRRR/RAP/RTMA with explicit high-terrain hypsometric reduction.
Upper Air Maps: Blended RAP (13km) + GFS (0.25deg) Isobaric Data.
Includes universal 4 dam upper-air intervals, dynamic colorbar locators, optimized wind barbs,
and tiered surface dew point contours.
"""

import logging
import io
import os
import json

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
import fb_softfail            # the ledger every soft catch below reports to
# --- end FrostByte paths ---
import re
import collections
import shutil
import sys
import pandas as pd
from datetime import datetime, timezone, timedelta
import requests
import argparse

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib.colors import LinearSegmentedColormap
import matplotlib.patheffects as pe
import matplotlib.ticker as ticker
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
import numpy as np
import xarray as xr

from scipy import ndimage
from scipy.interpolate import griddata
from scipy.ndimage import gaussian_filter

from siphon.catalog import TDSCatalog

import geopandas as gpd
from shapely.geometry import Polygon
from metpy.plots import ColdFront, WarmFront, StationaryFront, OccludedFront
import metpy.calc as mpcalc
from metpy.units import units

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# --- Constants & Layout Definitions ---
REGION = "CONUS"
EXTENT = [-125, -66.5, 20, 50]

# --- SPC-style mesoscale sectors (--sector) ---
# Extents georeferenced off the SPC Mesoscale Analysis sector locator
# (spc.noaa.gov/exper/mesoanalysis): the locator's Lambert projection was
# recovered by registering its state borders to Natural Earth (1.3 px RMS),
# then each sector rectangle's edges were converted and rounded outward to
# 0.25 deg. Lambert boxes bow in lat/lon, so these cover slightly MORE than
# the SPC plots at mid-edges -- sectors overlap by design, matching SPC.
SPC_SECTORS = {
    'nw':      ('Pacific Northwest', [-129.00, -100.75, 36.75, 52.00]),
    'sw':      ('Southwest',         [-126.75, -100.50, 27.75, 43.75]),
    'gb':      ('Great Basin',       [-121.75,  -99.50, 33.75, 47.50]),
    'nplains': ('Northern Plains',   [-110.50,  -83.50, 38.00, 51.00]),
    'cplains': ('Central Plains',    [-108.50,  -86.00, 31.75, 44.00]),
    'splains': ('Southern Plains',   [-110.00,  -85.00, 25.25, 39.50]),
    'mw':      ('Midwest',           [-102.50,  -79.50, 32.75, 46.00]),
    'gl':      ('Great Lakes',       [ -96.75,  -74.00, 38.25, 50.50]),
    'ne':      ('Northeast',         [ -89.75,  -64.00, 36.50, 51.75]),
    'ec':      ('East Central',      [ -92.75,  -71.00, 30.00, 44.00]),
    'se':      ('Southeast',         [ -97.25,  -76.50, 24.25, 38.50]),
}
SECTOR_KEY = None      # set by --sector; None = full CONUS
SECTOR_LABEL = None

# Full-CONUS EXTENT as it stood at import, captured before any --sector or any
# regional adapter re-points this module. reset_extent() puts it back.
_DEFAULT_EXTENT = list(EXTENT)


def reset_extent():
    """Put the engine back on full CONUS.

    This matters because EXTENT is process state, and more than one region can
    now run inside ONE process: the map window renders every tab in-process,
    and the OCONUS adapters re-point this module at their own box by mutating
    EXTENT. Without a reset, drawing Hawaii and then drawing CONUS gave a chart
    titled CONUS over the Hawaii box -- not an error, not a blank map, just a
    quietly wrong chart. main() calls this whenever a run does NOT ask for a
    sector, which is exactly the case that used to inherit whatever ran last.

    Mutated in place, not rebound, for the same reason apply_sector is: an
    adapter that did `wm.EXTENT[:] = ...` and this module rebinding the name
    would end up looking at two different lists.

    POST_SAVE_HOOK is deliberately NOT touched here. It looks like sector
    state -- apply_sector sets it -- but the shipped default is already
    _crop_sides, so clearing it to None would turn the side-crop OFF on every
    plain CONUS run. reset_engine() restores it from the import-time capture,
    which is the only thing that knows what it shipped as."""
    global SECTOR_KEY, SECTOR_LABEL
    EXTENT[:] = _DEFAULT_EXTENT
    SECTOR_KEY = SECTOR_LABEL = None


def apply_sector(key):
    """Re-target the whole engine at an SPC mesoscale sector. Every fetcher,
    blender and plot reads the module-global EXTENT at call time, so mutating
    it here re-scopes them all; titles and filenames pick up the sector via
    sector_title()/sector_filename()."""
    global SECTOR_KEY, SECTOR_LABEL, POST_SAVE_HOOK
    label, extent = SPC_SECTORS[key]
    EXTENT[:] = extent
    SECTOR_KEY, SECTOR_LABEL = key, label
    # Sector aspects rarely match the 18x11 figure; trim the resulting dark
    # side-margins from every saved PNG (same mechanism as the Mideast adapter).
    POST_SAVE_HOOK = _crop_sides
    logging.info(f"Sector '{key}' ({label}): extent {EXTENT}")

def sector_title(title):
    """Swap the title's DOMAIN word for the active sector's name.

    'CONUS' can also be part of a model's name -- 'NAM 3 km CONUS Nest' --
    and renaming that turned every sector chart into a 'NAM 3 km Southeast
    Nest', a model that does not exist. When the title carries the suite's
    explicit domain marker (' - CONUS: product'), only that occurrence is
    renamed; titles without it keep the old whole-string behavior."""
    if not SECTOR_LABEL:
        return title
    marker = '— CONUS:'
    if marker in title:
        return title.replace(marker, f'— {SECTOR_LABEL}:', 1)
    return title.replace('CONUS', SECTOR_LABEL) if 'CONUS' in title else f"{SECTOR_LABEL} {title}"

def sector_filename(name):
    return f"{SECTOR_KEY}_{name}" if SECTOR_KEY else name

def sector_barb_skip(base):
    """Thin barbs proportionally to the domain so sector zooms don't turn
    into a solid barb carpet (blend grids are also finer on sectors)."""
    span = EXTENT[1] - EXTENT[0]
    scale = span / 58.5                      # CONUS reference width
    if span <= 40: scale *= 2.0              # sector grids run 0.05 deg, twice as dense
    return max(5, int(round(base * scale)))

def blend_grid_res():
    """0.25 deg on global/hemispheric frames, 0.1 deg on CONUS-scale domains,
    0.05 deg on mesoscale sectors.

    The coarse step is a floor set by the DATA, not a corner cut: the global
    base is GFS 0.25 deg, so a 0.1 deg display grid over a 360-degree frame
    interpolates 6.1 million cells out of a source that has no detail below a
    quarter degree -- six times the memory and the LinearND cost to invent
    nothing. A world chart is read at synoptic scale anyway; the high-res
    tiers still land on this grid wherever they reach (see UA_EXTRA_TIERS),
    which is where the detail on a global frame actually comes from."""
    span = EXTENT[1] - EXTENT[0]
    if span > 150:
        return 0.25
    return 0.1 if span > 40 else 0.05
FIG_BG_COLOR = '#333333'
OCEAN_COLOR = '#1A2A3A'
LAND_COLOR = '#2B2B2B'
GRIDLINE_COLOR = '#3932A0'
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

# --- Wind-barb house style -------------------------------------------------
# One place for barb geometry, so a barb is the same weight and size on every
# product. Sized up and thickened from the old per-call values (length 5.5-6,
# linewidth 0.6-0.7, often no rim), which read as hairlines over a busy fill --
# worst on the shear charts, where plain black barbs disappeared into the dark
# terrain. `barb_style` gives every barb a CONTRASTING rim (dark barbs get a
# white one, light barbs black), the same trick the skew-T's hodograph barbs
# use, so a barb reads over bright fills, dark land and open water alike.
CITY_LABEL_FS = 10   # point size of a city NAME (place_city_label) -- the
                     # largest type on a map, and the yardstick below. Defined
                     # here rather than beside CITY_LABEL_COLOR because the
                     # barb sizes are computed from it at import time.

# ONE treatment for every inline contour number on a map -- isotherms, heights,
# isobars, dew points, isohumes, isotachs, thickness. They are all the same
# thing (a value written into the line that carries it), they were all drawn
# differently (10 pt bold behind a 3 px halo here, 12 pt bold white there, 6 pt
# there), and the chart read as several charts stacked up. Bold-in-a-heavy-halo
# is the treatment for a headline field; a contour label is an annotation ON a
# field, so: SMALLER than the city names (10 pt) that anchor the map, normal
# weight, and just enough outline to survive a saturated fill.
#
# The LINE weights stay per-family -- a height line should out-weigh an
# isotherm -- but every family's line is a thin core inside a casing about
# twice its width, and no family's number is bold.
CONTOUR_LABEL_FS = 8
CONTOUR_LABEL_STROKE = 1.2
CONTOUR_LABEL_WEIGHT = 'normal'

# SIZED OFF THE CITY TEXT, which is the largest type on the map and the thing
# a reader's eye already uses for scale (see place_city_label / the
# CITY_LABEL_COLOR block). A barb is an observation at a point, not a label, so
# it should read SMALLER than the name of a city -- at 6.5 pt against 10 pt
# type the barbs were within two thirds of the biggest text on the chart and a
# dense grid of them turned into a texture. Half the city size is a shaft that
# still resolves its feathers at 200 dpi and stops competing.
#
# Everything scales together: shrinking the shaft alone leaves a stubby barb
# drawn in the old heavy line, which reads thicker, not smaller.
BARB_CITY_RATIO = 0.5        # barb shaft / city label point size
BARB_LEN = round(CITY_LABEL_FS * BARB_CITY_RATIO, 2)   # 5.0 pt
BARB_LW = 0.9                # shaft/feather weight
BARB_RIM = 2.0               # contrast rim width


def barb_rim_color(color):
    """Rim colour that makes `color` read: light rim under a dark barb, dark
    rim under a light one."""
    try:
        r, g, b = mcolors.to_rgb(color)
        return 'white' if (0.299 * r + 0.587 * g + 0.114 * b) < 0.5 else 'black'
    except Exception:
        return 'black'


def barb_style(b, color='black', rim=BARB_RIM):
    """Apply the contrast rim to a barb collection. Returns it; never raises."""
    try:
        b.set_path_effects([pe.Stroke(linewidth=rim,
                                      foreground=barb_rim_color(color)),
                            pe.Normal()])
    except Exception:
        pass
    return b
INTERSTATES_SHP = './shapefiles/tl_2023_us_primaryroads.shp'
# Computed at import, CREATED at save time. Every lane that imports this
# module (the globe rota, the storm globe, the overlays, the GUI itself) used
# to leave an empty <lane name>/<today>/ folder in the user's output tree each
# day, named after a script that never writes there. Every writer in this
# module creates the folder first (save_map_buf, the explicit makedirs before
# each direct savefig, render_hours' per-frame dirs), and so do the adapters.
OUTPUT_DIR = fb_paths.output_dir(create=False)

# Raster resolution of every saved map PNG. The figure stays 18x11 INCHES, so
# this scales pixels only: identical framing, identical relative text/line
# weight, just more detail per element. 100 was matplotlib's default (the old
# buf saves) and mslp/pwat hardcoded 150 — both are now this one knob, so the
# whole suite ships at one resolution. 200 dpi -> 3600x2200 full-CONUS before
# the side crop. Dial per run with FB_MAP_DPI (e.g. 150 on a slow box, 300 for
# print); the adapters that ride this module (Europe / Australia / Mideast /
# Atlantic / W.Pacific / polar) inherit it, and forecast_maps reads it as
# wm.FIG_DPI so the analysis and forecast suites always match.
try:
    FIG_DPI = max(72, int(os.environ.get('FB_MAP_DPI', '200')))
except ValueError:
    FIG_DPI = 200

# ====================================================================
# PAST-HOUR (ARCHIVE) ANALYSIS — COD-mesoanalysis-style time scrolling
# ====================================================================
# ANALYSIS_DT = None renders the live analysis exactly as always. The CLI's
# --past flag sets it to an archived top-of-hour, and every THREDDS fetcher
# below then (a) swaps the 'latest run' dataset for the collection's *Best
# time series* (which serves each archived hour's shortest-lead field — the
# analysis — on one time axis; UCAR keeps ~2 days of RAP/HRRR/RTMA/GFS) and
# (b) adds a time filter for that hour. Current-issuance layers that have no
# archive (real GOES imagery, GOES TPW correction, WPC fronts, SPC/WPC
# outlooks) skip themselves with a note instead of lying about the hour.
ANALYSIS_DT = None


def analysis_stamp():
    """The timestamp charts should carry: the archived hour when --past is
    in effect, else 'now' (the original behaviour, byte-for-byte)."""
    return ANALYSIS_DT if ANALYSIS_DT is not None else datetime.now(timezone.utc)


# Label of the most recent model run registered on the banner's source list
# (see _note_model / _drop_last_model). A THREDDS dataset resolves — and is
# registered — BEFORE its NCSS query runs, and that query can still come back
# empty, so every model fetcher's failure path un-registers what it opened.
_LAST_MODEL_SOURCE = None


def _note_model(url, ds_name=None, cycle=None):
    """Register this model run on the banner's source list and remember the
    label, so the caller's `except` can drop it if the fetch dies."""
    global _LAST_MODEL_SOURCE
    try:
        _LAST_MODEL_SOURCE = fb_banner.note_model_dataset(url, ds_name=ds_name,
                                                          cycle=cycle)
    except Exception:
        _LAST_MODEL_SOURCE = None
    return _LAST_MODEL_SOURCE


def _drop_last_model():
    """Un-register the model run opened by the enclosing fetcher. Called from
    the failure paths so the chip names the tiers that actually drew — a blend
    that fell back to GFS must not still advertise the HRRR it couldn't get."""
    global _LAST_MODEL_SOURCE
    try:
        if _LAST_MODEL_SOURCE:
            fb_banner.drop_source(_LAST_MODEL_SOURCE)
    except Exception:
        pass
    _LAST_MODEL_SOURCE = None


def _tds_subset(latest_xml_url):
    """NCSS handle honoring ANALYSIS_DT: datasets[0] of latest.xml (the
    newest run) when live; the collection's 'Best ... Time Series' dataset
    when a past hour is requested. Falls back to the newest run if a
    collection has no Best dataset (shouldn't happen on UCAR grib feeds)."""
    global _LAST_MODEL_SOURCE
    # Clear FIRST: if the catalog itself is unreachable, this fetcher opened
    # nothing, and its except-block must not drop the PREVIOUS tier's label.
    _LAST_MODEL_SOURCE = None
    if ANALYSIS_DT is None:
        ds = TDSCatalog(latest_xml_url).datasets[0]
        # Note the model run for the broadcast banner's chip. The dataset name
        # carries the cycle (RAP_CONUS_13km_20260728_2100.grib2). EVERY tier
        # registers: a blended chart is drawn from all of them and the chip
        # lists them in fetch order.
        _note_model(latest_xml_url, ds_name=str(ds))
        return ds.subset()
    cat = TDSCatalog(latest_xml_url.replace('latest.xml', 'catalog.xml'))
    for name in cat.datasets:
        if str(name).startswith('Best'):
            _note_model(latest_xml_url, cycle=ANALYSIS_DT)
            return cat.datasets[name].subset()
    logging.warning(f"No 'Best' time series under {latest_xml_url}; archive "
                    f"hour will ride the newest run instead.")
    ds = TDSCatalog(latest_xml_url).datasets[0]
    _note_model(latest_xml_url, ds_name=str(ds))
    return ds.subset()


# The coordinate arrays add_lonlat(True) appends, resolved by NAME and not by
# a scan for the first variable CONTAINING 'lat'.
#
# That scan is a trap, because NCSS returns the data variables FIRST and the
# lat/lon arrays last: 'Relative_humidity_height_above_ground' contains "lat"
# (re-LAT-ive) and wins, so latitude comes back as relative humidity —
# 5..100 "degrees", a quarter of it past the pole. Nothing downstream trips
# on it either, since RH arrives shaped (1, 1, ny, nx) and flattens to exactly
# as many points as the (ny, nx) longitudes it is paired with. A blend then
# scatters that model across latitudes it never observed, and a priority-tiered
# one lets it outrank the global model there (see blend_pwat_tiered) — which
# is how RAP came to own a wedge of Arctic Canada on the global PWAT field at
# 2.3 inches, roughly seven times the real September value.
#
# 'lon' has the same shape of hazard waiting in any longwave-radiation field.
_LAT_NAMES = ('lat', 'latitude', 'Latitude', 'nav_lat', 'XLAT')
_LON_NAMES = ('lon', 'longitude', 'Longitude', 'nav_lon', 'XLONG')


def _coord_name(data, exact, token, requested):
    """Name of the coordinate array in `data`: an exact match first, and only
    then a substring scan — with everything we ASKED for excluded, since a
    requested field is by definition not a coordinate."""
    for n in exact:
        if n in data.variables:
            return n
    skip = {str(r) for r in requested if r}
    for v in data.variables:
        if token in v.lower() and v not in skip:
            return v
    return None


def _latlon_arrays(data, requested=(), field_shape=None):
    """(lat, lon) from an NCSS response: squeezed, float, and VETTED.

    The vetting is the point. A coordinate array that is not a coordinate has
    no honest failure mode downstream — it silently relocates a model — so a
    latitude off the planet raises here and the caller's except-block drops
    that tier, the same as any other failed fetch. A tier that goes missing
    is visible; a tier drawn in the wrong hemisphere is not."""
    lat_var = _coord_name(data, _LAT_NAMES, 'lat', requested)
    lon_var = _coord_name(data, _LON_NAMES, 'lon', requested)
    if lat_var is None or lon_var is None:
        raise ValueError("the feed carries no latitude/longitude arrays")
    lat = np.ma.filled(np.squeeze(data.variables[lat_var][:]), np.nan).astype('float64')
    lon = np.ma.filled(np.squeeze(data.variables[lon_var][:]), np.nan).astype('float64')
    for nm, arr, lim in ((lat_var, lat, 90.0), (lon_var, lon, 360.0)):
        if arr.ndim not in (1, 2):
            raise ValueError(f"{nm!r} is {arr.ndim}-D; not a coordinate array")
        finite = arr[np.isfinite(arr)]
        if finite.size and np.abs(finite).max() > lim:
            raise ValueError(f"{nm!r} reaches {np.abs(finite).max():.1f}, "
                             f"past the {lim:.0f} a coordinate can hold — "
                             f"the feed's coordinate arrays are not what they "
                             f"are named")
    if field_shape is not None and lat.ndim == 2 and tuple(lat.shape) != tuple(field_shape):
        raise ValueError(f"{lat_var!r} is {lat.shape}, the field {tuple(field_shape)}")
    return lat, lon


def latest_dataset(catalog_url):
    """datasets[0] of a THREDDS latest.xml, noting the model + cycle for the
    broadcast banner's chip on the way past. Use this instead of a bare
    TDSCatalog(url).datasets[0] so a chart's chip gets its run for free — the
    fetchers that reach THREDDS directly (CAPE layers, the profile stack, the
    regional adapters' GFS pulls) bypass _tds_subset and would otherwise render
    with no official time at all."""
    global _LAST_MODEL_SOURCE
    _LAST_MODEL_SOURCE = None          # see _tds_subset
    ds = TDSCatalog(catalog_url).datasets[0]
    _note_model(catalog_url, ds_name=str(ds))
    return ds


def ncss_reply_times(data):
    """([valid times], [reference times]) read back out of an NCSS netCDF
    reply, as UTC datetimes; empty lists where the reply doesn't say.

    NCSS never refuses a time it doesn't have -- it answers with the NEAREST
    one. Asked for F001 of a GFS run (3-hourly) it returns F000's fields, and
    nothing in the reply's shape says so except these coordinates. A fetcher
    that titles a chart with the hour it ASKED for has to read them back."""
    valid, ref = [], []
    try:
        import netCDF4
        for name, var in data.variables.items():
            if name.endswith('_bounds'):
                continue
            if name.startswith('time'):
                bucket = valid
            elif name.startswith('reftime'):
                bucket = ref
            else:
                continue
            units = getattr(var, 'units', None)
            if not units or ' since ' not in str(units).lower():
                continue
            vals = np.ma.filled(np.ma.asarray(var[:], dtype='float64'), np.nan)
            for x in np.ravel(vals):
                if np.isfinite(x):
                    d = netCDF4.num2date(float(x), units)
                    bucket.append(datetime(d.year, d.month, d.day, d.hour,
                                           d.minute, tzinfo=timezone.utc))
    except Exception as e:
        logging.debug(f"NCSS reply times unreadable: {e}")
    return valid, ref


def _apply_analysis_time(query):
    """Add the archive-hour time filter to an NCSS query when --past is in
    effect. Returns True when a filter was applied."""
    if ANALYSIS_DT is None:
        return False
    query.time(ANALYSIS_DT.replace(tzinfo=None))
    return True

# Optional callback(out_path) run right after a map PNG is written (before the
# '✅ Saved:' line the GUI watches). The default is _crop_sides (set just below,
# once it's defined): it trims the dark figure-background bands beside a map
# whose domain is squarer than the 18x11 figure, and is a no-op on side-flush
# CONUS renders — so every product ships tight to the frame like sat.py does.
# Adapters may override it (the Atlantic box is ultra-wide, so it swaps in a
# row compactor instead). Kept as a module hook because products save inside
# the shared pipeline, out of the adapter's reach.
POST_SAVE_HOOK = None    # -> _crop_sides after its definition below

# Georeference sidecar: the main map axes' pixel box + PlateCarree extent, so
# the GUI can turn a click on a saved map into a lat/lon and GIS-export it.
# `_stash_geo` captures it from the header while the figure is still OPEN (most
# products close the figure before save_map_buf runs the hook, so a post-hoc
# read off gcf() would find nothing); the post-save hook adjusts it for any
# side-crop and flushes it to `<png>.geo.json`.
# The pending geo holds the map's corner positions as FIGURE FRACTIONS (x to the
# right, y UP) plus the PlateCarree extent — deliberately dpi- and size-agnostic,
# since buf-saved maps use the default dpi (not 150) and vary in pixel size. The
# fractions are converted to pixels against the ACTUAL saved image at flush time.
_PENDING_GEO = None


def _stash_geo(fig, ax=None):
    """Capture the drawn-map corner fractions + extent for the current map into
    the module-level pending slot. PlateCarree axes only (linear px<->lon/lat);
    the corners come from the data->display transform (after a draw, so cartopy's
    equal-aspect letterboxing is applied), expressed as figure fractions. When
    `ax` isn't supplied (most header calls don't pass it), the main map is found
    as the largest-area PlateCarree axes on the figure (skips locator insets /
    non-geo colorbar axes). Always sets or clears the slot, so no stale geo can
    leak onto the next map."""
    global _PENDING_GEO
    _PENDING_GEO = None
    try:
        if not isinstance(getattr(ax, 'projection', None), ccrs.PlateCarree):
            geo = [a for a in fig.axes
                   if isinstance(getattr(a, 'projection', None), ccrs.PlateCarree)]
            if not geo:
                return
            ax = max(geo, key=lambda a: a.get_position().width * a.get_position().height)
        west, east, south, north = ax.get_extent(ccrs.PlateCarree())
        fig.canvas.draw()                            # finalize aspect/transform
        inv = fig.transFigure.inverted()
        nw = inv.transform(ax.transData.transform((west, north)))   # figure frac
        se = inv.transform(ax.transData.transform((east, south)))
        _PENDING_GEO = {
            'frac': [float(nw[0]), float(nw[1]), float(se[0]), float(se[1])],
            'extent': [float(west), float(east), float(south), float(north)],
            'proj': 'platecarree',
        }
    except Exception:                                # noqa: BLE001
        _PENDING_GEO = None


def _flush_geo_sidecar(path):
    """Convert the pending map-corner fractions to pixels against the ACTUAL
    saved image and write `<path>.geo.json`, then clear the slot."""
    global _PENDING_GEO
    g, _PENDING_GEO = _PENDING_GEO, None
    if not g:
        return
    try:
        from PIL import Image
        W, H = Image.open(path).size
        fx0, fy0, fx1, fy1 = g['frac']
        axes_px = [fx0 * W, (1.0 - fy0) * H, fx1 * W, (1.0 - fy1) * H]
        meta = {'image_w': int(W), 'image_h': int(H),
                'axes_px': [round(float(v), 1) for v in axes_px],
                'extent': g['extent'], 'proj': 'platecarree'}
        with open(path + '.geo.json', 'w') as f:
            json.dump(meta, f)
    except Exception:                                # noqa: BLE001
        pass


def _crop_sides(path, tol=12, pad_px=10, flush=True):
    """Trim the figure-background bands from the LEFT and RIGHT of a saved PNG.
    SPC --sector domains (and some OCONUS extents) are squarer than the shared
    18x11 figure, so cartopy's equal-aspect shrink centres the map and leaves
    wide background margins on both sides.

    Detection keys on DRAWN CONTENT — saturated map fills, bright header /
    colorbar / axis labels, the cyan frame — rather than matching a flat
    background colour. That stays correct under the anti-tamper textured
    background (fb_watermark's gradient + grain + microtext), whose side bands
    are low-saturation and dim and which defeated the old corner-match test
    (it saw the texture as 'not background' and never cropped). The widest
    drawn element (map frame / header / colorbar, all flush via the header ax
    auto-fit) sets the crop, so nothing drawn is ever clipped. CONUS full
    renders span the width already -> effectively a no-op. Re-maps the pending
    georeference fractions across the trim, then (when `flush`) writes the
    sidecar for this map.

    `pad_px` is quoted at the 100-dpi baseline and scaled to FIG_DPI, so the
    breathing room beside the map stays the same FRACTION of the chart at any
    output resolution (a raw pixel pad would tighten as dpi rises and change
    the aspect ratio of every cropped product)."""
    global _PENDING_GEO
    if BANNER_THEME:
        # Banner mode: the product IS the figure. The banner bleeds to both
        # edges and anchors its emblem and chip to them, so trimming the sides
        # would either cut those off or (measuring below the banner) leave them
        # floating inside a narrower image. A sector domain keeps symmetric
        # background margins beside its map instead — the state maps' framing,
        # which is what this header came from.
        if flush:
            _flush_geo_sidecar(path)
        else:
            _PENDING_GEO = None
        return
    pad_px = max(1, int(round(pad_px * FIG_DPI / 100.0)))
    try:
        from PIL import Image
        im = Image.open(path).convert('RGB')
        a = np.asarray(im).astype(np.int16)
        sat = a.max(axis=2) - a.min(axis=2)          # colourfulness
        bright = a.max(axis=2)                        # luminance proxy
        content_col = ((sat > 50) | (bright > 140)).any(axis=0)
        cols = np.where(content_col)[0]
        if cols.size:
            orig_w = a.shape[1]
            left = max(int(cols[0]) - pad_px, 0)
            right = min(int(cols[-1]) + 1 + pad_px, orig_w)
            if not (left <= 0 and right >= orig_w):
                im.crop((left, 0, right, a.shape[0])).save(path)
                if _PENDING_GEO:                     # re-map x fractions to crop
                    new_w = right - left
                    fx0, fy0, fx1, fy1 = _PENDING_GEO['frac']
                    _PENDING_GEO['frac'] = [(fx0 * orig_w - left) / new_w, fy0,
                                            (fx1 * orig_w - left) / new_w, fy1]
    except Exception as e:
        logging.warning(f"Side-crop skipped for {os.path.basename(path)}: {e}")
    if flush:
        _flush_geo_sidecar(path)
    else:
        _PENDING_GEO = None


def _compact_rows(path, tol=12, pad_px=28, min_gap=64):
    """Collapse tall figure-background ROW bands in a saved PNG (port of the
    Atlantic adapter's compactor). Products with no colorbar (the outlook
    charts) leave the CONUS box centred in the 18x11 figure with dead bands
    between the header and the map frame and below the map; every run of
    >= min_gap consecutive all-background rows (within tol of the corner
    pixel) collapses to pad_px. Rows containing ANY drawn pixel are kept, so
    element order/content are untouched — only dead space shrinks.

    NOTE: the corner-pixel test means this is effectively INERT under the
    anti-tamper textured background (fb_watermark's gradient + grain), where no
    row matches the corner — the same thing that broke the old _crop_sides. It
    is deliberately left that way: switching it to _crop_sides' content test
    would activate row collapsing everywhere at once, and because row content
    varies frame to frame it would give animation frames differing heights.

    `pad_px` / `min_gap` are quoted at the 100-dpi baseline and scaled to
    FIG_DPI, so what counts as a dead band -- and how much of it survives --
    stays proportional and a higher-resolution render keeps the same shape."""
    scale = FIG_DPI / 100.0
    pad_px = max(2, int(round(pad_px * scale)))
    min_gap = max(4, int(round(min_gap * scale)))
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
        if keep.all():
            return
        Image.fromarray(a[keep]).save(path)
    except Exception as e:
        logging.warning(f"Row-compact skipped for {os.path.basename(path)}: {e}")


def _crop_sides_and_rows(path):
    """Post-save hook for colorbar-less products (outlooks): trim side bands
    AND collapse the vertical dead bands. Each step no-ops when clean. No
    georeference sidecar here — the row-compaction would invalidate its y box,
    and the categorical outlooks aren't point/GIS-export targets anyway."""
    _crop_sides(path, flush=False)
    _compact_rows(path)


# Default: every product trims its dark side bands (no-op on side-flush CONUS).
POST_SAVE_HOOK = _crop_sides


# ====================================================================
# MULTI-HOUR FRAME RENDERING
# ====================================================================
# Rendering IS the wall clock of a --fhr range. Profiled at ~11 s/frame on the
# CONUS forecast suite, ~8 s of it savefig — Agg rasterizing the vector basemap
# at 200 dpi, single-threaded — and the regional adapters are worse, because an
# Atlantic or WPac box carries far more coastline than a sector does. That cost
# is real work, not overhead: cartopy already caches its Natural Earth geometry
# for the life of the process, and PNG encoding is a fifth of a second of it.
#
# Frames don't depend on each other, so the win is scheduling, not caching.
# Shared here rather than per-adapter because all nine callers (the CONUS
# forecast suite and the eight regional adapters) had byte-identical loops.
_FRAME_SET_HOUR = None      # callback: install the caller's per-frame state
_FRAME_DISPATCH = None      # callback: render the current product


# What one forked frame worker costs on top of what it shares with its parent,
# and what is kept back for everything else on the machine before any worker
# is counted. Measured in the 2026-09-16 soak: six forecast_maps workers at
# 719-872 MB RSS each added 2.4-3.8 GB in one burst -- the session's peak --
# from a lane the cross-lane budget counts as ONE render. Sized at the high
# end, so a busy machine gets fewer workers rather than an OOM kill.
FRAME_WORKER_MB = 900
FRAME_RESERVE_MB = 1500


def _available_mb():
    """Memory the OS could hand out now (MB), or None when it can't say."""
    try:
        import psutil
        return psutil.virtual_memory().available / 2 ** 20
    except Exception:
        return None


def frame_workers(n_jobs):
    """How many frames to render at once.

    fork ONLY. A spawned child would re-import the world and lose the resolved
    cycle, the patched fetchers and every warmed cache, so Windows and
    macOS-spawn keep the sequential path they have always had -- and that
    holds for FROSTBYTE_FRAME_WORKERS too, which used to be returned before
    the fork check and would have sent render_hours to a start method that
    does not exist there.

    Capped well under the core count (each worker holds its own figure and
    fields), at FROSTBYTE_FRAME_WORKERS when set, and ALWAYS by the memory
    actually available: FRAME_WORKER_MB per worker after FRAME_RESERVE_MB is
    left for the GUI and the other lanes. A machine that can't afford a second
    worker renders sequentially in this process."""
    if n_jobs < 2:
        return 1
    try:
        import multiprocessing as mp
        if 'fork' not in mp.get_all_start_methods():
            return 1
        cores = mp.cpu_count() or 1
    except Exception:
        return 1
    want = max(1, min(n_jobs, cores // 2, 6))
    env = os.environ.get('FROSTBYTE_FRAME_WORKERS', '').strip()
    if env:
        try:
            want = max(1, min(int(env), n_jobs))
        except ValueError:
            pass
    avail = _available_mb()
    if avail is not None and want > 1:
        afford = max(1, int((avail - FRAME_RESERVE_MB) // FRAME_WORKER_MB))
        if afford < want:
            logging.info(f"Rendering {afford} frame(s) at a time, not {want}: "
                         f"{avail / 1024:.1f} GB of memory is free, and each "
                         f"extra frame worker needs about "
                         f"{FRAME_WORKER_MB} MB.")
            want = afford
    return want


def _frame_worker_dies_with(parent_pid):
    """Pool initializer: a frame worker never outlives the engine that forked it.

    A lane is killed with SIGKILL (the model page re-aiming the fan rota, the
    three-hour watchdog, closing the app), which reaches the engine and nothing
    under it. Its forked workers -- each a copy of a process holding fields,
    basemap geometry and a 3600-px figure -- were reparented to init and kept
    rendering frames nobody would collect, outside every lane budget, while the
    rota started the next piece beside them.

    Two ways, because neither covers every case alone. On Linux the kernel
    delivers SIGKILL the moment the parent dies (PR_SET_PDEATHSIG), even to a
    worker deep in a C call that never returns to Python. Everywhere fork
    exists, a daemon thread also checks once a second that the parent is still
    the one that forked it, and exits if not; that is the whole mechanism on
    macOS, and the backstop for the moment between fork and the prctl. (There
    is no pool on Windows at all -- frame_workers keeps it sequential.)"""
    if sys.platform.startswith('linux'):
        try:
            import ctypes
            import signal
            libc = ctypes.CDLL(None, use_errno=True)
            libc.prctl(1, int(signal.SIGKILL), 0, 0, 0)     # 1 = PR_SET_PDEATHSIG
        except Exception:
            pass
    if os.getppid() != parent_pid:
        os._exit(1)                     # the parent died before we got here

    def _watch():
        import time as _time
        while True:
            _time.sleep(1.0)
            if os.getppid() != parent_pid:
                os._exit(1)

    import threading
    threading.Thread(target=_watch, name='frame-worker-parent-watch',
                     daemon=True).start()


def _render_frame_job(job):
    """(index, hour, out_dir, capture) -> (index, hour, [png names], log, lost).

    Runs in a FORKED child, so it inherits the caller's resolved run, patched
    fetchers, warmed caches and loaded basemap geometry, and needs nothing
    passed but the hour and where to put the file.

    ``capture`` is for POOL WORKERS ONLY: six of them writing to one terminal
    interleave into mush, and the GUI parses these lines, so a worker buffers
    its frame and the parent replays it whole. A frame rendered right here in
    the parent — hour 0 always, and every hour when the pool is off — logs
    LIVE. Buffering those was the reason a one-shot chart sat silent for the
    whole run and then dumped its log at the end, with nothing on screen to
    say it was alive.

    ``lost`` is the layers this frame lost, for a POOL WORKER only (None in
    the parent, which counted them itself). A worker leaves through os._exit,
    so fb_softfail's exit census never runs there; the parent merges this
    instead, or eleven of a fan's twelve hours drop out of the count."""
    global OUTPUT_DIR
    idx, h, out_dir, capture = job
    mark = None
    if capture:
        # The pending ledger this worker inherited across the fork is the
        # parent's, and the parent attaches it to its own next figure; a
        # frame that picked it up would file the same loss once per worker.
        mark = fb_softfail.checkpoint()
        fb_softfail.reset()
    _FRAME_SET_HOUR(h)
    os.makedirs(out_dir, exist_ok=True)
    OUTPUT_DIR = out_dir
    cap = io.StringIO() if capture else None
    root = logging.getLogger()
    saved_handlers, saved_stdout = root.handlers, sys.stdout
    if capture:
        handler = logging.StreamHandler(cap)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        root.handlers = [handler]
        sys.stdout = cap
    try:
        _FRAME_DISPATCH()
    except Exception as e:
        logging.error(f"F{h:03d} failed: {e}")
    finally:
        sys.stdout, root.handlers = saved_stdout, saved_handlers
    try:
        names = sorted(fn for fn in os.listdir(out_dir)
                       if fn.lower().endswith('.png'))
    except OSError:
        names = []
    lost = fb_softfail.since(mark) if capture else None
    return idx, h, names, (cap.getvalue() if capture else ''), lost


def render_hours(hours, set_hour, dispatch, out_dir_for, valid_label=None,
                 on_frame=None):
    """Render every hour in ``hours``, several at once where fork allows.
    ``on_frame(index, hour, names)``, when given, is called in THIS process
    the moment a frame's files exist — before the next one lands — so a
    caller can move it into place and say so while the rest still render.
    College of DuPage's grid lights hour by hour for that reason; a fan that
    only appears when its last hour is done is a dark grid for minutes.

    ``set_hour(h)`` installs the caller's per-frame state (its FHR/VALID_DT
    globals, the ICON valid time); ``dispatch()`` renders the current product;
    ``out_dir_for(index)`` says where that frame's PNG should land — give each
    frame its own directory when they'd otherwise collide. ``valid_label(h)``
    is an optional string for the frame header.

    Returns {index: [png filenames]}, so the caller keeps its own collection
    rules (the adapters park stills in the output dir; the CONUS suite moves
    them into the animation folder).

    Hour 0 always renders HERE, in this process, whatever the worker count: it
    proves the product works before six copies of it go out and fail together,
    and it warms every cache the workers then inherit free across the fork. If
    it produces nothing the failure is structural — the pool would just
    reproduce it six at a time — so the rest stays sequential and the caller's
    own error handling governs."""
    global _FRAME_SET_HOUR, _FRAME_DISPATCH, OUTPUT_DIR
    _FRAME_SET_HOUR, _FRAME_DISPATCH = set_hour, dispatch
    keep_out = OUTPUT_DIR
    results, n = {}, len(hours)

    def _header(h):
        """The frame banner. Goes out BEFORE a live frame renders and after a
        buffered one comes back, so in both cases it sits above its own log."""
        if n <= 1:
            return
        lab = valid_label(h) if valid_label else None
        print(f"\n===== F{h:03d}" + (f"  ({lab})" if lab else "")
              + " =====", flush=True)

    def _emit(res, headed=False):
        idx, h, names, log, lost = res
        fb_softfail.merge(lost)
        results[idx] = names
        done = len(results)
        if n > 1:
            print(f"PROGRESS {0.02 + 0.90 * done / n:.3f} "
                  f"Rendered F{h:03d} ({done}/{n})...", flush=True)
        if not headed:
            _header(h)
        if log:
            sys.stdout.write(log)
            sys.stdout.flush()
        if on_frame is not None:
            try:
                on_frame(idx, h, list(names))
            except Exception as e:                            # noqa: BLE001
                logging.warning(f"frame hook failed for F{h:03d}: {e}")

    try:
        _header(hours[0])
        _emit(_render_frame_job((0, hours[0], out_dir_for(0), False)),
              headed=True)
        rest = [(i, h, out_dir_for(i)) for i, h in enumerate(hours) if i]
        n_w = frame_workers(len(rest)) if results.get(0) else 1
        if n_w > 1:
            logging.info(f"Rendering the remaining {len(rest)} frames {n_w} "
                         f"at a time (they don't depend on each other).")
            import multiprocessing as mp
            with mp.get_context('fork').Pool(
                    n_w, initializer=_frame_worker_dies_with,
                    initargs=(os.getpid(),)) as pool:
                for res in pool.imap_unordered(
                        _render_frame_job, [j + (True,) for j in rest]):
                    _emit(res)
        else:
            for job in rest:
                _header(job[1])
                _emit(_render_frame_job(job + (False,)), headed=True)
                OUTPUT_DIR = keep_out
                # Nothing has rendered AT ALL several hours in: the failure is
                # structural (bad gate, absent field, dead feed) and every
                # remaining hour would fail identically. Stop hammering the
                # servers. A mid-run gap can't trip this — by then something
                # has rendered.
                if len(results) >= 4 and not any(results.values()):
                    logging.error(f"The first {len(results)} frames produced "
                                  f"nothing — skipping the remaining "
                                  f"{n - len(results)} hours (the errors "
                                  f"above would just repeat).")
                    break
    finally:
        OUTPUT_DIR = keep_out
    return results


def save_map_buf(buf, out_path):
    """Write a rendered-map PNG buffer to disk, run the active POST_SAVE_HOOK
    (side/row crop), and emit the '✅ Saved: <path>' line the GUI watches. The
    single choke point every jet writer routes through, so side-cropping and
    the Saved line stay consistent across CONUS and every adapter."""
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(buf.getbuffer())
    logging.info(f"✅ Generated {os.path.basename(out_path)}")
    # Anything a soft catch swallowed while this figure was being built lands
    # beside it as <out_path>.softfail.json, and the ledger resets for the next
    # figure. A chart that lost nothing writes no sidecar at all, so a find(1)
    # over the output tree is an honest census of the day's gaps.
    fb_softfail.attach(out_path)
    if callable(POST_SAVE_HOOK):
        try:
            POST_SAVE_HOOK(out_path)
        except Exception as _e:
            logging.warning(f"POST_SAVE_HOOK failed on {os.path.basename(out_path)}: {_e}")
    print(f"✅ Saved: {out_path}", flush=True)

# Standardized Text Styling for Axes and Labels
LABEL_STYLE = {
    'size': 11, 
    'fontweight': 'bold', 
    'color': 'white', 
    'path_effects': TEXT_OUTLINE
}

# ====================================================================
# FROSTBYTE GLASSY THEME EXTENSION
# Frosted-glass panels, glossy "gel" gradient bars and a TV-style header,
# matching the FROSTBYTE Skew-T look, applied across all map charts.
# ====================================================================
import colorsys
from matplotlib.patches import FancyBboxPatch

GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL   = '#222A35'   # Cool dark slate for the frosted body
# City NAMES, suite-wide (see place_city_label). A dull warm off-white that
# reads as a quieter relative of the gold city DOT (sat.CITY_DOT_COLOR
# #FFD966) instead of competing with it: pure white sat at the same value as
# the height lines and the road casings, so the names were the brightest thing
# on a chart whose subject is the fill underneath them.
CITY_LABEL_COLOR = '#EFE3BE'   # (CITY_LABEL_FS is defined up with the barbs,
                               # which are measured against it)

# --- Base geographic-feature styling ---------------------------------------
# Coastline / border / state line colors, overridable per-adapter (the WPac
# adapter flips these to cyan). Defaults preserve the original CONUS look.
# GEO_HALO, when set to a color, draws a wider halo of that color BENEATH the
# coast + borders so cyan lines stay legible over bright fills (e.g. 300-mb wind).
COAST_COLOR  = 'black'
BORDER_COLOR = 'black'
STATE_COLOR  = 'black'
GEO_HALO     = None
# Opt-in flags for the road overlays drawn through _draw_geo_features. Both
# default OFF; a caller flips the one it wants ONCE (module global) and then
# every product it renders picks up roads with no per-product wiring:
#   DRAW_INTL_ROADS  Natural Earth worldwide major highways (draw_major_roads) --
#                    the "interstate-equivalent" net for the regional adapters
#                    (Europe / Australia / Mideast / W.Pacific / Atlantic), set
#                    in each adapter's _apply_region_patches.
#   DRAW_US_ROADS    US Interstates / primary roads from the TIGER file
#                    (draw_interstates_from_shapefile), set by the CONUS forecast
#                    suite (forecast_maps) so its charts match the CONUS analysis
#                    maps -- those call draw_interstates_from_shapefile directly
#                    and leave this flag OFF, so there is never a double-draw.
DRAW_INTL_ROADS = False
DRAW_US_ROADS   = False
# Per-chart road restyle, honoured by BOTH road drawers (US Interstates AND the
# Natural Earth international net) so a chart that recolours its roads gets the
# whole net, on CONUS and overseas alike. None = the suite default white casing
# with a thin black core. run_upper_air_pipeline sets/restores it per product.
# Per-chart road restyle, honoured by BOTH road drawers (US Interstates AND the
# Natural Earth net) so an override reaches the whole net at once. Nothing in
# tree sets it today -- the suite runs one road identity everywhere (see
# ROAD_ACCENT) -- it stays as the hook a future per-chart exception would use.
ROAD_STYLE = None   # {'casing_color','casing_lw','core_color','core_lw'} or None
# Master on/off for the road overlay, honoured by BOTH road drawers so one
# switch covers the US Interstates and the international net together. Gated
# inside the drawers rather than at the ~10 call sites so a new chart cannot
# forget to respect it. NOTE this is the regional/CONUS engine only -- the
# state maps draw their own roads and are deliberately unaffected.
#
# OFF by default, on every map and every region. At synoptic scale a road net
# is a bright mesh over the field the chart exists to show, and defaulting it
# on meant every product had to remember to turn it off. --roads (or the GUI's
# Roads switch) asks for it; --no-roads is kept as an explicit no-op so old
# command lines and saved presets do not break.
SHOW_ROADS = False

# Master on/off for the boxology overlay on run_thickness_pipeline (crosshatch
# shading of geostrophic thermal advection, read off where the isobars cross
# the thickness lines -- see fb_boxology). OFF by default: it is a genuinely
# different reading of the chart, layered densely enough over a sharpening
# wave to compete with the fill it sits on, not something every thickness
# chart should carry unasked. --boxology (or the GUI's Boxology switch) turns
# it on; only run_thickness_pipeline reads this, so it is harmless set on any
# other product.
DRAW_BOXOLOGY = False

# Master on/off for the gridded temperature stamps -- the value of the fill,
# printed on a snapped lat/lon lattice (see fb_temp_stamps). Every product
# whose FILL is a temperature reads this: the surface analysis in every region
# and the 850/700/500 hPa temperature charts. OFF by default, because a chart
# that already carries labelled isotherms does not need the numbers to be
# legible -- they are for reading a value off a fill the isotherms are too
# coarse to resolve, which is a choice, not a default. --temp-stamps (or the
# GUI's Temps switch) turns them on; harmless set on any other product.
DRAW_TEMP_STAMPS = False
# Default road core. Chartreuse measures as the ONLY hue that never sinks into
# any fill this suite uses: 5th-pct dE76 against the worst ramp is 65 (mean 85),
# where the old WHITE core scored 4 (mean 15) -- white was invisible somewhere on
# essentially every chart, leaving a 0.7-wide black line to carry the whole net.
# It is also clear of every existing line family (nearest is gold at dE 50, and
# roads are solid where isotherms are dashed). Tightest fill anywhere is the WPC
# ERO 'Slight' yellow at dE 31 -- still above the ~25 vanish threshold, and those
# bands are alpha-blended, so the black casing carries the separation regardless.
#
# The wind charts briefly ran a CYAN core instead -- on their YlOrBr fill cyan
# edges chartreuse 68 to 65. Reverted 2026-07-27: that comparison only scored
# road-vs-FILL. Roads also have to separate from GEOGRAPHY, and draw_geo_cyan
# haloes every coast and border in GLASS_ACCENT -- the identical #00BFFF, dE 0.
# On road-dense views (Europe 850) the net and the coastline blurred into one
# another. Chartreuse sits dE 137 from cyan geography and 139 from the red the
# jet/WV charts use, so ONE road identity works on every chart.
ROAD_ACCENT = '#B2FF00'
# --- Shared reference-layer z band -------------------------------------------
# Bottom-to-top stacking of the reference stack every product shares:
#   roads 9.5-11  ->  city dots  ->  Interstate shields 11.5/11.6  ->  STATION
#   PLOTS  ->  city names  ->  (fronts 15, temperature stamps 15.5, pressure
#   centers 16, on top of it all).
# The station models are DATA, so they ride ABOVE the road net that used to bury
# them, but stay UNDER the place names that say WHERE the data is; the dot a name
# belongs to clears the roads with it, so the pair never gets split by a highway.
# The regional adapters' draw_*_cities helpers pass these; the CONUS overlay
# hardcodes the same numbers in sat.draw_us_overlays / sat.draw_city_labels
# (sat.py can't import this module -- the dependency runs the other way).
Z_CITY_DOT      = 11.2
Z_STATION_PLOTS = 11.7
Z_CITY_LABEL    = 12.0
# Faint county reference layer, drawn through _draw_geo_features on every
# product whose view is a US one (see _draw_us_counties for the gate). ON by
# default -- a US chart without counties reads as a floating blob; an adapter
# or a one-off render clears this to opt out.
DRAW_US_COUNTIES = True
# ETOPO terrain hillshading over land, drawn through _draw_geo_features on
# every product (fb_topo.draw_terrain_shading). ON by default suite-wide;
# --no-topo or FB_NO_TOPO=1 clears it for a run.
DRAW_TERRAIN = os.environ.get('FB_NO_TOPO', '') not in ('1', 'true', 'yes')
# Counties are their OWN tier, so they get their own color instead of
# inheriting STATE_COLOR: a dim steel blue that sits a step below both the
# cyan accent (outlook/WWA state lines) and the black analysis geography, and
# stays legible on dark land AND under bright CAPE/PWAT fills. Matches the
# radar_mrms county mesh. Set to 'auto' to follow STATE_COLOR instead (falling
# back to the cyan accent when STATE_COLOR is too dark to see).
COUNTY_COLOR = '#8FA9BC'

# metpy's USCOUNTIES feature memoized per scale -- a multi-product run (or an
# animation) pays the shapefile load once instead of per frame. Mirrors
# radar_mrms._county_feature; None means metpy or the download is unavailable,
# and the caller just skips the layer.
_COUNTY_FEATURES = {}


def _county_feature(scale):
    """metpy USCOUNTIES at `scale` ('20m'/'5m'/'500k'), memoized (see above)."""
    if scale not in _COUNTY_FEATURES:
        try:
            from metpy.plots import USCOUNTIES
            _COUNTY_FEATURES[scale] = USCOUNTIES.with_scale(scale)
        except Exception as _e:
            logging.warning(f"County boundaries unavailable ({_e}); skipping.")
            _COUNTY_FEATURES[scale] = None
    return _COUNTY_FEATURES[scale]


def _is_us_view(ax, extent=None):
    """True when the axes shows a US, regional-scale view -- the gate for the
    county layer AND for the heavier state-line weight (US states carry the
    political read that national borders carry abroad; foreign provinces are a
    reference tier and stay light). Two conditions, same as the county layer
    has always used: a <=70 deg lon span (counties/states at hemispheric scale
    are ink, not information), and an intersection with a US box.

    ``extent`` (lon W, lon E, lat S, lat N) states the view instead of asking
    the axes, for panels whose own answer is useless (see _draw_us_counties).
    Never raises: a projection that can't report a PlateCarree extent (the
    polar axes) answers False."""
    try:
        x0, x1, y0, y1 = extent if extent else ax.get_extent(ccrs.PlateCarree())
        if not (0 < x1 - x0 <= 70):
            return False
        # lon W, lon E, lat S, lat N -- Aleutians past the dateline get their
        # own box so an AK view isn't rejected for sitting in the E hemisphere.
        us_boxes = [(-125.5, -66.0, 23.5, 49.8), (-170.0, -129.0, 51.0, 72.0),
                    (168.0, 180.0, 50.0, 56.0), (-161.0, -154.5, 18.5, 22.5),
                    (-68.0, -64.5, 17.5, 18.7)]
        return any(x0 < bx1 and x1 > bx0 and y0 < by1 and y1 > by0
                   for bx0, bx1, by0, by1 in us_boxes)
    except Exception:
        return False


def _draw_us_counties(ax, alpha=0.95, linewidth=0.65, zorder=3.0, halo_lw=None,
                      extent=None, scale=None, color=None):
    """Dash-accent US county lines on any axes whose view is a US one.

    The suite's shared ground truth: counties are how every US warning, LSR and
    forecast-office product is written, so a chart that stops at state lines
    makes the reader guess. Drawn as the state lines' own two-tone treatment
    (line over a black casing) one tier quieter: FINE DASHES where the states
    are dotted, steel blue where the states are cyan, a weight step thinner --
    so counties are legible over any fill yet never read as state borders.
    Z3.0 sits below the outlook bands / WWA polygons, above the analysis fills.
    See the color note below.

    Two gates keep it off the charts it would only clutter:
      * the view must intersect a US box (CONUS / AK+Aleutians / HI / PR) --
        the Europe, WPac, Australia and Mideast adapters share this helper;
      * the view must be regional, not hemispheric (a <=70 deg lon span) --
        counties at global or polar scale are ink, not information.
    Scale follows the span, same tiers as the radar mesh: metpy's coarse '20m'
    set on a CONUS-wide view, '5m' on a sector, the full '500k' on a tight zoom.
    Never fatal: a missing metpy or a projection that can't report a PlateCarree
    extent (the polar axes) just skips the layer.

    ``extent`` (lon W, lon E, lat S, lat N) states the view instead of asking
    the axes, for the panels whose own answer is useless: the CPC Aleutian
    strip is a dateline-centered PlateCarree, so get_extent reports a 360 deg
    span and both gates would (wrongly) reject it. Pass the E-hemisphere edge
    unwrapped past 180 there (166 -> 197) so the span stays a real width.
    ``scale`` overrides the span-derived county resolution; ``color`` overrides
    COUNTY_COLOR for one call.

    Color does NOT follow STATE_COLOR (unless COUNTY_COLOR is 'auto'): counties
    are their own tier, and inheriting broke both ways -- on the cyan charts
    they became the state lines' exact hue, and the analysis family draws its
    geography BLACK, where a dotted hairline at reference alpha is invisible on
    the dark land fill and the darker data fills alike. A layer nobody can see
    is just render time. See COUNTY_COLOR."""
    if not DRAW_US_COUNTIES:
        return
    try:
        if not _is_us_view(ax, extent):
            return
        x0, x1, y0, y1 = extent if extent else ax.get_extent(ccrs.PlateCarree())
        span = x1 - x0
        if color is None:
            color = COUNTY_COLOR
            if color == 'auto':
                r, g, b = mcolors.to_rgb(STATE_COLOR)
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                color = STATE_COLOR if lum > 0.35 else GLASS_ACCENT
        if scale is None:
            scale = '20m' if span > 26 else ('5m' if span > 11 else '500k')
        feat = _county_feature(scale)
        if feat is None:
            return
        # Weight follows the ZOOM, the way the city labels do: more as you zoom
        # in, less as you zoom out. Evan's calls (2026-07-26): counties at
        # state-like weight on the SECTOR views -- but NONE at all on the
        # CONUS-wide charts. There are ~3000 counties; at national scale even
        # a promoted mesh turned the eastern US into texture, and the earlier
        # "whisper" compromise was invisible -- so the wide tier draws nothing.
        # The CPC AK/Aleutian insets live in the same >26 deg span band but
        # keep their thin mesh (Evan asked for it, 2026-07-25): they announce
        # their view via `extent`, so an explicit extent opts out of the skip.
        #   >26 deg  CONUS-wide  : NO counties (unless extent= says otherwise)
        #   11-26    state/sector: ~0.77 lw, cased -- near state weight
        #   <=11     tight zoom  : full weight, counties are the subject
        # The defaults ARE the tight-zoom treatment; tiers scale DOWN from
        # there multiplicatively, so explicit caller values (the CPC insets)
        # scale with the same intent.
        if span > 26:
            if extent is None:
                return
            lw_z, a_z = linewidth * 0.62, alpha * 0.82
        elif span > 11:
            lw_z, a_z = linewidth * 0.85, alpha * 0.92
        else:
            lw_z, a_z = linewidth, alpha
        # halo None -> the line plus ~0.5 px of casing on each side. Scaling the
        # MARGIN rather than fixing a width keeps the small-panel callers honest:
        # the CPC insets draw thin, where a fixed 1.5 casing would read as
        # black county lines with a steel core.
        #
        # The casing matters because #8FA9BC sits at mid luminance: against a
        # mid-tone data fill the bare line measures 1.0-1.5:1 (invisible), and
        # raising alpha barely moves it (1.04 on the 110 F tan even at 0.70).
        _halo = (lw_z + 0.95) if halo_lw is None else halo_lw
        # Fine dashes, not the states' dots: dashes keep ~60% of their ink
        # (dots keep ~half), so the same width reads a touch stronger AND the
        # texture difference keeps a county line from ever being mistaken for
        # a state line where they run parallel.
        _dash = (0, (2.4, 1.6))
        # Inverted with the rest of the geography stack (2026-07-27): BLACK
        # core outlined in the county tier's own steel accent, so counties
        # match the coast/border/state look while the hue still separates
        # them from the state lines. An UN-cased caller (halo_lw=0, the CPC
        # insets) keeps the steel CORE instead -- a bare black hairline is
        # the invisible-layer problem all over again.
        if _halo:
            ax.add_feature(_county_feature(scale), facecolor='none', linestyle=_dash,
                           edgecolor=color, linewidth=_halo,
                           alpha=min(1.0, a_z * 0.9), zorder=zorder - 0.05)
        ax.add_feature(feat, facecolor='none',
                       edgecolor='black' if _halo else color, linestyle=_dash,
                       linewidth=lw_z, alpha=a_z, zorder=zorder)
    except Exception as _ce:
        fb_softfail.note("county boundaries", _ce)
        logging.warning(f"County boundaries skipped ({type(_ce).__name__}: {_ce})")


def _draw_geo_features(ax, res='10m', border_lw=0.9, border_alpha=0.9,
                       state_lw=0.6, state_alpha=0.75, halo_lw=2.0,
                       coast_lw=1.4, coast_halo_lw=3.0, state_halo_lw=1.8):
    """Ocean/land fill + coastline / country-border / state lines, colored from
    the module constants. When GEO_HALO is set, a wider halo of that color is
    laid under the coast + borders first, so cyan lines read cleanly over bright
    fills. Adapters (e.g. WPac) recolor by setting COAST_COLOR/BORDER_COLOR/
    STATE_COLOR/GEO_HALO before rendering.

    The defaults ARE tropical_atl.py's political-boundary theme -- crisp 10m
    coasts with fine, faint DOTTED country + state/province borders -- shared by
    every product (upper-air, surface, PWAT, CAPE, outlooks, and the forecast
    maps that call through here) so the whole suite reads as one map. Only the
    colors change per adapter; the dotted treatment stays. Knobs, pass to
    override (e.g. a coarser res for a big hemispheric domain):
      res          Natural Earth scale ('10m'/'50m'/'110m') for every feature;
                   None falls back to cartopy's 110m default.
      border_lw / border_alpha   country-border dotted line width / opacity.
      state_lw  / state_alpha    state/province dotted line width / opacity.
      halo_lw      width of the GEO_HALO under-stroke on the borders; keep it
                   near ~2x border_lw so a thin accent isn't swallowed by a fat
                   halo.
      coast_lw / coast_halo_lw   same pair for the coastline (the surface
                   analyses run these heavier -- see draw_geo_cyan)."""
    _feat = (lambda f: f.with_scale(res)) if res else (lambda f: f)
    ax.add_feature(_feat(cfeature.OCEAN), facecolor=OCEAN_COLOR, zorder=0)
    ax.add_feature(_feat(cfeature.LAND), facecolor=LAND_COLOR, zorder=0)
    # ETOPO hillshade over land, zorder 1.75: above EVERY data fill — the
    # surface analyses run their contourf at an explicit 1.5, which is level
    # with fb_topo's old default and, being added later, painted straight
    # over the shade (terrain never showed on the MSLP charts) — while still
    # below contour lines (2) and the coast/border stack (3), so terrain
    # texture never dims line work or labels. DEM is fetched once per extent
    # then cached; any failure logs and skips, never breaks a map.
    if DRAW_TERRAIN:
        try:
            import fb_topo
            fb_topo.draw_terrain_shading(ax, zorder=1.75)
        except Exception as _e:                              # noqa: BLE001
            logging.warning(f"terrain shading skipped: {_e}")
    if GEO_HALO:
        ax.add_feature(_feat(cfeature.COASTLINE), edgecolor=GEO_HALO, linewidth=coast_halo_lw, zorder=2.9)
        ax.add_feature(_feat(cfeature.BORDERS), edgecolor=GEO_HALO, linestyle=':', linewidth=halo_lw, zorder=2.9)
    ax.add_feature(_feat(cfeature.COASTLINE), edgecolor=COAST_COLOR, linewidth=coast_lw, zorder=3)
    ax.add_feature(_feat(cfeature.BORDERS), edgecolor=BORDER_COLOR, linestyle=':', linewidth=border_lw, zorder=3, alpha=border_alpha)
    # State / province boundaries. facecolor='none' so only the lines draw over
    # the fills; wrapped because the 10m admin_1 shapefile downloads on first use
    # (mirrors tropical_atl.py's guard).
    #
    # These get the SAME black casing as the coast/borders. They went without
    # one for a long time, which is why they read weak on a filled chart no
    # matter how the color was chosen: bare cyan measures 1.5-1.7:1 against the
    # 50-70 F band and 1.25:1 against the 110 F tan. Width was never the fix.
    try:
        if GEO_HALO:
            ax.add_feature(_feat(cfeature.STATES), facecolor='none', edgecolor=GEO_HALO,
                           linestyle=':', linewidth=state_halo_lw, zorder=2.9,
                           alpha=min(1.0, state_alpha * 0.95))
        ax.add_feature(_feat(cfeature.STATES), facecolor='none', edgecolor=STATE_COLOR,
                       linestyle=':', linewidth=state_lw, zorder=3, alpha=state_alpha)
    except Exception as _e:
        fb_softfail.note("state/province boundaries", _e)
        print(f"[DEBUG] state/province boundaries unavailable ({type(_e).__name__}); skipping.")
    # County lines under the state lines' own theme -- self-gating on a US,
    # regional-scale view, so the overseas adapters that share this helper are
    # a no-op (see _draw_us_counties).
    _draw_us_counties(ax)
    # Road overlays (both opt-in, see the DRAW_*_ROADS flags). The regional
    # adapters flip on the worldwide Natural Earth net; the CONUS forecast suite
    # flips on the TIGER US Interstates so its charts match the CONUS analysis
    # maps. Each clips to the axis extent, so an out-of-region view is a no-op.
    if DRAW_INTL_ROADS:
        draw_major_roads(ax)
    if DRAW_US_ROADS:
        draw_interstates_from_shapefile(ax)


def draw_geo_black(ax, **kw):
    """`_draw_geo_features` with the geography forced BLACK and un-haloed, then
    the module colors restored. The regional surface analyses (Atlantic / Europe
    / Mideast / WPac / Australia) want black coast + borders over their bright
    temperature fill -- the CONUS surface look -- even though those adapters set
    the region theme to cyan for their other products. This keeps them on the
    shared 10m dotted-boundary theme without each one re-hardcoding it."""
    global COAST_COLOR, BORDER_COLOR, STATE_COLOR, GEO_HALO
    _prev = (COAST_COLOR, BORDER_COLOR, STATE_COLOR, GEO_HALO)
    COAST_COLOR = BORDER_COLOR = STATE_COLOR = 'black'
    GEO_HALO = None
    try:
        _draw_geo_features(ax, **kw)
    finally:
        COAST_COLOR, BORDER_COLOR, STATE_COLOR, GEO_HALO = _prev


def draw_geo_cyan(ax, color=None, **kw):
    """`_draw_geo_features` in the shared accent boundary theme: BLACK coast +
    borders outlined in a CYAN halo, run heavier than the raw defaults. This is
    the suite-wide treatment -- surface, upper-air, CAPE, PWAT, outlooks, WWA,
    the polar discs -- so geography reads the same everywhere. ``color``
    overrides the accent (the jet-level / WV upper-air charts pass 'red').

    Why not plain black (what these charts used to do): the surface temperature
    colormap runs white -> navy -> magenta -> cyan -> green -> yellow -> red ->
    tan -> white, so NO single line color clears 3:1 contrast across it. Black
    vanishes into the dark navy (-20 F, 1.34:1) and the dark reds that cover a
    summer desert (100 F, 2.91:1) -- which is exactly how a Mideast chart ends
    up with invisible countries. Cyan alone is no better: it dies on the tan
    110 F fill (1.25:1) and at 50 F the fill IS cyan (1.69:1).

    The PAIR is what works. Where cyan fails the fill is bright, so the black
    halo carries the line; where black fails the fill is dark, so the cyan
    carries it. Worst case for the pair is ~3.4:1 (the 90-100 F dark reds),
    above the 3:1 floor for line work. White scores higher still, but the MSLP
    isobars already own white -- cyan keeps the boundaries a distinct tier and
    matches the suite's cyan accent (GLASS_ACCENT, same as the axis labels).

    Only the NATIONAL borders get the big width bump (1.6 vs the shared 0.9):
    the dotted pattern loses ~half its ink to the gaps, so a hairline dotted
    line reads far weaker than its linewidth suggests over a busy fill. The
    coast stays near its old weight (1.5) on purpose -- scaled up with the
    borders it became the loudest thing on the map, pulling the eye before the
    pressure pattern and fighting the cyan city/axis labels for the same visual
    channel. Provinces stay a faint reference tier. Order of loudness, top
    down: national borders > coast > provinces. Callers can override any knob.

    The same argument covers the charts with no full-field fill at all (the
    outlooks, WWA, MD, the sparse smoke/dust plumes): they sit on the suite's
    own dark basemap, and LAND_COLOR/OCEAN_COLOR score 1.48/1.44 against black
    -- so black boundaries were never really visible on those either."""
    global COAST_COLOR, BORDER_COLOR, STATE_COLOR, GEO_HALO
    _prev = (COAST_COLOR, BORDER_COLOR, STATE_COLOR, GEO_HALO)
    # Inverted 2026-07-27 (Evan): BLACK core outlined in the accent, matching
    # the black-on-white isobar/height flip. Same contrast pair as before --
    # where black fails the fill is dark and the accent halo carries the line;
    # where the accent fails the fill is bright and the black core carries it
    # -- the roles just swapped, so the worst-case ratios are unchanged.
    COAST_COLOR = BORDER_COLOR = STATE_COLOR = 'black'
    GEO_HALO = (color or GLASS_ACCENT)
    # US views run their states heavier: inside CONUS there is barely any
    # national border in frame, so the STATE line is the political read that
    # the country border carries abroad. A foreign province (Saudi governorate,
    # Australian state) is a reference tier and stays light -- bumping those
    # globally just re-clutters the regional charts.
    _states = ({'state_lw': 1.15, 'state_alpha': 0.95, 'state_halo_lw': 2.4}
               if _is_us_view(ax) else
               {'state_lw': 0.8, 'state_alpha': 0.70, 'state_halo_lw': 1.8})
    kw = {'border_lw': 1.6, 'border_alpha': 1.0, 'halo_lw': 3.2,
          'coast_lw': 1.5, 'coast_halo_lw': 3.0, **_states, **kw}
    try:
        _draw_geo_features(ax, **kw)
    finally:
        COAST_COLOR, BORDER_COLOR, STATE_COLOR, GEO_HALO = _prev


GLASS_ALPHA  = 0.62        # Frosted translucency
GLASS_SHINE  = 0.10        # Strength of the top sheen


def _glossy_gradient(base_color, n_points=256):
    """Vertical 'hard gel' gradient (bright reflection top -> base -> dark
    horizon -> soft reflective bottom). Returns an (n, 1, 3) image array so
    imshow renders it as horizontal bands from top to bottom."""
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
    col = np.stack([R, G, B], axis=-1)
    return col.reshape(len(R), 1, 3)


def add_glass_panel(fig, x, y, w, h, accent=GLASS_ACCENT, fill=GLASS_FILL,
                    alpha=GLASS_ALPHA, radius=0.012, zorder=2, shine=True):
    """Frosted-glass rounded panel built from figure-level artists. Pass a low
    zorder to sit behind content, or a high one to back a floating element."""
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
    """Draw a single rounded glossy 'gel' bar (gradient fill + shine + rim) in
    its own transparent axes, returning that axes for optional extra drawing."""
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


# ---------------------------------------------------------------------------
# FROSTBYTE EMBLEM BADGE (replaces the drawn "FROSTBYTE" gel text badge).
# Point FROSTBYTE_ICON at your SVG. The loader tries, in order: a same-named
# .png next to the SVG (no runtime deps), cairosvg, then ImageMagick `convert`.
# Each result is sanity-checked, so a weak renderer's black-disc output is
# rejected and the header falls back to the drawn gel badge instead.
# ---------------------------------------------------------------------------
FROSTBYTE_ICON = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons', 'frostbyte_metoc_icon.svg')
BADGE_EMBLEM_SCALE = 1.8   # emblem height as a multiple of the header-bar height
EMBLEM_DRAW_SCALE = 0.72   # shrink ONLY the drawn emblem; layout/anchor stay put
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
    """Rasterize the FrostByte emblem to an RGBA array (cached). Tries, in order:
    a same-named .png next to the SVG, cairosvg, then ImageMagick `convert`. Each
    result is sanity-checked, so a weak renderer's black-disc output is rejected
    and the caller falls back to the drawn gel badge instead. Returns the array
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
        from PIL import Image
        return np.asarray(Image.open(png_path).convert('RGBA')) if os.path.exists(png_path) else None

    def _from_cairosvg():
        if not os.path.exists(path):
            return None
        import cairosvg
        from PIL import Image
        png = cairosvg.svg2png(url=path, output_width=px, output_height=px)
        return np.asarray(Image.open(io.BytesIO(png)).convert('RGBA'))

    def _from_convert():
        if not os.path.exists(path):
            return None
        import subprocess, tempfile
        from PIL import Image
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

    if arr is None:
        logging.info(f"Badge emblem unavailable/garbled for {path}; using the drawn "
                     f"FROSTBYTE gel badge. For the emblem, install librsvg2-bin and run "
                     f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None):
    """Place the square FrostByte emblem with its right edge at x_right and its
    bottom at y_bottom (figure fractions), kept square in inches and sized to
    `size_frac` of the figure height. Returns the badge's left x for layout, or
    None if the icon couldn't be loaded."""
    if icon is None:
        icon = load_badge_icon()
    if icon is None:
        return None
    fig_w_in, fig_h_in = fig.get_size_inches()
    w_frac = (size_frac * fig_h_in) / fig_w_in        # square in inches
    x0 = x_right - w_frac
    iax = fig.add_axes([x0, y_bottom, w_frac, size_frac], zorder=34)
    iax.imshow(icon, interpolation='antialiased')
    iax.axis('off')
    iax.patch.set_alpha(0.0)
    return x0


def _wrap_title_lines(title, avail_frac, fig_w_pt, size_ladder, max_lines=2):
    """Greedy word-wrap `title` into at most `max_lines` rows, returning
    (lines, ts) for the LARGEST font in `size_ladder` (points) whose wrap fits
    `avail_frac` (figure-fraction width). Character widths use the same bold
    ~0.62-em/char estimate as the single-line auto-fit in draw_glass_map_header.
    A leading em-dash / hyphen on a continuation row is dropped, so a title
    split at its ' — ' separator reads cleanly. Falls back to the smallest
    ladder size (accepting however many rows it needs) so a stray long word
    can never overflow the bar."""
    def _wrap(ts):
        budget = max(1.0, avail_frac * fig_w_pt / (ts * 0.62))   # chars per row
        lines, cur = [], ''
        for word in title.split(' '):
            trial = (cur + ' ' + word).strip()
            if len(trial) <= budget or not cur:
                cur = trial
            else:
                lines.append(cur); cur = word
        if cur:
            lines.append(cur)
        return [lines[0]] + [re.sub(r'^[—\-]\s*', '', ln) for ln in lines[1:]]
    for ts in size_ladder:
        lines = _wrap(ts)
        if len(lines) <= max_lines:
            return lines, ts
    return _wrap(size_ladder[-1]), size_ladder[-1]


# ---------------------------------------------------------------------------
# BROADCAST BANNER THEME (the state maps' header, shared via fb_banner.py).
# The house header for the whole map family: every product that routes through
# draw_glass_map_header (CONUS + sectors, the outlook and severe families, the
# OCONUS regional adapters, forecast_maps, cross_section, ...) renders the
# TV-style two-tier banner. On by default -- FB_BANNER_THEME=0 restores the old
# flat gel bar.
# ---------------------------------------------------------------------------
import fb_banner
import fb_pressure_centers as _fb_hl
import fb_temp_stamps as _fb_ts
import fb_valid_time as _fb_vt              # weekday + year + local clock stamp
from fb_attribution import eumetsat_credit   # EUMETSAT license para. 6 attribution
BANNER_THEME = fb_banner.banner_enabled()
BANNER_ACCENT = fb_banner.BANNER_ACCENT
set_banner_stamp = fb_banner.set_stamp     # products announce an official time
BANNER_MIN_IN = 0.80    # floor before the MAP gives up height instead
BANNER_GAP_IN = 0.14    # clear air between the banner and the map's top edge


def streak_line_grays(levels):
    """Grayscale ramp for the jet-streak contour lines: mid-gray at the bottom
    of the ladder, darkening as the speed climbs.

    The rings used to be one flat class colour, so a 60 kt loop and a 140 kt
    loop looked identical and the only way to tell them apart was to find and
    read a label. Shade carries that instead: the darker the ring, the faster
    the air inside it, which is legible at a glance and at a glance is when you
    read a jet chart.

    Starts just under the middle of a plain grayscale bar, because the rings
    sit on a bright cyan-to-magenta wind fill and anything lighter disappears
    into it. Floors at 0.05 rather than 0.0 so the innermost ring stays
    distinguishable from the casing drawn under it.
    """
    lv = list(levels or [])
    n = len(lv)
    if n == 0:
        return []
    if n == 1:
        return [(0.5, 0.5, 0.5)]
    out = []
    for i in range(n):
        g = 0.45 - (0.45 - 0.05) * (i / (n - 1))
        out.append((g, g, g))
    return out


def hatch_jet_max(ax, gx, gy, field, lon, lat, levels, color, rung_out=None,
                  zorder=4.15):
    """Hatch ONE jet max: the closed area at the heart of the streak whose
    star sits at (lon, lat).

    Called per SEEDED core, and only per seeded core. The seeder is the one
    authority on what a jet max IS -- it stars every real wind maximum,
    keeps a merged cluster's secondary maxima as star-only members, and
    demotes over-budget cores to stars instead of dropping them -- so the
    star set and the oval set are the same set by construction. Hatching
    field maxima the seeder never starred was tried and reverted: every
    closed 30 kt terrain bump and sub-jet eddy on the chart grew an oval
    (Evan: "there should only be a green oval around a jet max"). One star,
    one oval; no star, no oval.

    The bound starts at the highest ladder rung under the core's local peak
    and grows in 2 kt steps until the ring both CLOSES and is this core's
    ALONE:

      closes -- every cell ringing the connected region >= bound is finite.
      A region cut by a masked (NaN) zone has no closed isotach, only an
      open ARC, and drawing arcs scattered green fragments along every mask
      boundary (the other half of the same complaint). This is also why the
      caller hands over the class-BLIND speed field: the airmass
      classifier's boundaries slice straight through real jets, and the
      oval is a statement about the wind maximum, not about class
      membership. The GRID edge is deliberately NOT a cut: a Pacific jet
      entering from BC carries maxima whose isotachs run off the top of the
      domain, and a real chart draws that feature clipped at the frame --
      the fetch pads the grid past EXTENT, so the open ends land outside
      the visible frame and the oval reads as continuing off-chart (which
      it is). Demanding full closure there left every near-edge star bare,
      which is complaint number one again.

      alone -- the region contains no already-hatched cell, so a secondary
      core's ring pinches off above the saddle instead of swallowing a
      stronger neighbour's oval whole.

    If nothing below (peak - 1 kt) manages both, the core has no closed
    centre of its own and nothing is drawn: either its star already sits
    inside a neighbour's oval (the box test below returns early on that),
    or the field is genuinely too flat to close, and inventing a ring would
    put an isotach on the chart the analysis cannot support.

    `rung_out` (float grid, NaN = unhatched) records each oval's bounding
    level and is the ledger between calls: it is how a later core knows the
    ground is taken, and how the streak block turns the inline label on an
    oval's own bounding ring green.

    `color` is the doctrine colour (JET_MAX_HATCH_COLOR), not a step on the
    speed ramp. The rings carry speed in grayscale; the max is a NAMED
    feature on an analysed chart and is called out the way the manuals call
    for it.

    Unfilled (colors='none'), so only the hatch marks land and the wind
    fill, terrain and height contours underneath stay visible. Never fatal:
    on some cores this legitimately draws nothing at all.
    """
    try:
        if not np.isfinite(field).any():
            return None
        x1, y1 = gx[0, :], gy[:, 0]
        j = int(np.argmin(np.abs(x1 - float(lon))))
        i = int(np.argmin(np.abs(y1 - float(lat))))
        # A small box, not the exact cell: the star sits at the RAW-grid max,
        # and the easterly/vortex-masked field can peak a cell or two away
        # (or be NaN right under the star at a mask-boundary pixel).
        i0, j0 = max(i - 3, 0), max(j - 3, 0)
        box = field[i0:i + 4, j0:j + 4]
        if not np.isfinite(box).any():
            # Also a bare star, also worth answering from the log.
            logging.info(f"jet max oval declined at ({lat:.1f}, {lon:.1f}): "
                         f"field is masked (NaN) across the core box")
            return None
        if rung_out is not None and np.isfinite(rung_out[i0:i + 4, j0:j + 4]).any():
            return None                    # already inside (or on) an oval
        bi, bj = np.unravel_index(int(np.nanargmax(box)), box.shape)
        ci, cj = i0 + int(bi), j0 + int(bj)
        peak = float(box[bi, bj])
        # levels arrives as the fill's ndarray in production and as a plain
        # list from the tests -- `levels or []` blows up on the ndarray.
        _ls = [] if levels is None else np.asarray(levels).ravel().tolist()
        # <= peak - 2, not < peak: a max that GRAZES its isotach (100.1 kt
        # over a 100 rung) closes a two-cell sliver there -- a green speck
        # that reads as a bare star at chart scale. Grazing cases bound one
        # rung down instead, where the oval has body.
        lv = sorted({float(x) for x in _ls if float(x) <= peak - 2.0})
        b = lv[-1] if lv else peak - 6.0
        b0 = b
        finite = np.isfinite(field)
        hatched = np.isfinite(rung_out) if rung_out is not None else None
        while True:
            lab = ndimage.label(finite & (field >= b))[0]
            rid = lab[ci, cj]
            if rid == 0:
                return None                # climbed past the core itself
            mine = lab == rid
            # An "oval" covering a quarter of the chart is not a jet max,
            # it is a flat field exceeding a low bound everywhere (an
            # off-ladder bound over open ocean does exactly that, and its
            # whole-grid region has an EMPTY ring, which would pass the
            # closure test below). Climb instead.
            ok = mine.sum() <= 0.25 * finite.sum()
            if ok:
                # Cut by a masked zone: an arc, not a ring. The ring never
                # reaches past the array, so the grid edge is not a cut
                # (see the docstring) -- only interior NaN is.
                ring = ndimage.binary_dilation(mine) & ~mine
                ok = bool(np.isfinite(field[ring]).all())
            if ok and (hatched is None or not (mine & hatched).any()):
                break
            b += 2.0
            if b >= peak - 1.0:
                # The one decline worth a log line: a STAR is on the chart
                # with no oval, and "why" should be answerable from the
                # engine log rather than from a debugger.
                logging.info(
                    f"jet max oval declined at ({lat:.1f}, {lon:.1f}): "
                    f"no bound in {b0:.0f}..{peak - 1:.0f} kt closes a ring "
                    f"of its own (peak {peak:.0f} kt)")
                return None                # nothing below the peak closes
        # Contour a copy masked to the region, dilated 2 cells: matplotlib
        # breaks a contour at NaN corners, and an un-dilated mask ends
        # exactly ON the crossing it is supposed to trace.
        band = ndimage.binary_dilation(mine, iterations=2)
        sub = np.where(band, field, np.nan)
        cs = ax.contourf(gx, gy, sub, levels=[b, 1e4],
                         colors='none', hatches=['///'], zorder=zorder)
        # A SOLID outline on the oval. Every other ring on the chart is
        # dashed, so solid means "this is the max" without a legend entry.
        _edge_cs = ax.contour(gx, gy, sub, levels=[b], colors=[color],
                              linewidths=2.2, linestyles='-',
                              zorder=zorder + 0.06)
        # A THIN BLACK outline. Enough to lift the green off the deep
        # purple/magenta the fastest wind fill paints under it, without the
        # casing becoming the thing you notice.
        _edge_cs.set_path_effects([pe.Stroke(linewidth=3.4, foreground='black'),
                                   pe.Normal()])
        try:                           # matplotlib >= 3.8: the set IS the artist
            cs.set_edgecolor(color)
            cs.set_linewidth(0.0)
        except AttributeError:         # older: per-collection
            for coll in cs.collections:
                coll.set_edgecolor(color)
                coll.set_linewidth(0.0)
        if rung_out is not None:
            rung_out[mine] = b
        return cs
    except Exception as e:
        fb_softfail.note("jet max hatching", e, lon=lon, lat=lat)
        logging.warning(f"Jet max hatching skipped: {e}")
        return None


def arrow_jet_axis_end(ax, segs, x_1d, y_1d, u, v, color='white', zorder=4.7):
    """Put one arrowhead at the DOWNSTREAM end of a traced jet axis.

    streamplot draws its own direction arrows, but it parks them at the MIDDLE
    of each streamline -- and clip_jet_axis then removes any that ended up on a
    tail it trimmed off. The result is axes that lose their arrow entirely, so
    a line runs across the chart with nothing saying which way the air is
    going. That is the one thing the axis is for.

    So the arrow is placed here instead, after clipping, at the end of what
    actually survived. Which end is downstream is decided by the WIND, not by
    the order streamplot happened to emit segments in: the tangent at each
    terminus is dotted with the flow there, and the end whose tangent points
    along the flow is the one the air is heading toward.
    """
    try:
        if not segs:
            return None
        pts = np.vstack(segs)
        if len(pts) < 3:
            return None

        def _wind_at(lon, lat):
            j = int(np.clip(np.searchsorted(x_1d, lon), 0, len(x_1d) - 1))
            i = int(np.clip(np.searchsorted(y_1d, lat), 0, len(y_1d) - 1))
            return float(u[i, j]), float(v[i, j])

        best = None
        for tip, prev in ((pts[-1], pts[-2]), (pts[0], pts[1])):
            tan = np.asarray(tip, float) - np.asarray(prev, float)
            n = float(np.hypot(*tan))
            if n < 1e-9:
                continue
            tan = tan / n
            wu, wv = _wind_at(tip[0], tip[1])
            score = tan[0] * wu + tan[1] * wv
            if best is None or score > best[0]:
                best = (score, np.asarray(tip, float), tan)
        if best is None:
            return None
        _score, tip, tan = best
        # Start the arrow a short way back along the line so the head sits ON
        # the terminus instead of floating past it. Scaled to the domain so a
        # global adapter's arrow is not a speck and a city zoom's is not a slab.
        back = max(0.60, 0.018 * (EXTENT[1] - EXTENT[0]))
        tail = tip - tan * back
        return ax.annotate(
            '', xy=(tip[0], tip[1]), xytext=(tail[0], tail[1]),
            xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
            textcoords=ccrs.PlateCarree()._as_mpl_transform(ax),
            arrowprops=dict(arrowstyle='-|>', mutation_scale=38,
                            color=color, lw=0.0,
                            path_effects=[pe.Stroke(linewidth=2.6,
                                                    foreground='black'),
                                          pe.Normal()]),
            zorder=zorder, annotation_clip=True)
    except Exception as e:
        logging.warning(f"Jet axis arrow skipped: {e}")
        return None


def draw_glass_map_header(fig, title, date_str, x0, width, tray=None, badge_text="FROSTBYTE", accent=GLASS_ACCENT, ax=None):
    title = sector_title(title)   # --sector localizes every map's title in one place
    # Relabel an OCONUS surface chart's trailing "(GFS)" when the ICON surface
    # tier actually blended this render (one-shot flag from blend_icon_surface;
    # excludes CONUS/EU). UA charts get the parallel relabel in
    # generate_upper_air_map. Consume the flag so it can't leak to the next map.
    global _SFC_SOURCE_TAG
    if _SFC_SOURCE_TAG != 'GFS' and title.rstrip().endswith('(GFS)'):
        title = title.rstrip()[:-len('(GFS)')].rstrip() + f' ({_SFC_SOURCE_TAG})'
    _SFC_SOURCE_TAG = 'GFS'
    # The valid time gets the weekday, the year and THIS MACHINE's local clock
    # alongside the Z time -- see fb_valid_time for why here rather than at the
    # forty call sites that hand this string in already formatted. Restates the
    # instant the caller announced; it never invents one, and a subtitle that
    # is not a time at all comes back untouched.
    date_str = _fb_vt.enrich(date_str)
    """Glossy map header in the flat blue-line theme (matching skewt.py): a
    glossy title bar anchored to the map's LEFT edge (title left, valid time
    right), the FrostByte emblem at the top-RIGHT of the frame, and the byline
    nested just UNDER the bar, right-aligned to the bar's right edge. `tray` is
    accepted for call-site compatibility but no longer used — with the frosted
    tray gone, the bar anchors to the map's own left edge (x0).

    If `ax` is provided, x0/width are OVERRIDDEN by the axes' actual drawn
    position (after cartopy's equal-aspect shrink), so the bar and emblem stay
    flush with the map on any domain aspect ratio (AU/NZ, WPac, city zooms)."""
    map_top = None
    if ax is not None:
        try:
            ax.apply_aspect()               # settle the equal-aspect box shrink
            pos = ax.get_position()
            x0, width = pos.x0, pos.width
            map_top = pos.y1                # drawn top edge — caps a stacked bar's growth
        except Exception as e:
            logging.warning(f"Header ax-alignment failed, using x0/width: {e}")
        # FrostByte in-map watermark. The header is the one chokepoint every
        # wm-family product (CONUS + sectors, forecast_maps, the regional
        # adapters, cross_section) passes through with the map axes in hand,
        # so stamping here covers them all without touching each save site.
        try:
            from fb_watermark import draw_map_watermark
            draw_map_watermark(ax)
        except Exception:
            pass
    if fb_banner.lite():
        # Minimal look — the in-app interactive charts (fb_figcapture) and the
        # FB_LITE=1 subprocess saves the GUI's "Saved look: Minimal" makes.
        # No broadcast plate and no clearance shrink: the map keeps its frame
        # and grows INTO the strip the banner would have occupied instead
        # (the same conservative reclaim the capture path applies post-hoc;
        # calling it twice is a no-op, so the two paths cannot fight). The
        # stamp is still consumed inside draw_banner via take_stamp() below —
        # a source list left pending here would leak onto the next figure.
        try:
            import fb_figcapture
            fb_figcapture._reclaim_header_space(fig)
        except Exception as e:
            logging.warning(f"Lite header reclaim skipped: {e}")
        fb_banner.draw_banner(fig, title, date_str, 0.0, 1.0, top=1.0,
                              stamp=fb_banner.take_stamp())
        _stash_geo(fig, ax)
        return

    fw, fh = fig.get_size_inches()
    frame_left = x0
    frame_right = x0 + width

    if BANNER_THEME:
        # State-maps banner (FB_BANNER_THEME=0 opts back out). The right-hand
        # chip carries whatever OFFICIAL time this product announced (SPC/WPC
        # issuance, the model run auto-captured at the THREDDS chokepoint) —
        # never the render time, which the sub-bar already shows.
        #
        # FULL BLEED: the banner spans the whole figure, not the map's frame, so
        # it ends up exactly as wide as the finished image (the side-crop trims
        # it along with everything else — see _crop_sides, which measures its
        # content BELOW the banner so a sector map still crops to its frame).
        #
        # CLEARANCE: nothing on the figure may end up under the banner. The top
        # of the content is the map's drawn edge when we were handed one, else
        # the highest axes on the figure (severe_outlook's day-panel strip and
        # the other multi-panel products call this WITHOUT an ax). Whichever it
        # is, the banner keeps BANNER_GAP_IN of clear air below itself:
        #   * a map can give up a little height to make room;
        #   * a panel layout can't be shrunk safely, so the FIGURE grows instead
        #     and everything slides down under a full-size banner.
        # Height scales with the figure's WIDTH (fb_banner.default_h_in) so every
        # product carries the same-looking banner; 0.22 * height keeps a short,
        # wide chart (severe14 at a small --days) from wearing half the image.
        h_want = min(fb_banner.default_h_in(fig), 0.22 * fh)
        try:
            content_top = map_top if map_top is not None else max(
                (a.get_position().y1 for a in fig.axes), default=0.0)
        except Exception:
            content_top = map_top or 0.0
        room_in = (1.0 - content_top) * fh - BANNER_GAP_IN
        if room_in < h_want:
            if ax is not None:
                h_want = max(min(BANNER_MIN_IN, h_want), room_in)
                if room_in < h_want:          # buy the difference from the map
                    try:
                        pos = ax.get_position()
                        new_y1 = 1.0 - (BANNER_GAP_IN + h_want) / fh
                        ax.set_position([pos.x0, pos.y0, pos.width, new_y1 - pos.y0])
                        ax.apply_aspect()
                        content_top = ax.get_position().y1
                    except Exception as e:
                        logging.warning(f"Banner clearance shrink failed: {e}")
            else:
                try:
                    fb_banner.make_room_on_top(fig, h_want - room_in)
                    fw, fh = fig.get_size_inches()
                    content_top = max((a.get_position().y1 for a in fig.axes),
                                      default=0.0)
                except Exception as e:
                    logging.warning(f"Banner clearance grow failed: {e}")
        map_top = content_top + BANNER_GAP_IN / fh   # draw_banner's backstop
        # Everything anchors to the IMAGE edges: bars bleed left and right, the
        # emblem bezel sits flush in the corner, the chip against the right
        # edge. _crop_sides is inert in banner mode, so these edges are the
        # finished product's edges.
        fb_banner.draw_banner(fig, title, date_str, 0.0, 1.0, top=1.0,
                              stamp=fb_banner.take_stamp(), icon=load_badge_icon(),
                              map_top=map_top, h_in=h_want,
                              min_in=min(BANNER_MIN_IN, h_want))
        _stash_geo(fig, ax)
        return

    # Legacy gel-bar header (FB_BANNER_THEME=0): it carries no chip, but the
    # pending stamp/source list still has to be consumed here — otherwise the
    # sources this figure registered would leak onto the next one.
    fb_banner.take_stamp()

    bh = 0.052
    icon_top = 0.995                       # top edge shared by the emblem and the bar
    icon_right = frame_right

    # Emblem square, TOP-anchored, at the frame's top-right.
    size_frac = max(bh * BADGE_EMBLEM_SCALE, 0.045)
    icon_w = (size_frac * fh) / fw
    icon_x0 = icon_right - icon_w
    icon_y0 = icon_top - size_frac
    icon_cy = icon_top - size_frac / 2.0

    # --- Title bar: anchored at the map's left edge, extending to just before the
    #     emblem. The byline now lives UNDER the bar, so no right-hand reserve. ---
    by = icon_top - bh
    right_gap = 0.012
    bar_x0 = frame_left
    bar_w = max((icon_x0 - right_gap) - bar_x0, 0.20)

    n = len(title)
    ts = 21 if n <= 38 else (18 if n <= 50 else (16 if n <= 62 else 14))
    # Auto-fit: the length->size ladder above assumes the wide CONUS-style bar
    # (~0.85 of the figure). Squarer domains (e.g. the Mideast box, ~1.3
    # aspect) shrink the equal-aspect axes — and with them this bar — to ~0.5,
    # where even short titles run under the right-aligned valid time. Estimate
    # both strings' widths (bold ~0.62 em/char; digits+stroke in the date run
    # wider, ~0.80) and step the title size down until they coexist. Regions
    # whose titles already fit take the ladder size unchanged.
    fig_w_pt = fw * 72.0
    date_frac = (len(date_str) * 14 * 0.80) / fig_w_pt
    avail = bar_w - 0.022 - date_frac - 0.015
    while ts > 10 and (n * ts * 0.62) / fig_w_pt > avail:
        ts -= 1

    if (n * ts * 0.62) / fig_w_pt <= avail:
        # --- Single line (CONUS + wide domains): title left, valid time right ---
        _gel_bar(fig, bar_x0, by, bar_w, bh, '#11314d', accent, accent)
        fig.text(bar_x0 + 0.010, by + bh / 2, title, color='white', fontsize=ts, fontweight='bold',
                 ha='left', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=3, foreground='black')])
        fig.text(bar_x0 + bar_w - 0.012, by + bh / 2, date_str, color='#BFEFFF', fontsize=14, fontweight='bold',
                 ha='right', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])
        # --- Byline nested just UNDER the bar, right edge aligned to the bar's right edge ---
        fig.text(bar_x0 + bar_w, by - 0.006, "created by: Evan J. Lane",
                 color='#9AA0A6', fontsize=9, ha='right', va='top', zorder=33)
    else:
        # --- Stacked layout: even at the 10-pt floor the title won't share this
        #     (equal-aspect-shrunk) bar with the valid time — the near-square
        #     AU/NZ regional boxes (Perth, Tasman, Brisbane, ...) and other
        #     squarer domains. Word-wrap the title across up to two rows, then
        #     drop the valid time (with the byline tucked to its right) onto a
        #     final row. The bar grows DOWNWARD only as far as the map's top edge
        #     allows, so it never overruns the chart. ---
        title_lines, ts = _wrap_title_lines(
            title, bar_w - 0.024, fig_w_pt, (18, 17, 16, 15, 14, 13, 12, 11))
        n_rows = len(title_lines) + 1
        cap_bottom = (map_top + 0.006) if map_top is not None else 0.905
        bh_s = min(n_rows * (1.5 * ts / 72.0 / fh) + 0.012, icon_top - cap_bottom)
        by_s = icon_top - bh_s
        _gel_bar(fig, bar_x0, by_s, bar_w, bh_s, '#11314d', accent, accent)
        inner_top, inner_bot = icon_top - 0.008, by_s + 0.006
        step = (inner_top - inner_bot) / n_rows
        for i, line in enumerate(title_lines):
            fig.text(bar_x0 + 0.012, inner_top - (i + 0.5) * step, line,
                     color='white', fontsize=ts, fontweight='bold', ha='left', va='center',
                     zorder=33, path_effects=[pe.withStroke(linewidth=3, foreground='black')])
        cy = inner_top - (n_rows - 0.5) * step
        ds = max(11, min(13, ts - 2))
        fig.text(bar_x0 + 0.012, cy, date_str, color='#BFEFFF',
                 fontsize=ds, fontweight='bold', ha='left', va='center',
                 zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])
        # The byline shares this row with the valid time, and the time now
        # carries the weekday, the year and the local clock as well as Z (see
        # fb_valid_time). On the squarer domains that land in this layout at
        # all, that can be the whole row -- so the credit stands down rather
        # than printing through the time. Same call as the banner's sub-bar.
        if ((len(date_str) * ds * 0.72 + 26 * 9 * 0.55) / fig_w_pt
                <= bar_w - 0.036):
            fig.text(bar_x0 + bar_w - 0.012, cy, "created by: Evan J. Lane",
                     color='#9AA0A6', fontsize=9, ha='right', va='center', zorder=33)

    # --- FrostByte emblem (or gel fallback) at the frame's top-right ---
    _icon = load_badge_icon()
    if _icon is not None:
        # Shrink only the drawn emblem, keeping its TOP-RIGHT corner exactly where
        # it was (icon_right / icon_top). The title bar and byline are computed
        # from the original size_frac, so nothing else moves.
        emblem_frac = size_frac * EMBLEM_DRAW_SCALE
        draw_frostbyte_icon(fig, icon_right, icon_top - emblem_frac, emblem_frac, icon=_icon)
    else:
        _gel_bar(fig, icon_x0, icon_y0, icon_w, size_frac, accent, accent, 'white')
        bn = len(badge_text)
        bs = 13 if bn <= 9 else (11 if bn <= 13 else 9)
        fig.text(icon_x0 + icon_w / 2, icon_cy, badge_text, color='white', fontsize=bs, fontweight='bold',
                 ha='center', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])

    # Capture this map's georeference (click-inspect + GIS export) while the
    # figure is open; the post-save hook flushes it, adjusted for any side-crop.
    # `ax` may be None here — _stash_geo then finds the main map on the figure.
    _stash_geo(fig, ax)


def glassify_colorbar(fig, cb, pad=0.010, bottom_pad=0.024):
    """Flat blue-line theme: give the colorbar just the FrostByte cyan rim, with
    no frosted-glass tray behind it (pad/bottom_pad kept for call-site
    compatibility)."""
    try:
        cb.outline.set_edgecolor(GLASS_ACCENT)
        cb.outline.set_linewidth(1.6)
    except Exception as e:
        logging.warning(f"glassify_colorbar failed: {e}")


def style_axes_blue_border(ax, accent=GLASS_ACCENT, lw=2.2):
    """Recolor the map's own frame to the FrostByte cyan 'blue-theme' line,
    replacing the old frosted-glass tray. Works for plain Matplotlib axes and for
    Cartopy GeoAxes, which expose the frame as the 'geo' spine on modern cartopy
    or as outline_patch on older versions. Ticks/labels stay white."""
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


def add_map_glass_tray(fig, ax, extent=None, lat_label_w=0.027, lon_label_h=0.020,
                       gap=0.008, side_pad=0.010, top_pad=0.012):
    """Flat blue-line map frame (replaces the old frosted-glass tray): recolor the
    map's own border to the FrostByte cyan and draw no panel behind it. Kept under
    the original name/signature so existing call sites work unchanged; returns
    None (the header no longer aligns to a tray)."""
    style_axes_blue_border(ax)
    return None


# --- Image-based legend handles (for the front symbols) ---
import matplotlib.image as mpimg
from matplotlib.image import BboxImage
from matplotlib.transforms import Bbox, TransformedBbox
from matplotlib.legend_handler import HandlerBase
from fb_legend import attach_legend   # single-draw legend attach

ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons') + _os.sep
FRONT_ICON_FILES = {
    'cold':       'Cold_front_symbol.png',
    'warm':       'Warm_front_symbol.png',
    'stationary': 'Stationary_front_symbol.png',
    'occluded':   'Occluded_front_symbol.png',
}


class HandlerImage(HandlerBase):
    """Legend handler that renders a PNG stretched to fill the handle box, so a
    front-symbol image can be used as a legend swatch."""
    def __init__(self, image_data, **kw):
        super().__init__(**kw)
        self.image_data = image_data

    def create_artists(self, legend, orig_handle, xdescent, ydescent, width, height, fontsize, trans):
        bb = Bbox.from_bounds(xdescent, ydescent, width, height)
        image = BboxImage(TransformedBbox(bb, trans), interpolation='bilinear', clip_on=False, zorder=5)
        image.set_data(self.image_data)
        return [image]


def load_front_icons(icon_dir=ICON_DIR):
    """Load the four front-symbol PNGs. Returns a dict {key: image_array or None}.
    Missing files degrade gracefully (None) so the caller can fall back to lines."""
    icons = {}
    for key, fname in FRONT_ICON_FILES.items():
        path = os.path.join(icon_dir, fname)
        try:
            icons[key] = mpimg.imread(path)
        except Exception as e:
            logging.warning(f"Front legend icon not found ({path}): {e}")
            icons[key] = None
    return icons
# ====================================================================

# Physics Constants
G = 9.80665          
RD = 287.05          
LAPSE_RATE = 0.0065  
EARTH_RADIUS = 6371000 
OMEGA = 7.292e-5  

# ====================================================================
# 1. COLORMAPS & STYLING
# ====================================================================

def get_ga_temp_cmap():
    color_stops_data = [
        (-100, "#F0F0F0"), (-80, "#000058"), (-60, "#0202BB"), (-40, "#15589B"), 
        (-20, "#4180BB"), (-10, "#AD006B"), (-5, "#B6009E"), (0, "#FF01FF"), 
        (5, "#7F1BB1"), (10, "#BA55D3"), (15, "#DA70D6"), (20, "#E0B0FF"), 
        (25, "#AFEEEE"), (30, "#00FFFF"), (35, "#00FF00"), (40, "#32CD32"), 
        (45, "#7CFC00"), (50, "#ADFF2F"), (55, "#FFFF00"), (60, "#FFD700"), 
        (65, "#FFA500"), (70, "#FF8C00"), (75, "#FF4500"), (80, "#FF0000"), 
        (85, "#DC143C"), (90, "#B22222"), (95, "#8B0000"), (100, "#A52A2A"), 
        (105, "#8B4513"), (110, "#A0522D"), (115, "#CD853F"), (120, "#D2B48C"), 
        (125, "#FFDDC1"), (130, "#FFFFFF")
    ]
    min_val, max_val = -100, 130
    normalized_stops = [((v - min_val) / (max_val - min_val), c) for v, c in color_stops_data]
    return mcolors.LinearSegmentedColormap.from_list('ga_temp_cmap', normalized_stops)

# helper functions
def outline_legend(leg, outline=TEXT_OUTLINE, zorder=20):
    """Give a legend's white title and entry labels the standard black outline,
    and frost its frame to match the glassy theme (cyan rim, translucent body,
    rounded corners when the legend was built with fancybox=True).

    Also lifts the whole box above every in-axes map annotation — reference
    city names sit at z 12 (interstate shields 11.5/11.6, ITCZ/jet stamps
    16-17), so anything lower lets those labels paint across the key."""
    if leg is None:
        return leg
    leg.set_zorder(zorder)
    title = leg.get_title()
    if title is not None and title.get_text():
        title.set_path_effects(outline)
    for txt in leg.get_texts():
        txt.set_path_effects(outline)
    # --- Glassy frame ---
    try:
        fr = leg.get_frame()
        fr.set_facecolor(GLASS_FILL)
        fr.set_edgecolor(GLASS_ACCENT)
        fr.set_alpha(0.72)
        fr.set_linewidth(1.6)
        try:
            fr.set_boxstyle("round,pad=0.4,rounding_size=0.04")  # only sticks if fancybox frame
        except Exception:
            pass
    except Exception:
        pass
    return leg

# ====================================================================
# 2. PHYSICS & CALCULATIONS
# ====================================================================

def calculate_adjusted_mslp(p_sfc, t_sfc_k, elevation_m):
    elevation_safe = np.where(elevation_m < 0, 0, elevation_m)
    base = 1.0 - ((LAPSE_RATE * elevation_safe) / (t_sfc_k + (LAPSE_RATE * elevation_safe)))
    exponent = - (G / (RD * LAPSE_RATE))
    return p_sfc * (base ** exponent)

def get_dlon_dlat(lat, lon):
    if lon.ndim == 2:
        dlon = np.abs(np.mean(np.diff(lon, axis=1)))
        dlat = np.abs(np.mean(np.diff(lat, axis=0)))
    else:
        dlon = np.abs(lon[1] - lon[0])
        dlat = np.abs(lat[1] - lat[0])
    if dlon == 0: dlon = 0.1
    if dlat == 0: dlat = 0.1
    return dlon, dlat

def compute_wind_speed(u, v):
    return np.sqrt(u**2 + v**2) * 1.94384

def _lat_row_sign(lat):
    """+1.0 if latitude increases with row index (south->north, e.g. the internal
    np.arange display mesh), -1.0 if it decreases (north->south, e.g. raw GFS
    grids). Meridional centered differences must be multiplied by this so that
    d/dy always points NORTH regardless of how the grid rows are ordered."""
    lat = np.asarray(lat)
    d = np.nanmean(np.diff(lat, axis=0)) if lat.ndim == 2 else np.nanmean(np.diff(lat))
    return 1.0 if d >= 0 else -1.0

def compute_vorticity(u, v, lat, lon):
    lat_rad = np.deg2rad(lat)
    dlon, dlat = get_dlon_dlat(lat, lon)
    dx = EARTH_RADIUS * np.cos(lat_rad) * np.deg2rad(dlon)
    dy = EARTH_RADIUS * np.deg2rad(dlat) * _lat_row_sign(lat)
    v_x = np.full_like(v, np.nan)
    u_y = np.full_like(u, np.nan)
    
    if dx.ndim == 2: v_x[:, 1:-1] = (v[:, 2:] - v[:, :-2]) / (2 * dx[:, 1:-1])
    else: v_x[:, 1:-1] = (v[:, 2:] - v[:, :-2]) / (2 * dx[:, None])
    u_y[1:-1, :] = (u[2:, :] - u[:-2, :]) / (2 * dy)

    return (v_x - u_y) * 1e5


def polar_vorticity(lon2d, lat2d, u, v, proj, ngrid=420):
    """Relative vorticity (x1e-5 s^-1, matching compute_vorticity) computed on a
    regular POLAR-STEREOGRAPHIC grid instead of lat/lon.

    On a lat/lon grid the meridians converge to a point at the pole, so the
    east-west spacing dx = R.cos(lat).dlon -> 0 and finite-difference vorticity
    blows up into a radial 'spoke'. The stereographic projection is CONFORMAL,
    so its grid axes stay locally orthogonal in earth space and its spacing
    stays finite through the pole; taking the curl there (with the earth-scale
    measured numerically from a meridian step) gives the true vorticity across
    the whole disc, pole included. The field is sampled back to the input
    lon/lat points so the existing plot path is unchanged. Falls back to NaN
    (caller can substitute compute_vorticity) if the resample fails."""
    from scipy.interpolate import griddata
    pc = ccrs.PlateCarree()
    lon2d = np.asarray(lon2d, float); lat2d = np.asarray(lat2d, float)
    u = np.asarray(u, float); v = np.asarray(v, float)
    P = proj.transform_points(pc, lon2d, lat2d)
    X, Y = P[..., 0], P[..., 1]
    eps = 1e-3
    Pn = proj.transform_points(pc, lon2d, lat2d + eps)   # geographic-north step
    Pe = proj.transform_points(pc, lon2d + eps, lat2d)   # geographic-east step
    nx, ny = Pn[..., 0] - X, Pn[..., 1] - Y
    ex, ey = Pe[..., 0] - X, Pe[..., 1] - Y
    nl = np.hypot(nx, ny); el = np.hypot(ex, ey)
    nl_s = np.where(nl > 0, nl, np.nan); el_s = np.where(el > 0, el, np.nan)
    # earth metres per map metre (isotropic on a conformal map): a meridian step
    # is R.eps_rad on earth and `nl` on the map, both finite through the pole.
    scale = (EARTH_RADIUS * np.deg2rad(eps)) / nl_s
    # wind projected onto the map +X / +Y axes (earth-relative m/s)
    Wx = u * (ex / el_s) + v * (nx / nl_s)
    Wy = u * (ey / el_s) + v * (ny / nl_s)
    good = (np.isfinite(X) & np.isfinite(Y) & np.isfinite(Wx)
            & np.isfinite(Wy) & np.isfinite(scale))
    if good.sum() < 100:
        return np.full_like(u, np.nan)
    pts = np.column_stack((X[good], Y[good]))
    xs = np.linspace(np.nanmin(X[good]), np.nanmax(X[good]), ngrid)
    ys = np.linspace(np.nanmin(Y[good]), np.nanmax(Y[good]), ngrid)
    GX, GY = np.meshgrid(xs, ys)
    gWx = griddata(pts, Wx[good], (GX, GY), method='linear')
    gWy = griddata(pts, Wy[good], (GX, GY), method='linear')
    gS = griddata(pts, scale[good], (GX, GY), method='linear')
    dxm = xs[1] - xs[0]; dym = ys[1] - ys[0]        # uniform MAP spacings (m)
    zeta = (np.gradient(gWy, dxm, axis=1) - np.gradient(gWx, dym, axis=0)) / gS
    gpts = np.column_stack((GX.ravel(), GY.ravel()))
    zr = zeta.ravel(); ok = np.isfinite(zr)
    if ok.sum() < 100:
        return np.full_like(u, np.nan)
    out = griddata(gpts[ok], zr[ok], (X, Y), method='linear')
    return out * 1e5


def icon_polar_upper(gfs, level, extent, res=0.15):
    """Rebuild a round-polar isobaric field dict onto a finer regular cap grid,
    ICON global (13 km) primary + GFS (25 km) fallback, so the hemispheric disc
    carries ICON's higher-res heights/wind/temp (and the stereo vorticity picks
    up the finer wind). Returns `gfs` unchanged if ICON is unavailable, so the
    caller degrades to plain GFS. `extent` is the cap box (w, e, s, n)."""
    icon = fetch_icon_upper(level, extent)
    if not icon or icon.get('hgt') is None:
        return gfs
    from scipy.interpolate import griddata
    xmin, xmax, ymin, ymax = extent
    # Keep the grid a hair off the exact pole: a lat=+/-90 row collapses every
    # longitude to one point, which makes cartopy's contour geometry throw
    # ("LinearRing not closed"). The disc centre is filled by the projection.
    ymin = max(ymin, -89.85); ymax = min(ymax, 89.85)
    GX, GY = np.meshgrid(np.arange(xmin, xmax + res, res),
                         np.arange(ymin, ymax + res, res))

    def interp(plon, plat, vals):
        plon = np.asarray(plon).ravel(); plat = np.asarray(plat).ravel()
        vals = np.asarray(vals).ravel()
        m = np.isfinite(plon) & np.isfinite(plat) & np.isfinite(vals)
        if m.sum() < 50:
            return None
        # CYCLIC PAD across the dateline: linear griddata fills only the
        # convex hull of its source points in lon/lat space, and the
        # sources end at ~179.85 while the target grid runs to +180.0 —
        # every column at/near the seam fell outside the hull and came
        # back NaN, drawing a dark pole-to-rim wedge at 180° on every
        # polar disc (long-standing "missing slice", worst on the RH fill
        # where the pale colormap shows the background through).
        # Replicating the seam-adjacent points shifted ±360° closes the
        # hull over the seam; the pad is ±10° so the linear triangles
        # there are as well-conditioned as anywhere else on the circle.
        lo, la, va = plon[m], plat[m], vals[m]
        wl = lo > 170.0
        wr = lo < -170.0
        lo = np.concatenate([lo, lo[wl] - 360.0, lo[wr] + 360.0])
        la = np.concatenate([la, la[wl], la[wr]])
        va = np.concatenate([va, va[wl], va[wr]])
        return griddata(np.column_stack((lo, la)), va,
                        (GX, GY), method='linear')

    glon = np.where(np.asarray(gfs['lon']) > 180, np.asarray(gfs['lon']) - 360,
                    np.asarray(gfs['lon']))
    out = {'lon': GX, 'lat': GY}
    for key in ('hgt', 'u', 'v', 'temp', 'rh'):
        iv, gv = icon.get(key), gfs.get(key)
        ig = interp(icon['lon'], icon['lat'], iv) if iv is not None else None
        gg = interp(glon, gfs['lat'], gv) if gv is not None else None
        if ig is None:
            out[key] = gg
        elif gg is None:
            out[key] = ig
        else:
            out[key] = np.where(np.isfinite(ig), ig, gg)   # ICON primary
    logging.info(f"Polar isobaric rebuilt on {res}deg ICON/GFS grid "
                 f"({GX.size} pts).")
    return out


def compute_advection(phi, u, v, lat, lon):
    lat_rad = np.deg2rad(lat)
    dlon, dlat = get_dlon_dlat(lat, lon)
    dx = EARTH_RADIUS * np.cos(lat_rad) * np.deg2rad(dlon)
    dy = EARTH_RADIUS * np.deg2rad(dlat) * _lat_row_sign(lat)
    phi_x = np.full_like(phi, np.nan)
    phi_y = np.full_like(phi, np.nan)
    
    if dx.ndim == 2: phi_x[:, 1:-1] = (phi[:, 2:] - phi[:, :-2]) / (2 * dx[:, 1:-1])
    else: phi_x[:, 1:-1] = (phi[:, 2:] - phi[:, :-2]) / (2 * dx[:, None])
    phi_y[1:-1, :] = (phi[2:, :] - phi[:-2, :]) / (2 * dy)
    
    return u * phi_x + v * phi_y


def compute_cyclonic_curvature(u, v, lat, lon, smooth_sigma=1.0, kappa_sigma=3.0):
    """Signed streamline curvature, sign-normalised so POSITIVE = CYCLONIC in
    BOTH hemispheres (NH cyclonic is CCW, SH cyclonic is CW):

        kappa = (u^2 dv/dx - v^2 du/dy + uv (dv/dy - du/dx)) / |V|^3

    kappa's units are 1/m and are INDEPENDENT of the wind's speed unit (m/s or
    knots cancel), so 1/kappa is the local streamline turning radius in metres.
    The 300-hPa jet logic uses this twice: to demote cyclonic warm arcs out of
    the STJ class, and to reject tropical-cyclone wind maxima as jet cores —
    a TC eyewall/CDO ring turns with a radius of O(100-300 km), while even a
    hard trough-base jet streak stays >~1000 km."""
    lat = np.asarray(lat, dtype=float)
    u_s = gaussian_filter(u, sigma=smooth_sigma)
    v_s = gaussian_filter(v, sigma=smooth_sigma)
    lat_rad = np.deg2rad(lat)
    dx_m = np.gradient(lon, axis=1) * 111320.0 * np.maximum(np.cos(lat_rad), 0.05)
    dy_m = np.gradient(lat, axis=0) * 111320.0
    dudx = np.gradient(u_s, axis=1) / dx_m
    dudy = np.gradient(u_s, axis=0) / dy_m
    dvdx = np.gradient(v_s, axis=1) / dx_m
    dvdy = np.gradient(v_s, axis=0) / dy_m
    spd = np.sqrt(u_s ** 2 + v_s ** 2)
    with np.errstate(divide='ignore', invalid='ignore'):
        kappa = (u_s ** 2 * dvdx - v_s ** 2 * dudy
                 + u_s * v_s * (dvdy - dudx)) / np.maximum(spd, 1e-6) ** 3
    kappa = gaussian_filter(np.nan_to_num(kappa), sigma=kappa_sigma)
    return kappa * np.sign(lat)


# ====================================================================
# MONSOONAL TROUGH / ITCZ AXIS  (opt-in surface overlay, --itcz)
# ====================================================================
# The near-equatorial trough where the trade winds (open-ocean ITCZ) or the
# monsoon flow (land monsoon trough) converge into a cyclonic shear line.
# Located objectively at 850 hPa from TWO channels, both of which an analyst
# uses at the board, and both anchored on the same cyclonic-shear requirement:
#
#   ZONAL REVERSAL (u = 0)  — westerlies (monsoon / equatorial flow) equatorward,
#       trade easterlies poleward. The strongest, least ambiguous signature, but
#       it only exists where the cross-equatorial monsoon actually reaches: over
#       the Atlantic that is roughly Africa to ~50W, and NOTHING west of it.
#   TRADE CONFLUENCE (v = 0 with dv/dphi < 0) — the trades meeting head-on
#       across the axis (equatorward flow poleward of it, poleward flow
#       equatorward of it). Holds in BOTH hemispheres in true-latitude terms,
#       and it is what carries the axis through the long stretches where the
#       flow is easterly on BOTH flanks and u never crosses zero at all.
#
# Both channels are working from FIELDS (u, v) rather than relative vorticity
# (a wind derivative, hence noise-amplifying), so the axis stays on the SYNOPTIC
# feature instead of chasing mesoscale wind wrinkles; the cyclonic-shear gate is
# what keeps a confluence line off e.g. the sheared flank of the Caribbean
# low-level jet, which is a jet flank and not a trough.
#
# Candidates are picked per MERIDIAN and then linked into tracks by latitude
# continuity, bridging short gaps. The old build contoured the zero line inside
# the cyclonic-shear mask, which meant every momentary flip of the shear sign
# chopped one physical axis into fragments and each fragment then had to clear
# the basin-scale length floor alone — the reason a real, basin-long ITCZ could
# draw as one short piece with the rest of the belt bare. Linking the axis
# across those gaps is the same thing the analyst does by hand.
#
# Drawn in the WMO surface-analysis convention: a black-cased line carrying a
# repeating long-dash / double-dot pattern.
#
# Every regional adapter already fetches 850 hPa u/v for its upper-air
# products (fetch_gfs_upper(85000)), so this is a draw-time overlay: hand
# overlay_itcz the 850 wind mesh and it detects + draws, or draws nothing.

ITCZ_COLOR      = '#FF2E9A'   # bright rose-magenta: distinct from the fronts
                              # (blue/red/purple), troughs (orange) and tropical
                              # waves (yellow) that can share a surface chart
ITCZ_BELT_LAT   = 25.0        # |lat| ceiling: the ITCZ / monsoon trough lives in
                              # the deep tropics; 25 keeps the subtropical ridge's
                              # own easterly<->westerly reversal out of the search
ITCZ_EQ_SKIP    = 2.0         # skip the +/- this equatorial strip (deg)
ITCZ_SMOOTH_SIG = 5.0         # gaussian sigma (grid cells) on the 850 u field;
                              # heavy on purpose — we want the SYNOPTIC reversal,
                              # not mesoscale wind wrinkles
ITCZ_SHEAR_MIN  = 0.6         # (m/s)/deg: minimum cyclonic meridional shear
                              # across the axis, so a real wind reversal qualifies
                              # and a u=0 wiggle in near-calm air does not
ITCZ_MIN_KM     = 1800.0      # minimum along-axis length: basin-scale only. The
                              # overlay is opt-in and conservative by design —
                              # better to draw nothing than a spurious squiggle.
                              # 1800 (was 2200) now that continuity linking, not
                              # a fragment of a zero contour, is what is being
                              # measured: 2200 was throwing away whole real
                              # branches, e.g. the ~2000 km E Pac ITCZ segment
                              # east of the Papagayo gap
ITCZ_EDGE_MIN_FRAC = 0.6      # an axis that runs off the LEFT/RIGHT frame edge is
                              # only showing the part of itself the map contains,
                              # so it clears this fraction of ITCZ_MIN_KM instead
                              # of the whole thing
ITCZ_EDGE_CLIP_DEG = 2.5      # deg of longitude within which a track's end counts
                              # as cut off by the frame rather than ended by the
                              # atmosphere. Generous on purpose: the smoothing
                              # stencil and the extent gate both fray the last
                              # degree or two, so an axis crossing the frame
                              # usually stops just short of it
ITCZ_MAX_TILT   = 0.9         # sum|dlat|/sum|dlon| ceiling -> quasi-zonal only;
                              # rejects the near-meridional u=0 crossings a
                              # closed low or a col in the flow would throw off
ITCZ_EDGE_DEG   = 0.6         # keep the axis this far off the map frame (deg)
ITCZ_MAX_COUNT  = 3           # at most N axes (e.g. a split ITCZ / twin trough,
                              # or an ITCZ the size of a basin broken by a genuine
                              # trade-wind gap into two analyzable branches)
ITCZ_LON_OVERLAP = 0.25       # two axes sharing more than this fraction of the
                              # shorter one's longitude span are a fork, not two
                              # features -> keep the equatorward (ITCZ) branch
ITCZ_LABEL_MIN_SPAN_DEG = 16.0  # only an axis at least this wide seats the
                              # "ITCZ / MONSOON TROUGH" text without the label
                              # overhanging both ends of the line it names
ITCZ_DUP_DLAT   = 2.5         # deg: two candidates this close on one meridian are
                              # the same axis seen by both channels -> keep one
ITCZ_LINK_DLAT  = 1.2         # deg: latitude tolerance when linking the next
                              # meridian's candidate onto a track...
ITCZ_LINK_SLOPE = 0.55        # ...widened by this much per degree of longitude
                              # gap, so a bridged gap may drift but a step cannot
ITCZ_LINK_GAP_DEG = 6.0       # deg of longitude a track may jump before it is
                              # closed. The ITCZ routinely goes briefly
                              # undetectable under a passing wave; it does not
                              # cease to exist for 6 degrees and then resume

# --- Frame-spanning (analysis convention) ---------------------------------
# Detection above is a DETECTOR: it answers "where is the reversal / confluence
# strong enough to be sure", and it goes quiet over the long stretches where the
# belt is weak — mid-summer Caribbean being the standard example. A hand
# analysis does not go quiet there. TAFB/WPC carry the ITCZ / monsoon trough
# across the chart as one line, because the belt IS continuous even where its
# signature is; the analyst runs it through the weak stretch on the best
# available trough position.
#
# So the detected branches become ANCHORS, and the stretches between them (and
# out to the frame) are filled by following the strongest trough signal
# available — cyclonic shear plus low-level convergence — inside a window
# around the interpolation between the anchors either side. Where even that is
# flat the line simply interpolates. Nothing is drawn on a map with NO anchor
# at all, so a domain with no ITCZ in it (AU/NZ in winter) still gets a clean
# chart rather than a line invented from nothing.
ITCZ_SPAN_FRAME = True        # carry the axis edge to edge off its anchors
ITCZ_SPAN_WINDOW_DEG = 5.0    # deg of latitude either side of the interpolated
                              # guide that the fill may search for the trough
ITCZ_SPAN_EDGE_WINDOW_DEG = 2.5  # ...but only this much on the runs BEYOND the
                              # outermost anchor. A stretch bracketed by anchors
                              # is pinned at both ends and can be let out; an
                              # extension to the frame answers to nothing, and a
                              # wide window there lets it wander onto whatever
                              # else the belt contains (observed: an east-Pacific
                              # extension climbing to the |lat| ceiling)
ITCZ_SPAN_GAIN  = 1.15        # the fill leaves its guide only for a signal this
                              # RATIO stronger than the one the guide itself sits
                              # on. Deviating needs a reason, and a ratio is the
                              # test that travels: the quiet stretches are quiet
                              # in absolute terms by definition, so an absolute
                              # bar there just pins the line to the
                              # interpolation and ignores the trough that IS
                              # visible, only faintly. A dead-flat belt still
                              # keeps the interpolation, which is what the hand
                              # analysis draws through a dead stretch
ITCZ_SPAN_SLOPE = 0.5         # deg of latitude the fill may drift per deg of
                              # longitude — the belt leans, it does not zigzag
ITCZ_SPAN_FILL_STEP_DEG = 1.0 # deg of longitude between the fill's decisions.
                              # It has to exceed the mesh spacing by enough that
                              # the slope budget (above) clears a whole grid row:
                              # step with the mesh and a 0.25 deg row costs
                              # 0.125 deg of budget to reach, which it never has,
                              # and the fill can only ever sit on its guide
ITCZ_SPAN_SMOOTH_DEG = 3.0    # smoothing length (deg lon) on the finished line,
                              # so anchored and filled stretches join seamlessly

# --- Fitting a HAND-ANALYZED belt to the field ----------------------------
# TAFB writes the ITCZ and the monsoon trough as a RUN OF POSITIONS -- "the
# monsoon trough enters the Atlantic near 20N17W, and continues southwestward
# to 10N32W" -- because a teletype bulletin cannot carry a curve. The chart the
# same desk draws from the same analysis DOES carry one, and the belt on it is
# not a ruled line between the two coordinates it happened to spell out: it
# bows, it steps around a wave, it leans with the trades. Joining the stated
# points with straight chords throws that away and, on a sphere, does not even
# get the straight part right -- a 28-degree leg drawn as one screen segment
# cuts inside the globe it is supposed to lie on.
#
# So the stated positions become ANCHORS and the stretch between each pair is
# drawn at the field's own resolution, following the same trough signal the
# detector and the frame span follow. Three things keep this an analysis with
# detail rather than a diagnosis wearing the desk's name:
#
#   THE ANCHORS DO NOT MOVE. The window closes to nothing at every position the
#   desk stated, so the fitted line passes through each of them -- an interior
#   corner rounded off by the along-line smoothing and nothing else, which is
#   a few kilometres on a position the bulletin wrote to the nearest degree.
#
#   THE WINDOW IS NARROW. Two degrees at the middle of a long leg -- enough for
#   the bow the chart has and the wave the text does not mention, nowhere near
#   enough to relocate the belt.
#
#   A LEG THE DESK DREW SHORT STAYS STRAIGHT. Two points close together are a
#   tight claim about where the line goes; two points a basin apart are an
#   endpoint report. The window opens in proportion (ITCZ_FIT_FREE_SPAN_DEG),
#   so the fit adds detail exactly where the bulletin left room for it.
ITCZ_FIT_WINDOW_DEG = 2.0     # deg of latitude the fitted line may leave the
                              # desk's own straight line by, at the MIDDLE of a
                              # long leg and tapering to zero at both anchors
ITCZ_FIT_FREE_SPAN_DEG = 10.0 # a leg this long (deg of arc) gets the whole
                              # window; a shorter one gets it in proportion
ITCZ_FIT_SLOPE  = 0.5         # deg of latitude the fit may drift per deg along
                              # the line -- the belt leans, it does not zigzag
ITCZ_FIT_STEP_DEG = 0.25      # deg of arc between the SAMPLES that ship: the
                              # 0.25 deg mesh's own resolution, and the same
                              # density the detected runs come out at
ITCZ_FIT_DECIDE_DEG = 1.0     # deg of arc between the fit's DECISIONS, which
                              # has to clear a whole grid row on the drift
                              # budget above -- ITCZ_SPAN_FILL_STEP_DEG's rule,
                              # and for its reason
ITCZ_FIT_SMOOTH_SIG = 3.0     # gaussian sigma (grid cells) on the wind field
                              # for the fit. LIGHTER than ITCZ_SMOOTH_SIG (5):
                              # detection has to be sure a belt exists at all
                              # and wants the synoptic reversal only, while the
                              # fit already knows where the belt is and is
                              # asking a finer question -- where between two
                              # points the desk gave does it actually run
ITCZ_FIT_SMOOTH_DEG = 1.5     # smoothing length (deg of arc) on the finished
                              # offsets, so the fitted line is a curve rather
                              # than a staircase of grid rows
ITCZ_FIT_PULL   = 0.05        # what a degree of offset COSTS, in the same
                              # quartile-scaled units the trough signal is in.
                              # Small on purpose: it is a tiebreak, not a
                              # spring. Where the field says nothing (a dead
                              # stretch scores the same everywhere) it leaves
                              # the desk's own line standing, which is what the
                              # analyst draws through a dead stretch anyway
ITCZ_FIT_BEND   = 0.10        # ...and what a degree of DRIFT costs, so the
                              # fitted line prefers the straighter of two paths
                              # carrying the same trough
ITCZ_FIT_MAX_TILT = 1.0       # a leg steeper than this (|dlat|/|dlon|) is
                              # densified and left alone: the fit searches one
                              # meridian at a time, which is the wrong question
                              # to ask about a line running down one


def locate_itcz(lon2d, lat2d, u, v, extent=None):
    """Place the monsoonal trough / ITCZ axis from an 850 hPa wind mesh, using
    both tropical signatures of the same feature: the ZONAL-WIND REVERSAL
    (u crosses zero, monsoon / equatorial westerlies equatorward and trade
    easterlies poleward) and the TRADE CONFLUENCE (v crosses zero with
    dv/dphi < 0, the trades meeting head-on across the line). Both are taken
    only where the meridional shear across the line is cyclonic and biting, so
    the confluence channel cannot pick up the sheared flank of a low-level jet.

    Candidates are picked one MERIDIAN at a time and linked into quasi-zonal
    tracks by latitude continuity, bridging up to ITCZ_LINK_GAP_DEG of longitude
    — the ITCZ goes briefly undetectable under a passing wave without ceasing to
    exist, and the old zero-contour-inside-a-mask approach turned every such
    lapse into a fragment that then had to clear the length floor on its own.

    Returns (xs, ys) lon/lat polylines, strongest first."""
    lon2d = np.asarray(lon2d, dtype=float)
    lat2d = np.asarray(lat2d, dtype=float)
    u = np.asarray(u, dtype=float)
    v = np.asarray(v, dtype=float)
    # GFS hands back 0..360 longitudes; a signed-frame domain (Atlantic / E Pac,
    # extent[0] < 0) needs them wrapped to -180..180 so the extent gate and the
    # drawn axis land in the map's own frame. Positive-frame boxes (WPac / AU /
    # Mideast) are already consistent and left untouched.
    if extent is not None and extent[0] < 0:
        lon2d = ((lon2d + 180.0) % 360.0) - 180.0

    us = _nan_gaussian(u, ITCZ_SMOOTH_SIG)
    vs = _nan_gaussian(v, ITCZ_SMOOTH_SIG)
    # Meridional derivatives in TRUE-latitude terms (signed by the mesh's row
    # order). The shear is hemisphere-normalised so shear < 0 == CYCLONIC in
    # BOTH hemispheres; dv/dphi needs no such flip, because the trades converge
    # ONTO the axis from both sides either side of the equator, which is
    # dv/dphi < 0 in true latitude in the north and the south alike.
    dphi = _itcz_dphi(lat2d)
    dudy = np.gradient(us, axis=0) / dphi              # (m/s)/deg, +ve = northward
    shear = dudy * np.sign(lat2d)
    dvdy = np.gradient(vs, axis=0) / dphi

    zone = _itcz_belt_zone(lat2d, us, vs)
    if extent is not None:
        zone &= ((lon2d >= extent[0] + ITCZ_EDGE_DEG)
                 & (lon2d <= extent[1] - ITCZ_EDGE_DEG)
                 & (lat2d >= extent[2] + ITCZ_EDGE_DEG)
                 & (lat2d <= extent[3] - ITCZ_EDGE_DEG))
    if not zone.any():
        return []

    # --- Candidate axis points, one meridian at a time ------------------
    # A cell PAIR (rows i, i+1 of one column) hosts a candidate where the
    # channel's field changes sign across it AND the cyclonic shear there is
    # real, not a zero-crossing wiggle in near-calm air.
    pair = zone[:-1, :] & zone[1:, :]
    shear_mid = 0.5 * (shear[:-1, :] + shear[1:, :])
    pair &= np.isfinite(shear_mid) & (shear_mid <= -ITCZ_SHEAR_MIN)
    lat_a, lat_b = lat2d[:-1, :], lat2d[1:, :]

    def _crossings(field, extra=None):
        """(hit mask, interpolated crossing latitude) for one channel. A field
        that lands EXACTLY on zero at a grid row still crosses there — counted
        on the pair it opens, never on the one it closes, so it is found once."""
        a, b = field[:-1, :], field[1:, :]
        hit = pair & ((a * b < 0) | ((a == 0.0) & (b != 0.0)))
        if extra is not None:
            hit &= extra
        with np.errstate(invalid='ignore', divide='ignore'):
            t = a / (a - b)
        return hit, lat_a + t * (lat_b - lat_a)

    hit_u, lat_u = _crossings(us)
    hit_v, lat_v = _crossings(vs, extra=(0.5 * (dvdy[:-1, :] + dvdy[1:, :]) < 0))
    strength = np.abs(shear_mid)

    lon1d = lon2d[0, :]
    cols = []
    for j in np.argsort(lon1d):
        cand = []
        for hit, lats, reversal in ((hit_u, lat_u, True), (hit_v, lat_v, False)):
            for i in np.flatnonzero(hit[:, j]):
                cand.append((float(lats[i, j]), float(strength[i, j]), reversal))
        if not cand:
            continue
        # One axis routinely shows in BOTH channels a fraction of a degree
        # apart; the reversal is the stronger evidence, so it wins the merge.
        cand.sort(key=lambda c: (not c[2], -c[1]))
        keep = []
        for c in cand:
            if all(abs(c[0] - k[0]) > ITCZ_DUP_DLAT for k in keep):
                keep.append(c)
        cols.append((float(lon1d[j]), keep))
    if not cols:
        return []

    # --- Link candidates across meridians into tracks -------------------
    # Greedy nearest-in-latitude, with the tolerance widening as a gap is
    # bridged: a bridged stretch may DRIFT, but a single 0.25 deg step may not
    # jump, so two axes passing close never swap identities.
    tracks, live = [], []
    for lon, cand in cols:
        taken, nxt = set(), []
        for tr in live:
            gap = lon - tr['lon'][-1]
            if gap > ITCZ_LINK_GAP_DEG:
                tracks.append(tr)
                continue
            tol = ITCZ_LINK_DLAT + ITCZ_LINK_SLOPE * gap
            best, best_d = None, np.inf
            for k, c in enumerate(cand):
                if k in taken:
                    continue
                d = abs(c[0] - tr['lat'][-1])
                if d <= tol and d < best_d:
                    best, best_d = k, d
            if best is None:
                nxt.append(tr)
                continue
            taken.add(best)
            tr['lon'].append(lon)
            tr['lat'].append(cand[best][0])
            tr['shear'].append(cand[best][1])
            nxt.append(tr)
        for k, c in enumerate(cand):
            if k not in taken:
                nxt.append({'lon': [lon], 'lat': [c[0]], 'shear': [c[1]]})
        live = nxt
    tracks.extend(live)

    from scipy.ndimage import gaussian_filter1d
    lon_lo = extent[0] if extent is not None else -np.inf
    lon_hi = extent[1] if extent is not None else np.inf
    out = []
    for tr in tracks:
        xs = np.asarray(tr['lon'], dtype=float)
        ys = np.asarray(tr['lat'], dtype=float)
        if len(xs) < 8:
            continue
        zonal = float(np.abs(np.diff(xs)).sum())
        if zonal < 1e-6 or float(np.abs(np.diff(ys)).sum()) / zonal > ITCZ_MAX_TILT:
            continue                                   # quasi-zonal only
        path_km = float(np.hypot(
            np.diff(xs) * 111.0 * np.cos(np.radians(ys[:-1])),
            np.diff(ys) * 111.0).sum())
        # An axis that runs off the left or right frame is only showing the part
        # of itself this map contains, so it answers to a shorter floor than a
        # free-standing one -- otherwise a basin edge silently deletes the
        # neighbouring basin's ITCZ where it reaches into the frame.
        clipped = (xs.min() <= lon_lo + ITCZ_EDGE_CLIP_DEG or
                   xs.max() >= lon_hi - ITCZ_EDGE_CLIP_DEG)
        if path_km < ITCZ_MIN_KM * (ITCZ_EDGE_MIN_FRAC if clipped else 1.0):
            continue
        strength_mean = float(np.mean(tr['shear']))
        # Smooth the LATITUDES only: the track is lat(lon) on an uneven
        # longitude spacing wherever a gap was bridged, so smoothing xs would
        # drag the axis along its own length.
        ys = gaussian_filter1d(ys, 2.0)
        step = max(1, len(xs) // 150)
        idx = np.unique(np.r_[np.arange(0, len(xs), step), len(xs) - 1])
        out.append((strength_mean * path_km, xs[idx], ys[idx]))

    # De-fork: two axes stacked at the SAME meridians (e.g. off West Africa the
    # ITCZ near 12N and the Saharan intertropical-discontinuity near 20N) would
    # draw as a fork. Walk candidates equatorward-first and keep one only if it
    # doesn't overlap an already-kept axis in longitude — so the ITCZ proper
    # wins and the poleward branch is dropped, while a genuinely SPLIT ITCZ
    # (separate longitude bands, no overlap) keeps both.
    out.sort(key=lambda t: (abs(float(np.mean(t[2]))), -t[0]))
    kept = []
    for cand in out:
        _, xs, ys = cand
        lo, hi = float(xs.min()), float(xs.max())
        span = max(hi - lo, 1e-6)
        forked = False
        for _, kxs, _ in kept:
            klo, khi = float(kxs.min()), float(kxs.max())
            ov = min(hi, khi) - max(lo, klo)
            if ov > 0 and ov / min(span, max(khi - klo, 1e-6)) > ITCZ_LON_OVERLAP:
                forked = True
                break
        if not forked:
            kept.append(cand)
        if len(kept) >= ITCZ_MAX_COUNT:
            break
    axes = [(xs, ys) for _, xs, ys in kept]
    if not axes or not ITCZ_SPAN_FRAME:
        return axes
    return _itcz_span_frame(axes, lon2d, lat2d, us, vs, shear, zone, extent)


def _itcz_dphi(lat2d):
    """Signed degrees of latitude per mesh ROW, nan where the mesh is flat --
    the denominator every meridional derivative in this section divides by."""
    d = np.gradient(lat2d, axis=0)
    return np.where(np.abs(d) < 1e-6, np.nan, d)


def _itcz_belt_zone(lat2d, us, vs):
    """Where a trough may be looked for at all: finite wind inside the
    tropical belt, off the equator itself."""
    abslat = np.abs(lat2d)
    return (np.isfinite(us) & np.isfinite(vs)
            & (abslat <= ITCZ_BELT_LAT) & (abslat >= ITCZ_EQ_SKIP))


def _itcz_trough_score(lon2d, lat2d, us, vs, shear, zone):
    """HOW MUCH TROUGH is on each cell: cyclonic meridional shear plus
    low-level convergence, each scaled by its own upper quartile inside the
    zone so the two contribute comparably whatever the regime. -inf outside
    the zone, so an argmax over a column cannot leave it.

    Shared by the two things that follow a belt rather than detect one --
    the frame span (_itcz_span_frame) and the fit between a desk's stated
    positions (fit_itcz_to_field). Both are answering the same question,
    "where does the trough actually run between the points I am sure of",
    and they have to answer it off the same field or the two halves of one
    drawn belt would disagree where they meet."""
    with np.errstate(invalid='ignore', divide='ignore'):
        dx = 111e3 * np.cos(np.radians(lat2d)) * np.gradient(lon2d, axis=1)
        dy = 111e3 * np.gradient(lat2d, axis=0)
        conv = -(np.gradient(us, axis=1) / dx + np.gradient(vs, axis=0) / dy)
    cyc = np.where(np.isfinite(shear), np.maximum(-shear, 0.0), 0.0)
    conv = np.where(np.isfinite(conv), np.maximum(conv, 0.0), 0.0)

    def _scale(field):
        vals = field[zone & (field > 0)]
        q = float(np.percentile(vals, 75)) if vals.size else 0.0
        return q if q > 1e-12 else 1.0

    return np.where(zone, cyc / _scale(cyc) + conv / _scale(conv), -np.inf)


def _itcz_span_frame(axes, lon2d, lat2d, us, vs, shear, zone, extent):
    """Carry the detected axes across the frame as ONE line, the way the axis is
    analyzed by hand: the detections are anchors, and every stretch between them
    — and from the outermost anchor out to each frame edge — is filled by
    following the best trough signal in the flow, inside a window around the
    interpolation between the anchors either side.

    The signal is cyclonic meridional shear plus low-level convergence, each
    scaled by its own upper quartile inside the belt so the two contribute
    comparably whatever the regime. Where neither says anything the fill is just
    the interpolation, which is what a hand analysis draws through a dead
    stretch anyway. Returns a single [(xs, ys)] polyline."""
    lon1d, lat1d = lon2d[0, :], lat2d[:, 0]
    order = np.argsort(lon1d)
    lon1d = lon1d[order]

    score = _itcz_trough_score(lon2d, lat2d, us, vs, shear, zone)[:, order]

    # --- Anchors, as one latitude per anchored meridian ------------------
    a_lon = np.concatenate([xs for xs, _ in axes])
    a_lat = np.concatenate([ys for _, ys in axes])
    srt = np.argsort(a_lon)
    a_lon, a_lat = a_lon[srt], a_lat[srt]
    covered = [(float(xs.min()), float(xs.max())) for xs, _ in axes]

    lo = (extent[0] + ITCZ_EDGE_DEG) if extent is not None else float(lon1d[0])
    hi = (extent[1] - ITCZ_EDGE_DEG) if extent is not None else float(lon1d[-1])
    cols = np.flatnonzero((lon1d >= lo) & (lon1d <= hi))
    if cols.size < 8:
        return axes
    xs_out = lon1d[cols]
    guide = np.interp(xs_out, a_lon, a_lat)        # flat beyond the end anchors
    anchored = np.zeros(xs_out.shape, dtype=bool)
    for c_lo, c_hi in covered:
        anchored |= (xs_out >= c_lo) & (xs_out <= c_hi)
    ys_out = np.where(anchored, guide, np.nan)

    def _best(col, guide_lat, prev_lat, dlon, width):
        """Latitude of the strongest trough signal on one meridian, inside the
        window around the guide and within one step's drift of where the line
        already is -- but only if that signal is meaningfully better than what
        the guide itself sits on. Otherwise the guide stands."""
        def _held():
            if prev_lat is None:
                return float(guide_lat)
            step = ITCZ_SPAN_SLOPE * abs(dlon)
            return float(np.clip(guide_lat, prev_lat - step, prev_lat + step))

        window = np.abs(lat1d - guide_lat) <= width
        if prev_lat is not None:
            window &= np.abs(lat1d - prev_lat) <= ITCZ_SPAN_SLOPE * abs(dlon) + 0.05
        s = np.where(window, score[:, col], -np.inf)
        best = int(np.argmax(s))
        if not np.isfinite(s[best]) or s[best] <= 0.0:
            return _held()                     # nothing to follow at all
        here = score[int(np.argmin(np.abs(lat1d - _held()))), col]
        if not np.isfinite(here):
            here = 0.0
        return float(lat1d[best]) if s[best] >= max(here * ITCZ_SPAN_GAIN,
                                                    1e-9) else _held()

    # --- Fill every unanchored run --------------------------------------
    # Interior runs are walked from BOTH anchored ends and blended, so the fill
    # leaves one anchor and arrives at the next without a kink at either join.
    # The two end runs are walked outward from their single anchor.
    idx = np.flatnonzero(~anchored)
    if idx.size:
        runs, start = [], idx[0]
        for a, b in zip(idx[:-1], idx[1:]):
            if b != a + 1:
                runs.append((start, a))
                start = b
        runs.append((start, idx[-1]))
        mesh_dlon = abs(float(np.median(np.diff(xs_out)))) if len(xs_out) > 1 else 0.25
        stride = max(1, int(round(ITCZ_SPAN_FILL_STEP_DEG / max(mesh_dlon, 1e-6))))
        for i0, i1 in runs:
            left = ys_out[i0 - 1] if i0 > 0 else None
            right = ys_out[i1 + 1] if i1 + 1 < len(ys_out) else None
            n = i1 - i0 + 1
            ks = np.unique(np.r_[np.arange(0, n, stride), n - 1])

            # A run bracketed by anchors may be let out; one running off to the
            # frame with nothing on its far side is held close to its anchor.
            width = (ITCZ_SPAN_WINDOW_DEG
                     if (left is not None and right is not None)
                     else ITCZ_SPAN_EDGE_WINDOW_DEG)

            def _walk(start_lat, order_ks, anchor_col):
                """One decision per stride, then back onto every column."""
                prev, got = start_lat, {}
                col_prev = anchor_col
                for k in order_ks:
                    j = i0 + int(k)
                    dlon = abs(xs_out[j] - xs_out[col_prev]) if col_prev is not None \
                        else stride * mesh_dlon
                    prev = _best(cols[j], guide[j], prev, dlon, width)
                    got[int(k)] = prev
                    col_prev = j
                keys = np.array(sorted(got))
                return np.interp(np.arange(n), keys, [got[int(k)] for k in keys])

            fwd = np.full(n, np.nan)
            if left is not None or right is None:
                fwd = _walk(left, ks, i0 - 1 if i0 > 0 else None)
            bwd = np.full(n, np.nan)
            if right is not None:
                bwd = _walk(right, ks[::-1],
                            i1 + 1 if i1 + 1 < len(ys_out) else None)
            if np.isnan(fwd).all():
                ys_out[i0:i1 + 1] = bwd
            elif np.isnan(bwd).all():
                ys_out[i0:i1 + 1] = fwd
            else:
                w = np.linspace(1.0, 0.0, n) if n > 1 else np.array([0.5])
                ys_out[i0:i1 + 1] = w * fwd + (1.0 - w) * bwd

    from scipy.ndimage import gaussian_filter1d
    dlon = float(np.median(np.diff(xs_out))) if len(xs_out) > 1 else 0.25
    sigma = max(ITCZ_SPAN_SMOOTH_DEG / max(abs(dlon), 1e-6), 1.0)
    ys_out = gaussian_filter1d(ys_out, sigma, mode='nearest')
    # Keep the finished line inside the belt it is only ever analyzed in.
    if extent is not None:
        ys_out = np.clip(ys_out, extent[2] + ITCZ_EDGE_DEG, extent[3] - ITCZ_EDGE_DEG)
    ys_out = np.clip(np.abs(ys_out), ITCZ_EQ_SKIP, ITCZ_BELT_LAT) * np.sign(
        np.where(ys_out == 0.0, 1.0, ys_out))
    step = max(1, len(xs_out) // 300)
    sel = np.unique(np.r_[np.arange(0, len(xs_out), step), len(xs_out) - 1])
    return [(xs_out[sel], ys_out[sel])]


def trough_score(lon2d, lat2d, u, v, sigma=ITCZ_SMOOTH_SIG):
    """HOW MUCH TROUGH is on each cell of an 850 hPa wind mesh -- the public
    door onto the field locate_itcz ranks its own axes by.

    A caller that has to weigh two axes found in two SEPARATE calls (the
    globe's detector boxes are split at the equator, and the belt is still
    one belt) has no other way to compare them: locate_itcz hands back
    geometry and keeps its strengths to itself. Scaled by the upper quartile
    inside the tropical belt of whatever mesh it is given, so weigh two axes
    on ONE mesh or the numbers mean nothing to each other."""
    lon2d = np.asarray(lon2d, dtype=float)
    lat2d = np.asarray(lat2d, dtype=float)
    us = _nan_gaussian(np.asarray(u, dtype=float), sigma)
    vs = _nan_gaussian(np.asarray(v, dtype=float), sigma)
    shear = np.gradient(us, axis=0) / _itcz_dphi(lat2d) * np.sign(lat2d)
    return _itcz_trough_score(lon2d, lat2d, us, vs, shear,
                              _itcz_belt_zone(lat2d, us, vs))


def fit_itcz_to_field(pts, lon2d, lat2d, u, v,
                      window_deg=ITCZ_FIT_WINDOW_DEG):
    """A hand-analyzed belt, redrawn at the wind field's resolution BETWEEN the
    positions the desk stated.

    `pts` is the analyzed run as [(lon, lat), ...] in the mesh's own longitude
    frame, two points or more. Returns a densified [(lon, lat), ...] through
    every one of them -- to within the smoothing length at an interior corner
    -- following the trough signal in between; or None if the run cannot be
    fitted (too short, or a mesh that does not cover it), in which case the
    caller keeps what the desk wrote.

    The offset is carried in LATITUDE, not along the normal: the trough is
    looked for one meridian at a time, the way locate_itcz looks for it, so a
    leg steeper than ITCZ_FIT_MAX_TILT is left straight rather than answered
    with the wrong question.
    """
    pts = np.asarray(pts, dtype=float)
    if pts.ndim != 2 or pts.shape[0] < 2:
        return None
    lon2d = np.asarray(lon2d, dtype=float)
    lat2d = np.asarray(lat2d, dtype=float)

    # The mesh as ASCENDING axes: the walk looks a candidate up by index, and
    # GFS hands its rows back north-to-south.
    ordx = np.argsort(lon2d[0, :])
    ordy = np.argsort(lat2d[:, 0])
    lon1d, lat1d = lon2d[0, :][ordx], lat2d[:, 0][ordy]
    if lon1d.size < 8 or lat1d.size < 8:
        return None
    # The mesh has to actually COVER the run: a leg hanging off the edge of
    # the cut would be fitted against whatever the edge column happens to
    # hold, which is a worse line than the straight one it replaced.
    if (pts[:, 0].min() < lon1d[0] or pts[:, 0].max() > lon1d[-1]
            or pts[:, 1].min() < lat1d[0] or pts[:, 1].max() > lat1d[-1]):
        return None
    ix = np.ix_(ordy, ordx)
    lon2d, lat2d = np.meshgrid(lon1d, lat1d)
    us = _nan_gaussian(np.asarray(u, dtype=float)[ix], ITCZ_FIT_SMOOTH_SIG)
    vs = _nan_gaussian(np.asarray(v, dtype=float)[ix], ITCZ_FIT_SMOOTH_SIG)
    shear = np.gradient(us, axis=0) / _itcz_dphi(lat2d) * np.sign(lat2d)
    # NOT _itcz_belt_zone: its equatorial skip is a DETECTOR gate, there to
    # keep a zero-crossing on the equator itself from starting a track. Here
    # the desk has already said the belt is there, and an ITCZ analyzed at 3N
    # would have half its search window cut away.
    zone = (np.isfinite(us) & np.isfinite(vs)
            & (np.abs(lat2d) <= ITCZ_BELT_LAT))
    if not zone.any():
        return None
    score = _itcz_trough_score(lon2d, lat2d, us, vs, shear, zone)

    # --- The desk's own line, densified ---------------------------------
    # Parameterised by arc in plain degrees: it is only a parameter, and one
    # that behaves the same on a leg running down a meridian as across one.
    seg = np.hypot(np.diff(pts[:, 0]), np.diff(pts[:, 1]))
    if not np.all(np.isfinite(seg)) or seg.sum() <= 0:
        return None
    s = np.r_[0.0, np.cumsum(seg)]
    n = max(int(round(s[-1] / ITCZ_FIT_STEP_DEG)) + 1, 2)
    ss = np.linspace(0.0, s[-1], n)
    glon = np.interp(ss, s, pts[:, 0])
    glat = np.interp(ss, s, pts[:, 1])

    # --- How far the fit may leave it, sample by sample ------------------
    # Zero at every anchor, opening as a half sine across each leg, scaled by
    # how long that leg is and shut entirely on a leg too steep to search.
    k = np.clip(np.searchsorted(s, ss, side='right') - 1, 0, len(s) - 2)
    span = np.maximum(s[k + 1] - s[k], 1e-9)
    t = np.clip((ss - s[k]) / span, 0.0, 1.0)
    tilt = np.abs(np.diff(pts[:, 1])) / np.maximum(np.abs(np.diff(pts[:, 0])),
                                                   1e-9)
    room = np.minimum(span / ITCZ_FIT_FREE_SPAN_DEG, 1.0)
    room = np.where(tilt[k] > ITCZ_FIT_MAX_TILT, 0.0, room)
    win = window_deg * room * np.sin(np.pi * t)
    if not np.any(win > 0.0):
        return [[round(float(x), 2), round(float(y), 2)]
                for x, y in zip(glon, glat)]

    # --- The path with the most trough on it -----------------------------
    # Solved as a short dynamic program over (decision, offset) rather than
    # marched: every decision is taken knowing what the rest of the leg looks
    # like, so the line cannot be led off by a strong cell at one meridian
    # and then have to spend its whole drift budget climbing back. It also
    # makes the answer independent of which end the desk wrote down first,
    # which a marching fill is not.
    #
    # DECIDED every ITCZ_FIT_DECIDE_DEG and interpolated back onto every
    # sample, for the reason ITCZ_SPAN_FILL_STEP_DEG spells out: a decision
    # taken every 0.25 deg cannot reach the next 0.25 deg grid row on a drift
    # budget of half a degree per degree, and a line that cannot reach another
    # row can only ever sit on the one it started on.
    step = float(ss[1] - ss[0]) if n > 1 else ITCZ_FIT_STEP_DEG
    stride = max(1, int(round(ITCZ_FIT_DECIDE_DEG / max(step, 1e-6))))
    # ...and every stated position is a decision, whatever the stride: the
    # anchor is where the window shuts, and a stride that stepped over one
    # would interpolate straight past the point the desk actually gave.
    ks = np.unique(np.r_[np.arange(0, n, stride), n - 1,
                         np.round(s[1:-1] / max(step, 1e-6))
                         .astype(int).clip(0, n - 1)])
    rate = ITCZ_FIT_SLOPE * stride * step
    cols = np.clip(np.searchsorted(lon1d, glon), 1, lon1d.size - 1)
    cols = np.where(np.abs(lon1d[cols] - glon)
                    <= np.abs(glon - lon1d[cols - 1]), cols, cols - 1)

    # the states: offsets one mesh row apart, out to the widest the window
    # ever opens. A state is unreachable at a decision whose window is
    # narrower than it, which is what pins the line at the anchors.
    dlat = float(np.median(np.abs(np.diff(lat1d)))) or 0.25
    # symmetric about zero BY CONSTRUCTION: offset zero is the desk's own
    # line, and it has to be a state the path can always be in -- it is the
    # only one an anchor's shut window leaves open.
    offs = np.arange(-int(np.ceil(win.max() / dlat)),
                     int(np.ceil(win.max() / dlat)) + 1) * dlat
    rows = np.clip(np.searchsorted(lat1d, glat[ks][:, None] + offs[None, :]),
                   1, lat1d.size - 1)
    rows = np.where(np.abs(lat1d[rows] - (glat[ks][:, None] + offs[None, :]))
                    <= np.abs((glat[ks][:, None] + offs[None, :])
                              - lat1d[rows - 1]), rows, rows - 1)
    emit = score[rows, cols[ks][:, None]]
    # a tie goes to the desk: the analyzed line is what is drawn unless the
    # field has an actual reason to leave it
    emit = emit - ITCZ_FIT_PULL * np.abs(offs)[None, :]
    emit = np.where(np.abs(offs)[None, :] <= win[ks][:, None] + 1e-9,
                    emit, -np.inf)
    emit[~np.isfinite(emit)] = -np.inf
    # ...and the desk's own line is always a legal path, however little the
    # field has to say there -- otherwise a leg whose guide runs off the
    # scored belt would have no path at all.
    zero = int(np.argmin(np.abs(offs)))
    emit[:, zero] = np.where(np.isfinite(emit[:, zero]), emit[:, zero], 0.0)
    reach = np.abs(offs[:, None] - offs[None, :]) <= rate + 1e-9
    bend = np.where(reach, -ITCZ_FIT_BEND * np.abs(offs[:, None]
                                                   - offs[None, :]), -np.inf)
    best = np.zeros((len(ks), offs.size))
    back = np.zeros((len(ks), offs.size), dtype=int)
    best[0] = emit[0]
    for a in range(1, len(ks)):
        cand = best[a - 1][:, None] + bend          # (from, to)
        back[a] = np.argmax(cand, axis=0)
        best[a] = emit[a] + cand[back[a], np.arange(offs.size)]
    d_at = np.empty(len(ks))
    at = int(np.argmax(best[-1]))
    for a in range(len(ks) - 1, -1, -1):
        d_at[a] = offs[at]
        at = int(back[a][at])
    d = np.interp(np.arange(n), ks, d_at)

    from scipy.ndimage import gaussian_filter1d
    d = gaussian_filter1d(d, max(ITCZ_FIT_SMOOTH_DEG / max(step, 1e-6), 1.0),
                          mode='nearest')
    d = np.clip(d, -win, win)          # the stated positions are not smoothed
    return [[round(float(x), 2), round(float(y), 2)]
            for x, y in zip(glon, glat + d)]


def _itcz_dashes(scale=1.0):
    """WMO ITCZ pattern in points: long dash, gap, dot, gap, dot, gap. The 0.1
    'on' segments render as round dots under a round cap style."""
    return (14 * scale, 5 * scale, 0.1, 5 * scale, 0.1, 5 * scale)


def itcz_legend_handle(label='ITCZ / Monsoon Trough'):
    """A legend key matching the drawn axis (for adapters that expose one)."""
    import matplotlib.lines as mlines
    return mlines.Line2D([], [], color=ITCZ_COLOR, lw=2.6, label=label,
                         dashes=_itcz_dashes(0.7), dash_capstyle='round',
                         solid_capstyle='round',
                         path_effects=[pe.Stroke(linewidth=4.2, foreground='black'),
                                       pe.Normal()])


def draw_itcz(ax, axes, label=True):
    """Draw each (xs, ys) axis from locate_itcz in the WMO ITCZ convention:
    a black-cased line carrying the long-dash / double-dot pattern."""
    if not axes:
        return
    dashes = _itcz_dashes()
    for xs, ys in axes:
        ax.plot(xs, ys, transform=ccrs.PlateCarree(), color=ITCZ_COLOR, lw=2.8,
                dashes=dashes, dash_capstyle='round', solid_capstyle='round',
                zorder=16,
                path_effects=[pe.Stroke(linewidth=5.0, foreground='black'),
                              pe.Normal()])
    if label:
        # The belt can carry more than one branch (a basin-long ITCZ split by a
        # genuine trade-wind gap, or a neighbouring basin's axis reaching into
        # the frame), and an unlabelled second line reads as a mystery. Label
        # every branch wide enough to seat the text, and always the longest one
        # so a map showing only short branches still says what they are.
        longest = max(axes, key=lambda a: len(a[0]))
        for xs, ys in axes:
            span = float(xs.max() - xs.min())
            if span < ITCZ_LABEL_MIN_SPAN_DEG and (xs is not longest[0]):
                continue
            mid = len(xs) // 2
            ax.text(xs[mid], ys[mid] + 0.5, 'ITCZ / MONSOON TROUGH',
                    transform=ccrs.PlateCarree(), color=ITCZ_COLOR, fontsize=9.5,
                    fontweight='bold', ha='center', va='bottom',
                    path_effects=TEXT_OUTLINE, zorder=17)


def overlay_itcz(ax, extent, lon2d, lat2d, u850, v850, label=True):
    """Detect + draw the monsoonal trough / ITCZ axis from an 850 hPa wind mesh
    (the dict a regional adapter's fetch_gfs_upper(85000) returns). Returns the
    number of axes drawn; any failure degrades to 0 and leaves the map intact."""
    try:
        axes = locate_itcz(lon2d, lat2d, u850, v850, extent=extent)
        if not axes:
            logging.info("    No monsoon-trough / ITCZ axis met the criteria.")
            return 0
        draw_itcz(ax, axes, label=label)
        logging.info(f"    Monsoon-trough / ITCZ: drew {len(axes)} axis "
                     f"segment(s).")
        return len(axes)
    except Exception as e:
        logging.warning(f"ITCZ overlay failed (map continues without): {e}")
        return 0


def detect_closed_low_zone(grid_x, grid_y, hgt, u, v,
                           scale_deg=5.0, vort_core_deg=2.0, vort_thresh=8.0,
                           exclusion_radius_deg=6.0, edge_margin_deg=1.5):
    """Closed-low / tropical-cyclone detector — the SAME physics test
    draw_shortwave_axes already trusts: a centre is a CLOSED height minimum
    over ~scale_deg whose OWN small-radius vorticity core is strongly
    cyclonic. Returns (bool zone mask dilated to exclusion_radius_deg,
    list of (lon, lat) centres). Used by the 300-hPa jet logic so a TC's
    wind ring is never contoured as a jet streak or traced as a jet axis."""
    from scipy.ndimage import maximum_filter, minimum_filter, distance_transform_edt
    lat1, lon1 = grid_y[:, 0], grid_x[0, :]
    d_deg = 0.5 * (abs(float(np.nanmean(np.diff(lat1)))) +
                   abs(float(np.nanmean(np.diff(lon1)))))
    hgt_s = gaussian_filter(hgt, sigma=2.0)
    smooth_vort = gaussian_filter(compute_vorticity(u, v, grid_y, grid_x), sigma=2.0)
    finite_vort = np.where(np.isfinite(smooth_vort), smooth_vort, -1e9)
    closure_win = max(int(round(scale_deg / d_deg)), 3)
    vort_win = max(int(round(vort_core_deg / d_deg)), 3)
    interior = ((grid_x > EXTENT[0] + edge_margin_deg) & (grid_x < EXTENT[1] - edge_margin_deg) &
                (grid_y > EXTENT[2] + edge_margin_deg) & (grid_y < EXTENT[3] - edge_margin_deg))
    tc_center = ((hgt_s == minimum_filter(hgt_s, size=closure_win)) &
                 (maximum_filter(finite_vort, size=vort_win) >= vort_thresh) & interior)
    centres = [(float(grid_x[cy, cx]), float(grid_y[cy, cx]))
               for cy, cx in zip(*np.where(tc_center))]
    if tc_center.any():
        zone = (distance_transform_edt(~tc_center) * d_deg) <= exclusion_radius_deg
    else:
        zone = np.zeros(hgt_s.shape, dtype=bool)
    return zone, centres


# ====================================================================
# --- JET CLASSIFICATION (STJ / PFJ / AJ), 300 & 200 hPa -------------
# ====================================================================
# The three westerly jets are DIFFERENT beasts and get different numbers:
# the subtropical jet (angular-momentum jet on the Hadley-cell rim) is the
# planet's strongest and cores at 200 hPa; the polar-front jet cores near
# 300 hPa; the arctic jet is the weakest and cores at 400-500 hPa, so it
# presents 15-25 kt weaker than its core on BOTH chart levels. One flat
# 45-kt membership / 80-kt seed (the old logic) therefore both drowned the
# STJ in sub-jet fluff AND made a real 60-75 kt arctic jet untraceable.
JET_AJ, JET_PFJ, JET_STJ = 0, 1, 2
JET_CLASS_NAMES = {JET_AJ: 'AJ', JET_PFJ: 'PFJ', JET_STJ: 'STJ'}
# Class colours, chosen against the WIND FILL rather than against each other.
# That fill runs cyan -> blue -> purple -> magenta, so every cool hue is taken:
# the old cyan PFJ sat on top of 60 kt cyan and the lavender AJ vanished into
# the purple. These three are the ones that ramp has no claim on, and they are
# also distinct from the two colours that now mean something specific -- red
# for the traced axis, green for the max.
#   AJ   white
#   PFJ  black
#   STJ  amber
#
# Measured against the 'cool' ramp, no single hue wins everywhere: that fill is
# BRIGHT end to end (cyan #00ffff through magenta #ff00ff), so black manages
# 4.9:1 at worst while white falls to 1.3:1 on the cyan end and amber to 1.1:1.
# Hue alone cannot carry it. So every jet line also gets a HALO, and the
# contrast comes from that pair rather than from the line colour fighting the
# map. The hue is then free to do the only job it needs to do, which is say
# WHICH jet this is.
JET_CLASS_COLORS = {JET_AJ: '#FFFFFF', JET_PFJ: '#101010', JET_STJ: '#FFC400'}
JET_SUP_COLOR = '#FF00FF'      # STJ/PFJ superposition ("shared energy")

# Jet max hatching, and the label of the ring that bounds it. Doctrine calls
# for purple or green and the two services taught different ones; green is the
# Marine Corps answer. (The MOAF publications the Weather School cites by
# number -- 1008 / 1016 / 1034 / 1045 -- are not in this repo, so this is on
# Evan's word rather than verified in-tree.) Named and defined once because
# TWO things wear it: the hatch and the number sitting in it.
JET_MAX_HATCH_COLOR = '#00C853'

# Per-level (Pa) / per-class thresholds, all in KNOTS:
#   mask   = minimum speed to BE that jet (membership; axis tracing floor)
#   core   = minimum speed for a jet MAX to seed an axis
#   streaks= per-class isotach ladder for the streak contours
#   stj_hgt_floor = minimum geopotential height (m) of the chart level for
#       the STJ class — the STJ rides the poleward rim of the high-thickness
#       subtropical column, so low-height (troughy/polar) columns can't be
#       STJ no matter how warm T500 is. Kills the summer whole-CONUS-orange
#       failure mode of the old T500-only classifier.
#   sup_core = minimum core speed for a CONFIRMED STJ/PFJ superposition —
#       superposed jets are anomalously strong because both fronts'
#       thermal-wind contributions add through the column.
JET_CLASS_PARAMS = {
    30000: {'mask':  {JET_AJ: 50, JET_PFJ: 60, JET_STJ: 70},
            'core':  {JET_AJ: 65, JET_PFJ: 80, JET_STJ: 100},
            # Ladders run well past each class's core floor: the PFJ is the
            # residual class, so demoted 150-kt STJ trough segments and SH
            # winter 150+ kt cores need rungs up to 160 or the star label
            # ("PFJ 159 kt") outruns the outermost ring by 40 kt.
            'streaks': {JET_AJ: [65, 80, 100], JET_PFJ: [80, 100, 120, 140, 160],
                        JET_STJ: [100, 120, 140, 160, 180]},
            'stj_hgt_floor': 9350.0, 'sup_core': 120.0},
    20000: {'mask':  {JET_AJ: 40, JET_PFJ: 50, JET_STJ: 80},
            'core':  {JET_AJ: 55, JET_PFJ: 70, JET_STJ: 110},
            'streaks': {JET_AJ: [55, 70, 90], JET_PFJ: [70, 90, 110, 130, 150],
                        JET_STJ: [110, 130, 150, 170, 190]},
            'stj_hgt_floor': 12100.0, 'sup_core': 130.0},
}
# Airmass boundaries at 500 hPa. -16C: winter STJ cores overlie T500 of
# -10..-15C while PFJ cores overlie -18..-30C, so the frontal midpoint is
# ~-16C (old -14C leaked summer PFJ into the STJ class). -34C: ordinary
# polar-maritime troughs reach -28..-32C most of the cold season; genuine
# arctic air at 500 hPa is <= about -34C (old -26C labelled garden-variety
# PFJ troughs "Arctic Jet" all winter).
STJ_T500_MAX_C = -16.0
AJ_T500_MAX_C = -34.0
# Latitude sanity gates (abs(lat), so the AU/NZ southern-hemisphere adapter
# works unchanged): the subtropical front lives equatorward of ~40 (winter
# STJ cores 25-35, East Asia to ~35); the arctic frontal zone lives at
# 55-75. 40 (not 45) matters in high summer: a strong 41-43N westerly max
# passes the warm-T500 test but is the PFJ in its summer position — the
# real summer STJ decays to 30-40 kt, so 100+ kt at that latitude is
# baroclinic (PFJ) dynamics and must get PFJ thresholds, or it fails the
# STJ core floor and vanishes from the chart entirely (seen on the ME
# 200-hPa chart, Jul 2026: 108-kt Black Sea max vs a 118-kt eff. STJ bar).
STJ_LAT_MAX_DEG = 40.0
AJ_LAT_MIN_DEG = 50.0
# Curvature demotion radii. STJ flows ONLY anticyclonically (2750 km kept:
# at STJ speeds the curvature Rossby number V/fR hits ~0.3 there — the
# regime where flow departs the anticyclonic Hadley-rim balance). AJ flows
# ONLY cyclonically (it lives on the cyclonic-shear flank of arctic
# troughs; an anticyclonically-ridging cold segment is a polar ridge = PFJ).
# The PFJ meanders both ways — no gate. Quasi-straight flow keeps its
# thermal class in every case: straight segments are the best-balanced,
# most reliably classified parts of any jet.
# A PFJ SEED has to be polar-front air, not merely "failed the other two
# gates". classify_jet_airmass fills the grid with PFJ and stamps STJ/AJ over
# it, so PFJ is the residual class -- which is right for COLOURING (mid-
# latitude air is polar-front air by default) and wrong for SEEDING: a
# subtropical cell demoted out of STJ by the curvature or height gate stayed
# labelled PFJ, and then seeded a polar-front axis in subtropical air,
# equatorward of the STJ it was demoted from.
#
# BOTH conditions, not just the thermal one. The thermal boundary is tuned on
# a winter jet, and 500-hPa temperatures over the midlatitudes warm 5-8 C by
# late summer -- the 2026-08-22 CONUS chart carried a 92 kt max at 44.5N in
# -15 C air, which is an ordinary August polar-front jet and which a thermal
# test alone threw away. The artifact this gate exists for is warm air AT
# SUBTROPICAL LATITUDES (a demoted STJ cell), so it takes both.
#
# Same failure mode the class core floors already have, and the same lesson:
# see the weak-regime fallback below, which exists because absolute winter
# thresholds silently empty a summer chart.
PFJ_SEED_T500_MAX_C = -16.0          # == STJ_T500_MAX_C, named for its own use
PFJ_SEED_LAT_MIN_DEG = 40.0          # == STJ_LAT_MAX_DEG: equatorward of this
                                     # is where a demoted STJ turns up

# ...and it has to sit POLEWARD of any subtropical jet sharing its longitudes.
# The two jets are ordered by the thermal structure that creates them; a PFJ
# core equatorward of an STJ core in the same band is a misclassification, not
# a split-flow regime. 15 deg is about the longitudinal coherence of one jet
# couplet -- wider and unrelated jets half a continent apart start vetoing each
# other.
JET_ORDER_LON_BAND_DEG = 15.0

STJ_CYC_DEMOTE_RADIUS_M = 2750e3
AJ_ANT_DEMOTE_RADIUS_M = 3000e3

# Turning-radius vortex test: >=45 kt flow curving CYCLONICALLY tighter than
# this is a vortex ring, not a jet.
#
# 2026-07-29: WAS 800e3, and that number was eating the jet it was meant to
# protect. The premise ("even a hard trough-base jet streak stays >~1000 km")
# is measurably false around a cutoff low — on the CONUS 300-hPa chart that
# day the jet's OWN cyclonic turning radius ran 368 km at the 1st percentile
# and 834 km at the 25th, so the 800-km bar flagged 22% of the >=55 kt jet as
# "TC". Those flags punched NaN speckle straight through the jet band, and
# since streamplot terminates a trajectory at the first NaN interpolation
# stencil, the axis died after 6 deg of a 50-deg jet.
#
# 400e3 keeps the whole point of the test: a TC eyewall/CDO turns at
# O(100-300 km), and a synthetic 100-kt Rankine vortex (RMW 50 km) still has
# 100% of its 40-300 km ring flagged at 400 km — identical to 800 km. The
# jet, meanwhile, goes from 6 deg of drawn axis to 11.2 deg. Nothing about TC
# rejection is traded away; only the false positives on sharply-curved jets.
TC_CURV_RADIUS_M = 400e3

# A merged cluster keeps a STAR for any member this far from every seeded
# core. The merge exists to stop duplicate AXES stacking on one jet, not to
# hide real wind maxima: a 12-deg jet routinely carries an upstream and a
# downstream streak, and collapsing both into one star under-reports the
# pattern. 4 deg is wide enough that two stars never crowd each other.
JET_STAR_MIN_SEP_DEG = 4.0

# How many jet axes a GLOBAL frame will individually trace. Each one is a
# separate streamline integration across the whole field, so this is a time
# budget, not an aesthetic: a measured world 300 mb run seeded 56 axes and
# spent ~17 minutes on them (its data took ~2.5). Cores past the budget are
# demoted to stars, so every wind maximum is still marked -- see the demotion
# in the core builder for why nothing is allowed to simply vanish.
#
# 20 is chosen to cover both hemispheres' polar and subtropical jets with
# room for the split-flow and superposed segments that make a world chart
# worth reading. Regional frames seed a handful and never reach it.
JET_GLOBAL_MAX_AXES = 20


def apply_jet_axis_budget(cores):
    """Spend the global axis budget across BOTH hemispheres and both jet
    families, instead of handing every slot to whichever hemisphere is in
    winter.

    Each seeded core is an individual streamline integration across a
    360-degree field -- a measured world 300 mb run seeded 56 and spent
    seventeen minutes on them, against about two and a half for all of its
    data -- so the cap is a TIME budget and it still holds exactly. What
    changed is who spends it.

    Ranked by knots alone, the planet's twenty strongest cores on 30 Aug
    2026 were ALL southern (171 down to 142 kt, the SH in winter) and the
    strongest northern core -- 124 kt at 63.5N -- ranked thirty-third. So
    every northern core was demoted and the world chart traced no northern
    axis at all: the jet "never shows on the northern hemisphere", and in
    February it would be the south that vanished. The budget's own comment
    always said it was sized "to cover both hemispheres' polar and
    subtropical jets"; a global speed ranking cannot deliver that, because
    a summer jet never outranks a winter one.

    So: round-robin over hemisphere x class, taking the strongest core left
    in each group in turn. Both hemispheres and both families reach the
    chart, an empty group yields its turn rather than wasting a slot, and
    within any one group it is still strongest-first. Over budget, cores
    are DEMOTED to stars (seed=False), never dropped -- the wind maximum
    stays marked exactly where it is.

    Regional frames never reach the cap (a CONUS chart seeds a handful), so
    this is global-only in practice as well as in intent. Returns the number
    demoted."""
    if (EXTENT[1] - EXTENT[0]) <= 150:
        return 0
    seeded = [c for c in cores if c.get('seed', True)]
    if len(seeded) <= JET_GLOBAL_MAX_AXES:
        return 0
    groups = {}
    for c in seeded:
        groups.setdefault((float(c['lat']) >= 0.0, c.get('cls')), []).append(c)
    for g in groups.values():
        g.sort(key=lambda c: float(c['kt']), reverse=True)
    keep, turns = set(), sorted(groups, key=lambda k: (not k[0], str(k[1])))
    while len(keep) < JET_GLOBAL_MAX_AXES:
        took = False
        for k in turns:
            if not groups[k]:
                continue
            keep.add(id(groups[k].pop(0)))
            took = True
            if len(keep) >= JET_GLOBAL_MAX_AXES:
                break
        if not took:
            break
    demoted = 0
    for c in seeded:
        if id(c) not in keep:
            c['seed'] = False
            demoted += 1
    kept = [c for c in seeded if id(c) in keep]
    print(f"  · Global frame: tracing {len(kept)} jet axes "
          f"({sum(1 for c in kept if float(c['lat']) >= 0)} northern, "
          f"{sum(1 for c in kept if float(c['lat']) < 0)} southern); "
          f"{demoted} weaker core(s) kept as stars without their own axis.")
    return demoted


# --- REGIME TRIMMING -------------------------------------------------
# Everything above is absolute knots, tuned on a winter/polar jet. That is
# correct physics and stays, but a chart also has to READ in a regime the
# thresholds were not tuned for. Both helpers below trim presentation to the
# observed field WITHOUT touching a single classification threshold — they
# are deliberately shared by the regional charts and the polar discs so one
# jet cannot get two different ladders where the two domains overlap.
def jet_streak_levels(level, cid, vmax, min_rungs=2):
    """Isotach ladder for ONE jet class's streak contours, trimmed to the regime.

    The ladders in JET_CLASS_PARAMS start at each class's CORE floor. That is
    the right spacing for a winter or polar jet and draws NOTHING in a weak
    one: on the 2026-07-29 CONUS 300-hPa chart the field topped out at 70 kt
    while the PFJ ladder started at 80, so every class tripped the "nothing
    reaches the first rung" guard and a chart titled "Jet Stream, Streaks &
    Axes" carried zero streak contours.

    Two rules:
      - the class MEMBERSHIP floor becomes the bottom rung. That is the number
        the legend already advertises ("PFJ >=60 kt"), so the outermost ring
        now agrees with the legend instead of starting a rung above it.
      - rungs above the observed maximum are dropped, and if that leaves fewer
        than `min_rungs`, the gap above the top surviving rung is halved (never
        finer than 5 kt) so a weak jet still shows a gradient instead of one
        lonely ring.

    Returns [] when the field never reaches the class floor — that is a real
    "no jet of this class here", not a regime artifact, and the caller should
    draw nothing."""
    params = JET_CLASS_PARAMS.get(level, JET_CLASS_PARAMS[30000])
    if not np.isfinite(vmax):
        return []
    base = sorted({float(params['mask'][cid])} |
                  {float(x) for x in params['streaks'][cid]})
    keep = [r for r in base if r <= float(vmax)]
    if not keep:
        return []
    while len(keep) < min_rungs:
        top = keep[-1]
        nxt = next((r for r in base if r > top), None)
        if nxt is None:
            break
        gap, added = nxt - top, False
        while gap >= 10.0:
            gap /= 2.0
            if top + gap <= float(vmax):
                keep.append(top + gap)
                added = True
                break
        if not added:
            break
    return keep


def jet_fill_levels(wind_kts, design_max, floor=20.0, step=10.0,
                    min_ceiling=80.0):
    """Wind-speed fill ladder for the jet charts, trimmed to the regime.

    A fixed floor..design_max ramp is right for January and useless in July:
    with the 2026-07-29 CONUS 300-hPa field topping out near 70 kt, the entire
    chart rendered inside the first quarter of a 20-200 kt colormap — one flat
    cyan wash with no readable structure anywhere on it. Trimming the ceiling
    to the next step above the observed maximum spends the whole colormap on
    the flow that is actually present. A strong regime is untouched (a 180-kt
    field still asks for the full ramp) and `min_ceiling` stops a genuinely
    calm chart collapsing onto a two-colour ramp."""
    arr = np.asarray(wind_kts, dtype=float)
    vmax = float(np.nanmax(arr)) if np.isfinite(arr).any() else float(design_max)
    ceiling = float(np.ceil((vmax + step) / step) * step)
    ceiling = float(min(max(ceiling, min_ceiling), float(design_max)))
    return np.arange(floor, ceiling + step, step)


def _class_color_at(segs, grid_x, grid_y, cls_grid, fallback):
    """Jet-class colour of the cell under the DOWNSTREAM end of a traced axis.

    Used for the end arrow, which marks the end most likely to have left the
    class its seed was in. Falls back to the caller's colour if the point is
    off-grid or the segments are empty."""
    if not len(segs) or cls_grid is None:
        return fallback
    try:
        px, py = np.asarray(segs[-1])[-1]
        lon0, lat0 = float(grid_x[0, 0]), float(grid_y[0, 0])
        dlon = float(grid_x[0, 1] - grid_x[0, 0])
        dlat = float(grid_y[1, 0] - grid_y[0, 0])
        j = int(round((float(px) - lon0) / dlon))
        i = int(round((float(py) - lat0) / dlat))
        ny, nx = np.shape(cls_grid)
        if not (0 <= i < ny and 0 <= j < nx):
            return fallback
        return JET_CLASS_COLORS[int(cls_grid[i, j])]
    except Exception:
        return fallback


def clip_jet_axis(ax, strm, grid_x, grid_y, keep):
    """Trim a traced jet axis to the cells where the flow is jet-grade.

    THE POINT: the axis must be integrated on the FLOW, with only the vortex
    firewall punched out of it — never on a speed-thresholded field. A
    streamline follows the wind, and the wind is not parallel to its own
    isotachs, so a trajectory crosses the membership isotach within a few
    degrees of the core. With the threshold applied as NaN, the integrator
    hits a NaN interpolation stencil there and the ENTIRE trajectory ends —
    matplotlib's `interpgrid` returns NaN if any of the four surrounding
    cells is NaN, and the step then leaves the grid. Measured on the
    2026-07-29 CONUS chart: the axis drew 6 deg of a 50-deg jet, and it made
    no difference whether the field was regridded at cartopy's default 60x60
    or at native 0.1 deg — the mask, not the resolution, was the truncator.

    Trimming the drawn polyline instead puts the ends exactly where the jet
    ends and costs nothing in the middle. It works cleanly because streamplot
    with an ARRAY color/linewidth emits one tiny two-point segment per vertex
    pair, with the colour and width arrays aligned 1:1 to it — so dropping
    segments is per-vertex trimming, and the arrays stay consistent.

    `keep` is a boolean grid (True = jet-grade). Returns the number of
    segments kept. No-ops safely if the colour array is not per-segment (a
    scalar-colour streamplot emits whole trajectories, where trimming would
    be all-or-nothing and therefore worse than leaving it alone)."""
    segs = strm.lines.get_segments()
    if not segs:
        return 0
    arr = strm.lines.get_array()
    lws = np.atleast_1d(strm.lines.get_linewidths())
    # A SOLID-coloured streamplot carries no per-segment array. That used to
    # bail out here, which silently turned the trim off altogether and let the
    # axis run on past jet-grade flow -- the colour of the line deciding
    # whether the line is correct. The trim runs either way now; only the
    # recolouring is conditional.
    if arr is not None and len(arr) != len(segs):
        return len(segs)

    lon0, lat0 = float(grid_x[0, 0]), float(grid_y[0, 0])
    dlon = float(grid_x[0, 1] - grid_x[0, 0])
    dlat = float(grid_y[1, 0] - grid_y[0, 0])
    ny, nx = keep.shape

    mid = np.array([[s[:, 0].mean(), s[:, 1].mean()] for s in segs])
    jj = np.rint((mid[:, 0] - lon0) / dlon).astype(int)
    ii = np.rint((mid[:, 1] - lat0) / dlat).astype(int)
    ok = (ii >= 0) & (ii < ny) & (jj >= 0) & (jj < nx)
    ok[ok] &= keep[ii[ok], jj[ok]]
    if not ok.any():
        strm.lines.set_segments([])
        return 0

    idx = np.where(ok)[0]
    strm.lines.set_segments([segs[i] for i in idx])
    if arr is not None:
        strm.lines.set_array(np.asarray(arr)[idx])
    if len(lws) == len(segs):
        strm.lines.set_linewidth(lws[idx])

    # Drop direction arrows that were parked on the trimmed-away tails.
    kept_xy = np.vstack([segs[i] for i in idx])
    for p in list(ax.patches):
        if not isinstance(p, matplotlib.patches.FancyArrowPatch):
            continue
        try:
            px, py = p._posA_posB[0]
        except Exception:
            continue
        if float(np.min(np.hypot(kept_xy[:, 0] - px,
                                 kept_xy[:, 1] - py))) > 2.0 * abs(dlon):
            p.remove()
    return len(idx)


def classify_jet_airmass(t500_c, cyc_curv, lat, hgt, level, wind_kts=None):
    """Three-way jet class grid (JET_AJ / JET_PFJ / JET_STJ) from 500-hPa
    temperature + latitude + chart-level height + sign-normalised streamline
    curvature (POSITIVE = cyclonic in both hemispheres — pass the field from
    compute_cyclonic_curvature, never raw kappa, or the gates invert in the
    SH). PFJ is the residual class: anything failing an STJ or AJ gate.

    wind_kts (optional): enables the AJ strength demotion. The arctic jet is
    a shallow low-tropopause jet that physically cannot present 100+ kt at
    300 hPa — a polar-night storm-track core under T500 <= -34 C air (an
    arctic outbreak dragged over the North Atlantic jet) is the PFJ
    ingesting arctic air, so AJ-class cells at/above the PFJ core floor are
    reclassed PFJ."""
    params = JET_CLASS_PARAMS.get(level, JET_CLASS_PARAMS[30000])
    alat = np.abs(np.asarray(lat, dtype=float))
    cls = np.full(np.shape(t500_c), JET_PFJ, dtype=np.uint8)
    stj = ((t500_c > STJ_T500_MAX_C) &
           (alat <= STJ_LAT_MAX_DEG) &
           (hgt >= params['stj_hgt_floor']) &
           (cyc_curv <= 1.0 / STJ_CYC_DEMOTE_RADIUS_M))
    aj = ((t500_c <= AJ_T500_MAX_C) &
          (alat >= AJ_LAT_MIN_DEG) &
          (cyc_curv >= -1.0 / AJ_ANT_DEMOTE_RADIUS_M))
    if wind_kts is not None:
        aj &= (wind_kts < float(params['core'][JET_PFJ]))
    cls[stj] = JET_STJ
    cls[aj] = JET_AJ
    return cls


def gradient_wind_speed_factor(hgt, grid_x, grid_y, cyc_curv, wind_kts):
    """Bounded gradient-wind threshold scaling for the jet gates.

    Real flow in a cyclonically-curved trough base is SUBgeostrophic (a
    sharp base at 45N, V ~ 50 m/s, R ~ 1500 km balances near 0.76*Vg), so
    fixed-knot gates systematically miss trough-base jet maxes; ridge-crest
    flow is SUPERgeostrophic and over-triggers them. This returns a factor
    grid in [0.75, 1.15] that multiplies the DETECTION thresholds only —
    the drawn/labelled isotachs stay raw observed knots.

    Solves V^2*kappa + f*V - f*Vg = 0 per cell (natural coordinates) with
    |f| floored at its 15-deg value and the whole correction tapered to a
    no-op equatorward of 10 deg (WPac grid crosses the equator; geostrophy
    is meaningless there). The anticyclonic branch has no balanced solution
    when Vg > fR/4 — capped at the physical max anticyclonic gradient wind
    fR/2 instead of erroring. cyc_curv must be the sign-normalised field
    (positive = cyclonic, both hemispheres)."""
    lat = np.asarray(grid_y, dtype=float)
    lat_rad = np.deg2rad(lat)
    f = np.maximum(np.abs(2.0 * OMEGA * np.sin(lat_rad)), 3.8e-5)
    hgt_s = gaussian_filter(hgt, sigma=2.0)
    dx_m = np.gradient(np.asarray(grid_x, dtype=float), axis=1) * 111320.0 \
        * np.maximum(np.cos(lat_rad), 0.05)
    dy_m = np.gradient(lat, axis=0) * 111320.0
    dzdx = np.gradient(hgt_s, axis=1) / dx_m
    dzdy = np.gradient(hgt_s, axis=0) / dy_m
    vg = (G / f) * np.hypot(dzdx, dzdy)                    # m/s

    kappa = np.asarray(cyc_curv, dtype=float)
    straight = np.abs(kappa) < 2e-8                        # R > 50,000 km
    k_safe = np.where(straight, 1e-9, kappa)
    disc = f ** 2 + 4.0 * k_safe * f * vg
    with np.errstate(invalid='ignore', divide='ignore'):
        root = (-f + np.sqrt(np.maximum(disc, 0.0))) / (2.0 * k_safe)
    vgr = np.where(straight, vg, root)
    anti_capped = (~straight) & (kappa < 0.0) & (disc <= 0.0)
    vgr = np.where(anti_capped, f / (2.0 * np.abs(k_safe)), vgr)

    ratio = vgr / np.maximum(vg, 5.0)      # 5 m/s floor kills weak-gradient noise
    factor = np.clip(ratio, 0.75, 1.15)
    w = np.clip((np.abs(lat) - 10.0) / 10.0, 0.0, 1.0)     # tropics taper
    factor = 1.0 + w * (factor - 1.0)
    factor = np.where(wind_kts < 40.0, 1.0, factor)        # skip sub-jet flow
    return np.where(np.isfinite(factor), factor, 1.0)


def select_jet_cores(grid_x, grid_y, wind_kts, u_smooth, v_smooth, cls_grid,
                     core_thr_eff, vortex_cell, tc_centres, t500_c, level,
                     extent=None, gw_factor=None, mask_thr_eff=None):
    """Find, gate, and CLASS-AWARE-merge jet wind maxima. Returns a list of
    dicts {lon, lat, kt, cls, superposed}, one per axis seed.

    Gates per candidate local max (2.5-deg physical neighborhood, so 0.05-deg
    sector grids behave like the 0.1-deg synoptic grids): must beat its OWN
    class's core threshold (already gradient-wind-scaled by the caller), not
    be predominantly easterly (no backwards jets — but meridional blocking
    legs where u ~ 0 pass), sit outside TC/vortex cells, and not be
    radial TC OUTFLOW (within 8 deg of a closed-low centre with the wind
    blowing away from it — a TC's poleward outflow channel is anticyclonic
    warm 60-100 kt air that would otherwise seed a bogus "STJ").

    Merge rules (replaces the class-blind 6-deg single linkage, which fused
    a parallel STJ+PFJ couplet and silently deleted the weaker jet exactly
    when superposition matters):
      - same class within 6 deg -> one jet, keep the strongest core;
      - different class within 2.5 deg -> superposition candidate (two
        distinct jets cannot coexist closer than ~one core half-width);
      - different class at 2.5-6 deg -> split-flow / parallel-jet regime:
        DO NOT merge, seed both;
      - inside a merged cluster, members > 8 deg from every accepted seed
        also seed (single-linkage chains can bridge distinct jets).

    Superposition ("shared energy") is a property of a SINGLE core, not of
    a core pair: when the STJ and PFJ truly phase they merge into ONE wind
    max (and the 2.5-deg local-max neighborhood shadows any secondary peak
    anyway). An accepted STJ/PFJ core is flagged superposed=True when both:
      - thermal fusion: T500 within 3 deg of the core spans BOTH airmasses
        (> STJ_T500_MAX_C and <= -26 C) — the proxy for the polar and
        subtropical tropopause breaks being collocated;
      - anomalous strength: core >= sup_core (both fronts' thermal winds
        are adding through the column)."""
    from scipy.ndimage import maximum_filter
    params = JET_CLASS_PARAMS.get(level, JET_CLASS_PARAMS[30000])
    if extent is None:
        extent = EXTENT
    lat1, lon1 = grid_y[:, 0], grid_x[0, :]
    d_deg = 0.5 * (abs(float(np.nanmean(np.diff(lat1)))) +
                   abs(float(np.nanmean(np.diff(lon1)))))
    neigh = max(int(round(2.5 / max(d_deg, 1e-6))), 3)
    local_max = maximum_filter(wind_kts, size=neigh) == wind_kts

    # "No backwards jets" — but only reject PREDOMINANTLY easterly flow
    # (direction beyond ~107° from due west). A strict u > 0 test throws
    # away the strongest feature on high-amplitude blocking charts: the
    # meridional leg of an omega/Rex block carries 100+ kt where smoothed u
    # hovers around zero. A TEJ core is near-purely easterly and still fails.
    westerly_ok = u_smooth > -0.3 * np.hypot(u_smooth, v_smooth)
    core_ok = (local_max & (wind_kts >= core_thr_eff) &
               westerly_ok & (~vortex_cell))

    # Regime fallback. The class core floors are absolute knots tuned on a
    # winter jet, so a summer chart can carry an obvious, well-organised jet
    # and still label NO jet max at all (2026-07-29 CONUS: a coherent 70-kt
    # PFJ across five states against an 80-kt floor). When nothing anywhere
    # clears its core floor, fall back to the class MEMBERSHIP floor — the
    # same bar the legend advertises and the axis tracer already uses. This
    # can only ever weaken the gate to "jet-grade flow", never below it: a
    # chart with no jet-grade flow on it still yields no cores, which is the
    # honest answer rather than a star on the strongest 30-kt breeze.
    if not core_ok.any() and mask_thr_eff is not None:
        relaxed = (local_max & (wind_kts >= mask_thr_eff) &
                   westerly_ok & (~vortex_cell))
        if relaxed.any():
            print("  ⚖ No core cleared its class core floor — weak-regime "
                  "fallback: seeding on the class membership floor instead.")
            core_ok = relaxed

    # Diagnostic: log candidates that were locally strong but failed a gate.
    min_core = 0.75 * min(params['core'].values())
    rejected = local_max & (wind_kts >= min_core) & (~core_ok)
    for ry, rx in zip(*np.where(rejected)):
        if not (extent[0] <= grid_x[ry, rx] <= extent[1] and
                extent[2] <= grid_y[ry, rx] <= extent[3]):
            continue
        cname = JET_CLASS_NAMES[int(cls_grid[ry, rx])]
        if not westerly_ok[ry, rx]:
            why = 'easterly (backwards)'
        elif vortex_cell[ry, rx]:
            why = 'TC / closed vortex'
        else:
            why = (f'below {cname} core floor '
                   f'({wind_kts[ry, rx]:.0f} < {core_thr_eff[ry, rx]:.0f} kt eff.)')
        print(f"  ✋ Core REJECTED [{why}]: {wind_kts[ry, rx]:.0f} kt at "
              f"({grid_y[ry, rx]:.1f}, {grid_x[ry, rx]:.1f})")

    raw = []
    _pfj_thermal_rejects = []
    for y, x in zip(*np.where(core_ok)):
        lon_v, lat_v = float(grid_x[y, x]), float(grid_y[y, x])
        # Accept cores anywhere on the DATA grid, not just inside the map
        # frame: the grid runs 0.5° past EXTENT, and jet maxima love map
        # edges — a Pacific-jet max just off the CONUS west frame must
        # still seed, or the jet crosses the whole chart as streaks with
        # no axis and no star (integration_direction='both' carries the
        # axis into the frame; the star clips at the boundary).
        outflow = False
        for clon, clat in tc_centres:
            dlon_ = (lon_v - clon) * np.cos(np.deg2rad(0.5 * (lat_v + clat)))
            dlat_ = lat_v - clat
            dist = float(np.hypot(dlon_, dlat_))
            if 1e-6 < dist <= 8.0:
                wspd = float(np.hypot(u_smooth[y, x], v_smooth[y, x]))
                if wspd > 0:
                    radial = (dlon_ * u_smooth[y, x] + dlat_ * v_smooth[y, x]) / (dist * wspd)
                    if radial > 0.5:
                        outflow = True
                        break
        if outflow:
            print(f"  ✋ Core REJECTED [TC outflow channel]: "
                  f"{wind_kts[y, x]:.0f} kt at ({lat_v:.1f}, {lon_v:.1f})")
            continue
        _cls_v = int(cls_grid[y, x])
        # PFJ is the residual class, so "PFJ" here can mean "demoted out of
        # STJ" rather than "polar-front air". Only seed one where the air
        # agrees: T500 on the polar side of the subtropical boundary. A cell
        # that fails this is not reassigned -- it simply seeds nothing, which
        # is the honest outcome for flow the classifier cannot place.
        if _cls_v == JET_PFJ and t500_c is not None:
            _t = float(np.asarray(t500_c)[y, x])
            if (np.isfinite(_t) and _t > PFJ_SEED_T500_MAX_C
                    and abs(lat_v) <= PFJ_SEED_LAT_MIN_DEG):
                print(f"  ✋ Core REJECTED [PFJ seed in subtropical air: "
                      f"T500 {_t:.0f}C > {PFJ_SEED_T500_MAX_C:.0f}C at "
                      f"{abs(lat_v):.0f} deg]: "
                      f"{wind_kts[y, x]:.0f} kt at ({lat_v:.1f}, {lon_v:.1f})")
                _pfj_thermal_rejects.append(
                    {'lon': lon_v, 'lat': lat_v, 'kt': float(wind_kts[y, x]),
                     'cls': _cls_v, 'y': y, 'x': x})
                continue
        raw.append({'lon': lon_v, 'lat': lat_v, 'kt': float(wind_kts[y, x]),
                    'cls': _cls_v, 'y': y, 'x': x})

    # Weak-regime relief for the thermal gate, the same shape as the core-floor
    # fallback above and for the same reason: an absolute threshold tuned on a
    # winter jet can empty a summer chart. If the gate took EVERY candidate on
    # the frame, it was the gate that was wrong, not the chart -- hand them
    # back rather than draw a jet map with no jet on it.
    if not raw and _pfj_thermal_rejects:
        print("  ⚖ Every core failed the PFJ thermal gate — weak-regime "
              "fallback: seeding them anyway (a summer midlatitude jet sits "
              "in air warmer than the winter-tuned boundary).")
        raw = _pfj_thermal_rejects

    # A PFJ core cannot sit EQUATORWARD of an STJ core sharing its longitudes:
    # the two jets are ordered by the thermal structure that makes them. Done
    # here, across the whole candidate set, because it is a statement about a
    # PAIR -- no single cell can be tested for it. Hemisphere-safe (|lat|), and
    # longitude differences are wrapped so a band straddling the dateline is
    # one band rather than 350 deg of separation.
    _stj = [c for c in raw if c['cls'] == JET_STJ]
    if _stj:
        _kept = []
        for c in raw:
            if c['cls'] != JET_PFJ:
                _kept.append(c)
                continue
            _bad = None
            for s_ in _stj:
                _dlon = abs((c['lon'] - s_['lon'] + 180.0) % 360.0 - 180.0)
                if _dlon <= JET_ORDER_LON_BAND_DEG and \
                        abs(s_['lat']) > abs(c['lat']):
                    _bad = s_
                    break
            if _bad is None:
                _kept.append(c)
            else:
                print(f"  ✋ Core REJECTED [PFJ equatorward of the STJ at "
                      f"({_bad['lat']:.1f}, {_bad['lon']:.1f})]: "
                      f"{c['kt']:.0f} kt at ({c['lat']:.1f}, {c['lon']:.1f})")
        raw = _kept

    for c in raw:
        print(f"  --> Core Found [{JET_CLASS_NAMES[c['cls']]}]: {c['kt']:.1f} kt "
              f"at ({c['lat']:.2f}, {c['lon']:.2f})")

    # --- class-aware single-linkage merge -------------------------------
    parent = list(range(len(raw)))

    def _find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(len(raw)):
        for j in range(i + 1, len(raw)):
            ci, cj = raw[i], raw[j]
            dlon = (ci['lon'] - cj['lon']) * np.cos(np.deg2rad(0.5 * (ci['lat'] + cj['lat'])))
            dist = float(np.hypot(dlon, ci['lat'] - cj['lat']))
            if ci['cls'] == cj['cls']:
                if dist <= 6.0:
                    parent[_find(i)] = _find(j)
            elif dist <= 2.5:
                parent[_find(i)] = _find(j)
            # 2.5-6.0 deg, different class: parallel jets — keep both.

    clusters = {}
    for i in range(len(raw)):
        clusters.setdefault(_find(i), []).append(i)

    cores = []
    for members in clusters.values():
        # accept the strongest member, then any member > 8 deg from every
        # accepted seed (guards against single-linkage chain bridges)
        members = sorted(members, key=lambda m: -raw[m]['kt'])
        accepted = []
        for m in members:
            cm = raw[m]
            far = True
            for a in accepted:
                ca = raw[a]
                dlon = (cm['lon'] - ca['lon']) * np.cos(np.deg2rad(0.5 * (cm['lat'] + ca['lat'])))
                if np.hypot(dlon, cm['lat'] - ca['lat']) <= 8.0:
                    far = False
                    break
            if far:
                accepted.append(m)
        for m in accepted:
            cm = raw[m]
            superposed = False
            if cm['cls'] in (JET_STJ, JET_PFJ) and t500_c is not None:
                box = max(int(round(3.0 / max(d_deg, 1e-6))), 3)
                y0, y1 = max(cm['y'] - box, 0), cm['y'] + box + 1
                x0, x1 = max(cm['x'] - box, 0), cm['x'] + box + 1
                t_box = t500_c[y0:y1, x0:x1]
                thermal_fusion = (np.nanmax(t_box) > STJ_T500_MAX_C and
                                  np.nanmin(t_box) <= -26.0)
                # Scale the strength bar like the detection gates: a truly
                # superposed jet in a subgeostrophic trough base observes
                # 15-20% below its balanced speed, so a raw-knots bar would
                # silently drop exactly the trough-amplification geometry
                # superposition events prefer.
                sup_bar = params['sup_core'] * (
                    float(gw_factor[cm['y'], cm['x']]) if gw_factor is not None else 1.0)
                superposed = thermal_fusion and cm['kt'] >= sup_bar
                if thermal_fusion and not superposed:
                    print(f"  ~ Superposition candidate at ({cm['lat']:.1f}, "
                          f"{cm['lon']:.1f}) NOT confirmed "
                          f"({cm['kt']:.0f} kt vs "
                          f"{sup_bar:.0f} kt eff. bar)")
            if superposed:
                print(f"  ⚡ SUPERPOSED STJ/PFJ jet confirmed: {cm['kt']:.0f} kt "
                      f"at ({cm['lat']:.1f}, {cm['lon']:.1f}) — shared-energy segment")
            cores.append({'lon': cm['lon'], 'lat': cm['lat'], 'kt': cm['kt'],
                          'cls': cm['cls'], 'superposed': superposed,
                          'seed': True})

        # Members the merge folded away are still real wind maxima. The merge
        # exists to stop duplicate AXES stacking along one jet — not to hide
        # the jet's other streaks. Any folded member far enough from every
        # seeded core keeps its STAR (seed=False, so it never re-traces an
        # axis): a long jet genuinely carries an upstream and a downstream
        # max, and showing one of them under-reports the pattern.
        for m in members:
            if m in accepted:
                continue
            cm = raw[m]
            if all(float(np.hypot(
                    (cm['lon'] - c['lon']) * np.cos(np.deg2rad(
                        0.5 * (cm['lat'] + c['lat']))),
                    cm['lat'] - c['lat'])) >= JET_STAR_MIN_SEP_DEG
                   for c in cores):
                print(f"  ★ Secondary {JET_CLASS_NAMES[cm['cls']]} max kept "
                      f"(star only, no duplicate axis): {cm['kt']:.0f} kt at "
                      f"({cm['lat']:.1f}, {cm['lon']:.1f})")
                cores.append({'lon': cm['lon'], 'lat': cm['lat'],
                              'kt': cm['kt'], 'cls': cm['cls'],
                              'superposed': False, 'seed': False})

    apply_jet_axis_budget(cores)

    seeds = sum(1 for c in cores if c.get('seed', True))
    stars = len(cores) - seeds
    merged = len(raw) - len(cores)
    if cores:
        print(f"• Merged {merged} duplicate core(s) on shared jets -> "
              f"seeding {seeds} streamline(s) through distinct jet cores"
              + (f" (+{stars} secondary max{'es' if stars > 1 else ''} "
                 f"starred without an axis)" if stars else "") + "...")
    else:
        print("  --> No significant jet cores found inside map extent.")
    return cores


def upper_air_height_levels(level):
    """The height-contour ladder (in dam) each chart level draws, or None
    for a level with no height contours. One body, two callers — the drawn
    chart and fb_meso_global's world view — same reason jet_core_analysis
    below is a seam: the ladder is part of what a FrostByte map IS, and a
    browser view of the same air must not contour it differently."""
    if level == 50000: return np.arange(480, 620, 6)                # noqa: E701
    elif level == 30000: return np.arange(800, 1040, 4)             # noqa: E701
    elif level == 20000: return np.arange(1080, 1300, 6)            # noqa: E701  STJ-level chart (Mideast adapter)
    elif level == 70000: return np.arange(210, 350, 4)              # noqa: E701
    elif level == 85000: return np.arange(90, 230, 4)               # noqa: E701
    elif level == 92500: return np.arange(30, 122, 3)               # noqa: E701
    return None


def jet_core_analysis(grid_x, grid_y, hgt, u, v, temp_500, level):
    """The jet block's COMPUTE half: everything generate_upper_air_map knows
    about the jets before it draws a single artist.

    Extracted as a seam so it has exactly two callers and one body: the
    300/200-hPa wind chart (which draws streaks and traces axes from these
    fields) and fb_meso_global (which ships the cores to the browser-side
    world view as geometry). The classification thresholds, vortex gates and
    gradient-wind scaling live HERE and nowhere else — a second copy in
    either caller is the drift the meso-web docstring forbids.

    `u`/`v` in m/s (the blend's units); `temp_500` in Kelvin or None.
    Returns a dict of every intermediate the chart consumes plus `cores`
    (select_jet_cores' output). With no 500-hPa temperature there is no
    classification: `cls_grid` is None, `cores` is empty, and the chart's
    legacy single-ladder branch takes over exactly as before.

    The prints are load-bearing narration: they are the engine log a person
    reads to answer "why is this chart empty", and both callers must narrate
    identically, so they live in the shared body."""
    jp = JET_CLASS_PARAMS.get(level, JET_CLASS_PARAMS[30000])
    wind_kts = compute_wind_speed(u, v)
    # Curvature smoothing sigmas are tuned for the 0.1-deg synoptic grid;
    # rescale so 0.05-deg sector/sub-domain grids smooth the same PHYSICAL
    # length instead of half of it.
    _d_deg = 0.5 * (abs(float(np.nanmean(np.diff(grid_y[:, 0])))) +
                    abs(float(np.nanmean(np.diff(grid_x[0, :])))))
    _sig = 0.1 / max(_d_deg, 1e-6)
    tc_zone, tc_centres = detect_closed_low_zone(grid_x, grid_y, hgt, u, v)
    cyc_curv = compute_cyclonic_curvature(u, v, grid_y, grid_x,
                                          smooth_sigma=1.0 * _sig,
                                          kappa_sigma=3.0 * _sig)
    vortex_cell = tc_zone | ((cyc_curv > 1.0 / TC_CURV_RADIUS_M) &
                             (wind_kts >= 45))
    for _clon, _clat in tc_centres:
        print(f"  🌀 {int(level/100)}-hPa closed low/TC @ ({_clat:.1f}, "
              f"{_clon:.1f}) — jet streaks & axes suppressed within 6°")
    # Sub/super-geostrophic gate scaling: trough bases run subgeostrophic
    # (fixed-kt gates under-detect there), ridge crests run supergeostrophic
    # (over-detect). Scales the DETECTION gates only; drawn isotach labels
    # stay raw observed knots.
    gw_factor = gradient_wind_speed_factor(hgt, grid_x, grid_y,
                                           cyc_curv, wind_kts)
    t500_c = cls_grid = None
    if temp_500 is not None:
        t500_c = temp_500 - 273.15
        cls_grid = classify_jet_airmass(t500_c, cyc_curv, grid_y, hgt, level,
                                        wind_kts=wind_kts)
    # The streak field: wind with the vortex ring and PREDOMINANTLY easterly
    # maxima masked out (mirrors the axis tracer's no-backwards-jets gate; a
    # summer Tropical Easterly Jet max would otherwise draw streaks with no
    # axis) — but meridional flow where u ~ 0 keeps its streaks (blocking
    # legs are real jets). Computed HERE rather than at the chart's streak
    # block so the world view's streak lines mask exactly what the chart's
    # do.
    streak_base = None
    if cls_grid is not None:
        _u_sign = gaussian_filter(u, sigma=1.0)
        _v_sign = gaussian_filter(v, sigma=1.0)
        _easterly = _u_sign <= -0.3 * np.hypot(_u_sign, _v_sign)
        streak_base = np.where(vortex_cell | _easterly, np.nan, wind_kts)

    out = {"jp": jp, "wind_kts": wind_kts, "tc_zone": tc_zone,
           "tc_centres": tc_centres, "cyc_curv": cyc_curv,
           "vortex_cell": vortex_cell, "gw_factor": gw_factor,
           "t500_c": t500_c, "cls_grid": cls_grid,
           # the grid spacing rides along: the chart clamps axis seeds a
           # cell inside the frame with it, and a recompute would be the
           # second body this seam exists to forbid
           "d_deg": _d_deg, "streak_base": streak_base,
           "sel": None, "mask_thr": None, "core_thr": None,
           "mask_eff": None, "core_eff": None,
           "u_smooth": None, "v_smooth": None, "cores": []}
    if cls_grid is None:
        return out

    print("\n" + "=" * 50)
    print(" ✈️  SWEATY DEBUGGING: JET AXIS ALGORITHM")
    print("=" * 50)

    u_smooth = gaussian_filter(u * _MS_TO_KT, sigma=1.0)
    v_smooth = gaussian_filter(v * _MS_TO_KT, sigma=1.0)

    # --- per-class thresholds, gradient-wind scaled ------------------------
    _sel = [cls_grid == JET_AJ, cls_grid == JET_PFJ, cls_grid == JET_STJ]
    mask_thr = np.select(_sel, [float(jp['mask'][JET_AJ]),
                                float(jp['mask'][JET_PFJ]),
                                float(jp['mask'][JET_STJ])])
    core_thr = np.select(_sel, [float(jp['core'][JET_AJ]),
                                float(jp['core'][JET_PFJ]),
                                float(jp['core'][JET_STJ])])
    # The gradient-wind factor is clamped at 1.0 wherever it sets a DETECTION
    # floor — the same call the trace floor makes, for the same reason. The
    # subgeostrophic half (trough relief, <1) is the half that earns its
    # keep: it finds trough-base streaks a flat gate misses. The
    # supergeostrophic half only ever RAISES the bar over ridges, and in a
    # weak regime that is the difference between "59 kt rejected against a
    # 92-kt effective floor" and a chart with a jet on it.
    _gw_gate = np.minimum(gw_factor, 1.0)
    mask_eff = mask_thr * _gw_gate
    core_eff = core_thr * _gw_gate

    jet_mask = wind_kts >= mask_eff
    _n_jet = int(jet_mask.sum())
    if _n_jet:
        for _cid in (JET_STJ, JET_PFJ, JET_AJ):
            _n = int((jet_mask & (cls_grid == _cid)).sum())
            print(f"  {JET_CLASS_NAMES[_cid]:>3}: {100.0 * _n / _n_jet:3.0f}% "
                  f"of jet-grade cells (floor {jp['mask'][_cid]} kt · "
                  f"jet-max core {jp['core'][_cid]} kt)")
    # Regime line: every "why is this chart empty?" starts here — the class
    # floors are absolute knots, so the peak tells you at a glance whether
    # the field can reach them at all.
    print(f"• Peak wind on the frame: {float(np.nanmax(wind_kts)):.0f} kt "
          f"(class core floors "
          f"{'/'.join(str(jp['core'][c]) for c in (JET_AJ, JET_PFJ, JET_STJ))}"
          f" kt for AJ/PFJ/STJ)")
    print(f"• Gradient-wind gate scaling: x{float(np.nanmin(gw_factor)):.2f} "
          f"(subgeostrophic trough relief) to "
          f"x{float(np.nanmax(gw_factor)):.2f} "
          f"(supergeostrophic ridge penalty)")

    print("• Scanning for jet maxes (per-class core floors, "
          "gradient-wind scaled, 2.5° neighborhood)...")
    cores = select_jet_cores(grid_x, grid_y, wind_kts, u_smooth, v_smooth,
                             cls_grid, core_eff, vortex_cell,
                             tc_centres, t500_c, level,
                             gw_factor=gw_factor, mask_thr_eff=mask_eff)
    out.update(sel=_sel, mask_thr=mask_thr, core_thr=core_thr,
               mask_eff=mask_eff, core_eff=core_eff,
               u_smooth=u_smooth, v_smooth=v_smooth, cores=cores)
    return out


def trace_jet_axes(ax, grid_x, grid_y, jca, extent):
    """The jet-axis TRACING — the same one body, two callers rule the rest
    of the jet block follows. The CHART calls this with its own axes and
    keeps every artist exactly as it always drew them: per-seed streamplot,
    per-vertex class coloring, clip_jet_axis trim, one black-cased arrow at
    the surviving downstream end. fb_meso_global calls it with a throwaway
    PlateCarree axes that is never rendered, and takes the RETURN instead:
    the traced trajectories as constant-class runs of [lon, lat] points,
    ready for the browser to stroke.

    `jca` is jet_core_analysis' dict; nothing is recomputed here that the
    seam already computed. Returns [] when there is nothing to trace."""
    from matplotlib.colors import BoundaryNorm, ListedColormap

    jp = jca["jp"]
    wind_kts = jca["wind_kts"]
    vortex_cell = jca["vortex_cell"]
    gw_factor = jca["gw_factor"]
    cls_grid = jca["cls_grid"]
    u_smooth = jca["u_smooth"]
    v_smooth = jca["v_smooth"]
    _sel = jca["sel"]
    mask_thr = jca["mask_thr"]
    d_deg = jca["d_deg"]
    if cls_grid is None or not jca["cores"]:
        return []

    # --- TC firewall + trace mask ---------------------------------
    # The ONLY thing NaN-ed out of the integration field is the vortex
    # firewall: streamplot integrates 'both' directions, so a legit
    # jet streamline that brushes a TC would otherwise get captured
    # and loop the closed circulation. That firewall is a real
    # topological hazard and has to be a hard hole in the field.
    #
    # The SPEED floor deliberately is NOT applied here — it is applied
    # to the drawn polyline afterwards by clip_jet_axis(). Putting it
    # in the field was the bug behind "the jet axis is cut off": a
    # streamline follows the wind, the wind is not parallel to its own
    # isotachs, so the trajectory crosses the membership isotach a few
    # degrees from the core and dies on the NaN there. Measured on the
    # 2026-07-29 CONUS chart, that cost 6 deg of drawn axis out of a
    # 50-deg jet, and it was NOT a resolution artifact — the native
    # 0.1-deg grid truncated at exactly the same place as cartopy's
    # 60x60 regrid. Trace on the flow, trim the line: same end points,
    # no severed middle.
    trace_floor = (mask_thr * np.minimum(gw_factor, 1.0) * 0.85)
    jet_grade = (wind_kts >= trace_floor) & (~vortex_cell)
    u_jet = np.where(~vortex_cell, u_smooth, np.nan)
    v_jet = np.where(~vortex_cell, v_smooth, np.nan)

    # --- color field from class sentinels --------------------------
    # classify_jet_airmass already applied the thermal boundaries
    # (-16/-34 C), the |lat| gates, the STJ height floor, and BOTH
    # curvature demotions (STJ = anticyclonic-only, AJ = cyclonic-
    # only; each demotes to PFJ). Sentinels per class keep the
    # streamline coloring crisp: AJ -40, PFJ -20, STJ 0, and a
    # confirmed STJ/PFJ superposition paints +20 near its core.
    jet_color_field = np.select(_sel, [-40.0, -20.0, 0.0])

    cores = jca["cores"]

    for c in cores:
        if c['superposed']:
            _dlon_s = (grid_x - c['lon']) * np.cos(np.deg2rad(grid_y))
            _dd_s = np.hypot(_dlon_s, grid_y - c['lat'])
            jet_color_field[(_dd_s <= 3.0) &
                            (wind_kts >= jp['mask'][JET_PFJ])] = 20.0

    # Cap the dynamic linewidth so the fixed 5-pt black halo always
    # survives (the ME 200-hPa STJ tops 200 kt -> lw 6.7 uncapped).
    lw_dynamic = np.minimum(wind_kts / 30.0, 4.5)

    cmap_jets = ListedColormap([JET_CLASS_COLORS[JET_AJ],
                                JET_CLASS_COLORS[JET_PFJ],
                                JET_CLASS_COLORS[JET_STJ],
                                JET_SUP_COLOR])
    bounds = [-80, -34, -16, 5, 40]
    norm_jets = BoundaryNorm(bounds, cmap_jets.N)

    # Integration mesh for the axis traces. On a GLOBAL frame this
    # is decimated, and only this -- the fill, the contours and the
    # clip mask below all keep the full grid.
    #
    # A jet axis is a large-scale curve: it is traced through a field
    # already smoothed to u_smooth/v_smooth, and its drawn line moves
    # by well under a linewidth when the integration step doubles.
    # What DOES double is the number of RK steps each trajectory
    # takes to cross a 360-degree domain, once per seeded core -- and
    # that, with the axis budget above, is the seventeen minutes a
    # measured world run spent here.
    #
    # Decimating the mesh (not the data) keeps every field's values
    # exactly as computed; the tracer simply reads them at every
    # other point. clip_jet_axis still trims against the FULL-
    # resolution jet_grade, so the ends of the line land where the
    # jet-grade flow really ends.
    _tr = 2 if (extent[1] - extent[0]) > 150 else 1
    if _tr > 1:
        print(f"  · Global frame: tracing jet axes on every "
              f"{_tr}nd grid point (the drawn line is unchanged; the "
              f"integration is {_tr * _tr}x cheaper).")
    x_1d = grid_x[0, ::_tr]
    y_1d = grid_y[::_tr, 0]
    u_jet = u_jet[::_tr, ::_tr]
    v_jet = v_jet[::_tr, ::_tr]
    jet_color_field = jet_color_field[::_tr, ::_tr]
    lw_dynamic = lw_dynamic[::_tr, ::_tr]

    # One streamplot call PER seed: every call gets a fresh density
    # occupancy grid, so parallel STJ/PFJ axes 3-6° apart BOTH render
    # (a single call would suppress the second line as too close).
    # The flip side: integration_direction='both' traces the WHOLE
    # jet from any seed, so two same-class maxes far apart along ONE
    # jet would stack duplicate axes. Draw strongest-first and skip a
    # seed within 2° of an already-traced SAME-class trajectory —
    # different classes are never suppressed (that's the split-flow
    # case the per-seed calls exist for). Its jet-max star stays.
    _traced = []            # (core, segs, color array) per seed
    drawn_paths = {cid: np.empty((0, 2)) for cid in
                   (JET_AJ, JET_PFJ, JET_STJ)}
    for c in sorted(cores, key=lambda k: -k['kt']):
        # seed=False members are secondary maxima on an already-traced
        # jet: they keep their star, they never re-trace an axis.
        if not c.get('seed', True):
            continue
        prev = drawn_paths[c['cls']]
        if prev.size:
            _dlon_p = (prev[:, 0] - c['lon']) * np.cos(np.deg2rad(c['lat']))
            if float(np.min(np.hypot(_dlon_p, prev[:, 1] - c['lat']))) < 2.0:
                print(f"  ↩ {JET_CLASS_NAMES[c['cls']]} {c['kt']:.0f} kt at "
                      f"({c['lat']:.1f}, {c['lon']:.1f}): same-class axis already "
                      f"traced through here — marker kept, duplicate line skipped")
                continue
        # Clamp the seed just inside the MAP FRAME: cartopy's
        # streamplot regrids the vector field to the axes extent, so
        # a seed in the 0.5° data fringe outside the frame raises
        # "Starting point outside of data boundaries" — which the
        # outer try/except would turn into a blank map. A fringe
        # core's axis still traces from the frame edge along the
        # whole jet (integration_direction='both').
        _sx = float(np.clip(c['lon'], extent[0] + d_deg,
                            extent[1] - d_deg))
        _sy = float(np.clip(c['lat'], extent[2] + d_deg,
                            extent[3] - d_deg))
        # The axis is coloured PER VERTEX, from the class of the cell
        # each step passes through -- not in one colour off the seed.
        #
        # The class is a property of a CELL. The trajectory is not: it
        # is integrated on the flow with only the vortex firewall
        # punched out of it (see the trace-mask note above), so nothing
        # keeps a streamline inside the class it was seeded in, and
        # nothing should -- a jet that runs out of subtropical air into
        # polar air is a real thing that happens, and stopping the line
        # at the boundary would sever an axis that is physically
        # continuous. What was wrong was PAINTING the whole line the
        # seed's colour: an STJ seed whose trajectory curved down into
        # a trough drew a fully subtropical-coloured axis through
        # polar-front air, and the chart asserted a class for ground
        # the line only passed over.
        #
        # jet_color_field carries one sentinel per class (AJ -40,
        # PFJ -20, STJ 0, a confirmed superposition +20) and
        # norm_jets/cmap_jets map those onto the same colours the
        # class rings and the core stars use, so the axis still reads
        # as one jet with its streaks -- it just changes colour where
        # the air it is in changes. Where a line runs one class end to
        # end, which is the common case, nothing about it changes.
        #
        # streamplot with an ARRAY colour emits one two-point segment
        # per vertex pair with the colour array aligned 1:1, which is
        # the same property clip_jet_axis relies on to trim per-vertex
        # (it was written for this case and has been taking the
        # solid-colour fallback ever since).
        #
        # streamplot INTERPOLATES the field along the trajectory, so a
        # segment straddling a class boundary carries an in-between
        # value; norm_jets quantises it back into a class bin, so the
        # drawn colour is always one of the four. The one way that
        # could invent a class is a boundary whose two sides sit either
        # side of a THIRD bin -- AJ (-40) directly against STJ (0)
        # would interpolate through the PFJ bin and paint a PFJ segment
        # on a boundary that has no PFJ air on it. The classifier's own
        # latitude gates make that geometry impossible (AJ needs
        # |lat| >= 50, STJ |lat| <= 40, so the two can never be
        # adjacent), but it is the assumption to check first if a
        # one-segment class ever shows up somewhere absurd.
        _axis_c = (JET_SUP_COLOR if c['superposed']
                   else JET_CLASS_COLORS[c['cls']])
        strm = ax.streamplot(x_1d, y_1d, u_jet, v_jet,
                             color=jet_color_field,
                             cmap=cmap_jets, norm=norm_jets,
                             linewidth=lw_dynamic, arrowsize=3.0,
                             start_points=[(_sx, _sy)], density=2.0,
                             integration_direction='both',
                             zorder=4.5, transform=ccrs.PlateCarree())
        # No casing on the axis. One stroke width has to serve a
        # line whose own width varies along its length (lw_dynamic
        # scales it with speed), so any casing reads thin at the core
        # and heavy on the flanks -- there is no width that is right
        # everywhere. The line carries itself: class-coloured, and
        # thicker than anything else on the chart.
        # Trim the traced line back to jet-grade flow (see
        # clip_jet_axis: the speed floor is a POST filter, never a
        # NaN in the integration field).
        clip_jet_axis(ax, strm, grid_x, grid_y, jet_grade)
        _segs = strm.lines.get_segments()
        # One arrow at the surviving downstream end. streamplot's own
        # mid-line arrows are unreliable here -- clip_jet_axis removes
        # any that sat on a trimmed tail, leaving axes with no
        # direction at all. See arrow_jet_axis_end.
        # The arrow takes the class of the ground it is STANDING on,
        # not the seed's: it marks the downstream end, which is the end
        # most likely to have left the class it started in, and an
        # STJ-coloured arrowhead on a PFJ-coloured tail would put the
        # contradiction at the one place the eye goes first.
        arrow_jet_axis_end(ax, _segs, x_1d, y_1d, u_jet, v_jet,
                           color=_class_color_at(_segs, grid_x, grid_y,
                                                 cls_grid, _axis_c)
                           if not c['superposed'] else _axis_c)
        if _segs:
            drawn_paths[c['cls']] = np.vstack([prev] + _segs)
            _arr = strm.lines.get_array()
            _traced.append((c, [np.asarray(sg, dtype=float)
                                for sg in _segs],
                            None if _arr is None
                            else np.asarray(_arr, dtype=float)))
    if cores:
        for patch in ax.patches:
            if type(patch) == matplotlib.patches.FancyArrowPatch:
                patch.set_path_effects([pe.Stroke(linewidth=2.0, foreground='black'), pe.Normal()])
                patch.set_zorder(4.6)


    # ---- the geometry, for the caller that draws in a browser ----------
    # Segments arrive one vertex pair at a time with the color array
    # aligned 1:1 (the same property clip_jet_axis relies on); stitching
    # consecutive same-class segments back into runs gives the viewer the
    # chart's per-vertex class coloring at polyline cost. The LAST run of
    # each seed carries the arrow, on the class of the ground it stands on
    # -- the chart's own rule for where the arrowhead's color comes from.
    out = []
    for c, segs, vals in _traced:
        seed_cls = ("SUP" if c["superposed"]
                    else JET_CLASS_NAMES.get(c["cls"], "PFJ"))
        runs, cur, cur_cls = [], [], None
        for k, seg in enumerate(segs):
            if vals is not None and k < len(vals) and np.isfinite(vals[k]):
                v = float(vals[k])
                name = ("AJ" if v < bounds[1] else
                        "PFJ" if v < bounds[2] else
                        "STJ" if v < bounds[3] else "SUP")
            else:
                name = seed_cls
            p0, p1 = seg[0], seg[-1]
            joined = (bool(cur) and name == cur_cls
                      and abs(cur[-1][0] - float(p0[0])) < 1e-9
                      and abs(cur[-1][1] - float(p0[1])) < 1e-9)
            if joined:
                cur.append([float(p1[0]), float(p1[1])])
            else:
                if len(cur) >= 2:
                    runs.append({"cls": cur_cls, "pts": cur})
                cur = [[float(p0[0]), float(p0[1])],
                       [float(p1[0]), float(p1[1])]]
                cur_cls = name
        if len(cur) >= 2:
            runs.append({"cls": cur_cls, "pts": cur})
        if runs:
            runs[-1]["arrow"] = True
            out.append({"cls": JET_CLASS_NAMES.get(c["cls"], ""),
                        "sup": bool(c["superposed"]), "runs": runs})
    return out


def _nan_gaussian(arr, sigma):
    """Gaussian smooth that ignores NaNs (renormalises by the valid weight) so
    edges/missing data don't bleed zeros into the field."""
    arr = np.asarray(arr, dtype='float64')
    mask = np.isfinite(arr)
    if sigma <= 0 or not mask.any():
        return arr
    filled = np.where(mask, arr, 0.0)
    sm = gaussian_filter(filled, sigma=sigma)
    norm = gaussian_filter(mask.astype('float64'), sigma=sigma)
    out = np.divide(sm, norm, out=np.full_like(sm, np.nan), where=norm > 1e-6)
    return out


def temperature_advection_khr(temp_k, u, v, lon2d, lat2d, smooth_sigma=1.5, mask_below=0.0):
    """Temperature advection in K/hr with the correct meteorological sign
    (advection = -V·∇T, so warm-air advection is POSITIVE). Uses MetPy for
    projection-aware gradients and unit handling; lightly smooths the inputs so
    the field renders as a smooth continuous wash. By default nothing is masked,
    so 0 advection shows as the pale colorbar center and the whole map is shaded;
    set mask_below > 0 to hide the weak near-zero band instead. Falls back
    to a sign-correct finite-difference estimate if MetPy is unavailable."""
    T = _nan_gaussian(temp_k, smooth_sigma)
    U = _nan_gaussian(u, smooth_sigma)
    V = _nan_gaussian(v, smooth_sigma)
    try:
        dx, dy = mpcalc.lat_lon_grid_deltas(lon2d, lat2d)
        adv = mpcalc.advection(T * units.kelvin, U * units('m/s'), V * units('m/s'), dx=dx, dy=dy)
        data = np.asarray(adv.to('kelvin/hour').magnitude, dtype='float64')
    except Exception as e:
        logging.warning(f"MetPy advection unavailable ({e}); using sign-corrected fallback.")
        data = -compute_advection(T, U, V, lat2d, lon2d) * 3600.0
    if mask_below and mask_below > 0:
        data = np.where(np.isfinite(data) & (np.abs(data) < mask_below), np.nan, data)
    return data


def _mixing_ratio_gkg(temp_k, rh_pct, p_pa):
    """Water-vapor mixing ratio (g/kg) from temperature, RH and pressure, via the
    Bolton saturation-vapor-pressure formula. Used as a MetPy-free fallback."""
    Tc = temp_k - 273.15
    es = 6.112 * np.exp(17.67 * Tc / (Tc + 243.5))      # hPa
    e = np.clip(rh_pct, 0.0, 100.0) / 100.0 * es         # hPa
    p_hpa = p_pa / 100.0
    w = 0.622 * e / np.maximum(p_hpa - e, 1e-6)          # kg/kg
    return w * 1000.0                                    # g/kg


def moisture_advection_gkghr(temp_k, rh_pct, u, v, lon2d, lat2d, p_pa,
                             smooth_sigma=1.5, mask_below=0.0):
    """True moisture advection in g/kg per hour: advection of the water-vapor
    MIXING RATIO (not RH), with the correct sign (-V·∇q, so moistening is
    POSITIVE). Mixing ratio is derived from RH+T+pressure with MetPy; the field
    is lightly smoothed and rendered as a smooth continuous wash. By default
    nothing is masked, so 0 advection shows as the pale colorbar center; set
    mask_below > 0 to hide the weak near-zero band instead. Falls back to a
    MetPy-free mixing-ratio + sign-correct finite-difference estimate."""
    T = _nan_gaussian(temp_k, smooth_sigma)
    R = _nan_gaussian(rh_pct, smooth_sigma)
    U = _nan_gaussian(u, smooth_sigma)
    V = _nan_gaussian(v, smooth_sigma)
    try:
        q = mpcalc.mixing_ratio_from_relative_humidity(
            pressure=p_pa * units.pascal, temperature=T * units.kelvin,
            relative_humidity=R * units.percent).to('g/kg')
        dx, dy = mpcalc.lat_lon_grid_deltas(lon2d, lat2d)
        adv = mpcalc.advection(q, U * units('m/s'), V * units('m/s'), dx=dx, dy=dy)
        data = np.asarray(adv.to('g/kg/hour').magnitude, dtype='float64')
    except Exception as e:
        logging.warning(f"MetPy moisture advection unavailable ({e}); using fallback.")
        q = _mixing_ratio_gkg(T, R, p_pa)
        data = -compute_advection(q, U, V, lat2d, lon2d) * 3600.0   # g/kg/hr, sign-correct
    if mask_below and mask_below > 0:
        data = np.where(np.isfinite(data) & (np.abs(data) < mask_below), np.nan, data)
    return data

def compute_dewpoint(T, rh):
    T_C = T - 273.15
    rh = np.clip(rh, 1e-10, 100)
    ln_rh = np.log(rh / 100.0)
    a, b = 17.67, 243.5
    gamma = (a * T_C) / (b + T_C)
    return (b * (ln_rh + gamma)) / (a - ln_rh - gamma)

def compute_theta_e(T, rh, level_pa):
    """Equivalent potential temperature (K) at a pressure level.

    Bolton (1980) end to end, through the same helpers the skew-T stack
    already trusts: dewpoint by inverting Bolton's SVP, T_lcl by eq 15,
    theta-e by eq 39. T in K, rh in %, level_pa in Pa."""
    T = np.asarray(T, dtype='float64')
    p = float(level_pa)
    Td = _dewpoint_K(T, rh)
    r = _mix_ratio(p, _svp_pa(Td))
    return _theta_e_K(T, p, r, _tlcl_K(T, Td))

def rh_from_temp_dewpoint(temp_f, dp_f):
    """2 m relative humidity (%) from temperature and dewpoint, both in °F.

    Magnus form (a=17.67, b=243.5) — the exact inverse of compute_dewpoint():
    RH = 100·es(Td)/es(T) = 100·exp(γ(Td) − γ(T)) with γ(x)=a·x/(b+x). Feed it
    the same 2 m T/Td the surface (MSLP) charts already blend, so surface RH is
    consistent with the dedicated 2 m dewpoint chart. Clipped to
    [0, 100] since interpolation can nudge Td a hair above T."""
    a, b = 17.67, 243.5
    t_c = (np.asarray(temp_f, dtype='float64') - 32.0) / 1.8
    td_c = (np.asarray(dp_f, dtype='float64') - 32.0) / 1.8
    gamma_t = (a * t_c) / (b + t_c)
    gamma_d = (a * td_c) / (b + td_c)
    rh = 100.0 * np.exp(gamma_d - gamma_t)
    return np.clip(rh, 0.0, 100.0)

def compute_divergence(u, v, lat, lon):
    lat_rad = np.deg2rad(lat)
    dlon, dlat = get_dlon_dlat(lat, lon)
    dx = EARTH_RADIUS * np.cos(lat_rad) * np.deg2rad(dlon)
    dy = EARTH_RADIUS * np.deg2rad(dlat) * _lat_row_sign(lat)
    u_x = np.full_like(u, np.nan)
    v_y = np.full_like(v, np.nan)
    
    if dx.ndim == 2: u_x[:, 1:-1] = (u[:, 2:] - u[:, :-2]) / (2 * dx[:, 1:-1])
    else: u_x[:, 1:-1] = (u[:, 2:] - u[:, :-2]) / (2 * dx[:, None])
    v_y[1:-1, :] = (v[2:, :] - v[:-2, :]) / (2 * dy)
    
    return (u_x + v_y) * 1e5

def frontogenesis_700hPa(T, u, v, lat, lon, level_pa=70000, smooth_sigma=1.0):
    """2D Petterssen kinematic frontogenesis on a constant-pressure surface,
    F = d|grad(theta)|/dt from the horizontal wind's deformation + convergence
    acting on the potential-temperature gradient. Positive = frontogenesis.
    Returned in K/100km/3hr (AWIPS/SPC convention).

    Improvements over the original:
      * Meridional derivative sign follows the grid's actual latitude ordering
        (via _lat_row_sign), so south->north display meshes and north->south
        raw model grids both produce correct fields.
      * Computed on potential temperature theta rather than raw T (the NWS/SPC
        convention). At constant pressure this scales |grad T| by (1000/p)^kappa.
      * Inputs are lightly NaN-aware smoothed before differencing: F is built
        from PRODUCTS of first derivatives, which double the grid-scale noise
        wavenumber and turn raw model fields into speckle.
    `T` may be Kelvin or Celsius (auto-detected)."""
    try:
        T = np.asarray(T, dtype='float64')
        T_k = T + 273.15 if np.nanmax(T) < 150.0 else T          # accept C or K
        theta = T_k * (100000.0 / float(level_pa)) ** 0.2854      # Poisson eqn

        TH = _nan_gaussian(theta, smooth_sigma)
        U = _nan_gaussian(u, smooth_sigma)
        V = _nan_gaussian(v, smooth_sigma)

        lat_rad = np.deg2rad(lat)
        dlon, dlat = get_dlon_dlat(lat, lon)
        dx = EARTH_RADIUS * np.cos(lat_rad) * np.deg2rad(dlon)
        dy = EARTH_RADIUS * np.deg2rad(dlat) * _lat_row_sign(lat)

        dT_dx, dT_dy = np.full_like(TH, np.nan), np.full_like(TH, np.nan)
        du_dx, du_dy = np.full_like(U, np.nan), np.full_like(U, np.nan)
        dv_dx, dv_dy = np.full_like(V, np.nan), np.full_like(V, np.nan)

        if dx.ndim == 2:
            dT_dx[:, 1:-1] = (TH[:, 2:] - TH[:, :-2]) / (2 * dx[:, 1:-1])
            du_dx[:, 1:-1] = (U[:, 2:] - U[:, :-2]) / (2 * dx[:, 1:-1])
            dv_dx[:, 1:-1] = (V[:, 2:] - V[:, :-2]) / (2 * dx[:, 1:-1])
        else:
            dT_dx[:, 1:-1] = (TH[:, 2:] - TH[:, :-2]) / (2 * dx[:, None])
            du_dx[:, 1:-1] = (U[:, 2:] - U[:, :-2]) / (2 * dx[:, None])
            dv_dx[:, 1:-1] = (V[:, 2:] - V[:, :-2]) / (2 * dx[:, None])

        dT_dy[1:-1, :] = (TH[2:, :] - TH[:-2, :]) / (2 * dy)
        du_dy[1:-1, :] = (U[2:, :] - U[:-2, :]) / (2 * dy)
        dv_dy[1:-1, :] = (V[2:, :] - V[:-2, :]) / (2 * dy)

        mag_grad_T = np.sqrt(dT_dx**2 + dT_dy**2)
        mag_grad_T_safe = np.where(mag_grad_T < 1e-10, 1e-10, mag_grad_T)

        F = (1 / mag_grad_T_safe) * (- (dT_dx**2) * du_dx - dT_dx * dT_dy * (dv_dx + du_dy) - (dT_dy**2) * dv_dy)
        return F * 1e5 * 10800
    except Exception as e:
        logging.error(f"Error computing frontogenesis: {e}")
        return None

# front stuff
def fetch_and_plot_wpc_fronts(ax, extent):
    """
    Fetches WPC Fronts via ArcGIS API and plots them on the given axes.
    Scans multiple layers (1-6) to ensure both Fronts and Troughs are caught,
    then combines them before plotting.
    """
    if ANALYSIS_DT is not None:
        logging.info("WPC fronts skipped: the drawn-front feed is "
                     "current-issuance only, no archive at past hours.")
        return 0
    if FORECAST_HOUR > 0:
        # Same reason in the other direction: the feed is valid NOW, so
        # stamping it on an F096 frame draws today's fronts over next
        # week's model field.
        logging.info(f"WPC fronts skipped at F{FORECAST_HOUR:03d}: the drawn "
                     f"fronts are valid at analysis time, not this frame.")
        return
    logging.info("Fetching WPC Fronts (ArcGIS Source)...")
    print("\n--- FETCHING FRONTS (ARCGIS API) ---")
    
    base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
    
    # We scan layers 1 through 6 to catch Highs, Lows, Fronts, and Troughs.
    layers_to_scan = [1, 2, 3, 4, 5, 6] 
    all_gdfs = []
    
    for layer_id in layers_to_scan:
        try:
            print(f"• Scanning Layer {layer_id}...", end=" ", flush=True)
            query_url = f"{base_url}/{layer_id}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
            
            r = requests.get(query_url, timeout=5)
            if r.status_code != 200:
                print(f"HTTP {r.status_code}. ❌")
                continue
                
            data = r.json()
            if 'features' in data and data['features']:
                gdf_layer = gpd.GeoDataFrame.from_features(data['features'])
                if not gdf_layer.empty:
                    if gdf_layer.crs is None: 
                        gdf_layer.set_crs("EPSG:4326", allow_override=True)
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
        print("• ⚠️ Converting Web Mercator to Lat/Lon...", end=" ", flush=True)
        try:
            full_gdf.crs = "EPSG:3857"
            full_gdf = full_gdf.to_crs("EPSG:4326")
            print("Done. ✅")
        except: pass

    try:
        xmin, xmax, ymin, ymax = extent
        bbox_poly = Polygon([(xmin-10, ymin-10), (xmin-10, ymax+10), (xmax+10, ymax+10), (xmax+10, ymin-10)])
        
        gdf_clipped = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
        
        if gdf_clipped.empty:
            print(f"• No fronts found inside map area.")
            return
        
        count = 0

        # Black outline for the front SYMBOLS (cold triangles, warm scallops,
        # occluded/stationary pips) AND the base line. We draw the EXACT same
        # front (identical size/spacing -> identical pip positions) in black a
        # few times, each nudged a hair in screen space, then the colored front
        # on top. The nudge is applied in the axes transform, not by changing
        # metpy's size/spacing, so the black copies sit on the same pips as the
        # colored ones and read as an even rim — no drift. StationaryFront uses
        # a `colors` pair rather than `color`, so it carries its own black kwarg.
        import math
        from matplotlib.transforms import offset_copy
        HALO_R = 1.4  # outline radius in points
        HALO_RING = [(math.cos(a) * HALO_R, math.sin(a) * HALO_R)
                     for a in [i * math.pi / 4.0 for i in range(8)]]
        geo_disp = ccrs.PlateCarree()._as_mpl_transform(ax)

        def get_style(feature_type):
            ft = str(feature_type).upper()

            def front(FrontClass, line_color, black_kw, size=6.0, spacing=1.0, lw=2.5):
                return {'kind': 'front', 'FrontClass': FrontClass, 'line_color': line_color,
                        'black_kw': black_kw, 'size': size, 'spacing': spacing, 'lw': lw, 'zorder': 15}

            def dashed(color, lw=2.0, ls='--', dashes=(5, 5)):
                return {'kind': 'dashed', 'plot_kw': {
                    'color': color, 'lw': lw, 'linestyle': ls, 'dashes': dashes, 'zorder': 15,
                    'path_effects': [pe.Stroke(linewidth=lw + 2.0, foreground='black'), pe.Normal()]}}

            if 'COLD' in ft: return front(ColdFront, 'blue', {'color': 'black'})
            elif 'WARM' in ft: return front(WarmFront, 'red', {'color': 'black'})
            elif 'STAT' in ft: return front(StationaryFront, 'red', {'colors': ('black', 'black')})
            elif 'OCCL' in ft: return front(OccludedFront, 'purple', {'color': 'black'})
            elif 'TROF' in ft or 'TROUGH' in ft: return dashed('#FF8C00')
            elif 'DRY' in ft: return dashed('brown', ls='-')
            return None

        def draw_front(x, y, s):
            """Colored front with a black outline on both its line and symbols."""
            FrontClass, size, spacing = s['FrontClass'], s['size'], s['spacing']
            lw, z = s['lw'], s['zorder']
            # Black symbol/line halo: same geometry, nudged in screen space.
            for dx, dy in HALO_RING:
                tr = offset_copy(geo_disp, fig=ax.figure, x=dx, y=dy, units='points')
                ax.plot(x, y, transform=tr, color='black', lw=lw,
                        path_effects=[FrontClass(size=size, spacing=spacing, **s['black_kw'])],
                        zorder=z - 0.1)
            # Colored front on top, with a crisp black casing on the base line.
            ax.plot(x, y, transform=ccrs.PlateCarree(), color=s['line_color'], lw=lw,
                    path_effects=[pe.Stroke(linewidth=lw + 2.5, foreground='black'),
                                  FrontClass(size=size, spacing=spacing)],
                    zorder=z)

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
                    if style['kind'] == 'dashed':
                        ax.plot(x, y, transform=ccrs.PlateCarree(), **style['plot_kw'])
                    else:
                        draw_front(x, y, style)
                    count += 1

        print(f"✅ Plotted {count} frontal features.\n")
        if count:
            fb_banner.note_source('WPC SFC ANALYSIS')

    except Exception as e:
        print(f"❌ Error plotting fronts: {e}")

def _add_black_outline_to_icon(img_arr, thickness=3):
    """Return a straight-alpha RGBA copy of an icon (e.g. the H/L stamp PNG)
    with a solid black outline halo added around its opaque pixels, so the
    glyph reads cleanly against a busy background. The halo is built by
    grey-dilating the alpha channel and compositing the original glyph on top."""
    arr = np.array(img_arr, dtype=np.float32)
    if arr.max() > 1.0:
        arr = arr / 255.0
    if arr.ndim == 2:                                   # grayscale -> RGBA
        arr = np.dstack([arr, arr, arr, np.ones_like(arr)])
    if arr.shape[2] == 3:                               # RGB -> add opaque alpha
        arr = np.dstack([arr, np.ones(arr.shape[:2], np.float32)])

    pad = thickness + 2
    arr = np.pad(arr, ((pad, pad), (pad, pad), (0, 0)), mode='constant')

    ga = arr[..., 3]                                    # glyph alpha
    k = 2 * thickness + 1
    ha = ndimage.grey_dilation(ga, size=(k, k))         # halo alpha (dilated)

    res_a = ga + ha * (1.0 - ga)                        # glyph over black halo
    safe = np.where(res_a > 1e-6, res_a, 1.0)
    res_rgb = arr[..., 0:3] * ga[..., None] / safe[..., None]  # black (0) where glyph absent

    out = np.zeros_like(arr)
    out[..., 0:3] = np.clip(res_rgb, 0.0, 1.0)
    out[..., 3] = np.clip(res_a, 0.0, 1.0)
    return out


# Pressure-centre stamps. The implementation lives in fb_pressure_centers so
# the standalone state maps -- which share no code with this engine -- draw the
# same H/L from the same rules. See that module for why the thresholds scale to
# the domain span (a state is a few degrees across; 5 deg is bigger than
# Georgia) and for the two traps in deriving centres from a grid.
#
# The one thing wired in HERE is the anchor registry: stamps register like the
# jet-max stars do, so city labels dodge them.
def mark_pressure_centers(ax, grid_x, grid_y, mslp_hpa, extent=None, **kw):
    """Stamp H/L at the highs and lows of a pressure field. Returns the count."""
    if extent is None:
        extent = EXTENT
    return _fb_hl.mark_pressure_centers(
        ax, grid_x, grid_y, mslp_hpa, extent=extent,
        on_place=lambda pts: register_label_anchors(pts), **kw)


# Gridded temperature stamps. Implementation in fb_temp_stamps, for the same
# reason the H/L stamps live outside this file -- the state maps draw the same
# numbers from the same rules and share no code with this engine.
#
# The wiring done HERE is the anchor registry, and it runs the OPPOSITE way to
# the pressure centres: a centre REGISTERS itself so city names dodge it, a
# temperature stamp READS the registry and drops itself where a city dot or a
# jet star already is. One H is worth moving a label for; one number out of
# seventy is not, and the lattice reads fine with a hole in it. (The registry
# carries MARKERS; the module measures the rendered text itself.)
#
# Call this LAST, after the cities, the contour labels and the centres -- both
# of its collision tests read what is already on the chart.
def stamp_temperatures(ax, grid_x, grid_y, values, extent=None, **kw):
    """Print a temperature field's values on a lattice. Returns the count."""
    if extent is None:
        extent = EXTENT
    return _fb_ts.stamp_temperatures(ax, grid_x, grid_y, values, extent=extent,
                                     avoid=list(_LABEL_ANCHORS), **kw)


def stamp_metar_temperatures(ax, extent=None, obs=None, **kw):
    """Stamp the MEASURED 2 m temperature at every METAR station on the map.
    Returns the count.

    Worldwide by construction, because fetch_metar_obs is: AWC's decoded cache
    is the whole global network in one file, so this is the same layer over
    Europe, the Mideast and the Pacific rim as it is over CONUS -- it simply
    thins out where the network does, which is itself worth seeing.

    Pass `obs` -- the list ingest_surface_obs just QC'd -- wherever the chart
    has one. Fetching is the FALLBACK, for a product with no assimilation pass;
    it is not the normal path, because the AWC cache is ~10 MB and pulling it
    twice for one chart is pure waste. Either way the obs are the ones the
    blend assimilated, so a sensor whose temperature QC nulled is not -- these
    numbers and the fill under them come from the same data, and a station
    contradicting the analysis it was folded into would be a bug on the chart
    rather than a disagreement worth reading.

    Ordering is freshest first, so where two stations are too close for both to
    get a slot, the more recent report keeps it."""
    if extent is None:
        extent = EXTENT
    if obs is None:
        obs = fetch_metar_obs(extent)
    pts = sorted((o for o in (obs or []) if o.get('atmp_f') is not None),
                 key=lambda o: o.get('age_h') or 0.0)
    return _fb_ts.stamp_point_temperatures(
        ax, [(o['lon'], o['lat'], o['atmp_f']) for o in pts],
        extent=extent, avoid=list(_LABEL_ANCHORS), **kw)


def fetch_and_plot_wpc_pressure_centers(ax, extent, pressure_data=None):
    """
    Fetches NWS High/Low Pressure Centers via ArcGIS API and plots them.
    Uses background pressure grid to assign exact values if available.
    """
    import geopandas as gpd
    from matplotlib.offsetbox import AnnotationBbox, TextArea, OffsetImage, VPacker
    import matplotlib.patheffects as pe
    from shapely.geometry import Polygon
    from scipy.spatial import cKDTree
    import re

    if ANALYSIS_DT is not None:
        logging.info("WPC pressure centers skipped: the drawn H/L feed is "
                     "current-issuance only, no archive at past hours.")
        return 0
    if FORECAST_HOUR > 0:
        # The H/L are analysis-time centers; the model's own forecast lows
        # are already in the isobars on a forecast frame, and these would
        # sit wherever the systems WERE.
        logging.info(f"WPC pressure centers skipped at F{FORECAST_HOUR:03d}: "
                     f"the drawn H/L are valid at analysis time.")
        return 0
    logging.info("Fetching WPC Pressure Centers (ArcGIS Source)...")
    print("\n--- FETCHING PRESSURE CENTERS (WPC) ---")
    
    ICON_PATHS = {
        'H': _os.path.join(fb_paths.BASE_DIR, 'icons', 'high.png'),
        'L': _os.path.join(fb_paths.BASE_DIR, 'icons', 'low.png')
    }
    
    # --- AI BRAIN RESIZING ADJUSTMENTS ---
    ICON_ZOOM = 0.065  # Dropped from 0.15 (much better proportion for CONUS)

    base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
    layers_to_scan = [0, 1, 2, 3] 
    all_gdfs = []
    
    for layer_id in layers_to_scan:
        try:
            print(f"• Scanning Layer {layer_id}...", end=" ", flush=True)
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
                        print(f"Found {len(points)} items. ✅")
                    else:
                        print("No points. ⚪")
                else:
                    print("Empty. ⚪")
            else:
                print(f"HTTP {r.status_code}. ❌")
        except Exception:
            print("Timeout/Error. ⚠️")
            continue

    if not all_gdfs:
        print("❌ No pressure centers found.")
        return 0

    full_gdf = pd.concat(all_gdfs, ignore_index=True)
    
    xmin_d, ymin_d, xmax_d, ymax_d = full_gdf.total_bounds
    if abs(xmin_d) > 180 or abs(xmax_d) > 180:
        try:
            full_gdf.crs = "EPSG:3857"
            full_gdf = full_gdf.to_crs("EPSG:4326")
        except: pass

    xmin, xmax, ymin, ymax = extent
    buffer_deg = 15.0 
    bbox_poly = Polygon([(xmin-buffer_deg, ymin-buffer_deg), (xmin-buffer_deg, ymax+buffer_deg), 
                         (xmax+buffer_deg, ymax+buffer_deg), (xmax+buffer_deg, ymin-buffer_deg)])
    full_gdf = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
    
    if full_gdf.empty:
        print("• No systems inside map boundary.")
        return 0

    pressure_tree = None
    p_vals = None
    if pressure_data:
        try:
            p_lat, p_lon, p_grid = pressure_data
            if p_lat is not None and p_grid is not None:
                pts = np.column_stack((p_lon.ravel(), p_lat.ravel()))
                p_vals = p_grid.ravel()
                pressure_tree = cKDTree(pts)
        except Exception as e:
            logging.warning(f"Failed to build pressure lookup tree: {e}")

    count = 0
    print(f"• Plotting systems...", end=" ")
    
    for _, row in full_gdf.iterrows():
        try:
            row_text = str(row.to_dict()).upper()
            sys_type = None
            color = 'black'
            
            if "HIGH" in row_text or "'TYPE': 'H'" in row_text:
                sys_type, color = 'H', 'blue'
            elif "LOW" in row_text or "'TYPE': 'L'" in row_text:
                sys_type, color = 'L', 'red'
            
            if not sys_type: continue

            geom = row.geometry
            if geom.geom_type == 'MultiPoint': geom = geom.centroid
            lon_sys, lat_sys = geom.x, geom.y

            plot_lon = max(xmin, min(lon_sys, xmax))
            plot_lat = max(ymin, min(lat_sys, ymax))
            
            pressure_val = "U"
            
            if pressure_tree:
                dist, idx = pressure_tree.query([lon_sys, lat_sys])
                if dist < 1.5:
                    pressure_val = int(round(p_vals[idx]))
            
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

            label_text = f"{pressure_val} hPa" if pressure_val != "U" else "U"
            
            # --- AI BRAIN TEXT ADJUSTMENTS ---
            # Font size dropped to 8, outline thinned to 2.0 to prevent blobbing
            text_area = TextArea(label_text, textprops=dict(
                color='black', fontsize=8, fontweight='bold',
                path_effects=[pe.withStroke(linewidth=2.0, foreground='white')]
            ))
            
            icon_path = ICON_PATHS.get(sys_type)
            final_artist = None
            
            if icon_path and os.path.exists(icon_path):
                try:
                    img_arr = plt.imread(icon_path)
                    try:
                        img_arr = _add_black_outline_to_icon(img_arr, thickness=3)
                    except Exception:
                        pass
                    image_box = OffsetImage(img_arr, zoom=ICON_ZOOM)
                    # Separator reduced from 2 to 1 so the text sits tighter to the icon
                    packed_box = VPacker(children=[image_box, text_area], align="center", pad=0, sep=1)
                    final_artist = AnnotationBbox(packed_box, (plot_lon, plot_lat), 
                                                  frameon=False, pad=0.0, zorder=16)
                except Exception: pass
            
            if final_artist is None:
                ha, va = 'center', 'center'
                if lon_sys <= xmin: ha = 'left'
                elif lon_sys >= xmax: ha = 'right'
                if lat_sys <= ymin: va = 'bottom'
                elif lat_sys >= ymax: va = 'top'

                # Font size dropped to 9 for the fallback text; black glyph
                # outline + black box edge so the stamp is outlined in black.
                ax.text(plot_lon, plot_lat, f'{sys_type}\n{label_text}', 
                        color=color, fontsize=9, fontweight='bold',
                        ha=ha, va=va, transform=ccrs.PlateCarree(),
                        path_effects=[pe.withStroke(linewidth=2.5, foreground='black')],
                        bbox=dict(facecolor='white', alpha=0.7, edgecolor='black', pad=1), 
                        zorder=16, clip_on=False)
            else:
                ax.add_artist(final_artist)

            count += 1

        except Exception: continue
            
    print(f"Done. Plotted {count} Pressure Centers. ✅\n")
    if count:
        # Same NOAA vector service as the fronts (natl_fcst_wx_chart), so it is
        # the same WPC surface analysis on the chip — one entry, not two.
        fb_banner.note_source('WPC SFC ANALYSIS')
    # The COUNT, so a caller can fall back to mark_pressure_centers when this
    # drew nothing -- which is every OCONUS region (WPC is a national product),
    # every forecast hour and every archived hour (the returns above).
    return count


# ====================================================================
# NDBC MARINE OBSERVATIONS (assimilated into the surface chart's grids)
# ====================================================================
# The surface analysis blends RAP/HRRR/RTMA grids; offshore that blend is
# nearly pure model (RTMA's obs weight thins fast off the coast), so the
# chart never actually saw a measured value over water. Rather than
# cluttering the map with station plots, the obs are folded INTO the
# blended fields: NDBC's latest_obs.txt (every moored buoy + C-MAN
# coastal station in one keyless fetch) is QC'd against the blend, then a
# Cressman-style correction pass nudges the 2 m temp / dewpoint / MSLP
# grids toward each ob over water, so the drawn isobars and isotherms (and
# the dewpoint chart's own Td contours) carry the buoys without a single extra
# glyph. The classic station plots are still available behind --buoy-plots.
_BUOY_OBS = True          # ingest buoy obs at all — --no-buoys clears this
_BUOY_PLOTS = False       # ALSO draw station plots — --buoy-plots sets this
_METAR_PLOTS = False      # draw full WMO station models for the METARs that
                          # are already fetched and assimilated — --metar-plots
                          # sets this (see draw_metar_obs). Worldwide: the AWC
                          # cache behind fetch_metar_obs is the global network.
_BUOY_URL = 'https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt'
_MS_TO_KT = 1.94384


def fetch_buoy_obs(extent, max_age_h=2.0):
    """Latest NDBC buoy / C-MAN obs inside `extent` in plot-ready units.

    latest_obs.txt is one whitespace row per station ('MM' = missing;
    WSPD m/s, ATMP/WTMP/DEWP degC, PRES hPa and already sea-level), so a
    single fetch covers every platform. Stations older than `max_age_h`,
    outside the (slightly inset) extent, or with no atmospheric sensor at
    all (pure tide/wave gauges) are dropped. latest_obs.txt is current-only,
    so under --past the archive hour is served from each station's NDBC
    realtime2 file via fetch_buoy_obs_past (same dict shape)."""
    if ANALYSIS_DT is not None:
        return fetch_buoy_obs_past(extent, ANALYSIS_DT)
    logging.info("Fetching NDBC buoy / C-MAN latest obs...")
    try:
        r = requests.get(_BUOY_URL, timeout=15)
        r.raise_for_status()
    except Exception as e:
        logging.warning(f"NDBC latest_obs fetch failed ({e}); surface chart "
                        f"renders without buoy obs.")
        return []

    def num(tok, lo, hi):
        try:
            v = float(tok)
        except ValueError:
            return None                      # 'MM'
        return v if lo <= v <= hi else None

    xmin, xmax, ymin, ymax = extent
    # Inset the box a hair so an edge station's text doesn't ride the frame.
    pad_x, pad_y = 0.02 * (xmax - xmin), 0.02 * (ymax - ymin)
    now = datetime.now(timezone.utc)
    obs = []
    for line in r.text.splitlines():
        t = line.split()
        if not t or t[0].startswith('#') or len(t) < 20:
            continue
        try:
            lat, lon = float(t[1]), float(t[2])
            ob_dt = datetime(int(t[3]), int(t[4]), int(t[5]),
                             int(t[6]), int(t[7]), tzinfo=timezone.utc)
        except ValueError:
            continue
        if not (xmin + pad_x <= lon <= xmax - pad_x
                and ymin + pad_y <= lat <= ymax - pad_y):
            continue
        age_h = (now - ob_dt).total_seconds() / 3600.0
        if not (-0.5 <= age_h <= max_age_h):
            continue
        wdir = num(t[8], 0, 360)
        wspd = num(t[9], 0, 105)             # m/s
        pres = num(t[15], 870, 1090)         # hPa, sea level
        atmp = num(t[17], -60, 60)           # degC
        wtmp = num(t[18], -5, 45)
        dewp = num(t[19], -60, 40)
        wind_ok = wdir is not None and wspd is not None
        if not wind_ok and pres is None and atmp is None and dewp is None:
            continue                          # water-level/wave gauge only
        obs.append({
            'id': t[0], 'lat': lat, 'lon': lon, 'age_h': age_h,
            'wdir': wdir if wind_ok else None,
            'wspd_kt': wspd * _MS_TO_KT if wind_ok else None,
            'pres': pres,
            'atmp_f': atmp * 1.8 + 32.0 if atmp is not None else None,
            'dewp_f': dewp * 1.8 + 32.0 if dewp is not None else None,
            'wtmp_f': wtmp * 1.8 + 32.0 if wtmp is not None else None,
        })
    logging.info(f"NDBC latest_obs: {len(obs)} fresh marine stations in extent.")
    if obs:
        fb_banner.note_source('NDBC BUOY')
    return obs


# --- Archived-hour buoy source (NDBC realtime2 per-station files) ---------
# latest_obs.txt is current-only, so --past frames pull historical marine obs
# from each station's realtime2 file — 45 days of obs at ~10-min cadence, so
# ONE fetch per station covers the whole --past window AND every animation
# frame (cached for the run). The station roster + coords come from
# latest_obs.txt (platform positions are static, so the current roster is
# fine for archived hours). Returned in the exact shape fetch_buoy_obs
# produces so the shared QC / Cressman code assimilates them identically.
_NDBC_REALTIME2 = 'https://www.ndbc.noaa.gov/data/realtime2/{sid}.txt'
_NDBC_ROSTER_CACHE = {}   # extent -> [(id, lat, lon)]
_NDBC_PAST_CACHE = {}     # station id -> [(dt, wdir, wspd, pres, atmp, wtmp, dewp)] | None


def _ndbc_stations_for_extent(extent):
    """(id, lat, lon) for every NDBC / C-MAN platform inside `extent`, read
    from latest_obs.txt (positions are static, so the current roster serves
    archived hours). Cached per extent (stable across animation frames)."""
    key = tuple(round(float(v), 3) for v in extent)
    if key in _NDBC_ROSTER_CACHE:
        return _NDBC_ROSTER_CACHE[key]
    xmin, xmax, ymin, ymax = extent
    pad_x, pad_y = 0.02 * (xmax - xmin), 0.02 * (ymax - ymin)
    stations = []
    try:
        r = requests.get(_BUOY_URL, timeout=15)
        r.raise_for_status()
        for line in r.text.splitlines():
            t = line.split()
            if not t or t[0].startswith('#') or len(t) < 3:
                continue
            try:
                lat, lon = float(t[1]), float(t[2])
            except ValueError:
                continue
            if (xmin + pad_x <= lon <= xmax - pad_x
                    and ymin + pad_y <= lat <= ymax - pad_y):
                stations.append((t[0], lat, lon))
    except Exception as e:
        logging.warning(f"NDBC roster fetch failed ({e}); no archived buoys.")
    _NDBC_ROSTER_CACHE[key] = stations
    return stations


def _fetch_ndbc_realtime2(sid):
    """Parse one station's realtime2 file into
    [(dt, wdir, wspd_ms, pres_hpa, atmp_c, wtmp_c, dewp_c)]. Cached per station
    for the run; None on fetch failure (distinct from an empty [] for a
    station with no met rows)."""
    if sid in _NDBC_PAST_CACHE:
        return _NDBC_PAST_CACHE[sid]

    def num(tok, lo, hi):
        try:
            v = float(tok)
        except ValueError:
            return None                      # 'MM'
        return v if lo <= v <= hi else None

    recs = []
    try:
        r = requests.get(_NDBC_REALTIME2.format(sid=sid), timeout=20)
        if r.status_code != 200:
            _NDBC_PAST_CACHE[sid] = []
            return []
        for line in r.text.splitlines():
            t = line.split()
            if not t or t[0].startswith('#') or len(t) < 16:
                continue
            try:
                dt = datetime(int(t[0]), int(t[1]), int(t[2]),
                              int(t[3]), int(t[4]), tzinfo=timezone.utc)
            except ValueError:
                continue
            recs.append((dt,
                         num(t[5], 0, 360),      # WDIR degT
                         num(t[6], 0, 105),      # WSPD m/s
                         num(t[12], 870, 1090),  # PRES hPa (sea level)
                         num(t[13], -60, 60),    # ATMP degC
                         num(t[14], -5, 45),     # WTMP degC
                         num(t[15], -60, 40)))   # DEWP degC
    except Exception:
        _NDBC_PAST_CACHE[sid] = None
        return None
    _NDBC_PAST_CACHE[sid] = recs
    return recs


def fetch_buoy_obs_past(extent, target_dt, window_min=60):
    """Historical NDBC buoy / C-MAN obs valid nearest `target_dt` inside
    `extent`, in the same dict shape as fetch_buoy_obs. Each station's
    realtime2 file (45-day archive) is fetched once and cached, so an
    animation reuses it across every frame — only the nearest-ob pick varies.
    Returns [] on failure so the frame falls back to the pure model blend."""
    from concurrent.futures import ThreadPoolExecutor
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=timezone.utc)
    stations = _ndbc_stations_for_extent(extent)
    if not stations:
        return []
    todo = [s for s in stations if s[0] not in _NDBC_PAST_CACHE]
    if todo:
        logging.info(f"Fetching archived NDBC obs for {len(todo)} stations "
                     f"(realtime2 45-day files, cached for the run)...")
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(lambda s: _fetch_ndbc_realtime2(s[0]), todo))
    now = datetime.now(timezone.utc)
    tol = window_min * 60.0
    obs = []
    for sid, lat, lon in stations:
        recs = _NDBC_PAST_CACHE.get(sid)
        if not recs:
            continue
        # nearest ob that actually carries a met sensor (skip wave-only rows)
        met = [rc for rc in recs
               if (rc[1] is not None and rc[2] is not None)
               or rc[3] is not None or rc[4] is not None or rc[6] is not None]
        if not met:
            continue
        best = min(met, key=lambda rc: abs((rc[0] - target_dt).total_seconds()))
        if abs((best[0] - target_dt).total_seconds()) > tol:
            continue
        dt, wdir, wspd, pres, atmp, wtmp, dewp = best
        wind_ok = wdir is not None and wspd is not None
        obs.append({
            'id': sid, 'lat': lat, 'lon': lon,
            'age_h': (now - dt).total_seconds() / 3600.0,
            'wdir': wdir if wind_ok else None,
            'wspd_kt': wspd * _MS_TO_KT if wind_ok else None,
            'pres': pres,
            'atmp_f': atmp * 1.8 + 32.0 if atmp is not None else None,
            'dewp_f': dewp * 1.8 + 32.0 if dewp is not None else None,
            'wtmp_f': wtmp * 1.8 + 32.0 if wtmp is not None else None,
        })
    logging.info(f"NDBC archive: {len(obs)} marine stations near "
                 f"{target_dt:%Y-%m-%d %HZ} (±{window_min} min).")
    if obs:
        fb_banner.note_source('NDBC BUOY')
    return obs


def _thin_buoy_obs(obs, sep_x, sep_y):
    """Greedy min-separation thin so coastal station strings don't stack
    station plots on top of each other. Richer platforms win a slot first
    (a full buoy beats a bare anemometer C-MAN), freshest breaks ties; a
    challenger is dropped only when it overlaps a kept plot in BOTH axes."""
    def richness(o):
        return sum(o[k] is not None
                   for k in ('wspd_kt', 'pres', 'atmp_f', 'dewp_f', 'wtmp_f'))
    kept = []
    for o in sorted(obs, key=lambda o: (-richness(o), o['age_h'])):
        if all(abs(o['lon'] - k['lon']) >= sep_x
               or abs(o['lat'] - k['lat']) >= sep_y for k in kept):
            kept.append(o)
    return kept


_WATER_WEIGHT_CACHE = {}   # (bounds, shape) -> water-weight grid (or None)


def _water_weight(grid_y, grid_x):
    """0..1 water weight on the blend grid (1 = open water, 0 = land),
    Natural Earth 50m land minus lakes, coastline softened one cell. Buoy
    corrections are scaled by this so a marine increment can bend offshore
    isobars without touching the land analysis, where RTMA is already
    obs-rich and a lake-moderated temperature would be a lie. Returns None
    (→ corrections skip themselves) if shapely/NE data are unavailable.

    Cached by grid bounds+shape: --past animations regenerate an identical
    grid every frame, and the shapely land/lake union + point-in-polygon is
    the expensive part, so the first frame builds it and the rest reuse it."""
    ck = (round(float(grid_x.min()), 4), round(float(grid_x.max()), 4),
          round(float(grid_y.min()), 4), round(float(grid_y.max()), 4),
          tuple(grid_x.shape))
    if ck in _WATER_WEIGHT_CACHE:
        return _WATER_WEIGHT_CACHE[ck]
    result = None
    try:
        import shapely
        from shapely.geometry import box as _sbox
        bx = _sbox(float(grid_x.min()), float(grid_y.min()),
                   float(grid_x.max()), float(grid_y.max()))
        land = shapely.union_all(
            [g for g in cfeature.NaturalEarthFeature('physical', 'land', '50m')
             .geometries() if g.intersects(bx)])
        lakes = shapely.union_all(
            [g for g in cfeature.NaturalEarthFeature('physical', 'lakes', '50m')
             .geometries() if g.intersects(bx)])
        shapely.prepare(land); shapely.prepare(lakes)
        on_land = shapely.contains_xy(land, grid_x.ravel(), grid_y.ravel())
        in_lake = shapely.contains_xy(lakes, grid_x.ravel(), grid_y.ravel())
        water = ((~on_land) | in_lake).reshape(grid_x.shape).astype(np.float32)
        result = np.clip(gaussian_filter(water, sigma=1.0), 0.0, 1.0)
    except Exception as e:
        logging.warning(f"Water mask unavailable ({e}); buoy corrections "
                        f"will be skipped.")
        result = None
    _WATER_WEIGHT_CACHE[ck] = result
    return result


def qc_buoy_obs(obs, grid_y, grid_x, g_temp, g_dp, g_p, w_water,
                flag_key='_marine', source_label='Buoy'):
    """Stamps each ob with residuals vs the blend and drops bad sensors.

    Backgrounds for temp/dewpoint are sampled from the medium-weighted side
    of the local grid (0.35-deg Gaussian window): a coastal ob compared
    against a half-land blend cell would show a huge 'error' that is really
    the land/sea contrast, not the sensor. Obs whose neighborhood is
    essentially outside their medium (a harbor C-MAN for the marine pass, a
    pier METAR for the land pass) get `flag_key`=False — they are plotted
    (if asked) but never assimilated.

    Generalized from the buoy-only original: `w_water` is the assimilation
    medium's weight (the water mask for buoys, the land mask for METARs) and
    `flag_key` names the per-ob assimilable flag ('_marine' / '_land'), so the
    same QC serves either network. The residual keys (`_t_res`/`_d_res`/
    `_p_res`) are shared, which is safe because buoys and METARs are QC'd on
    separate obs lists.

    Gross-error gates judge each residual against the LOCAL MEDIAN residual
    (buddies within 2.5 deg), not the analysis alone, so a storm the model
    misplaced — which displaces every ob around it — survives, while a
    drifting sensor does not. Pairwise same-sign support is not enough:
    OLCN6/RPRN6, two NOS drifters 1 deg apart, vouched for each other at
    -8/-9 hPa while five surrounding stations sat at +-1; a median cannot
    be outvoted. Seen live the same day: PWAW3 -19 hPa, 45161 +10, BARN6
    +8. Supersaturated dewpoints (Td > T) are dropped up front."""
    for o in obs:                             # supersaturated Td = bad sensor
        if (o['dewp_f'] is not None and o['atmp_f'] is not None
                and o['dewp_f'] > o['atmp_f'] + 1.0):
            o['dewp_f'] = None

    ys, xs = grid_y[:, 0], grid_x[0, :]
    res_deg = ys[1] - ys[0]
    half = max(2, int(round(0.35 / res_deg)))
    sig2_cells = (0.15 / res_deg) ** 2
    specs = (('atmp_f', g_temp, '_t_res'),
             ('dewp_f', g_dp, '_d_res'),
             ('pres',   g_p,   '_p_res'))
    for o in obs:
        iy = int(np.clip(round((o['lat'] - ys[0]) / res_deg), 0, len(ys) - 1))
        ix = int(np.clip(round((o['lon'] - xs[0]) / (xs[1] - xs[0])), 0, len(xs) - 1))
        y0, y1 = max(iy - half, 0), min(iy + half + 1, len(ys))
        x0, x1 = max(ix - half, 0), min(ix + half + 1, len(xs))
        wy, wx = np.mgrid[y0:y1, x0:x1]
        gauss = np.exp(-((wy - iy) ** 2 + (wx - ix) ** 2) / (2.0 * sig2_cells))
        ww = (w_water[y0:y1, x0:x1] * gauss) if w_water is not None else None
        o[flag_key] = (ww is not None
                       and float(ww.sum()) / float(gauss.sum()) >= 0.15)
        for key, grid, res_key in specs:
            if o[key] is None or grid is None:
                continue
            if o[flag_key]:
                win = grid[y0:y1, x0:x1]
                wv = np.where(np.isfinite(win), ww, 0.0)
                if wv.sum() <= 0:
                    continue
                bg = float(np.nansum(np.where(wv > 0, win, 0.0) * wv) / wv.sum())
            else:
                bg = float(grid[iy, ix])
                if not np.isfinite(bg):
                    continue
            o[res_key] = o[key] - bg

    for key, res_key, gate, unit in (('pres',   '_p_res',  6.0, 'hPa'),
                                     ('atmp_f', '_t_res', 10.0, 'F'),
                                     ('dewp_f', '_d_res', 12.0, 'F')):
        for o in obs:
            r = o.get(res_key)
            if r is None or abs(r) <= gate:
                continue
            buddies = [k[res_key] for k in obs
                       if k is not o and k.get(res_key) is not None
                       and abs(k['lon'] - o['lon']) < 2.5
                       and abs(k['lat'] - o['lat']) < 2.5]
            local = float(np.median(buddies)) if len(buddies) >= 2 else 0.0
            if abs(r - local) > gate:
                logging.info(f"{source_label} QC: dropped {o['id']} {key} "
                             f"{o[key]:.1f} {unit} ({r:+.1f} vs analysis, "
                             f"{r - local:+.1f} vs local median).")
                o[key] = None
                o[res_key] = None
    return obs


def apply_buoy_corrections(grid_y, grid_x, specs, obs,
                           sigma_km=100.0, cutoff_km=300.0, damp=0.35,
                           w_water=None, flag_key='_marine'):
    """Single-pass Cressman/Barnes correction: spread each assimilable ob's
    QC'd (ob - blend) residual over the grid with a Gaussian kernel
    (sigma_km, hard cutoff), normalized as sum(w*res)/(sum(w)+damp) so the
    correction approaches the obs consensus where obs cluster and fades
    to zero where none exist, then scaled by the medium weight (`w_water`)
    so the complementary medium is untouched. specs is
    ((grid, res_key, label), ...); grids are modified IN PLACE and must
    therefore be corrected BEFORE anything is contoured.

    Generalized from the buoy-only original: `flag_key` selects which obs are
    assimilated ('_marine' for NDBC buoys over water, '_land' for METARs over
    land) and `w_water` carries whichever mask that medium uses (the water
    weight for buoys, the land weight for METARs), so the same routine folds
    either network into the grids.
    RTMA has already assimilated near-shore obs, so where the blend
    matches a buoy the residual — and the correction — is ~0; this only
    moves the field where the models actually missed. Returns a
    {label: (n_obs, max_abs_correction)} summary for logging."""
    ys, xs = grid_y[:, 0], grid_x[0, :]
    used = {}
    for grid, res_key, label in specs:
        if grid is None:
            continue
        W = np.zeros(grid.shape, dtype=np.float32)
        WD = np.zeros(grid.shape, dtype=np.float32)
        n = 0
        for o in obs:
            r = o.get(res_key)
            if r is None or not o.get(flag_key):
                continue
            coslat = max(0.2, np.cos(np.deg2rad(o['lat'])))
            y0 = int(np.searchsorted(ys, o['lat'] - cutoff_km / 111.0))
            y1 = int(np.searchsorted(ys, o['lat'] + cutoff_km / 111.0)) + 1
            x0 = int(np.searchsorted(xs, o['lon'] - cutoff_km / (111.0 * coslat)))
            x1 = int(np.searchsorted(xs, o['lon'] + cutoff_km / (111.0 * coslat))) + 1
            dy = (ys[y0:y1, None] - o['lat']) * 111.0
            dx = (xs[None, x0:x1] - o['lon']) * 111.0 * coslat
            d2 = dy * dy + dx * dx
            w = np.exp(-d2 / (2.0 * sigma_km ** 2)).astype(np.float32)
            w[d2 > cutoff_km ** 2] = 0.0
            W[y0:y1, x0:x1] += w
            WD[y0:y1, x0:x1] += w * np.float32(r)
            n += 1
        if n == 0:
            continue
        corr = WD / (W + np.float32(damp))
        if w_water is not None:
            corr *= w_water
        good = np.isfinite(grid)
        grid[good] += corr[good]
        used[label] = (n, float(np.max(np.abs(corr))))
    return used


def ingest_buoy_obs(grid_y, grid_x, g_temp, g_dp, g_p, w_water=None, extent=None):
    """Fetch → QC → assimilate NDBC marine obs into the given blend grids
    (IN PLACE, so call it before anything is contoured). Shared by the
    mslp/tempgrad surface analysis and the surfrh/surfdew products so all
    three carry identical obs-corrected offshore fields. Returns the QC'd
    obs list for optional station plotting; [] when ingestion is disabled
    (--no-buoys) or anything fails — the chart then renders the pure model
    blend exactly as before. Under --past the obs come from the NDBC
    realtime2 archive (fetch_buoy_obs delegates).

    `w_water` may be supplied by ingest_surface_obs so the (moderately
    expensive) Natural-Earth water mask is built once and shared with the
    METAR land pass; when None it is computed here as before."""
    if not _BUOY_OBS:
        return []
    try:
        obs = fetch_buoy_obs(extent if extent is not None else EXTENT)
        if not obs:
            return []
        if w_water is None:
            w_water = _water_weight(grid_y, grid_x)
        qc_buoy_obs(obs, grid_y, grid_x, g_temp, g_dp, g_p, w_water)
        used = apply_buoy_corrections(
            grid_y, grid_x,
            ((g_temp, '_t_res', '2m temp (F)'),
             (g_dp,   '_d_res', '2m dewpoint (F)'),
             (g_p,    '_p_res', 'MSLP (hPa)')),
            obs, w_water=w_water)
        for label, (n, mx) in used.items():
            logging.info(f"Buoy assimilation: {label} corrected with "
                         f"{n} obs, max adjustment {mx:.1f}.")
        return obs
    except Exception as e:
        logging.error(f"Buoy ingest failed; rendering the pure model "
                      f"blend instead: {e}")
        return []


def draw_buoy_obs(ax, extent, obs=None):
    """OPT-IN (--buoy-plots) classic station plots for NDBC marine obs:
    white obs barb off a white-ringed station dot, air temp upper-left
    (white), dewpoint lower-left (isodrosotherm tier colors), sea-level
    pressure upper-right (grey, whole hPa — directly comparable to the
    isobars), water temp lower-right (turquoise). Pass obs that already
    went through qc_buoy_obs so bad sensors never print. Returns how many
    stations were drawn so the caller can skip the legend entry."""
    if obs is None:
        obs = fetch_buoy_obs(extent)
    obs = [o for o in obs if any(o[k] is not None
                                 for k in ('wspd_kt', 'pres', 'atmp_f', 'dewp_f'))]
    if not obs:
        return 0
    span = extent[1] - extent[0]
    # ~one full station-plot footprint (T + dot + 4-digit pressure runs
    # ~80 px on the fixed 18x11 canvas at any zoom, and px/deg scales with
    # 1/span, so the needed degrees scale with span).
    sep_x = max(0.32, span / 30.0)
    kept = _thin_buoy_obs(obs, sep_x, 0.65 * sep_x)

    def td_tier(td_f):
        return '#87CEFA' if td_f < 65 else ('#32CD32' if td_f < 75 else '#FFA500')

    for o in kept:
        lon, lat = o['lon'], o['lat']
        ax.plot(lon, lat, marker='o', markersize=4.5,
                markerfacecolor='#101820', markeredgecolor='white',
                markeredgewidth=1.2, transform=ccrs.PlateCarree(),
                zorder=Z_STATION_PLOTS)
        if o['wspd_kt'] is not None and o['wspd_kt'] >= 0.5:
            rad = np.deg2rad(o['wdir'])
            u, v = -o['wspd_kt'] * np.sin(rad), -o['wspd_kt'] * np.cos(rad)
            b = ax.barbs([lon], [lat], [u], [v], transform=ccrs.PlateCarree(),
                         length=BARB_LEN, color='white', linewidth=BARB_LW,
                         zorder=Z_STATION_PLOTS - 0.1)
            b.set_path_effects([pe.Stroke(linewidth=2.4, foreground='black'),
                                pe.Normal()])
        for val, (dx, dy), ha, color in (
                (o['atmp_f'], (-8, 6), 'right', 'white'),
                (o['dewp_f'], (-8, -6), 'right',
                 td_tier(o['dewp_f']) if o['dewp_f'] is not None else None),
                (o['pres'], (8, 6), 'left', '#E0E0E0'),
                (o['wtmp_f'], (8, -6), 'left', '#40E0D0')):
            if val is None:
                continue
            ax.annotate(f"{val:.0f}", xy=(lon, lat), xytext=(dx, dy),
                        textcoords='offset points', ha=ha, va='center',
                        color=color, fontsize=8, fontweight='bold',
                        path_effects=TEXT_OUTLINE,
                        zorder=Z_STATION_PLOTS + 0.1, annotation_clip=True)
    logging.info(f"Plotted {len(kept)} buoy/C-MAN station plots "
                 f"({len(obs) - len(kept)} thinned for overlap).")
    return len(kept)


def _shim_metpy_textcollection():
    """metpy 1.7 TextCollection.draw unpacks matplotlib's private
    Text._get_layout entries as (line, _, x, y); matplotlib 3.11 reshaped
    them to (line, (w, a, d), (x, y)) and every StationPlot text/symbol
    layer dies at savefig with 'not enough values to unpack'. Re-flatten
    to the old shape on the TextCollection subclass ONLY, so matplotlib's
    own Text instances keep the layout their draw() expects."""
    from metpy.plots.text import TextCollection
    if getattr(TextCollection, '_fb_layout_shim', False):
        return
    base = TextCollection._get_layout          # inherited from Text

    def _get_layout(self, renderer):
        bbox, info, rest = base(self, renderer)
        if info and len(info[0]) == 3:
            info = [(line, wad, x, y) for line, wad, (x, y) in info]
        return bbox, info, rest

    TextCollection._get_layout = _get_layout
    TextCollection._fb_layout_shim = True


# AWC flight-category palette (aviationweather.gov METAR display). The colored
# element is the sky-cover symbol at the model's centre, exactly as AWC does it.
_FLTCAT_COLORS = {'VFR': '#00D26A', 'MVFR': '#35A7FF',
                  'IFR': '#FF4D4D', 'LIFR': '#D65CFF'}


def draw_metar_obs(ax, extent=None, obs=None, fontsize=4.5,
                   zorder=Z_STATION_PLOTS):
    """OPT-IN (--metar-plots) AWC-style METAR station plots.

    Mirrors aviationweather.gov's METAR display rather than the classic WMO
    analyst model: the sky-cover symbol at the centre is COLORED BY FLIGHT
    CATEGORY (green VFR / blue MVFR / red IFR / magenta LIFR), temperature
    (°F) NW, dewpoint (°F) SW, present weather to the west with restricted
    visibility (statute mi) beyond it, the altimeter's last three digits
    (inHg hundredths) NE, ceiling in hundreds of feet east, station id SE,
    and an outlined wind barb. Visibility, ceiling and weather draw only when
    reported/restricted, so a fair-weather station stays a quiet four-corner
    plot the way AWC's do. Worldwide by construction -- the AWC decoded cache
    behind fetch_metar_obs is the global network in one file.

    COLLISION-FREE BY CONSTRUCTION: candidates are projected into the axes'
    display frame and greedily packed with a reserve the size of the drawn
    model (measured in points, the same units the text is sized in), so two
    plots cannot overlap at any zoom, projection or dpi -- and density still
    follows the zoom like the city labels, because a tighter view simply fits
    more reserves. Richer reports win a slot first, freshest breaks ties.

    Never fatal: any failure logs and returns 0, leaving the chart untouched.
    Returns how many stations were drawn, so the caller can skip the legend."""
    try:
        from metpy.plots import StationPlot
        from metpy.plots.wx_symbols import sky_cover, current_weather, wx_code_to_numeric
        _shim_metpy_textcollection()
    except Exception as e:                                    # noqa: BLE001
        logging.warning(f"METAR station plots skipped (metpy unavailable: {e}).")
        return 0
    # extent=None -> ask the axes, so every caller is the same one-liner and a
    # sector zoom is handled without the caller knowing its own region global.
    if extent is None:
        try:
            extent = tuple(ax.get_extent(ccrs.PlateCarree()))
        except Exception:                                     # noqa: BLE001
            extent = tuple(EXTENT)
    if obs is None:
        obs = fetch_metar_obs(extent)
    obs = [o for o in obs
           if any(o.get(k) is not None
                  for k in ('wspd_kt', 'pres', 'altim_inhg', 'atmp_f',
                            'dewp_f', 'sky', 'fltcat'))]
    if not obs:
        return 0

    # --- Collision-free packing in the axes' display frame ----------------
    # The reserve is the drawn model's true footprint: text at `fontsize` pts
    # reaching ~2.4 em either side of the circle (vis at W2 is the far edge)
    # and ~1.6 em above/below, plus breathing room. Points, not degrees, so
    # the same code packs a CONUS view, a sector zoom and a polar stereo map.
    # Intra-plot spacing: the corner text must clear the centre sky/wx glyphs,
    # which render ~3 pts LARGER than the text — so the offset grid follows
    # the glyph size, not the text size, plus breathing room.
    spacing = fontsize + 2.75
    foot_w = 9.0 * fontsize
    foot_h = 6.2 * fontsize
    pts_per_px = 72.0 / ax.figure.dpi
    try:
        prj = ax.projection.transform_points(
            ccrs.PlateCarree(),
            np.array([o['lon'] for o in obs]),
            np.array([o['lat'] for o in obs]))
        disp = ax.transData.transform(prj[:, :2]) * pts_per_px
        bb = ax.bbox
        vx0, vy0 = bb.x0 * pts_per_px, bb.y0 * pts_per_px
        vx1, vy1 = bb.x1 * pts_per_px, bb.y1 * pts_per_px
    except Exception as e:                                    # noqa: BLE001
        logging.warning(f"METAR station plots skipped (projection: {e}).")
        return 0

    def richness(o):
        return (sum(o.get(k) is not None
                    for k in ('atmp_f', 'dewp_f', 'wspd_kt', 'altim_inhg',
                              'sky', 'fltcat', 'ceil_hft'))
                + (1 if o.get('wx') else 0))

    margin_x, margin_y = 0.45 * foot_w, 0.45 * foot_h
    order = sorted(range(len(obs)),
                   key=lambda i: (-richness(obs[i]), obs[i]['age_h']))
    kept, kept_xy = [], []
    for i in order:
        x, y = disp[i]
        if not (np.isfinite(x) and np.isfinite(y)):
            continue                       # outside the projection's domain
        if not (vx0 + margin_x <= x <= vx1 - margin_x
                and vy0 + margin_y <= y <= vy1 - margin_y):
            continue                       # would draw half off the map
        if all(abs(x - kx) >= foot_w or abs(y - ky) >= foot_h
               for kx, ky in kept_xy):
            kept.append(obs[i])
            kept_xy.append((x, y))
    if not kept:
        return 0

    lons = np.array([o['lon'] for o in kept])
    lats = np.array([o['lat'] for o in kept])

    def _sub(mask):
        return lons[mask], lats[mask]

    def _splot(slon, slat, fs):
        return StationPlot(ax, slon, slat, transform=ccrs.PlateCarree(),
                           fontsize=fs, spacing=spacing, clip_on=True)

    # --- Wind barbs: drawn twice, black under white = the outline. Path
    #     effects on a Barbs collection silently drop the stroke, so the
    #     underlay pass is the only reliable way to get one.
    have_w = np.array([o.get('wspd_kt') is not None and o.get('wdir') is not None
                       and o['wspd_kt'] >= 0.5 for o in kept])
    if have_w.any():
        th = np.deg2rad(np.array([o['wdir'] for o, m in zip(kept, have_w) if m]))
        spd = np.array([o['wspd_kt'] for o, m in zip(kept, have_w) if m])
        u, v = -spd * np.sin(th), -spd * np.cos(th)
        wlon, wlat = _sub(have_w)
        for lw, col, zo in ((2.4, 'black', zorder - 0.15),
                            (0.9, 'white', zorder - 0.1)):
            _splot(wlon, wlat, fontsize).plot_barb(
                u, v, color=col, linewidth=lw, length=5.5, zorder=zo)

    # --- Corner text: temp NW, dewpoint SW (white, like AWC), altimeter's
    #     last three digits NE (29.92" -> 992), ceiling in hundreds of feet
    #     east (BKN010 -> 10), restricted visibility (mi) at far west.
    def _alt3(v):
        return f"{int(round(v * 100)) % 1000:03d}"

    for loc, key, cond, fmt, color in (
            ('NW', 'atmp_f', None, lambda v: f"{v:.0f}", 'white'),
            ('SW', 'dewp_f', None, lambda v: f"{v:.0f}", 'white'),
            ('NE', 'altim_inhg', None, _alt3, '#E0E0E0'),
            ((1, 0), 'ceil_hft', None, lambda v: f"{v:.0f}", 'white'),
            ((-2, 0), 'vis_mi', lambda v: v < 6.0, lambda v: f"{v:g}", 'white')):
        mask = np.array([o.get(key) is not None
                         and (cond is None or cond(o[key])) for o in kept])
        if not mask.any():
            continue
        vals = [fmt(o[key]) for o, m in zip(kept, mask) if m]
        slon, slat = _sub(mask)
        _splot(slon, slat, fontsize).plot_text(
            loc, vals, color=color, fontweight='bold',
            path_effects=TEXT_OUTLINE, zorder=zorder + 0.1)

    # --- Sky cover at the centre, colored by flight category (the AWC
    #     signature). One pass per category -- a station plot takes a single
    #     color per call. Stations with no category plot white; stations with
    #     no layer info get metpy's "missing" glyph (code 10) so the flight-
    #     category color is never silently dropped.
    for cat, col in list(_FLTCAT_COLORS.items()) + [(None, 'white')]:
        mask = np.array([o.get('fltcat') == cat for o in kept])
        if not mask.any():
            continue
        codes = np.array([o['sky'] if o.get('sky') is not None else 10
                          for o, m in zip(kept, mask) if m])
        slon, slat = _sub(mask)
        _splot(slon, slat, fontsize + 3.0).plot_symbol(
            'C', codes, sky_cover, color=col,
            path_effects=TEXT_OUTLINE, zorder=zorder)

    # --- Present weather, west. wx_code_to_numeric returns the WMO 4677
    #     code; the thunderstorm-with-precip family comes back offset by 1000
    #     (+TSRA -> 1097), so fold it back into 0-99 where metpy's symbol
    #     font lives. Code 0 means "nothing reported" and draws no glyph.
    wx_raw = [o.get('wx') or '' for o in kept]
    try:
        wx_num = np.asarray(wx_code_to_numeric(wx_raw)) % 100
    except Exception:                                          # noqa: BLE001
        wx_num = np.zeros(len(kept), dtype=int)
    wx_mask = wx_num > 0
    if wx_mask.any():
        slon, slat = _sub(wx_mask)
        _splot(slon, slat, fontsize + 3.0).plot_symbol(
            'W', wx_num[wx_mask], current_weather, color='#FFD166',
            path_effects=TEXT_OUTLINE, zorder=zorder + 0.05)

    # --- Station id (SE), quiet: identification, not data -----------------
    ids = [str(o.get('id') or '') for o in kept]
    if any(ids):
        _splot(lons, lats, max(3.5, fontsize - 1.0)).plot_text(
            'SE', ids, color='#9FB3C8', path_effects=TEXT_OUTLINE,
            zorder=zorder + 0.1)

    logging.info(f"Plotted {len(kept)} METAR station plots "
                 f"({len(obs) - len(kept)} thinned for overlap).")
    return len(kept)


# ====================================================================
# METAR SURFACE OBSERVATIONS (assimilated into the surface chart's grids)
# ====================================================================
# The land counterpart to the NDBC buoy assimilation above. RTMA already
# folds METARs into its 2.5 km analysis, but it is only one of the three
# models the surface blend averages (RAP/HRRR/RTMA), so the blended field
# drifts off the actual station wherever RTMA's vote is diluted or RTMA is
# late/missing. Rather than clutter the map with ~2500 CONUS station plots,
# the obs are folded INTO the blended fields exactly like the buoys: fetch
# → QC vs the blend → single-pass Cressman correction, this time scaled by
# the LAND weight (1 − water) so the marine side the buoys own is untouched.
# The two passes are complementary (water vs land masks) and self-limiting
# (where the blend already matches an ob the residual, and the correction,
# is ~0), so together they carry the whole surface's real obs without a
# single extra glyph. There is no station-plot path — the METARs are always
# masked. --no-metars turns the whole pass off.
_METAR_OBS = True         # ingest METAR land obs — --no-metars clears this
# AWC's decoded bulk cache: one gzipped CSV of every current global METAR
# (lat/lon/elev/temp/dewpoint/wind/altimeter/SLP all decoded). One ~250 KB
# fetch (~1 s) returns the complete network — the /api/data/metar bbox
# endpoint silently thins by area and caps ~400/request, so the cache file
# is the only way to actually get "as many stations as possible".
_METAR_URL = 'https://aviationweather.gov/data/cache/metars.cache.csv.gz'
# Above this elevation the METAR's reported sea-level pressure is a large,
# convention-dependent reduction that can sit systematically off the model's
# own reduction (a bias the buddy-median QC can't see when every neighbour
# shares it), so MSLP is not assimilated there. Directly-measured 2 m temp
# and dewpoint are always kept — they have no reduction.
_METAR_MSLP_MAX_ELEV_M = 1000.0

# METAR sky-cover token -> WMO oktas code for metpy's sky_cover symbol font
# (0 clear, 1-7 partial eighths, 8 overcast, 9 sky obscured). FEW is 1-2/8 and
# SCT 3-4/8; the lower of each pair is used so the symbol never overstates the
# cloud. CAVOK/CLR/SKC/NSC all mean "nothing to report" at their own thresholds.
_METAR_SKY_CODE = {'SKC': 0, 'CLR': 0, 'CAVOK': 0, 'NSC': 0, 'NCD': 0,
                   'FEW': 1, 'SCT': 3, 'BKN': 6, 'OVC': 8, 'OVX': 9, 'VV': 9}


def fetch_metar_obs(extent, max_age_h=2.0):
    """Latest decoded METAR surface obs inside `extent`, in the same
    plot-ready dict shape as fetch_buoy_obs (so the shared QC / correction
    code consumes either). Source is AWC's decoded bulk cache CSV — one
    fetch for the entire global network, from which we keep the freshest ob
    per station inside the (slightly inset) extent.

    Fields used: 2 m temp / dewpoint (°C → °F, directly measured) and the
    station's reported sea-level pressure (`sea_level_pressure_mb`; the
    honest SLPxxx reduction, used only ≤ _METAR_MSLP_MAX_ELEV_M — above that
    it is dropped rather than derived from the altimeter). Wind is parsed
    for completeness but not assimilated (the surface blend keeps its model
    wind, exactly as with the buoys). The AWC decoded cache is current-only,
    so under --past the archive hour is served from the IEM ASOS archive via
    fetch_metar_obs_past (same dict shape, assimilated identically)."""
    if ANALYSIS_DT is not None:
        return fetch_metar_obs_past(extent, ANALYSIS_DT)
    import csv
    import gzip
    logging.info("Fetching AWC decoded METAR cache...")
    try:
        r = requests.get(_METAR_URL, timeout=30)
        r.raise_for_status()
        text = gzip.decompress(r.content).decode('latin-1')
    except Exception as e:
        logging.warning(f"METAR cache fetch failed ({e}); surface chart "
                        f"renders without METAR obs.")
        return []

    rows = list(csv.reader(io.StringIO(text)))
    # The file leads with a few metadata lines; the real table starts at the
    # 'raw_text,station_id,...' header. Map each needed column to its FIRST
    # index (the cloud columns 'sky_cover'/'cloud_base_ft_agl' repeat 4×; a
    # plain reader + first-occurrence map avoids the DictReader key collapse).
    hdr_i = next((i for i, row in enumerate(rows)
                  if row and row[0] == 'raw_text'), None)
    if hdr_i is None:
        logging.warning("METAR cache: header row not found; skipping METAR obs.")
        return []
    col = {}
    for j, name in enumerate(rows[hdr_i]):
        col.setdefault(name, j)
    # sky_cover repeats once per cloud layer (up to 4), so col[] -- which keeps
    # the FIRST index for a name -- only ever sees the lowest layer. The station
    # model wants TOTAL sky cover, i.e. the greatest coverage reported by any
    # layer, so collect every column index for the name.
    sky_cols = [j for j, name in enumerate(rows[hdr_i]) if name == 'sky_cover']
    # cloud_base_ft_agl repeats alongside sky_cover, pairwise in layer order —
    # zip(sky_cols, base_cols) walks the layers for the ceiling search.
    base_cols = [j for j, name in enumerate(rows[hdr_i])
                 if name == 'cloud_base_ft_agl']
    need = ('station_id', 'latitude', 'longitude', 'temp_c', 'dewpoint_c',
            'sea_level_pressure_mb', 'wind_dir_degrees', 'wind_speed_kt',
            'elevation_m', 'observation_time')
    if any(k not in col for k in need):
        logging.warning("METAR cache: unexpected columns; skipping METAR obs.")
        return []

    def cell(row, name):
        j = col[name]
        return row[j] if j < len(row) else ''

    def num(tok, lo, hi):
        try:
            v = float(tok)
        except (TypeError, ValueError):
            return None
        return v if lo <= v <= hi else None

    xmin, xmax, ymin, ymax = extent
    pad_x, pad_y = 0.02 * (xmax - xmin), 0.02 * (ymax - ymin)
    now = datetime.now(timezone.utc)
    obs = []
    for row in rows[hdr_i + 1:]:
        if not row or len(row) <= col['elevation_m']:
            continue
        lat = num(cell(row, 'latitude'), ymin, ymax)
        lon = num(cell(row, 'longitude'), xmin, xmax)
        if lat is None or lon is None:
            continue
        if not (xmin + pad_x <= lon <= xmax - pad_x
                and ymin + pad_y <= lat <= ymax - pad_y):
            continue
        try:
            # observation_time is ISO8601 with millis + 'Z'
            # (e.g. 2026-07-21T03:15:00.000Z) — fromisoformat handles both
            # the fractional seconds and the offset once Z→+00:00.
            ob_dt = datetime.fromisoformat(
                cell(row, 'observation_time').replace('Z', '+00:00'))
            if ob_dt.tzinfo is None:
                ob_dt = ob_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        age_h = (now - ob_dt).total_seconds() / 3600.0
        if not (-0.5 <= age_h <= max_age_h):
            continue
        atmp = num(cell(row, 'temp_c'), -60, 60)          # °C
        dewp = num(cell(row, 'dewpoint_c'), -60, 40)      # °C
        elev = num(cell(row, 'elevation_m'), -500, 6000)
        altim = num(cell(row, 'altim_in_hg'), 25.0, 33.0)  # inHg (QNH)
        pres = num(cell(row, 'sea_level_pressure_mb'), 870, 1090)   # hPa, sea level
        low_enough = elev is not None and elev <= _METAR_MSLP_MAX_ELEV_M
        if pres is not None and not low_enough:
            pres = None                                    # unreliable reduction aloft
        wdir = num(cell(row, 'wind_dir_degrees'), 0, 360)  # 'VRB' → None
        wspd = num(cell(row, 'wind_speed_kt'), 0, 250)     # already knots
        if atmp is None and dewp is None and pres is None and altim is None:
            continue                                       # nothing assimilable
        # --- Station-model extras (plot-only; never assimilated) -------------
        # Total sky cover = the greatest coverage any layer reports, mapped to
        # the WMO oktas code metpy's sky_cover font expects (0 clear .. 8
        # overcast, 9 obscured). Nothing here can fail a row: a station that
        # reports no clouds simply plots no circle.
        sky = None
        for j in sky_cols:
            tok = (row[j] if j < len(row) else '').strip().upper()
            code = _METAR_SKY_CODE.get(tok)
            if code is not None and (sky is None or code > sky):
                sky = code
        # Ceiling = lowest broken-or-worse layer base (or a reported vertical
        # visibility), in hundreds of feet — the AWC plot's east-side number.
        ceil_ft = None
        for js, jb in zip(sky_cols, base_cols):
            tok = (row[js] if js < len(row) else '').strip().upper()
            base = num(row[jb] if jb < len(row) else '', 0, 50000)
            if tok in ('BKN', 'OVC', 'OVX') and base is not None:
                ceil_ft = base if ceil_ft is None else min(ceil_ft, base)
        # UNITS TRAP: the AWC column is named 'vert_vis_ft' but carries the
        # METAR VV group verbatim -- HUNDREDS of feet. VV002 arrives as '2',
        # not '200'. Read as feet it produced a 2-FOOT ceiling, which then won
        # every min() against a real cloud base and printed as '0' on the
        # station plot -- and it did so on exactly the obscured-sky stations a
        # fog chart is read for. Verified against the live cache 2026-08-18:
        # every VV row's column value equals its raw VVddd group / 100.
        vv_hft = num(cell(row, 'vert_vis_ft'), 0, 200) if 'vert_vis_ft' in col else None
        if vv_hft is not None:
            vv = vv_hft * 100.0
            ceil_ft = vv if ceil_ft is None else min(ceil_ft, vv)
        fltcat = (cell(row, 'flight_category') or '').strip().upper() \
            if 'flight_category' in col else ''
        obs.append({
            'id': cell(row, 'station_id'), 'lat': lat, 'lon': lon, 'age_h': age_h,
            'wdir': wdir if wdir is not None else None,
            'wspd_kt': wspd,
            'pres': pres,
            'atmp_f': atmp * 1.8 + 32.0 if atmp is not None else None,
            'dewp_f': dewp * 1.8 + 32.0 if dewp is not None else None,
            'wtmp_f': None,
            'sky': sky,
            'wx': (cell(row, 'wx_string') or '').strip(),
            # AWC writes unlimited visibility as "6+" / "10+" — strip the '+'
            # so those parse (they're ≥6 and the plot omits them anyway).
            'vis_mi': num((cell(row, 'visibility_statute_mi') or '')
                          .strip().rstrip('+'), 0, 200),
            'gust_kt': num(cell(row, 'wind_gust_kt'), 0, 250),
            'ceil_hft': ceil_ft / 100.0 if ceil_ft is not None else None,
            'fltcat': fltcat if fltcat in _FLTCAT_COLORS else None,
            # plot-only altimeter (kept regardless of elevation; the NE corner
            # of the AWC plot is the altimeter's last three digits)
            'altim_inhg': altim,
            # kept for the altimeter→SLP fallback below; harmless to QC/Cressman.
            '_altim_inhg': altim if low_enough else None,
            '_elev_m': elev,
        })
    # Keep only the freshest ob per station (the cache is one-row-per-station
    # already, but guard against any duplicate id just in case).
    freshest = {}
    for o in obs:
        k = o['id']
        if k not in freshest or o['age_h'] < freshest[k]['age_h']:
            freshest[k] = o
    obs = list(freshest.values())

    # Reported SLP (the METAR SLPxxx remark) is largely a US convention — most
    # ICAO stations abroad send only the QNH altimeter, so `sea_level_pressure_mb`
    # is empty for them and MSLP assimilation would starve outside the US. Fill
    # it by reducing the altimeter to MSLP with the station's actual 2 m temp
    # (MetPy), for the low-elevation stations only (shared with the --past path).
    _derive_mslp_from_altimeter(obs)
    for o in obs:                                          # drop scratch keys
        o.pop('_altim_inhg', None); o.pop('_elev_m', None)
    logging.info(f"AWC METAR cache: {len(obs)} fresh land stations in extent.")
    if obs:
        fb_banner.note_source('METAR')
    return obs


def _derive_mslp_from_altimeter(obs):
    """Fill each ob's missing reported SLP by reducing its QNH altimeter to
    MSLP with the station's own 2 m temp (MetPy), for the low-elevation
    stations only (≤ _METAR_MSLP_MAX_ELEV_M, where the reduction is
    trustworthy) that carry the scratch keys '_altim_inhg' / '_elev_m'.
    Mutates `obs` in place; a no-op for obs that already have a reported
    'pres' or lack an altimeter/temp. Shared by the live AWC-cache path and
    the archived IEM path so both derive MSLP identically."""
    need = [o for o in obs if o.get('pres') is None
            and o.get('_altim_inhg') is not None and o.get('atmp_f') is not None]
    if not need:
        return
    try:
        a = np.array([o['_altim_inhg'] for o in need]) * units.inHg
        h = np.array([o['_elev_m'] for o in need]) * units.m
        t = np.array([(o['atmp_f'] - 32.0) / 1.8 for o in need]) * units.degC
        slp = mpcalc.altimeter_to_sea_level_pressure(a, h, t).to('hPa').magnitude
        n_der = 0
        for o, s in zip(need, np.atleast_1d(slp)):
            if np.isfinite(s) and 870.0 <= s <= 1090.0:
                o['pres'] = float(s)
                n_der += 1
        if n_der:
            logging.info(f"METAR: derived MSLP from altimeter for {n_der} "
                         f"stations without a reported SLP remark.")
    except Exception as e:
        logging.warning(f"METAR altimeter→MSLP reduction skipped ({e}).")


# --- Archived-hour METAR source (IEM ASOS archive) ------------------------
# The live AWC decoded cache is current-only, so --past frames pull historical
# obs from the Iowa State (IEM) ASOS archive instead — the same archive
# windrose.py uses. IEM rate-limits *concurrent* requests (429), but accepts
# every intersecting state network in ONE request, so the whole map area is a
# single call per archive hour. Returned in the exact shape fetch_metar_obs
# produces, so the shared QC / Cressman / altimeter→MSLP code assimilates them
# into the past frames identically to the live obs.
_IEM_ASOS_URL = 'https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py'
_IEM_NET_CACHE = {}    # extent -> [state network codes]  (stable across frames)
_IEM_PAST_CACHE = {}   # (nets, 10-min bucket, window) -> obs list


def _iem_networks_for_extent(extent):
    """US state ASOS network codes (e.g. 'TX_ASOS') whose state polygon
    intersects `extent`, read from the bundled Natural Earth admin-1 layer.
    IEM's per-state _ASOS network folds in that state's AWOS sites too, so
    this covers the whole surface network. Any station inside the extent
    belongs to a state whose polygon intersects it, so selecting every
    intersecting state's network captures them all (harmless over-selection
    at most — obs are bbox-filtered downstream). Cached per extent."""
    key = tuple(round(float(v), 3) for v in extent)
    if key in _IEM_NET_CACHE:
        return _IEM_NET_CACHE[key]
    nets = []
    try:
        import cartopy.io.shapereader as shpreader
        from shapely.geometry import box as _sbox
        xmin, xmax, ymin, ymax = extent
        bx = _sbox(xmin, ymin, xmax, ymax)
        shp = shpreader.natural_earth(resolution='50m', category='cultural',
                                      name='admin_1_states_provinces_lakes')
        found = set()
        for rec in shpreader.Reader(shp).records():
            a = rec.attributes
            if a.get('admin') != 'United States of America':
                continue
            post = (a.get('postal') or '').strip()
            if len(post) == 2 and rec.geometry.intersects(bx):
                found.add(f"{post}_ASOS")
        nets = sorted(found)
    except Exception as e:
        logging.warning(f"IEM network lookup failed ({e}); no archived METARs.")
    _IEM_NET_CACHE[key] = nets
    return nets


def fetch_metar_obs_past(extent, target_dt, window_min=45):
    """Historical METAR surface obs valid nearest `target_dt` inside `extent`,
    in the same dict shape as fetch_metar_obs. Source: the IEM ASOS archive —
    all intersecting state networks in one rate-limit-safe request, a narrow
    ±window_min around the archive hour, keeping each station's single closest
    ob. MSLP is the reported SLP where present, else reduced from the QNH
    altimeter (low elevations only), exactly like the live path. Returns [] on
    any failure so the frame falls back to the pure RAP/HRRR/RTMA blend."""
    import csv as _csv
    nets = _iem_networks_for_extent(extent)
    if not nets:
        return []
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=timezone.utc)
    ckey = (tuple(nets), int(target_dt.timestamp()) // 600, window_min)
    if ckey in _IEM_PAST_CACHE:
        # Register on the cached path too — an animation's later frames reuse
        # this bucket, and a chip that lists METAR on frame 1 and drops it on
        # frame 2 would read as the obs having gone away.
        if _IEM_PAST_CACHE[ckey]:
            fb_banner.note_source('METAR (IEM ARCHIVE)')
        return [dict(o) for o in _IEM_PAST_CACHE[ckey]]
    win = timedelta(minutes=window_min)
    s, e = target_dt - win, target_dt + win
    params = {
        'network': nets, 'data': ['tmpf', 'dwpf', 'mslp', 'alti'],
        'tz': 'UTC', 'format': 'comma', 'latlon': 'yes', 'elev': 'yes',
        'missing': 'M',
        'year1': s.year, 'month1': s.month, 'day1': s.day,
        'hour1': s.hour, 'minute1': s.minute,
        'year2': e.year, 'month2': e.month, 'day2': e.day,
        'hour2': e.hour, 'minute2': e.minute,
    }
    logging.info(f"Fetching archived METARs from IEM ({len(nets)} state "
                 f"networks) near {target_dt:%Y-%m-%d %HZ}...")
    try:
        r = requests.get(_IEM_ASOS_URL, params=params, timeout=120)
        r.raise_for_status()
        rows = [x for x in _csv.reader(io.StringIO(r.text))
                if x and not x[0].startswith('#')]
    except Exception as ex:
        logging.warning(f"IEM archive fetch failed ({ex}); frame renders "
                        f"without METAR obs.")
        return []
    if len(rows) < 2:
        logging.info("IEM archive returned no rows for this hour.")
        _IEM_PAST_CACHE[ckey] = []
        return []
    hdr = rows[0]
    idx = {name: i for i, name in enumerate(hdr)}
    need_cols = ('station', 'valid', 'lon', 'lat', 'elevation',
                 'tmpf', 'dwpf', 'mslp', 'alti')
    if any(c not in idx for c in need_cols):
        logging.warning("IEM archive: unexpected columns; skipping METAR obs.")
        return []
    xmin, xmax, ymin, ymax = extent
    pad_x, pad_y = 0.02 * (xmax - xmin), 0.02 * (ymax - ymin)
    now = datetime.now(timezone.utc)

    def fnum(tok, lo, hi):
        try:
            v = float(tok)
        except (TypeError, ValueError):
            return None
        return v if lo <= v <= hi else None

    best = {}   # station id -> (|Δt| seconds, ob dict)  — keep the closest ob
    for row in rows[1:]:
        if len(row) <= idx['alti']:
            continue
        lat = fnum(row[idx['lat']], ymin, ymax)
        lon = fnum(row[idx['lon']], xmin, xmax)
        if lat is None or lon is None:
            continue
        if not (xmin + pad_x <= lon <= xmax - pad_x
                and ymin + pad_y <= lat <= ymax - pad_y):
            continue
        try:
            vdt = datetime.strptime(
                row[idx['valid']], '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        atmp = fnum(row[idx['tmpf']], -80, 140)            # °F, directly measured
        dewp = fnum(row[idx['dwpf']], -80, 100)            # °F
        elev = fnum(row[idx['elevation']], -500, 6000)     # metres
        low_enough = elev is not None and elev <= _METAR_MSLP_MAX_ELEV_M
        pres = fnum(row[idx['mslp']], 870, 1090)           # hPa, reported SLP
        if pres is not None and not low_enough:
            pres = None                                    # unreliable aloft
        altim = fnum(row[idx['alti']], 25.0, 33.0)         # inHg (QNH)
        if atmp is None and dewp is None and pres is None and altim is None:
            continue                                       # nothing assimilable
        stid = row[idx['station']]
        dsec = abs((vdt - target_dt).total_seconds())
        prev = best.get(stid)
        if prev is not None and prev[0] <= dsec:
            continue
        best[stid] = (dsec, {
            'id': stid, 'lat': lat, 'lon': lon,
            'age_h': (now - vdt).total_seconds() / 3600.0,
            'wdir': None, 'wspd_kt': None, 'pres': pres,
            'atmp_f': atmp, 'dewp_f': dewp, 'wtmp_f': None,
            '_altim_inhg': altim if low_enough else None,
            '_elev_m': elev,
        })
    obs = [rec for _, rec in best.values()]
    _derive_mslp_from_altimeter(obs)
    for o in obs:
        o.pop('_altim_inhg', None); o.pop('_elev_m', None)
    logging.info(f"IEM archive METARs: {len(obs)} stations near "
                 f"{target_dt:%Y-%m-%d %HZ} (±{window_min} min).")
    _IEM_PAST_CACHE[ckey] = [dict(o) for o in obs]
    if obs:
        fb_banner.note_source('METAR (IEM ARCHIVE)')
    return obs


def ingest_metar_obs(grid_y, grid_x, g_temp, g_dp, g_p, w_water=None, extent=None):
    """Fetch → QC → assimilate METAR land obs into the blend grids IN PLACE,
    the land twin of ingest_buoy_obs. Corrections are scaled by the LAND
    weight (1 − water), with a tighter Cressman footprint than the buoys
    (sigma 45 km / cutoff 150 km) because the land network is dense and we
    want to sharpen mesoscale gradients, not smear them. Returns the QC'd
    obs list (never plotted — always masked); [] when disabled (--no-metars)
    or anything fails, so the chart falls back to the pure blend exactly as
    before. Under --past the obs come from the IEM archive (fetch_metar_obs
    delegates); `w_water` is shared from ingest_surface_obs."""
    if not _METAR_OBS:
        return []
    try:
        obs = fetch_metar_obs(extent if extent is not None else EXTENT)
        if not obs:
            return []
        if w_water is None:
            w_water = _water_weight(grid_y, grid_x)
        if w_water is None:
            logging.info("METAR assimilation skipped: land mask unavailable.")
            return obs
        w_land = np.clip(1.0 - w_water, 0.0, 1.0).astype(np.float32)
        qc_buoy_obs(obs, grid_y, grid_x, g_temp, g_dp, g_p, w_land,
                    flag_key='_land', source_label='METAR')
        used = apply_buoy_corrections(
            grid_y, grid_x,
            ((g_temp, '_t_res', '2m temp (F)'),
             (g_dp,   '_d_res', '2m dewpoint (F)'),
             (g_p,    '_p_res', 'MSLP (hPa)')),
            obs, sigma_km=45.0, cutoff_km=150.0,
            w_water=w_land, flag_key='_land')
        for label, (n, mx) in used.items():
            logging.info(f"METAR assimilation: {label} corrected with "
                         f"{n} obs, max adjustment {mx:.1f}.")
        return obs
    except Exception as e:
        logging.error(f"METAR ingest failed; rendering without METAR "
                      f"corrections: {e}")
        return []


def ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=None):
    """Run both surface-obs assimilation passes — NDBC buoys over water and
    METARs over land — into the blend grids IN PLACE, sharing one Natural-Earth
    water mask between them (it is the only expensive part). This is what the
    mslp/tempgrad surface analysis and the surfrh/surfdew products call so all
    of them carry the same obs-corrected fields.

    Returns (buoy_obs, metar_obs), both QC'd. Neither is PLOTTED by default --
    the obs go into the grids, not onto the chart -- but both are handed back
    because the layers that DO draw them must not re-fetch. The METAR list in
    particular is the ~10 MB global AWC cache: the temperature stamps read the
    list this pass already pulled and QC'd, so a stamped number and the fill
    under it come from the same ob, and a sensor whose temperature QC nulled is
    not stamped at all.

    `extent` (lon_min, lon_max, lat_min, lat_max) defaults to the module EXTENT
    (CONUS). The GFS-only regional adapters (Europe / Atlantic / WPac / AU /
    Mideast / Antarctica) pass THEIR box so the obs fetch is filtered to the
    region — the global METAR cache and Natural-Earth mask work for any of
    them, and buoys/METARs simply no-op where the network has no coverage.
    All the adapter extents share the feeds' -180..180 longitude convention
    (positive-east ≤ 180, straddling 0, or negative), none cross the dateline,
    so the plain bbox filter is correct without any longitude wrapping."""
    # Build the (moderately expensive, now cached) water mask once and share
    # it; both passes fall back to computing their own if this is None.
    # _water_weight is internally defensive — it returns None rather than
    # raising. Both feeds now have archives (METAR → IEM, buoy → NDBC
    # realtime2), so the mask is needed whenever either ingestion is on,
    # live or --past.
    build_mask = _METAR_OBS or _BUOY_OBS
    w_water = _water_weight(grid_y, grid_x) if build_mask else None
    buoy_obs = ingest_buoy_obs(grid_y, grid_x, g_temp, g_dp, g_p,
                               w_water=w_water, extent=extent)
    metar_obs = ingest_metar_obs(grid_y, grid_x, g_temp, g_dp, g_p,
                                 w_water=w_water, extent=extent)
    return buoy_obs, metar_obs


# Debug sink for the synthetic-axis test harness: when a test binds this to a
# list, every KEPT axis appends {'kind': 'TROUGH'|'RIDGE', 'pts': [(lon, lat)...]}
# — placement is assertable, which the (trough_count, ridge_count) return isn't.
_AXES_DEBUG_SINK = None

# Along-flow probe offsets (EARTH km) for the bounded-domain crest/valley
# snap (_snap_pt): every 30 km out to +-900, the scale of a broad ridge dome.
_SNAP_OFFS = np.arange(-900.0, 900.0 + 30.0, 30.0)


def draw_shortwave_axes(ax, grid_x, grid_y, u, v, hgt, level, variable,
                        # --- Physical scales (km / m / m^-1 — no cell units) ---
                        smooth_km=250.0,
                        kappa0=1.0 / 2.5e6,          # 1/(2500 km) turning radius —
                        # generous on purpose: broad planetary ridges turn gently
                        # (radius > 1500 km) yet carry the deepest axes on the map;
                        # the flank-depth gate below does the significance filtering.
                        longwave_km=1500.0,          # detrend switch: truthy =
                        # bounded (non-wrapping) domains detect on the zonal-mean
                        # EDDY z' = z − rowmean_lat(z), the same field the
                        # wrapped/polar path uses. (Historically this was the
                        # scale of a Gaussian high-pass — that kernel is one-sided
                        # at the data boundary, and the poleward height drop
                        # biased the residual into phantom rim axes that
                        # out-scored every real wave; a per-latitude mean has no
                        # kernel and no edge bias, so the magnitude is now
                        # unused.) None/0 disables it (raw synoptic axes).
                        trace_step_km=25.0,
                        min_len_km=500.0,
                        min_area_km2=150000.0,
                        max_axes=6,
                        min_seed_lat=None,
                        seed_lat_only=False,         # True = min_seed_lat gates
                        # SEEDS only (spine + closed-centre): junk subtropical
                        # shear axes never start, but a legitimately-seeded
                        # trough may still dig/anchor equatorward of the floor.
                        # False keeps the tropical adapters' belt contract: no
                        # DRAWN pixel below the floor (TWD overlay owns it).
                        min_depth_m=None, debug_rejects=False,
                        tc_suppress=False,
                        tc_vort_thresh=8.0,          # x1e-5 s^-1, compute_vorticity units
                        tc_exclusion_radius_km=900.0,
                        key_into=None):              # collect the key's handles
                        # instead of drawing a corner legend (the CONUS engine
                        # puts them in the band under the map -- draw_key_band).
                        # Adapters that don't pass it keep the in-map legend.
    """Trough & Ridge axes from the HEIGHT FIELD's contour curvature, detected
    on a CONFORMAL STEREOGRAPHIC WORKING PLANE (the polar_vorticity pattern).

    v1 ran the whole pipeline in lat/lon degree space with cos-lat patches
    (cos_mid smoothing/dedup/PCA, degree-stepped traces). Fine mid-latitude,
    catastrophic on the round polar charts: meridian convergence made the
    smoothing anisotropic (noisy κ), the cos_mid dedup overestimated east-west
    separation (duplicate parallel axes survived), a trace that lost the κ
    spine marched down ±∇z — which on a polar disc points ~equatorward
    everywhere — drawing dead-straight meridional 'spoke' ridges, the ±180
    column edge clipped any axis touching the dateline, and rows poleward of
    80° had to be culled outright. v2 resamples z onto a regular km grid in a
    stereographic plane (centred on the pole for wrapping/polar domains, on
    the domain centroid otherwise): the pole is a regular interior point, the
    dateline seam vanishes (cyclic-padded sampling), Euclidean steps replace
    every cos-lat correction, and a numerically-measured local map-scale m
    (plane km per earth km, isotropic because the map is conformal) keeps all
    km-denominated gates earth-true: κ_earth = κ_plane·m, len_earth = Σseg/m.

    Method (Schemm/Rüdisühli/Sprenger 2020-style, numpy/scipy only):
      1. Smooth z at ~smooth_km — the synoptic field the drawn contours show.
         Detection then runs on the zonal-mean EDDY z' = z − rowmean_lat(z)
         (wrapped domains subtract it at the source grid, bounded domains per
         plane node from the source-row profile — see longwave_km above);
         the FULL smoothed field is kept alongside for the depth gate.
      2. Signed isoline curvature κ = (zxx·zy² − 2·zx·zy·zxy + zyy·zx²)/|∇z|³
         on the plane. κ > 0 on height VALLEYS (troughs), κ < 0 on crests
         (ridges) — hemisphere-independent (zy enters squared).
      3. Closed lows/highs found FIRST by flood-fill closure (connected region
         within half a contour interval of the extremum, touching neither the
         plane edge nor missing data). They ANCHOR axes, hand-analysis style.
      4. ndimage.label the trough/ridge curvature blobs; small blobs dropped
         by earth-area (edge-touching blobs skip the area gate but face a
         stricter depth gate — sectors legitimately clip waves).
      5. One axis per blob: seed at the blob's |κ| maximum and integrate ±∇z
         in trace_step_km (earth) steps, re-centring each step on the local κ
         ridge. Terminate where |κ| falls below kappa0/2, |∇z| dies, the data
         ends, or a matching closed centre is reached.
      6. Gate by physical significance: arc length ≥ min_len_km AND cross-axis
         flank amplitude ≥ 40% of the plotted contour interval. Flanks are
         sampled ±300/±500 (bounded domains also ±800) earth-km perpendicular
         on the FULL smoothed field — the gate judges what the viewer's
         contours show; the eddy residual keeps only a dozen metres of a
         broad ridge's amplitude and once depth-gated away every ridge on
         the CONUS map.
      7. Dedup overlapping same-kind axes (keep the deeper), cap at max_axes.
         Bounded domains soften this two ways a hand analyst would: a kept
         axis mostly contained in a much longer candidate adopts the longer
         geometry, and same-kind axes that merely TOUCH (two arms meeting at
         a shared parent low) both survive when the candidate's bulk runs
         >400 km from the kept axis.

    tc_suppress (for the TC-basin adapters): a closed low whose smoothed
    relative vorticity — via the module-global compute_vorticity, so the
    SH adapters' cyclonic-positive patch is honoured — reaches tc_vort_thresh
    is a tropical cyclone, not a shortwave: it neither anchors nor seeds axes,
    κ is zeroed within tc_exclusion_radius_km of its centre, and traced axes
    are trimmed at that radius. Default off (CONUS/polar behaviour unchanged).

    u/v are accepted for call-site compatibility (PVA shading + the TC gate)
    but do not steer placement: axes land on the height trough the viewer
    sees. `level` (Pa) sets the plotted contour interval (60 m at 500 hPa,
    40 m at 700 hPa) used by the closure and depth gates. min_seed_lat floors
    seed |latitude| (monsoon-trough country on regional adapters); with
    seed_lat_only=True it stops only the SEEDING (the native CONUS chart
    floors junk subtropical shear axes at 28N without clipping real southward
    digs — see the generate_upper_air_map call site). Lat rows
    and lon columns may arrive in either order (sorted internally); NaN holes
    in hgt (e.g. rh700's high-terrain mask) read as missing data the axes
    stop at. Returns (trough_count, ridge_count)."""
    from scipy.ndimage import (label as ndi_label, minimum_filter,
                               maximum_filter, binary_dilation)
    from scipy.interpolate import RegularGridInterpolator
    import matplotlib.lines as mlines

    print("\n" + "=" * 50)
    print(" 🌀 SHORTWAVE AXES (plane height-curvature spine)")
    print("=" * 50)

    # --- PVA shading (vorticity maps only) — shortwave energy (unchanged;
    #     rectangular lat/lon assumption, so polar callers pass 'height') ---
    if variable == 'vorticity':
        try:
            vort = compute_vorticity(u, v, grid_y, grid_x)
            vort_adv = compute_advection(vort, u, v, grid_y, grid_x) * 1e4
            pva = np.where((vort_adv > 2) & (vort > 0), vort_adv, np.nan)
            if np.nanmax(vort_adv) > 2.0:
                ax.contourf(grid_x, grid_y, pva, levels=[2, 5, 10, 20],
                            colors=['#FFFF00', '#FFA500', '#FF0000', '#8B0000'],
                            alpha=0.35, zorder=3.5)
                print("  ✅ Plotted PVA shading (Shortwave Energy).")
        except Exception as _pe:
            # same never-cost-the-render contract as the detection scope
            fb_softfail.note("PVA shading", _pe)
            print(f"  ⚠️ PVA shading skipped ({_pe}).")

    KM_PER_DEG = 111.32
    pc = ccrs.PlateCarree()

    def _detect_axes():
        """Whole detection pipeline in a guarded scope: an overlay must
        never cost the map product itself (generate_upper_air_map catches
        escaped exceptions by DROPPING the entire render)."""
        # === 0. Source grid prep: 1-D ascending axes + matching field flips ===
        lat_src = np.asarray(grid_y, float)[:, 0]
        lon_src = np.asarray(grid_x, float)[0, :]
        flip_lat = lat_src[0] > lat_src[-1]
        flip_lon = lon_src[0] > lon_src[-1]
        if flip_lat:
            lat_src = lat_src[::-1]
        if flip_lon:
            lon_src = lon_src[::-1]
        dlat = float(np.mean(np.diff(lat_src)))
        dlon = float(np.mean(np.diff(lon_src)))
        lon_span = float(lon_src[-1] - lon_src[0])
        wraps = lon_span >= 360.0 - 2.5 * dlon
        # arange(-180, 180+res) carries ±180 twice — same meridian, drop one
        drop_dup_col = wraps and lon_span >= 360.0 - 0.5 * dlon
        if drop_dup_col:
            lon_src = lon_src[:-1]

        def _prep(a):
            a = np.asarray(a, float)
            if flip_lat:
                a = a[::-1, :]
            if flip_lon:
                a = a[:, ::-1]
            if drop_dup_col:
                a = a[:, :-1]
            return a

        z_src = _prep(hgt)
        if wraps:
            # Hemispheric (polar-cap) domain: detect on the EDDY height,
            # z' = z − zonal mean. Around a polar vortex every full-field
            # contour closes cyclonically, so isoline curvature is κ > 0
            # over the whole interior — the trough mask degenerates into one
            # annulus, ridges only survive at the disc rim, and rim-riding
            # fakes score huge flank depth off the radial vortex gradient.
            # The eddy field is what a hand analyst reads through the vortex:
            # its valleys/crests ARE the wave axes, and the axis positions
            # coincide with the full-field contour kinks the viewer sees.
            # (Manual row mean: nanmean warns on all-NaN rows, which the
            # antarctic rh700 plateau mask produces at every lon poleward
            # of ~75S. All-NaN rows subtract 0 and stay NaN.)
            zfin = np.isfinite(z_src)
            cnt = zfin.sum(axis=1, keepdims=True)
            zsum = np.where(zfin, z_src, 0.0).sum(axis=1, keepdims=True)
            z_src = z_src - np.where(cnt > 0, zsum / np.maximum(cnt, 1), 0.0)

        vort_src = None
        if tc_suppress:
            # module-global lookup on purpose: the SH adapters patch
            # wm.compute_vorticity cyclonic-positive, and the TC gate must
            # see cyclones as POSITIVE in both hemispheres. A vorticity
            # failure degrades to gate-off WITH a warning — silently losing
            # either the gate or (worse) every axis defeats the knob.
            try:
                vort_src = _prep(compute_vorticity(np.asarray(u, float),
                                                   np.asarray(v, float),
                                                   grid_y, grid_x))
                if not np.isfinite(vort_src).any():
                    print("  ⚠️ tc_suppress: vorticity all-NaN — TC gate OFF "
                          "(axes may cross tropical cyclones).")
                    vort_src = None
            except Exception as _tce:
                print(f"  ⚠️ tc_suppress: vorticity failed ({_tce}) — TC "
                      f"gate OFF (axes may cross tropical cyclones).")
                vort_src = None

        # --- Westerlies reference profile (bounded domains): the drawn
        # axes are WAVES IN THE WESTERLIES, and the products' junk class
        # (subtropical highs, TUTT blobs, monsoon structure) lives where
        # the background zonal flow dies. Row-mean u by TRUE latitude row
        # (like the z detrend), lightly smoothed; the gate below compares
        # an axis' best row against the domain's westerly maximum, so the
        # criterion is unit-free and hemisphere-symmetric. NB a WARM-CORE
        # temperature test was tried for this first and measured USELESS
        # at-level: the 700 Gulf high is 0.75 K COLD-core against its
        # annulus (maritime air beside the baking TX plateau) while the
        # legitimate 500 CO dome is +1.3 K WARM-core — same-level dT
        # separates the wrong way around.
        u_row_lat = u_row_prof = None
        u_ref = 0.0
        if not wraps:
            try:
                us_ = _prep(np.asarray(u, float))
                ufin_ = np.isfinite(us_)
                ucnt_ = ufin_.sum(axis=1)
                usum_ = np.where(ufin_, us_, 0.0).sum(axis=1)
                pu_ = np.where(ucnt_ > 0, usum_ / np.maximum(ucnt_, 1),
                               np.nan)
                oku_ = np.isfinite(pu_)
                if oku_.sum() >= 8:
                    pu_[oku_] = gaussian_filter(pu_[oku_], sigma=3.0,
                                                mode='nearest')
                    u_row_lat, u_row_prof = lat_src[oku_], pu_[oku_]
                    u_ref = float(np.nanmax(u_row_prof))
            except Exception:
                u_row_lat = u_row_prof = None
                u_ref = 0.0

        # === 1. Conformal working plane ===
        lat_c = 0.5 * (lat_src[0] + lat_src[-1])
        lon_c = 0.5 * (lon_src[0] + lon_src[-1])
        if wraps or float(np.max(np.abs(lat_src))) > 82.0:
            # polar / dateline-wrapping domain: centre the plane ON the pole
            work = ccrs.Stereographic(central_latitude=90.0 if lat_c >= 0
                                      else -90.0, central_longitude=0.0)
        else:
            work = ccrs.Stereographic(
                central_latitude=float(np.clip(lat_c, -89.0, 89.0)),
                central_longitude=float(lon_c))

        # === 2. Regular plane grid (km) covering the data ===
        LO, LA = np.meshgrid(lon_src, lat_src)
        P = work.transform_points(pc, LO, LA)
        okP = np.isfinite(P[..., 0]) & np.isfinite(P[..., 1])
        cell_src_km = KM_PER_DEG * dlat
        xmin = float(np.min(P[..., 0][okP])) / 1000.0
        xmax = float(np.max(P[..., 0][okP])) / 1000.0
        ymin = float(np.min(P[..., 1][okP])) / 1000.0
        ymax = float(np.max(P[..., 1][okP])) / 1000.0
        span = max(xmax - xmin, ymax - ymin)
        dstep = max(cell_src_km, span / 640.0)      # cap the plane ~640²
        xs = np.arange(xmin, xmax + dstep, dstep)
        ys = np.arange(ymin, ymax + dstep, dstep)
        GX, GY = np.meshgrid(xs, ys)
        pny, pnx = GX.shape

        # plane nodes back to lon/lat (NaN where the node leaves the globe)
        Q = pc.transform_points(work, GX * 1000.0, GY * 1000.0)
        plon, plat = Q[..., 0], Q[..., 1]
        pok = np.isfinite(plon) & np.isfinite(plat)

        # === 3. Sample source fields at plane nodes (seam-free when wrapped) ===
        if wraps:
            npad = 4
            lon_i = np.concatenate([lon_src[-npad:] - 360.0, lon_src,
                                    lon_src[:npad] + 360.0])

            def _ext(a):
                return np.concatenate([a[:, -npad:], a, a[:, :npad]], axis=1)
        else:
            lon_i = lon_src

            def _ext(a):
                return a

        def _sample(field):
            I = RegularGridInterpolator((lat_src, lon_i), _ext(field),
                                        bounds_error=False, fill_value=np.nan)
            out = np.full(GX.shape, np.nan)
            qlon = plon[pok]
            qlat = plat[pok]
            if wraps:
                qlon = lon_src[0] + ((qlon - lon_src[0]) % 360.0)
                # ICON-regrid cap grids stop at ±89.90 — without this clamp
                # the plane node AT the pole samples NaN, and that one hole
                # dilates into a ~100 km κ dead-zone that can reject the
                # displaced-vortex eddy low's closure (the most common
                # arctic regime). The field is single-valued at the pole to
                # within noise, so nearest-row sampling is exact enough.
                if lat_src[-1] >= 89.0:
                    qlat = np.minimum(qlat, lat_src[-1])
                if lat_src[0] <= -89.0:
                    qlat = np.maximum(qlat, lat_src[0])
            out[pok] = I(np.column_stack([qlat, qlon]))
            return out

        z_p = _sample(z_src)
        valid = np.isfinite(z_p)
        if valid.sum() < 400:
            print("  ❌ Too little valid height data on the working plane.")
            return [], work, 1.0

        # === 4. Local map scale m = plane km per earth km (conformal ⇒
        #     isotropic), measured numerically like polar_vorticity: an
        #     eps-degree meridian step is KM_PER_DEG*eps on earth. Stepping
        #     EQUATORWARD keeps |lat±eps| ≤ 90 at the pole node. ===
        eps = 1e-3
        m = np.full(GX.shape, np.nan)
        latq = plat[pok] - eps * np.where(plat[pok] >= 0.0, 1.0, -1.0)
        Pn = work.transform_points(pc, plon[pok], latq)
        m[pok] = np.hypot(Pn[:, 0] / 1000.0 - GX[pok],
                          Pn[:, 1] / 1000.0 - GY[pok]) / (KM_PER_DEG * eps)
        mmed = float(np.nanmedian(m[valid]))
        m = np.where(np.isfinite(m) & (m > 0.05), m, mmed)
        I_m = RegularGridInterpolator((ys, xs), m, bounds_error=False,
                                      fill_value=mmed)

        # Plotted contour interval (m) — the display-derived significance scale.
        cint = 60.0 if level <= 50000 else 40.0
        # NB: bind a NEW name — rebinding the min_depth_m parameter inside this
        # nested scope would make it local and the read above an UnboundLocalError.
        depth_floor = 0.4 * cint if min_depth_m is None else float(min_depth_m)
        k0 = kappa0 * 1000.0                 # param is 1/m; plane works in km

        # === 5. Smoothed height + signed contour curvature on the plane.
        #     NORMALIZED (NaN-aware) smoothing: G(z·w)/G(w) with w=valid.
        #     A plain fill-then-smooth manufactures phantom curvature rings
        #     and fake closed centres all along the data boundary (the plane
        #     bbox of a lat/lon quad has big empty corners) — near the edge
        #     this instead degrades gracefully to a one-sided estimate. ===
        sig = min(smooth_km * mmed / dstep, pny / 8.0, pnx / 8.0)
        w_val = valid.astype(float)
        zw = gaussian_filter(np.where(valid, z_p, 0.0), sigma=sig)
        ww = gaussian_filter(w_val, sigma=sig)
        with np.errstate(invalid='ignore', divide='ignore'):
            z_s = np.where(ww > 0.02, zw / np.maximum(ww, 1e-9), np.nan)
        # Bounded (non-wrapping) domains detect on the ZONAL-MEAN EDDY, the
        # same field the wrapped/polar path uses: z' = z − rowmean_lat(z).
        # This replaces the old ~longwave_km Gaussian high-pass, which was
        # structurally biased at the data boundary — the one-sided kernel
        # there averages interior points only, and since 500-hPa heights drop
        # poleward on every chart, the residual grew a phantom trough valley
        # along the poleward rim and a phantom ridge crest along the
        # equatorward rim whose κ spines out-scored every real wave (the
        # v2.0 engine drew those rim fakes and depth-gated away the real
        # axes). A per-latitude mean has no kernel and no edge: it is exactly
        # as trustworthy at the rim as in the interior, it cannot manufacture
        # curvature (each row loses a constant), and it splits same-latitude
        # ridge/trough pairs into crest/valley eddies a hand analyst would
        # mark. The row-mean profile comes from the SOURCE grid (true
        # latitude rows — plane rows bow across latitudes on a wide domain),
        # is lightly smoothed in lat so its own noise can't inject κ, and is
        # subtracted at each plane node by latitude. z_disp keeps the full
        # smoothed field for the display-derived flank-depth gate.
        z_disp = z_s          # full smoothed field — what the drawn contours show
        detrended = wraps
        if not wraps and longwave_km:   # falsy longwave_km = raw synoptic axes
            zfin_b = np.isfinite(z_src)
            cnt_b = zfin_b.sum(axis=1)
            zsum_b = np.where(zfin_b, z_src, 0.0).sum(axis=1)
            prof = np.where(cnt_b > 0, zsum_b / np.maximum(cnt_b, 1), np.nan)
            okp = np.isfinite(prof)
            if okp.sum() >= 8:
                prof_s = prof.copy()
                prof_s[okp] = gaussian_filter(prof[okp], sigma=3.0,
                                              mode='nearest')
                f_lat = np.interp(np.where(np.isfinite(plat), plat, lat_src[0]),
                                  lat_src[okp], prof_s[okp])
                z_s = z_s - np.where(pok, f_lat, 0.0)
                detrended = True
        zx = np.gradient(z_s, dstep, axis=1)
        zy = np.gradient(z_s, dstep, axis=0)
        zxx = np.gradient(zx, dstep, axis=1)
        zyy = np.gradient(zy, dstep, axis=0)
        zxy = np.gradient(zx, dstep, axis=0)
        g2 = zx ** 2 + zy ** 2
        gmag = np.sqrt(g2)
        g_floor = 0.1 * float(np.nanmedian(gmag[valid]))   # self-scaling
        with np.errstate(invalid='ignore'):
            kappa = (zxx * zy ** 2 - 2.0 * zx * zy * zxy + zyy * zx ** 2) \
                / np.maximum(g2, g_floor ** 2) ** 1.5
        kappa *= m                            # κ_earth = κ_plane · m  (1/km)
        kappa[~np.isfinite(kappa)] = 0.0      # NaN halo outside the data
        with np.errstate(invalid='ignore'):
            kappa[gmag < g_floor] = 0.0       # κ undefined where contours vanish
        near_bad = binary_dilation(~valid, iterations=3)
        kappa[near_bad] = 0.0                 # one-sided-gradient guard band
        kappa[:2, :] = kappa[-2:, :] = 0.0
        kappa[:, :2] = kappa[:, -2:] = 0.0

        # TC vorticity on the plane (smoothed ~100 earth-km), for the gate
        vort_p = None
        if tc_suppress and vort_src is not None:
            vort_p = _sample(np.where(np.isfinite(vort_src), vort_src, 0.0))
            vort_p = gaussian_filter(np.nan_to_num(vort_p),
                                     sigma=max(100.0 * mmed / dstep, 1.0))

        # === 6. Closed lows / highs by flood-fill closure ===
        ext_win = max(int(round(450.0 * mmed / dstep)), 3)
        closed_regions = []      # (kind, cx_km, cy_km, center_lat, mask)
        tc_centers = []          # (cx_km, cy_km, radius_plane_km)
        closed_mask_any = np.zeros_like(z_s, dtype=bool)
        edge_zone = np.zeros_like(z_s, dtype=bool)
        edge_zone[:3, :] = edge_zone[-3:, :] = True
        edge_zone[:, :3] = edge_zone[:, -3:] = True
        edge_zone |= binary_dilation(~valid, iterations=3)
        for kind, extremum in (('low', minimum_filter(z_s, size=ext_win)),
                               ('high', maximum_filter(z_s, size=ext_win))):
            # `seen` marks each candidate's own TIED-EXTREMUM plateau, so a flat
            # region of equal cells can't re-run the flood fill per cell —
            # but it must NOT blanket the whole flooded region (a weak
            # edge-touching maximum floods every real high on the map).
            # Deepest-first so dominant centres claim their interiors.
            seen = np.zeros_like(z_s, dtype=bool)
            cand = np.argwhere((z_s == extremum) & valid)
            order = np.argsort((1 if kind == 'low' else -1)
                               * z_s[cand[:, 0], cand[:, 1]])
            for j, i in cand[order]:
                if seen[j, i] or closed_mask_any[j, i]:
                    continue
                thr = z_s[j, i] + 0.5 * cint if kind == 'low' \
                    else z_s[j, i] - 0.5 * cint
                region = (z_s <= thr) if kind == 'low' else (z_s >= thr)
                lbl, _n = ndi_label(region)
                reg = (lbl == lbl[j, i])
                seen |= reg & (z_s == z_s[j, i])
                if (reg[0, :].any() or reg[-1, :].any() or reg[:, 0].any()
                        or reg[:, -1].any() or (reg & near_bad).any()):
                    continue                  # open wave / runs into missing data
                clat_c = float(plat[j, i])
                clon_c = float(plon[j, i])
                if kind == 'high' and u_row_prof is not None \
                        and u_ref > 0.0 and float(np.interp(
                            clat_c, u_row_lat, u_row_prof)) < 0.25 * u_ref:
                    # Barotropic (subtropical-belt) closed high: closed
                    # 3200/5880-class highs whose centre row carries <25%
                    # of the domain's westerly maximum ARE the subtropical
                    # high, not a wave crest — no axes through them (Evan:
                    # nothing barotropic; the 700 NW-Gulf 3200 high kept
                    # sprouting a ridge stub). Same suppression machinery
                    # as a TC: no anchor, no seeds, κ zeroed and axes
                    # trimmed within the disc. A warm-core temperature
                    # test was measured and rejected (see the westerlies-
                    # profile comment); midlat blocking highs keep their
                    # anchors — their latitude rows stay westerly.
                    m_c = float(m[j, i])
                    tc_centers.append((float(GX[j, i]), float(GY[j, i]),
                                       700.0 * m_c))
                    closed_mask_any |= reg
                    print(f"  🏝️ barotropic high @ ({clat_c:.1f}N, "
                          f"{abs(clon_c):.1f}"
                          f"{'E' if clon_c >= 0 else 'W'}) — suppressing "
                          f"axes within 700 km")
                    continue
                if vort_p is not None and kind == 'low' \
                        and float(np.nanmax(vort_p[reg])) >= tc_vort_thresh:
                    # tropical cyclone: no anchor, no seeds, κ veto zone
                    m_c = float(m[j, i])
                    tc_centers.append((float(GX[j, i]), float(GY[j, i]),
                                       tc_exclusion_radius_km * m_c))
                    closed_mask_any |= reg
                    print(f"  🌀 TC-class low @ ({clat_c:.1f}, {clon_c:.1f}) "
                          f"— suppressing axes within "
                          f"{tc_exclusion_radius_km:.0f} km")
                    continue
                closed_regions.append((kind, float(GX[j, i]), float(GY[j, i]),
                                       clat_c, reg))
                closed_mask_any |= reg
                print(f"  ⭕ closed {kind:4s} @ ({clat_c:.1f}N, "
                      f"{abs(clon_c):.1f}{'E' if clon_c >= 0 else 'W'}) "
                      f"— will anchor axes")
        for cx, cy, rad in tc_centers:
            kappa[((GX - cx) ** 2 + (GY - cy) ** 2) <= rad ** 2] = 0.0

        def _tc_trim(pts):
            """Cut a traced axis where it enters a TC exclusion disc — keep
            the longest run outside every disc."""
            if not tc_centers or not pts:
                return pts
            Pp = np.asarray(pts)
            bad = np.zeros(len(Pp), dtype=bool)
            for cx, cy, rad in tc_centers:
                bad |= np.hypot(Pp[:, 0] - cx, Pp[:, 1] - cy) < rad
            if not bad.any():
                return pts
            best, run, start = (0, 0), 0, 0
            for idx in range(len(Pp) + 1):
                if idx < len(Pp) and not bad[idx]:
                    if run == 0:
                        start = idx
                    run += 1
                    if run > best[1] - best[0]:
                        best = (start, start + run)
                else:
                    run = 0
            return [tuple(p) for p in Pp[best[0]:best[1]]]

        # === 7. Curvature blobs → seeds ===
        eight = np.ones((3, 3), dtype=bool)
        cell_area = (dstep / m) ** 2          # earth km² per plane cell
        seed_lat_ok = np.ones_like(z_s, dtype=bool)
        if min_seed_lat is not None:
            with np.errstate(invalid='ignore'):
                seed_lat_ok = np.abs(np.nan_to_num(plat)) >= float(min_seed_lat)

        axes_found = []          # dicts: kind, pts (plane km), depth, len
        nzk = kappa[kappa != 0]
        kap_pct = np.percentile(np.abs(nzk), [50, 90, 99]) if nzk.size else [0, 0, 0]
        print(f"  |κ| percentiles 50/90/99: {kap_pct[0]:.2e}/{kap_pct[1]:.2e}/"
              f"{kap_pct[2]:.2e} (threshold {k0:.2e} /km)")

        _rgi = dict(bounds_error=False, fill_value=None)
        I_zx = RegularGridInterpolator((ys, xs), zx, **_rgi)
        I_zy = RegularGridInterpolator((ys, xs), zy, **_rgi)
        I_kap = RegularGridInterpolator((ys, xs), kappa, **_rgi)
        # NaN (not extrapolation) outside the data: an off-domain flank sample
        # must not poison the min-flank depth (nanmin falls back to the valid
        # side); the trace also stops when z_s goes NaN under it.
        I_zs = RegularGridInterpolator((ys, xs), np.where(valid, z_s, np.nan),
                                       bounds_error=False, fill_value=np.nan)
        # Flank depth judges DISPLAY significance, so it samples the FULL
        # smoothed field the drawn contours show — not the high-passed
        # residual. A broad ridge (the viewer's most obvious feature) keeps
        # only a ~dozen metres of residual amplitude at ±300/500 km once the
        # longwave background is subtracted, so gating depth on the residual
        # rejected every ridge on the map against a floor (0.4·cint) derived
        # from the FULL field's contour interval. Tracing/κ stay residual.
        I_zdep = RegularGridInterpolator((ys, xs),
                                         np.where(valid, z_disp, np.nan),
                                         bounds_error=False, fill_value=np.nan) \
            if not wraps else I_zs
        # Earth-km distance to the nearest data/plane boundary (zero-pad
        # so the outer rim counts as boundary) — the drawn-point margin
        # trim below samples it. ALL domains: originally bounded-only, but
        # on the polar discs the >2800 m plateau mask is a data boundary
        # too, and with no margin the 700 rh chart drew a trough riding
        # the mask edge from ~85S out to the 60E rim — half its flank
        # evidence underground (Evan: "the heights don't match up... the
        # whole point of discarding the data where it's blank"). The
        # disc's outer rim gets the same 120-km haircut, which also
        # shrinks edge-clipped rim stubs.
        from scipy.ndimage import distance_transform_edt
        dist_cells = distance_transform_edt(
            np.pad(valid, 1, constant_values=False))[1:-1, 1:-1]
        I_edge = RegularGridInterpolator(
            (ys, xs), dist_cells * dstep / np.maximum(m, 0.05),
            bounds_error=False, fill_value=0.0)
        # Distance to INTERIOR data holes only (invalid regions that touch
        # the plane border are the chart frame — a real wave clipped by the
        # frame keeps its one-sided flank concession; an interior hole is a
        # PHYSICAL mask, e.g. rh700's >2800 m plateau/terrain, and axes
        # must keep a full flank-probe's clearance from it — the antarctic
        # rh700 chart drew a 'trough' hugging the mask whose poleward
        # flank was literally underground).
        I_hole = None
        inv_lbl, inv_n = ndi_label(~valid)
        if inv_n:
            border_ids = set(np.unique(np.concatenate([
                inv_lbl[0, :], inv_lbl[-1, :],
                inv_lbl[:, 0], inv_lbl[:, -1]]))) - {0}
            interior = (~valid) & ~np.isin(inv_lbl, sorted(border_ids))
            if interior.any():
                dh = distance_transform_edt(~interior)
                I_hole = RegularGridInterpolator(
                    (ys, xs), dh * dstep / np.maximum(m, 0.05),
                    bounds_error=False, fill_value=0.0)
        I_lat = RegularGridInterpolator((ys, xs),
                                        np.where(np.isfinite(plat), plat, 0.0),
                                        bounds_error=False, fill_value=0.0)

        # --- Local EAST direction field (bounded domains) for the RIDGE
        #     crest-snap below. The snap frame is ZONAL by construction: the
        #     bounded-domain detection field is the zonal-mean eddy
        #     z' = z − rowmean_lat(z), so "the crest" means the z' maximum
        #     along its latitude row — which is also the geostrophic v = 0
        #     locus (v ∝ ∂z/∂x), the line a hand analyst marks. A wind-based
        #     steering frame was tried first and rejected: at any smoothing
        #     that leaves synoptic structure, the broad ridge's OWN rotation
        #     dominates ŝ on its flanks (southerlies up the west shoulder),
        #     so flank points walked ALONG the crest instead of across it
        #     and the snapped axis shattered into sub-min_len fragments. ---
        I_sx = I_sy = None
        if not wraps:
            e_x = np.full(GX.shape, 1.0)
            e_y = np.zeros(GX.shape)
            Pe = work.transform_points(pc, plon[pok] + eps, plat[pok])
            ex_v = Pe[:, 0] / 1000.0 - GX[pok]
            ey_v = Pe[:, 1] / 1000.0 - GY[pok]
            en_v = np.hypot(ex_v, ey_v)
            ok_e = np.isfinite(en_v) & (en_v > 1e-12)
            e_x[pok] = np.where(ok_e, ex_v / np.where(ok_e, en_v, 1.0), 1.0)
            e_y[pok] = np.where(ok_e, ey_v / np.where(ok_e, en_v, 1.0), 0.0)
            I_sx = RegularGridInterpolator((ys, xs), e_x, **_rgi)
            I_sy = RegularGridInterpolator((ys, xs), e_y, **_rgi)

        def _snap_pt(x_, y_, sgn):
            """Snap one point onto the nearest z_s extremum ALONG the flow
            frame — the crest/valley (geostrophic v = 0) locus a hand
            analyst draws. sgn=+1 seeks valleys (troughs), −1 crests
            (ridges).

            Why: the κ-spine trace is exactly right for sharp waves, but a
            broad summer ridge is a flat-topped PLATEAU whose isoline
            curvature peaks on its SHOULDERS, not on its gentle crest. On
            the 2026-07-27 CONUS chart the traces rode that shoulder ring
            clean around the closed high — Nevada→Idaho→Nebraska→Texas —
            an arch a hand analyst would never draw, while the true axis
            (the crest the viewer's contours kink along) ran N–S near
            104W. The same chart's east-coast trough hooked west to
            Ontario poleward of Massachusetts on a secondary κ wiggle
            while the height valley ran NNE through Maine. The same-day
            Antarctic charts showed the polar version of the disease:
            traces rode the eddy field's ANNULAR κ rings into 5000-km
            rim-hugging zonal arcs, sprawling branched ridge zigzags and
            even crossing trough axes. This snap is the pre-polar (v1
            degree-space) engine's virtue — the drawn axis rides the
            crest/valley — grafted onto the v2 detection.

            Probe geometry per domain:
            - BOUNDED: a straight line along local east (the row-mean
              detrend's frame), every 30 earth-km to ±900.
            - WRAPPED/POLAR: an ARC of the latitude circle — rotations
              about the pole (the plane origin: wrapped planes are
              pole-centred by construction). Waves on the vortex are
              azimuthal wavenumber patterns, so the along-flow direction
              IS the circle; a straight tangent probe at 80° would leave
              the circle almost immediately (±900 km vs a ~1100-km circle
              radius). The arc is capped at ±120° so a probe can never
              wrap toward its own antipode, and points inside the ~250-km
              polar core don't snap at all — the circle is smaller than
              the probe resolution and wave phase is undefined there
              (this also breaks chains AT the pole, so trough spokes
              don't weld across the vortex centre into pole-crossing
              megalines).

            Peak choice: the NEAREST local extremum of SIGNIFICANT
            prominence (≥ max(2 m, 0.05·cint)); within ±450 km the most
            prominent wins — a global argmax could hop to a stronger
            neighbouring wave, while a plain walk-uphill stalls on
            metre-scale bumps that survive even 250-km smoothing (the 11Z
            CONUS crest snapped 1-2° short and under-measured its depth
            25 m vs 47 m). No significant peak: return None and the
            caller drops the point."""
            from scipy.signal import find_peaks
            if wraps:
                la_ = float(I_lat([[y_, x_]])[0])
                # earth km per RADIAN of longitude at this latitude
                r_circ = KM_PER_DEG * np.cos(np.radians(la_)) * 180.0 / np.pi
                if not np.isfinite(r_circ) or r_circ < 250.0:
                    return None                    # polar core: no phase
                th = _SNAP_OFFS / r_circ
                sel = np.abs(th) <= np.radians(120.0)
                if sel.sum() < 5:
                    return None
                offs_eff = _SNAP_OFFS[sel]
                th = th[sel]
                ct, st = np.cos(th), np.sin(th)
                xo = x_ * ct - y_ * st
                yo = x_ * st + y_ * ct
            else:
                sx_ = float(I_sx([[y_, x_]])[0])
                sy_ = float(I_sy([[y_, x_]])[0])
                nrm = np.hypot(sx_, sy_)
                if not np.isfinite(nrm) or nrm < 1e-9:
                    return None
                sx_, sy_ = sx_ / nrm, sy_ / nrm
                ml = float(I_m([[y_, x_]])[0])
                offs_eff = _SNAP_OFFS
                xo = x_ + _SNAP_OFFS * ml * sx_
                yo = y_ + _SNAP_OFFS * ml * sy_
            prof = -sgn * np.asarray(I_zs(np.column_stack([yo, xo])), float)
            fin = np.isfinite(prof)
            if fin.sum() < 5:
                return None
            base = float(np.nanmin(prof[fin]))
            prof = np.where(fin, prof, base - 1000.0)
            peaks, props = find_peaks(prof, prominence=max(2.0, 0.05 * cint))
            keep_f = fin[peaks]
            peaks = peaks[keep_f]
            if not len(peaks):
                return None
            prom = props['prominences'][keep_f]
            cmid = int(np.argmin(np.abs(offs_eff)))
            near = np.abs(offs_eff[peaks]) <= 450.0
            if near.any():
                cand = peaks[near]
                i = int(cand[np.argmax(prom[near])])
            else:
                i = int(peaks[np.argmin(np.abs(peaks - cmid))])
            return (float(xo[i]), float(yo[i]))

        def _snap_axis_pool(snapped_pts, sgn):
            """Rebuild clean axis polylines from the pooled snapped points
            of every same-kind trace. Pooling is what yields ONE axis per
            crest/valley curve: the arch's shoulders, a Montana stub and
            the dome core (or six trough traces down one valley) are
            separate traces that all land on the same locus — snapped
            separately they gate/dedup into disjoint sub-min_len segments
            with analyst-gap breaks mid-curve.

            Steps: collapse to a ~0.9-step spacing (nearest-kept greedy —
            a shoulder retrace piles onto crest points already kept), then
            nearest-neighbour CHAIN with a 5-step gap limit: chaining
            (unlike a PCA-projection sort) follows curved loci and walks a
            V — two arms meeting at a parent low — through its apex, the
            same through-axis the closed-centre splice draws; separate
            waves a wavelength apart exceed the gap limit and become
            separate chains. Each chain is double-swept (arbitrary start →
            sweep finds a true endpoint → resweep from there), relaxed
            with a light 1-2-1 smooth so the drawn axis stays calm."""
            if len(snapped_pts) < 3:
                return []
            kept = [snapped_pts[0]]
            sp_min = 0.9 * trace_step_km * mmed
            for p_ in snapped_pts[1:]:
                if min(np.hypot(p_[0] - q[0], p_[1] - q[1])
                       for q in kept) >= sp_min:
                    kept.append(p_)
            if len(kept) < 3:
                return []
            A = np.asarray(kept, float)
            thr = 5.0 * trace_step_km * mmed
            unused = set(range(len(A)))

            def _sweep(start, pool_idx):
                run = [start]
                used = {start}
                cur = start
                while True:
                    rest = [j for j in pool_idx if j not in used]
                    if not rest:
                        break
                    dd = np.hypot(A[rest, 0] - A[cur, 0],
                                  A[rest, 1] - A[cur, 1])
                    k_ = int(np.argmin(dd))
                    if dd[k_] > thr:
                        break
                    cur = rest[k_]
                    run.append(cur)
                    used.add(cur)
                return run

            lines = []
            while unused:
                s0 = next(iter(unused))
                r1 = _sweep(s0, unused)
                r2 = _sweep(r1[-1], unused)
                unused -= set(r2)
                if len(r2) < 2:
                    continue
                lines.append([tuple(p) for p in A[r2]])

            # Endpoint merge: the trace pool samples the locus only where
            # traces ran, so one crest can arrive as two chains separated
            # by a coverage HOLE bigger than the NN gap limit (the 11Z
            # CONUS crest split at 43N: the deep Montana segment then died
            # on min_len while the long southern piece died on depth —
            # together they were one 47N–31N axis that passes everything).
            # Merge chains whose closest ENDPOINTS sit within 400 earth-km
            # when the joining segment roughly continues both chains' end
            # directions (within ~75°) — direction-gating keeps parallel
            # neighbouring loci separate where a bigger NN gap limit would
            # zigzag between them (side-by-side chains join ⊥ to their
            # tangents, dot ≈ 0, blocked at any sane angle). 75° not 60°:
            # same-crest fragments on a TILTED crest meet end-to-end with
            # a sideways JOG (the 13Z 700 MT ridge split 387+177 km at a
            # kink and both halves died at min_len while the analyst —
            # and Evan — clearly draws one ridge there).
            def _end_tan(L, at_end):
                """Unit direction of travel THROUGH the given end: at the
                tail (at_end) the outgoing direction, at the head the
                continuation direction away from the head. NB the head
                branch originally reversed the slice, which NEGATED the
                tangent — a perfect end-to-end continuation then scored
                join·tb = −1 and was rejected while a U-turn scored +1,
                so same-crest fragments (the 13Z 700 MT ridge, dots
                0.98/−0.96) could never merge."""
                Q = np.asarray(L[-3:] if at_end else L[:3], float)
                v_ = Q[-1] - Q[0]
                n_ = np.hypot(*v_)
                return v_ / n_ if n_ > 1e-9 else np.zeros(2)

            merged = True
            while merged and len(lines) > 1:
                merged = False
                for a_i in range(len(lines)):
                    for b_i in range(a_i + 1, len(lines)):
                        La, Lb = lines[a_i], lines[b_i]
                        best = None
                        for ea in (0, -1):
                            for eb in (0, -1):
                                pa = np.asarray(La[ea])
                                pb = np.asarray(Lb[eb])
                                d_ = float(np.hypot(*(pa - pb)))
                                if best is None or d_ < best[0]:
                                    best = (d_, ea, eb)
                        d_, ea, eb = best
                        if os.environ.get('FB_AXES_DEBUG') and \
                                d_ < 900.0 * mmed:
                            print(f"      merge? d {d_ / mmed:.0f} km "
                                  f"nA {len(La)} nB {len(Lb)}")
                        if d_ > 400.0 * mmed or d_ < 1e-6:
                            continue
                        Aor = La if ea == -1 else La[::-1]   # ends at join
                        Bor = Lb if eb == 0 else Lb[::-1]    # starts at join
                        join = np.asarray(Bor[0]) - np.asarray(Aor[-1])
                        join = join / max(np.hypot(*join), 1e-9)
                        ta = _end_tan(Aor, True)
                        tb = _end_tan(Bor, False)
                        if os.environ.get('FB_AXES_DEBUG'):
                            print(f"      merge dots {float(ta @ join):.2f} "
                                  f"{float(join @ tb):.2f}")
                        if float(ta @ join) < 0.25 or float(join @ tb) < 0.25:
                            continue
                        lines[a_i] = Aor + Bor
                        del lines[b_i]
                        merged = True
                        break
                    if merged:
                        break

            # Locus extension: snapped points exist only where TRACES ran,
            # and κ traces hug the high-curvature parts of a wave — at 11Z
            # 2026-07-27 no trace visited the crest north of 46.6N, so the
            # chain missed the very stretch (47-48N, 47 m flanks) that
            # carried the axis' depth, and the whole ridge died at the
            # gate. Walk out from each chain end along its own direction,
            # snapping every step, until the locus ends (snap fails), it
            # jumps sideways (> 2.5 steps — a different wave), it curls
            # back onto the chain, or a 750-km leash runs out. The
            # crest-validity trim downstream still cuts wherever the
            # extended crest is too shallow to draw.
            def _extend(L):
                L = list(L)
                stp = trace_step_km * mmed
                _dbge = os.environ.get('FB_AXES_DEBUG')
                for _end in (0, 1):
                    if _end:
                        L = L[::-1]
                    added, why_e = 0, 'leash'
                    for _ in range(60):
                        tail = np.asarray(L[-1], float)
                        # End direction from a ~5-point baseline: a raw NN
                        # chain's final segment can zigzag, and a 2-point
                        # tangent then aims the walk back over the chain
                        # (every extension died 'curl' on step one).
                        back = np.asarray(L[max(0, len(L) - 5):-1], float)
                        d_ = tail - back.mean(axis=0)
                        n_ = np.hypot(*d_)
                        if n_ < 1e-9:
                            why_e = 'degenerate'
                            break
                        d_ = d_ / n_
                        cand = tail + stp * d_
                        s_ = _snap_pt(float(cand[0]), float(cand[1]), sgn)
                        if s_ is None:
                            why_e = 'snapfail'
                            break
                        s_ = np.asarray(s_, float)
                        if np.hypot(*(s_ - tail)) > 2.5 * stp:
                            why_e = 'jump'
                            break             # locus jumped: different wave
                        if min_seed_lat is not None and \
                                abs(float(I_lat([[s_[1], s_[0]]])[0])) \
                                < float(min_seed_lat):
                            # The extension NEVER enters the tropical belt,
                            # seed_lat_only or not: a southward dig earns
                            # its belt points from a TRACE (wave evidence);
                            # an extension is the engine following a locus,
                            # and equatorward that locus is the subtropical
                            # ridge/TUTT belt itself.
                            why_e = 'belt'
                            break
                        if len(L) > 8:
                            # curl guard vs the chain BODY (the ~6 points
                            # nearest the tail are legitimately close)
                            body = np.asarray(L[:-6], float)
                            DD = np.hypot(body[:, 0] - s_[0],
                                          body[:, 1] - s_[1])
                            if float(DD.min()) < 0.6 * stp:
                                why_e = 'curl'
                                break         # curled back onto itself
                        L.append((float(s_[0]), float(s_[1])))
                        added += 1
                    if _dbge:
                        print(f"      extend end{_end}: +{added} ({why_e})")
                    if _end:
                        L = L[::-1]
                return L

            out_lines = []
            for L in lines:
                if len(L) < 3:
                    continue
                C = np.asarray(_extend(L), float)
                for _ in range(2):
                    C[1:-1] = 0.25 * C[:-2] + 0.5 * C[1:-1] + 0.25 * C[2:]
                out_lines.append([tuple(p) for p in C])
            return out_lines

        def _trace(seed_x, seed_y, sgn):
            """March ±∇z from the seed in plane km, re-centring on the κ spine
            each step. sgn=+1 traces troughs (κ>0), −1 ridges. Steps are
            trace_step_km EARTH km — scaled to plane km by the local m."""
            branches = []
            _dbg = os.environ.get('FB_AXES_DEBUG')
            for direction in (+1.0, -1.0):
                pts = []
                trail = []            # sparse breadcrumb trail: anti-orbit guard
                x_, y_ = float(seed_x), float(seed_y)
                why = 'steps'
                for _step in range(240):
                    gx_v = float(I_zx([[y_, x_]])[0])
                    gy_v = float(I_zy([[y_, x_]])[0])
                    gm = np.hypot(gx_v, gy_v)
                    if not np.isfinite(gm) or gm < g_floor:
                        why = f'flat gm={gm:.3g} floor={g_floor:.3g}'
                        break                         # flat: closed-centre country
                    ml = float(I_m([[y_, x_]])[0])
                    step_p = trace_step_km * ml
                    ux_, uy_ = direction * gx_v / gm, direction * gy_v / gm
                    x2, y2 = x_ + step_p * ux_, y_ + step_p * uy_
                    # re-centre on the κ spine: probe perpendicular offsets
                    # (one batched interpolator call — this is the hot loop)
                    px_, py_ = -uy_, ux_
                    offs = np.array([-30.0, -15.0, 0.0, 15.0, 30.0]) * ml
                    xo = x2 + offs * px_
                    yo = y2 + offs * py_
                    kvs = sgn * np.asarray(I_kap(np.column_stack([yo, xo])),
                                           float)
                    bi = int(np.nanargmax(np.where(np.isfinite(kvs), kvs,
                                                   -np.inf)))
                    best_v = float(kvs[bi]) if np.isfinite(kvs[bi]) else -np.inf
                    x_, y_ = float(xo[bi]), float(yo[bi])
                    if not (xs[0] <= x_ <= xs[-1] and ys[0] <= y_ <= ys[-1]):
                        why = 'bbox'
                        break
                    if not np.isfinite(float(I_zs([[y_, x_]])[0])):
                        why = 'offdata'
                        break                         # walked off the data
                    if best_v < 0.5 * k0:             # spine died out
                        why = f'weak k/k0={best_v / k0:.2f}'
                        break
                    # Anti-orbit: around a closed centre the curvature annulus
                    # never dies; stop on re-approach to our own path.
                    if len(trail) >= 2:
                        dtr = np.hypot(np.array([t[0] for t in trail[:-1]]) - x_,
                                       np.array([t[1] for t in trail[:-1]]) - y_)
                        if dtr.min() < 4.0 * trace_step_km * ml:
                            why = 'orbit'
                            break
                    if _step % 8 == 7:
                        trail.append((x_, y_))
                    pts.append((x_, y_))
                if _dbg:
                    ll0 = pc.transform_points(work,
                                              np.array([seed_x * 1000.0]),
                                              np.array([seed_y * 1000.0]))[0]
                    print(f"      trace {'+' if direction > 0 else '-'} from "
                          f"({ll0[1]:.1f}N,{ll0[0]:.1f}E): {len(pts)} steps, "
                          f"end: {why}")
                branches.append(pts)
            # up-branch reversed + seed + down-branch = one continuous axis
            return branches[0][::-1] + [(float(seed_x), float(seed_y))] \
                + branches[1]

        def _arc_km(pts):
            """Earth arc length: plane segments divided by m at their midpoints."""
            if len(pts) < 2:
                return 0.0
            p = np.asarray(pts)
            seg = np.hypot(np.diff(p[:, 0]), np.diff(p[:, 1]))
            mid = 0.5 * (p[1:] + p[:-1])
            mm = I_m(mid[:, ::-1])
            return float(np.sum(seg / np.maximum(mm, 0.05)))

        def _flank_profile(pts, sgn):
            """Per-point cross-axis amplitude: how far the height flanks sit
            above (trough) or below (ridge) the axis at each point, sampled
            ±300/±500 EARTH km perpendicular to the local tangent. The WEAKER
            flank governs at each offset (a real trough/ridge needs BOTH
            sides higher/lower; a flank off the data is NaN → the valid side
            alone) and the BEST offset governs at each point. Returns
            (amp_pt, ok): metres per point, ok False on degenerate tangents."""
            p = np.asarray(pts, float)
            if len(p) < 3:
                return np.zeros(len(p)), np.zeros(len(p), dtype=bool)
            t = np.gradient(p, axis=0)
            nrm = np.hypot(t[:, 0], t[:, 1])
            ok = nrm > 1e-9
            nx_ = np.zeros_like(nrm)
            ny_ = np.zeros_like(nrm)
            nx_[ok] = -t[ok, 1] / nrm[ok]
            ny_[ok] = t[ok, 0] / nrm[ok]
            ml = np.asarray(I_m(p[:, ::-1]), float)
            z_axis = I_zdep(p[:, ::-1])
            amp_pt = np.full(len(p), -np.inf)
            mean_pt = np.full(len(p), -np.inf)
            both_pt = np.zeros(len(p), dtype=bool)
            # Bounded domains add an 800 km probe: a planetary-scale ridge
            # keeps its ±300/500 km flanks inside its own dome (the Rockies
            # ridge measured 9 m there) — the broadest waves only show their
            # amplitude further out. Wrapped/polar domains keep the original
            # probes: they already carry the eddy-amplitude broad-wave credit.
            for off_km in (300.0, 500.0) if wraps else (300.0, 500.0, 800.0):
                op = off_km * ml
                zp = I_zdep(np.column_stack([p[:, 1] + op * ny_,
                                             p[:, 0] + op * nx_]))
                zm = I_zdep(np.column_stack([p[:, 1] - op * ny_,
                                             p[:, 0] - op * nx_]))
                # fmin is the pairwise nanmin: NaN only when BOTH flanks are
                # off the data (no all-NaN-slice warnings)
                with np.errstate(invalid='ignore'):
                    a1 = sgn * (zp - z_axis)
                    a2 = sgn * (zm - z_axis)
                    amp = np.fmin(a1, a2)
                    mn = np.where(np.isfinite(a1) & np.isfinite(a2),
                                  0.5 * (a1 + a2),
                                  np.where(np.isfinite(a1), a1, a2))
                if off_km == 300.0:
                    # both flanks OBSERVABLE at the innermost probe — the
                    # verifiability mask for snapped axes (see call site)
                    both_pt = np.isfinite(a1) & np.isfinite(a2)
                amp_pt = np.maximum(amp_pt,
                                    np.where(np.isfinite(amp), amp, -np.inf))
                mean_pt = np.maximum(mean_pt,
                                     np.where(np.isfinite(mn), mn, -np.inf))
            amp_pt = np.where(np.isfinite(amp_pt), amp_pt, 0.0)
            mean_pt = np.where(np.isfinite(mean_pt), mean_pt, 0.0)
            return amp_pt, mean_pt, ok, both_pt

        def _flank_depth(pts, sgn):
            """The axis' single best cross-axis amplitude (gate scalar)."""
            amp_pt, _mn, ok, _b = _flank_profile(pts, sgn)
            return float(np.nanmax(amp_pt[ok])) if ok.any() else 0.0

        def _closed_center_seeds(kind_want, sgn):
            """Seed pairs just outside each matching closed centre, offset
            along the region's PCA major axis (plane km — no cos_mid): one
            branch stalls at the centre (→ anchored), the other walks the
            crest/valley ARM outward, the axis a hand analyst draws."""
            seeds = []
            for ckind, cx, cy, cla, reg in closed_regions:
                if ckind != kind_want:
                    continue
                # min_seed_lat must gate THIS path too (verified leak on a
                # synthetic 15N heat low in the v1 engine).
                if min_seed_lat is not None and abs(cla) < float(min_seed_lat):
                    continue
                jj, ii = np.where(reg)
                pts_xy = np.column_stack([GX[jj, ii] - cx, GY[jj, ii] - cy])
                if len(pts_xy) < 8:
                    continue
                cov = np.cov(pts_xy.T)
                evals, evecs = np.linalg.eigh(cov)
                major = evecs[:, int(np.argmax(evals))]
                half_len = 2.0 * np.sqrt(max(float(evals.max()), 1e-6))
                m_c = float(I_m([[cy, cx]])[0])
                for s_dir in (+1.0, -1.0):
                    sx = cx + s_dir * (half_len + 110.0 * m_c) * major[0]
                    sy = cy + s_dir * (half_len + 110.0 * m_c) * major[1]
                    if xs[0] < sx < xs[-1] and ys[0] < sy < ys[-1]:
                        seeds.append((sx, sy))
            return seeds

        for kind, sgn in (('TROUGH', +1.0), ('RIDGE', -1.0)):
            mask = (sgn * kappa >= k0) & (~closed_mask_any) & seed_lat_ok
            lbl, nblob = ndi_label(mask, structure=eight)
            seed_list = []
            if nblob:
                blob_info = {}
                for b in range(1, nblob + 1):
                    blob = (lbl == b)
                    area = float(np.nansum(cell_area[blob]))
                    touches_edge = bool((blob & edge_zone).any())
                    if area < min_area_km2 and not touches_edge:
                        continue
                    blob_info[b] = (touches_edge, area)
                # MULTI-SEED ON THE κ SPINE. v1's one-seed-per-blob collapsed
                # on hemispheric domains: κ clears the threshold over broad
                # swaths, the blobs percolate into one region, and the single
                # argmax seed lands on whichever noise pocket is sharpest
                # (short ripples carry HIGHER κ than deep long waves),
                # starving every other wave in the blob. But naive 2-D local
                # maxima seed OFF-spine, and an off-spine trace's uphill
                # branch fans across the col toward the next wave — the ±30
                # km re-centring polishes, it cannot pull a seed 1000 km onto
                # the spine. So: non-max suppression PERPENDICULAR to ∇z (on
                # an axis ∇z runs along it, so the κ cross-section peaks in
                # the normal direction) keeps only spine cells, then one seed
                # per ~400 km of spine. Gates + depth-sort + dedup cull the
                # extra traces afterwards.
                from scipy.ndimage import map_coordinates
                sk = sgn * kappa
                with np.errstate(invalid='ignore', divide='ignore'):
                    gsafe = np.maximum(gmag, 1e-9)
                    nxu = np.where(gmag > g_floor, -zy / gsafe, 0.0)
                    nyu = np.where(gmag > g_floor, zx / gsafe, 0.0)
                Jg, Ig = np.mgrid[0:pny, 0:pnx].astype(float)
                spine = mask.copy()
                for offc in (1.5, -1.5):
                    kn = map_coordinates(sk, [Jg + offc * nyu,
                                              Ig + offc * nxu],
                                         order=1, mode='nearest')
                    spine &= (sk >= kn)
                sk_sp = np.where(spine, sk, -np.inf)
                seed_sep = max(int(round(400.0 * mmed / dstep)), 3)
                locmax = np.isfinite(sk_sp) \
                    & (sk_sp == maximum_filter(sk_sp, size=seed_sep))
                jj, ii = np.where(locmax)
                order = np.argsort(-sk[jj, ii])[:64]
                for oi in order:
                    j, i = int(jj[oi]), int(ii[oi])
                    info = blob_info.get(int(lbl[j, i]))
                    if info is None:
                        continue
                    seed_list.append((GX[j, i], GY[j, i], info[0], info[1]))
            for sx, sy in _closed_center_seeds(
                    'low' if kind == 'TROUGH' else 'high', sgn):
                seed_list.append((sx, sy, False, np.inf))
            if os.environ.get('FB_AXES_DEBUG'):
                for sx, sy, te, ar in seed_list:
                    llx = pc.transform_points(work, np.array([sx * 1000.0]),
                                              np.array([sy * 1000.0]))[0]
                    kv0 = float(sgn * I_kap([[sy, sx]])[0])
                    print(f"    seed {kind} ({llx[1]:.1f}N,{llx[0]:.1f}E) "
                          f"edge={te} k/k0={kv0 / k0:.1f}")
            if I_sx is not None or wraps:
                # ALL domains: trace every seed, snap each trace's points
                # onto the along-flow crest/valley locus (_snap_pt — a
                # straight east line on bounded domains, a latitude-circle
                # ARC on wrapped/polar ones), pool the snapped points of
                # ALL traces, and gate ONE candidate per locus curve
                # (_snap_axis_pool). Points that fail to snap are dropped
                # — deliberately WITHOUT a raw-trace fallback: a trace
                # that can't find the along-flow extremum locus is
                # flow-parallel, and that is the signature of the
                # detrended eddy artifacts this snap exists to kill (the
                # 2026-07-27 CONUS chart's Michigan→Massachusetts zonal
                # 'trough' riding the eddy valley; the same day's
                # Antarctic charts' 5000-km rim-hugging zonal 'trough'
                # arcs riding the annular κ rings), not of a drawable
                # axis. The cost is that a genuinely zonal blocked-regime
                # axis goes undrawn — the rarer, lesser evil on every
                # domain we ship.
                pool = []
                for seed_x, seed_y, _te, _ar in seed_list:
                    tp = _tc_trim(_trace(seed_x, seed_y, sgn))
                    if len(tp) < 3:
                        continue
                    pool.extend(p_ for p_ in (_snap_pt(x_, y_, sgn)
                                              for (x_, y_) in tp)
                                if p_ is not None)
                cand_list = [(line, False, np.inf, True)
                             for line in _snap_axis_pool(pool, sgn)]
                if os.environ.get('FB_AXES_DEBUG'):
                    for _li, (_l, _t, _a, _s) in enumerate(cand_list):
                        _e = pc.transform_points(
                            work,
                            np.array([_l[0][0], _l[-1][0]]) * 1000.0,
                            np.array([_l[0][1], _l[-1][1]]) * 1000.0)
                        print(f"      chain {kind}#{_li} n={len(_l)} "
                              f"({_e[0][1]:.1f}N,{_e[0][0]:.1f}) -> "
                              f"({_e[1][1]:.1f}N,{_e[1][0]:.1f})")
            else:
                cand_list = [(None, te, ar, False)
                             for (_sx, _sy, te, ar) in seed_list]
                seed_xy = [(sx_, sy_) for (sx_, sy_, _t, _a) in seed_list]
            for ci_, (pre_pts, touches_edge, area, snapped) \
                    in enumerate(cand_list):
                if pre_pts is not None:
                    # a snap can land points back inside a TC exclusion
                    # disc (the row extremum through a TC IS the TC): trim.
                    # Fallback (raw-trace) candidates arrive already trimmed.
                    pts = _tc_trim(pre_pts) if snapped else pre_pts
                else:
                    sx_, sy_ = seed_xy[ci_]
                    pts = _tc_trim(_trace(sx_, sy_, sgn))
                if len(pts) < 3:
                    continue
                Pk = np.asarray(pts)[:, ::-1]
                kv = sgn * I_kap(Pk)
                # End-trim: the trace runs out to kappa0/2 so it doesn't
                # fragment across weak spots, but the drawn ENDPOINTS stop
                # where the wave is still meaningfully curved relative to
                # ITS OWN strength — otherwise tails wander across the col
                # into the next wave's territory. The 80th PERCENTILE (not
                # the peak) sets the scale: a cutoff/TC core's κ spike spans
                # few points, and trimming at peak/4 would amputate the
                # entire synoptic arm attached to an intense little core.
                thr_end = max(k0, 0.25 * float(np.nanpercentile(kv, 80.0)))
                keepm = kv >= thr_end
                if snapped:
                    # Crest-validity end-trim INSTEAD of the κ/amplitude
                    # trims: a snapped axis rides the crest of a broad dome,
                    # where κ is at its WEAKEST (it peaks on the shoulders),
                    # so the κ trim shredded the snapped line into sub-
                    # min_len fragments. The right ruler on a crest is
                    # whether the crest EXISTS there: both perpendicular
                    # flanks meaningfully lower. Ends where the dome flattens
                    # into the subtropical belt (or the next wave) fail this
                    # and fall away, which is also where a hand analyst
                    # lifts the pen. The floor is a sliver of the plotted
                    # contour interval: the snap locus EXISTS in every row
                    # (each row has a z' extremum somewhere), so a token
                    # floor let the chain run down artifact valleys — the
                    # synthetic dome probe chained its east trough into the
                    # flat subtropical corner, and the length cap then
                    # amputated the real wave in the window fight.
                    amp_pt, _mnp, okp, bothp = _flank_profile(pts, sgn)
                    keepm = okp & (amp_pt > 0.15 * cint)
                    if I_hole is not None:
                        # a snapped point must stand a full flank-probe
                        # clear of any INTERIOR data hole — one-sided
                        # flank evidence against an underground mask is no
                        # evidence (see I_hole above; frame-clipped waves
                        # keep the one-sided concession, which t3's rim
                        # axes rely on)
                        keepm &= np.asarray(I_hole(Pk), float) >= 300.0
                    if kind == 'RIDGE':
                        # Relative tail trim, ridges only: a crest locus
                        # fades gradually into the subtropical plateau, and
                        # the absolute floor alone let the 500 axis trail
                        # to 34N through 10-16 m mush (Evan flagged the
                        # tail twice). The axis ends where its depth falls
                        # under 30% of ITS OWN peak — the same self-scaling
                        # idea as the κ end-trim. Troughs keep their
                        # approved extents (their valleys end sharply; the
                        # absolute floor suffices).
                        pk_a = float(np.nanmax(np.where(okp, amp_pt,
                                                        -np.inf)))
                        if np.isfinite(pk_a) and pk_a > 0.0:
                            # ENDS only — a per-point relative floor split
                            # the axis at interior wiggles (the tangent
                            # jitter around a closed-contour ring) and
                            # shredded both the 500 crest and the 700
                            # plains ridge into sub-min_len fragments.
                            rel_ok = np.where(okp, amp_pt, -np.inf) \
                                >= 0.30 * pk_a
                            if rel_ok.any():
                                f_ = int(np.argmax(rel_ok))
                                l_ = int(len(rel_ok) - 1
                                         - np.argmax(rel_ok[::-1]))
                                emask = np.zeros(len(rel_ok), dtype=bool)
                                emask[f_:l_ + 1] = True
                                keepm &= emask
                            else:
                                keepm &= False
                elif detrended:
                    # Perturbation-amplitude end-trim: κ alone is BLIND to
                    # amplitude (near-flat contours wiggle tightly, so weak-
                    # gradient noise κ matches true-spine κ) and a tail can
                    # hook 1000+ km past the wave. Ends must also carry a
                    # fraction of the axis's own perturbation amplitude —
                    # z_s IS the perturbation field on a detrended domain
                    # (the zonal-mean eddy), so this is what keeps a
                    # shortwave axis to its own extent instead of the whole
                    # longwave trough. Bounded domains trim harder (30%):
                    # their product is SHORTWAVE kinks, and at 15% the east-
                    # coast eddy valley kept a single Quebec-to-27N axis
                    # (~2200 km) — the continental-arc failure mode again.
                    # Wrapped/polar keep 15% (long-wave-rich by design).
                    ezl = -sgn * np.asarray(I_zs(Pk), float)
                    with np.errstate(invalid='ignore'):
                        ea = float(np.nanmax(ezl)) if np.isfinite(ezl).any() \
                            else 0.0
                    if ea > 0.0:
                        keepm &= np.where(np.isfinite(ezl),
                                          ezl >= (0.15 if wraps else 0.30)
                                          * ea, False)
                if os.environ.get('FB_AXES_DEBUG'):
                    print(f"      keepm kappa-trim: {int(keepm.sum())}/"
                          f"{len(keepm)} thr_end/k0={thr_end / k0:.2f}")
                if True:
                    # Boundary-margin trim on DRAWN POINTS (all domains):
                    # within ~120 earth-km of the data edge an axis point's
                    # outboard flank is invisible, so its existence can't
                    # be verified against the contours — and edge-hugging
                    # stubs (the coastal troughs' "vertical extensions"
                    # riding the CONUS west rim; the polar rh700 trough
                    # riding the plateau-mask edge) read as artifacts.
                    # Clipped real waves keep their interior run; a stub
                    # living entirely in the margin falls below min_len_km
                    # and dies.
                    dedge = np.asarray(I_edge(Pk), float)
                    keepm &= dedge >= 120.0
                    if os.environ.get('FB_AXES_DEBUG'):
                        _e0 = pc.transform_points(
                            work, np.array([pts[0][0] * 1000.0]),
                            np.array([pts[0][1] * 1000.0]))[0]
                        _e1 = pc.transform_points(
                            work, np.array([pts[-1][0] * 1000.0]),
                            np.array([pts[-1][1] * 1000.0]))[0]
                        print(f"      keepm edge-margin: {int(keepm.sum())}"
                              f"/{len(keepm)} dedge med "
                              f"{float(np.nanmedian(dedge)):.0f} km  ends "
                              f"({_e1[1]:.1f}N,{_e1[0]:.1f}E)<-"
                              f"({_e0[1]:.1f}N,{_e0[0]:.1f}E)")
                if min_seed_lat is not None and not seed_lat_only:
                    # The belt floor is a contract on DRAWN PIXELS, not just
                    # seeds — the v=0 forks hard-clipped every axis point
                    # equatorward of the floor (the TWD overlay owns the
                    # tropical belt), and a trace seeded poleward of it can
                    # otherwise march deep inside. seed_lat_only skips this:
                    # the CONUS floor only stops junk from SEEDING in the
                    # deep subtropics, real digs may still reach south.
                    lat_pts = np.abs(np.asarray(I_lat(Pk), float))
                    keepm &= lat_pts >= float(min_seed_lat)
                if snapped:
                    # Bridge invalid dips before picking the run: hard
                    # per-point floors turned ONE shallow sample into an
                    # axis-splitting cut (at 700 the plains ridge lost the
                    # run fight to the Gulf tail; at 500 the crest shrank
                    # to its 38-43N core). Short gaps (≤5 pts ≈ 110 km)
                    # bridge unconditionally; wider ones (≤12 pts ≈ 270 km)
                    # bridge only while the crest still EXISTS through the
                    # dip (min-flank stays positive) — a significance sag
                    # must not split an axis whose crest never vanishes
                    # (the 13Z 700 MT ridge split 467+177 km across one
                    # shallow-but-real saddle and both halves died at
                    # min_len), while boundary tails and genuine crest
                    # loss still split.
                    amp_b, _mb, ok_b, _bb = _flank_profile(pts, sgn)
                    idxk = np.where(keepm)[0]
                    for a_, b_ in zip(idxk[:-1], idxk[1:]):
                        gap_ = b_ - a_
                        if 1 < gap_ <= 5:
                            keepm[a_:b_] = True
                        elif 5 < gap_ <= 12 and bool(
                                np.all(ok_b[a_:b_] & (amp_b[a_:b_] > 2.0))):
                            keepm[a_:b_] = True
                strong = np.where(keepm)[0]
                if len(strong) < 3:
                    continue
                if snapped:
                    # contiguous VALID runs — the first..last span would
                    # silently bridge every gap regardless of size. Gate
                    # the LONGEST run now; every other run ≥3 pts re-enters
                    # the candidate queue as its own axis: one chain can
                    # carry two real waves separated by a flat stretch (at
                    # 700 the plains ridge, valid 42-49N, lost the run
                    # fight to the Gulf ridge, valid 24-33N, and vanished —
                    # an analyst draws both), and dedup already owns any
                    # overlap.
                    grp = [g for g in np.split(
                        strong, np.where(np.diff(strong) > 1)[0] + 1)
                        if len(g) >= 3]
                    if not grp:
                        continue
                    grp.sort(key=len, reverse=True)
                    strong = grp[0]
                    for g_ in grp[1:]:
                        cand_list.append(
                            (pts[int(g_[0]):int(g_[-1]) + 1],
                             touches_edge, area, True))
                pts = pts[int(strong[0]):int(strong[-1]) + 1]
                kv = kv[int(strong[0]):int(strong[-1]) + 1]
                if detrended and not wraps and len(pts) > 3 \
                        and (kind == 'TROUGH' or snapped):
                    # raw mode (longwave_km=None) uncapped
                    # SHORTWAVE length focus (troughs, bounded domains): the
                    # eddy valley of a continental trough is uniformly deep
                    # and uniformly curved, so neither the amplitude nor the
                    # κ end-trim can shorten an axis riding it end to end
                    # (the east-coast axis drew Quebec→27N as one ~2200 km
                    # line). A shortwave IS a bounded-scale kink: when the
                    # trace runs past the trigger, keep the contiguous
                    # window with the greatest score — the axis collapses
                    # onto the wave the vorticity lobes mark. Troughs cap
                    # at ~1400 km; SNAPPED ridges at ~2800 km (Evan
                    # approved a 2800 km crest, so the cap only stops the
                    # locus extension's runaway cases — at 700 the plains
                    # crest chained onto the subtropical Gulf ridge's weak
                    # continuous tail, 3600 km to the Yucatán; there is NO
                    # eddy-amplitude col between them to split at, the
                    # tail just fades, so a length cap keeping the deepest
                    # window is the analyst-faithful limiter).
                    Pw = np.asarray(pts)
                    seg = np.hypot(np.diff(Pw[:, 0]), np.diff(Pw[:, 1]))
                    midw = 0.5 * (Pw[1:] + Pw[:-1])
                    seg_e = seg / np.maximum(
                        np.asarray(I_m(midw[:, ::-1]), float), 0.05)
                    cap_km = 1400.0 if kind == 'TROUGH' else 2800.0
                    cum = np.concatenate([[0.0], np.cumsum(seg_e)])
                    if cum[-1] > cap_km + 150.0:
                        if snapped:
                            # Depth-weighted window: κ is the wrong ruler on
                            # a snapped valley locus (flat noise wiggles can
                            # out-curve the real dig), and it once steered
                            # the window onto a shallow subtropical tail
                            # while the actual wave was cut off. The
                            # deepest 1400 km IS the wave.
                            av, _mn3, _ok3, _b3 = _flank_profile(pts, sgn)
                            kmid = 0.5 * (np.nan_to_num(av[1:])
                                          + np.nan_to_num(av[:-1]))
                        else:
                            kmid = 0.5 * (np.nan_to_num(kv[1:])
                                          + np.nan_to_num(kv[:-1]))
                        score = kmid * seg_e
                        best_i, best_s = 0, -np.inf
                        for i0 in range(len(cum) - 1):
                            j0 = int(np.searchsorted(cum, cum[i0] + cap_km))
                            s = float(np.sum(score[i0:j0]))
                            if s > best_s:
                                best_i, best_s = i0, s
                        j1 = int(np.searchsorted(cum, cum[best_i] + cap_km))
                        pts = pts[best_i:j1 + 1]
                        kv = kv[best_i:j1 + 1]
                        if len(pts) < 3:
                            continue
                # --- Identity gates on the FINAL trimmed geometry (they
                #     first ran pre-trim, where a 27-43N chain passed on
                #     its poleward bulk and THEN got trimmed down to its
                #     27-33N Gulf segment — the gates must judge what will
                #     actually be drawn). ---
                if snapped and min_seed_lat is not None and seed_lat_only:
                    # Belt-identity gate: seed_lat_only keeps the hard
                    # drawn-pixel clip OFF so a real winter dig (traced
                    # from a midlatitude seed) may still reach south of
                    # the floor — but a snapped chain living MOSTLY in the
                    # belt is not a dig, it IS the subtropical/barotropic
                    # structure (the 700 Gulf high wore a 24-33N ridge
                    # costume; Evan: no axes on tropics/TC/barotropic
                    # features). Majority poleward -> kept whole, no clip.
                    _blat = np.abs(np.asarray(I_lat(np.asarray(pts)[:, ::-1]), float))
                    if float((_blat < float(min_seed_lat)).mean()) > 0.5:
                        if os.environ.get('FB_AXES_DEBUG'):
                            print(f"      belt-identity drop {kind} "
                                  f"({float((_blat < min_seed_lat).mean()):.0%}"
                                  f" of points equatorward of "
                                  f"{min_seed_lat:.0f})")
                        continue
                if snapped and u_row_prof is not None and u_ref > 0.0:
                    # Westerlies gate: an axis' BULK (80th-percentile
                    # row-u along its points) must carry a fraction of the
                    # domain's westerly maximum. P80, not max: the NW-Gulf
                    # ridge stub's poleward TIP crept into marginal
                    # westerlies on successive runs (22->29->36% of max)
                    # and beat a max-based gate every time, while its bulk
                    # never left the belt (~26%); a winter dig is the
                    # mirror case and stays safe — its bulk hangs poleward
                    # in strong flow. RIDGES face a stiffer 35% (troughs
                    # 20%): the belt-margin junk class is the subtropical
                    # HIGH side, and the stub shares latitudes with the
                    # legitimate SE offshore trough — flow alone cannot
                    # split them, kind can. (The 3200 Gulf high never
                    # closes on the eddy field, so a closed-centre rule
                    # can't catch it — tried; a warm-core temperature test
                    # measured backwards — see the westerlies-profile
                    # comment.) Real ridges measured ≥55% at P80; winter
                    # westerlies reach the Gulf coast, so cold-season
                    # coastal ridges clear 35% comfortably.
                    _ula = np.asarray(I_lat(np.asarray(pts)[:, ::-1]), float)
                    _uax = np.interp(_ula, u_row_lat, u_row_prof)
                    _ufrac = 0.35 if kind == 'RIDGE' else 0.20
                    _ubulk = float(np.nanpercentile(_uax, 80.0))
                    if os.environ.get('FB_AXES_DEBUG'):
                        print(f"      westerlies chk {kind} p80 {_ubulk:.1f}"
                              f"/{u_ref:.1f} ({_ubulk / u_ref:.0%}) "
                              f"lat {float(np.nanmin(_ula)):.1f}.."
                              f"{float(np.nanmax(_ula)):.1f}")
                    if _ubulk < _ufrac * u_ref:
                        if os.environ.get('FB_AXES_DEBUG'):
                            print(f"      westerlies drop {kind} (p80 row-u "
                                  f"{_ubulk:.1f} < {_ufrac:.0%} of "
                                  f"{u_ref:.1f})")
                        continue
                # mean spine strength — the dedup tie-breaker: the true axis
                # rides the κ ridge crest, a parallel fan leg runs on lower κ
                kbar = float(np.nanmean(kv))   # kv already end-trimmed/capped
                # closed-centre anchoring: extend whichever end reached a
                # matching closed region to its centre (axis INTO the cutoff)
                want = 'low' if kind == 'TROUGH' else 'high'
                anchored_to = set()
                for endi in (0, -1):
                    ex_, ey_ = pts[endi]
                    for ckind, cx, cy, cla, reg in closed_regions:
                        if ckind != want:
                            continue
                        if min_seed_lat is not None and not seed_lat_only \
                                and abs(cla) < float(min_seed_lat):
                            continue              # don't extend INTO the belt
                        if (cx, cy) in anchored_to:
                            continue              # no hairpins through one centre
                        m_c = float(I_m([[cy, cx]])[0])
                        if np.hypot(ex_ - cx, ey_ - cy) < 450.0 * m_c:
                            anchor = (cx, cy)
                            pts = ([anchor] + pts) if endi == 0 \
                                else (pts + [anchor])
                            anchored_to.add((cx, cy))
                            break
                length = _arc_km(pts)
                depth = _flank_depth(pts, sgn)
                if snapped:
                    # Significance on the MEAN flank relief where the axis
                    # EXISTS (min-flank positive) — see _flank_profile.
                    a_g, m_g, o_g, b_g = _flank_profile(pts, sgn)
                    vp_g = o_g & (a_g > 2.0)
                    if I_hole is not None:
                        vp_g &= np.asarray(
                            I_hole(np.asarray(pts)[:, ::-1]), float) >= 300.0
                    depth = float(np.nanmax(m_g[vp_g])) if vp_g.any() else 0.0
                if snapped and os.environ.get('FB_AXES_DEBUG'):
                    _a4, _m4, _o4, _b4 = _flank_profile(pts, sgn)
                    _pp = np.asarray(pts)
                    _bi4 = int(np.nanargmax(np.where(_o4, _a4, -np.inf)))
                    _ll4 = pc.transform_points(
                        work, np.array([_pp[_bi4, 0] * 1000.0]),
                        np.array([_pp[_bi4, 1] * 1000.0]))[0]
                    print(f"      depth-dbg {kind}: n={len(_pp)} "
                          f"amp p25/50/75/max "
                          f"{np.nanpercentile(_a4[_o4], 25):.0f}/"
                          f"{np.nanpercentile(_a4[_o4], 50):.0f}/"
                          f"{np.nanpercentile(_a4[_o4], 75):.0f}/"
                          f"{np.nanmax(_a4[_o4]):.0f} "
                          f"argmax ({_ll4[1]:.1f}N,{_ll4[0]:.1f}E) "
                          f"latspan {np.min(_pp[:, 1]):.0f}.."
                          f"{np.max(_pp[:, 1]):.0f}km-plane")
                if wraps:
                    # Broad-wave credit: a ±500 km flank probe under-measures
                    # a planetary-scale wave (the kink 500 km off a 120°-
                    # wavelength axis is a fraction of its amplitude). On
                    # wrapped domains z_s IS the eddy field, so the eddy
                    # extremum along the axis reads the wave amplitude
                    # directly — without it, rim-scale noise outranks the
                    # deepest waves on the map in the dedup/cap sort.
                    ez = np.asarray(I_zs(np.asarray(pts)[:, ::-1]), float)
                    if np.isfinite(ez).any():
                        eddy_amp = float(np.nanmax(-sgn * ez))
                        if eddy_amp > 0.0:
                            depth = max(depth, 0.5 * eddy_amp)
                need_depth = depth_floor * (1.2 if (touches_edge
                                                    and area < min_area_km2)
                                            else 1.0)
                if length < min_len_km or depth < need_depth:
                    mp = np.asarray(pts).mean(axis=0)
                    ll = pc.transform_points(
                        work, np.array([mp[0] * 1000.0]),
                        np.array([mp[1] * 1000.0]))[0]
                    print(f"  ✂️  {kind:6s} ~{abs(ll[0]):.0f}"
                          f"{'E' if ll[0] >= 0 else 'W'} len {length:.0f} km "
                          f"depth {depth:.0f} m — below gates "
                          f"({min_len_km:.0f} km / {need_depth:.0f} m)")
                    if debug_rejects:
                        Pr = np.asarray(pts) * 1000.0
                        ax.plot(Pr[:, 0], Pr[:, 1], color='#888888', lw=1.2,
                                ls=':', zorder=4.7, transform=work)
                        ax.text(Pr[0, 0], Pr[0, 1], f"{kind[0]}{depth:.0f}m",
                                color='#aaaaaa', fontsize=7, transform=work)
                    continue
                if os.environ.get('FB_AXES_DEBUG'):
                    mp = np.asarray(pts).mean(axis=0)
                    ll = pc.transform_points(
                        work, np.array([mp[0] * 1000.0]),
                        np.array([mp[1] * 1000.0]))[0]
                    print(f"    cand {kind} ~({ll[1]:.1f}N,{ll[0]:.1f}E) "
                          f"len {length:.0f} km depth {depth:.0f} m "
                          f"kbar/k0 {kbar / k0:.1f}")
                axes_found.append({'kind': kind, 'pts': pts, 'depth': depth,
                                   'len': length, 'kbar': kbar,
                                   'anchors': anchored_to})

        # --- Dedup overlapping same-kind axes (keep the deeper). Distances
        #     in EARTH km via the local m — the v1 cos_mid version overstated
        #     east-west separation near the pole and kept duplicates. ---
        # Depth in 5-m bins, then ∫κ ds (mean spine κ × length = the wave's
        # total contour turning): several traces launched down one arm all
        # touch its closed centre and earn the same depth credit — the
        # integrated-curvature tie-break keeps the full on-spine arm over
        # both the short high-κ annulus stub and the long low-κ fan leg
        # wandering into the next wave's territory.
        def _splice(A, B, c):
            """Join two arms through their shared closed centre c: orient A
            to END at c, B to START at c, drop the duplicated centre point."""
            A, B = list(A), list(B)
            if np.hypot(A[0][0] - c[0], A[0][1] - c[1]) \
                    < np.hypot(A[-1][0] - c[0], A[-1][1] - c[1]):
                A = A[::-1]
            if np.hypot(B[-1][0] - c[0], B[-1][1] - c[1]) \
                    < np.hypot(B[0][0] - c[0], B[0][1] - c[1]):
                B = B[::-1]
            if np.hypot(A[-1][0] - B[0][0], A[-1][1] - B[0][1]) < 1e-6:
                B = B[1:]
            return A + B

        axes_found.sort(key=lambda a: (-round(a['depth'] / 5.0),
                                       -a['kbar'] * a['len']))
        kept_ax = []
        for cand_ax in axes_found:
            if len(kept_ax) >= max_axes:      # pre-sorted by keep priority
                break
            dup = False
            Pq = np.asarray(cand_ax['pts'])
            mP = np.asarray(I_m(Pq[:, ::-1]), float)
            for k_ax in kept_ax:
                if k_ax['kind'] != cand_ax['kind']:
                    continue
                Qq = np.asarray(k_ax['pts'])
                mQ = np.asarray(I_m(Qq[:, ::-1]), float)
                D = np.hypot(Pq[:, None, 0] - Qq[None, :, 0],
                             Pq[:, None, 1] - Qq[None, :, 1])
                # SYMMETRIC overlap: if the bulk of EITHER axis hugs the
                # other, they are one axis. CONVERGENCE: same-kind traces
                # whose paths touch (< 300 earth-km at closest approach)
                # meet at one closed centre — a hand analyst draws ONE axis
                # through a low/high, and real neighbouring same-kind waves
                # keep a full wavelength of separation.
                fP = (D.min(axis=1) / np.maximum(mP, 0.05) < 250.0).mean()
                fQ = (D.min(axis=0) / np.maximum(mQ, 0.05) < 250.0).mean()
                overlap = max(fP, fQ) > 0.4
                converge = float(D.min()) / mmed < 300.0
                if converge and not overlap and not wraps \
                        and (D.min(axis=1) / np.maximum(mP, 0.05)
                             > 400.0).mean() > 0.5:
                    # Distinct ARM, not a duplicate: the paths merely touch
                    # (usually at a shared parent low/high) while most of the
                    # candidate runs >400 km from the kept axis. A hand
                    # analyst draws both — e.g. a Great Lakes trough and the
                    # offshore east-coast trough meeting at one Ontario low
                    # are two axes, and the old rule silently killed the one
                    # the viewer was staring at. Genuine fan legs still die:
                    # they hug the kept axis (overlap) or rank below it in
                    # depth and fail elsewhere.
                    converge = False
                shared = (cand_ax['anchors'] & k_ax['anchors']) \
                    if (cand_ax.get('anchors') and k_ax.get('anchors')) \
                    else set()
                if converge and shared and not overlap:
                    # The poleward and equatorward ARMS of one wave axis are
                    # always separate traces (a trace stops at the flat
                    # closed-centre core), and both carry the centre point —
                    # dropping one would amputate half of every through-axis.
                    # Low mutual overlap = genuinely different arms: SPLICE
                    # them through the centre into the through-axis a hand
                    # analyst draws. (A fan leg overlaps the kept arm >40%
                    # and still dies by the overlap rule.)
                    k_ax['pts'] = _splice(k_ax['pts'], cand_ax['pts'],
                                          next(iter(shared)))
                    k_ax['len'] += cand_ax['len']
                    k_ax['depth'] = max(k_ax['depth'], cand_ax['depth'])
                    k_ax['anchors'] = k_ax['anchors'] | cand_ax['anchors']
                    dup = True
                    break
                if overlap and not wraps and fQ > 0.6 \
                        and cand_ax['len'] > 1.3 * k_ax['len']:
                    # Containment upgrade: the kept axis is the deep CORE of
                    # this longer candidate (depth-first sort keeps the short
                    # deep segment first; the full-length arm through the same
                    # wave then reads as a duplicate). Dropping the candidate
                    # amputated the drawn trough at its deepest kink — adopt
                    # the longer geometry, keep the deeper depth credit.
                    k_ax['pts'] = cand_ax['pts']
                    k_ax['len'] = cand_ax['len']
                    k_ax['anchors'] = k_ax['anchors'] | cand_ax['anchors']
                    if os.environ.get('FB_AXES_DEBUG'):
                        print(f"    dedup extend {k_ax['kind']} -> "
                              f"len {k_ax['len']:.0f} km (containment)")
                    dup = True
                    break
                if overlap or converge:
                    if os.environ.get('FB_AXES_DEBUG'):
                        mp = np.asarray(cand_ax['pts']).mean(axis=0)
                        ll = pc.transform_points(
                            work, np.array([mp[0] * 1000.0]),
                            np.array([mp[1] * 1000.0]))[0]
                        print(f"    dedup drop {cand_ax['kind']} "
                              f"~({ll[1]:.1f}N,{ll[0]:.1f}E) depth "
                              f"{cand_ax['depth']:.0f} m "
                              f"({'overlap' if overlap else 'converge'})")
                    dup = True
                    break
            if not dup:
                if not wraps and kept_ax:
                    # Analyst gap: a kept distinct ARM may still touch an
                    # already-kept same-kind axis at their shared parent
                    # low/high — drawn as-is the two fuse into one
                    # continental megaline (Quebec→30N read as ONE trough).
                    # Drop the candidate's points within 250 earth-km of any
                    # kept same-kind axis (territory that axis already
                    # marks) and keep the longest remaining run, so the
                    # chart shows two separate axes with a visible break.
                    Pq2 = np.asarray(cand_ax['pts'], float)
                    mP2 = np.asarray(I_m(Pq2[:, ::-1]), float)
                    bad2 = np.zeros(len(Pq2), dtype=bool)
                    for k_ax in kept_ax:
                        if k_ax['kind'] != cand_ax['kind']:
                            continue
                        Qq2 = np.asarray(k_ax['pts'], float)
                        D2 = np.hypot(Pq2[:, None, 0] - Qq2[None, :, 0],
                                      Pq2[:, None, 1] - Qq2[None, :, 1])
                        bad2 |= (D2.min(axis=1)
                                 / np.maximum(mP2, 0.05)) < 250.0
                    if bad2.any():
                        best2, run2, st2 = (0, 0), 0, 0
                        for idx2 in range(len(Pq2) + 1):
                            if idx2 < len(Pq2) and not bad2[idx2]:
                                if run2 == 0:
                                    st2 = idx2
                                run2 += 1
                                if run2 > best2[1] - best2[0]:
                                    best2 = (st2, st2 + run2)
                            else:
                                run2 = 0
                        if best2[1] - best2[0] < 3:
                            continue
                        cand_ax['pts'] = [tuple(p) for p in
                                          Pq2[best2[0]:best2[1]]]
                        cand_ax['len'] = _arc_km(cand_ax['pts'])
                        if cand_ax['len'] < min_len_km:
                            continue
                kept_ax.append(cand_ax)
        return kept_ax[:max_axes], work, mmed

    try:
        kept, work_crs, mmed = _detect_axes()
    except Exception as _e:
        print(f"  ❌ Axis detection failed ({_e}) — no axes drawn.")
        kept, work_crs, mmed = [], pc, 1.0

    # --- Zigzag generator for ridge axes (plane km — uniform on-earth zigzag;
    #     the v1 degree-space zigzag shrank toward the pole) ---
    def make_zigzag(x_arr, y_arr, amplitude, step):
        x_arr = np.asarray(x_arr, float)
        y_arr = np.asarray(y_arr, float)
        dist = np.hypot(np.diff(x_arr), np.diff(y_arr))
        cum = np.concatenate(([0], np.cumsum(dist)))
        if cum[-1] < step * 2:
            return x_arr, y_arr
        d = np.arange(0, cum[-1], step)
        # Include the TRUE endpoint: arange stops short by up to one step,
        # which drew every ridge visibly short at its far end — worst exactly
        # when that end is anchored into a closed high's centre.
        if cum[-1] - d[-1] < 0.5 * step:
            d = d[:-1]                    # avoid a cramped final zig
        d = np.append(d, cum[-1])
        ix = np.interp(d, cum, x_arr)
        iy = np.interp(d, cum, y_arr)
        zx_, zy_ = [], []
        for k in range(len(ix)):
            if k == 0:
                ddx, ddy = ix[1] - ix[0], iy[1] - iy[0]
            elif k == len(ix) - 1:
                ddx, ddy = ix[-1] - ix[-2], iy[-1] - iy[-2]
            else:
                ddx, ddy = ix[k + 1] - ix[k - 1], iy[k + 1] - iy[k - 1]
            nrm = np.hypot(ddx, ddy) or 1
            nx_, ny_ = -ddy / nrm, ddx / nrm
            s = 1 if k % 2 == 0 else -1
            # Pin the endpoints ON the detected axis (no normal displacement)
            # so the drawn ridge starts/ends exactly where the axis does.
            amp = 0.0 if k in (0, len(ix) - 1) else amplitude
            zx_.append(ix[k] + nx_ * s * amp)
            zy_.append(iy[k] + ny_ * s * amp)
        return np.array(zx_), np.array(zy_)

    # --- Smooth (decimate + Chaikin) and draw the kept axes ---
    def _chaikin(P, iters=2):
        for _ in range(iters):
            Q = [P[0]]
            for a_, b_ in zip(P[:-1], P[1:]):
                Q.append(0.75 * a_ + 0.25 * b_)
                Q.append(0.25 * a_ + 0.75 * b_)
            Q.append(P[-1])
            P = np.asarray(Q)
        return P

    trough_count = ridge_count = 0
    try:
        for ax_d in kept:
            P = np.asarray(ax_d['pts'], float)
            if len(P) > 8:                      # traced every 25 km; thin to ~75
                P = np.vstack([P[::3], P[-1:]])
            P = _chaikin(P)
            Pm = P * 1000.0                     # km → CRS metres for drawing
            if ax_d['kind'] == 'TROUGH':
                ax.plot(Pm[:, 0], Pm[:, 1], color='black', linewidth=2.5,
                        linestyle='-', zorder=4.8, transform=work_crs,
                        path_effects=[pe.Stroke(linewidth=6.0,
                                                foreground='#4B0082'),
                                      pe.Normal()])
                trough_count += 1
            else:
                zz_x, zz_y = make_zigzag(Pm[:, 0], Pm[:, 1],
                                         amplitude=36000.0 * mmed,
                                         step=72000.0 * mmed)
                ax.plot(zz_x, zz_y, color='black', linewidth=2.0,
                        linestyle='-', zorder=4.8, transform=work_crs,
                        path_effects=[pe.Stroke(linewidth=5.0,
                                                foreground='#00CED1'),
                                      pe.Normal()])
                ridge_count += 1
            ll = pc.transform_points(work_crs, Pm[:, 0], Pm[:, 1])
            lon_ax, lat_ax = ll[:, 0], ll[:, 1]
            if _AXES_DEBUG_SINK is not None:
                _AXES_DEBUG_SINK.append({'kind': ax_d['kind'],
                                         'pts': list(zip(lon_ax, lat_ax))})
            mlon = float(np.median(lon_ax))
            print(f"  --> {ax_d['kind']:6s} ~{abs(mlon):.0f}"
                  f"{'E' if mlon >= 0 else 'W'}  "
                  f"lat {np.nanmin(lat_ax):.0f}-{np.nanmax(lat_ax):.0f}  "
                  f"len {ax_d['len']:.0f} km  depth {ax_d['depth']:.0f} m")
        print(f"\n  ✅ Summary: {trough_count} Trough Axes, "
              f"{ridge_count} Ridge Axes.")
    except Exception as e:
        print(f"  ❌ Axis extraction failed: {e}")
    print("=" * 50 + "\n")

    # --- Legend (identical to the CONUS engine) ---
    trough_line = mlines.Line2D([], [], color='black', lw=2.5, linestyle='-',
                                label='Trough Axis',
                                path_effects=[pe.Stroke(linewidth=6,
                                                        foreground='#4B0082'),
                                              pe.Normal()])
    ridge_line = mlines.Line2D([], [], color='black', lw=2.0, linestyle='-',
                               label='Ridge (Zigzag)',
                               path_effects=[pe.Stroke(linewidth=5,
                                                       foreground='#00CED1'),
                                             pe.Normal()])
    if key_into is not None:
        # The caller is putting the key in the band under the map instead.
        key_into.extend([trough_line, ridge_line])
        return trough_count, ridge_count

    leg_waves = ax.legend(handles=[trough_line, ridge_line], loc='lower right',
                          facecolor=LAND_COLOR, edgecolor='black',
                          labelcolor='white', fontsize=10,
                          title="Kinematic Axes", fancybox=True)
    leg_waves.get_title().set_color('white')
    leg_waves.get_title().set_fontweight('bold')
    outline_legend(leg_waves)
    attach_legend(ax, leg_waves)

    return trough_count, ridge_count


# Reference to the native axes engine (the _NATIVE_UA_FETCH pattern): the
# basin/regional adapters monkeypatch wm.draw_shortwave_axes with partials
# binding their own min_seed_lat/tc_suppress, and partial keywords LOSE to
# call-time kwargs — so generate_upper_air_map only passes the native CONUS
# seed floor when the engine is still this unpatched function.
_NATIVE_AXES_ENGINE = draw_shortwave_axes


def _axes_engine_takes_key():
    """True when the axes engine in play is this module's (possibly wrapped in
    an adapter's partial), and so understands `key_into`. An adapter that swaps
    in a function of its OWN — a different signature — keeps the in-map legend,
    and the caller must not reserve a band for a key that won't be handed over."""
    engine = draw_shortwave_axes
    seen = 0
    while hasattr(engine, 'func') and seen < 8:      # unwrap functools.partial
        engine, seen = engine.func, seen + 1
    return engine is _NATIVE_AXES_ENGINE

# ====================================================================
# 3. Model Fetchers (Surface & Upper-Air)
# ====================================================================

def fetch_rap_full(extent):
    logging.info("Fetching RAP Surface Variables & Elevation Geopotential...")
    try:
        buffer = 8.0
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]
        ncss = _tds_subset('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml')
        available = set(ncss.variables)

        def find_var(options):
            for opt in options:
                if opt in available: return opt
            return None

        temp_var = find_var(['Temperature_height_above_ground', 'Temperature_surface', 'tmp2m'])
        dp_var = find_var(['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface', 'dpt2m'])
        # The UCAR RAP CONUS 13 km feed carries NO 2 m dewpoint under any of
        # those names — only 2 m RH. Without this fallback RAP contributed
        # temperature and MSLP to the surface blend but ZERO dewpoint, so the
        # dewpoint chart (and the RH chart derived from T/Td) was quietly
        # HRRR+RTMA-only and went blank everywhere those two don't reach.
        rap_rh_var = find_var(['Relative_humidity_height_above_ground']) if not dp_var else None
        u_var = find_var(['u-component_of_wind_height_above_ground', 'u-component_of_wind_surface'])
        v_var = find_var(['v-component_of_wind_height_above_ground', 'v-component_of_wind_surface'])
        sfc_press_var = find_var(['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl'])
        orog_var = find_var(['Geopotential_height_surface', 'orography', 'HGT_surface'])
        pw_var = find_var(['Precipitable_water_entire_atmosphere_single_layer',
                           'Precipitable_water_entire_atmosphere'])

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)

        vars_to_fetch = [v for v in [temp_var, dp_var, rap_rh_var, u_var, v_var,
                                     sfc_press_var, orog_var, pw_var] if v]
        query.variables(*vars_to_fetch)
        _apply_analysis_time(query)
        data = ncss.get_data(query)

        # This feed carries no 2 m dewpoint, so rap_rh_var is ALWAYS in the
        # request — which is exactly the case _latlon_arrays exists for.
        lat, lon = _latlon_arrays(data, vars_to_fetch)

        def get_val(v_name):
            val = data.variables[v_name][:].squeeze()
            if val.ndim == 3: val = val[0]
            return val

        t_k = get_val(temp_var)
        if dp_var:
            dp_f = (get_val(dp_var) - 273.15) * 9 / 5 + 32
        elif rap_rh_var:
            dp_f = compute_dewpoint(t_k, get_val(rap_rh_var)) * 9 / 5 + 32   # °C -> °F
        else:
            dp_f = np.full_like(t_k, np.nan)
        p_sfc = get_val(sfc_press_var)
        elev = get_val(orog_var) if orog_var else np.zeros_like(t_k)
        
        calculated_mslp = (p_sfc / 100.0) if sfc_press_var else np.zeros_like(t_k)

        return {
            'lat': lat, 'lon': lon,
            'temp': (t_k - 273.15) * 9/5 + 32,
            'dewpoint': dp_f,
            'u': get_val(u_var) * 1.94384, 'v': get_val(v_var) * 1.94384,
            'pressure': calculated_mslp,
            'pwat': get_val(pw_var) if pw_var else None   # kg/m^2 == mm
        }
    except Exception as e:
        logging.error(f"RAP Surface Fetch Failed: {e}")
        _drop_last_model()
        return None

# Composite sectors whose second bird is Meteosat/SEVIRI (EUMETSAT Data Tailor):
# these need EUMETSAT creds and are subject to the NRT license-gate 403 on
# <1 h-old imagery (see sat.py fetch_seviri; not usage throttling).
# (Mirrors sat.py's COMPOSITE_SECTORS 'birds' entries; sat is NOT importable
# here -- see the HDF5 note in fetch_composite_wv -- so the set is duplicated.)
_SEVIRI_COMPOSITE_SECTORS = {'composite_atlantic', 'composite_tropatl', 'composite_natl'}
COMPOSITE_WV_TTL_MIN = 20   # reuse a fetched grid this long (GOES FD cadence is 10 min)

# Set by fetch_composite_wv when the grid it hands back actually contains a
# Meteosat pane; generate_upper_air_map reads it to decide whether the EUMETSAT
# license para. 6 attribution belongs on the chart. A module global (rather than a
# return value) because the regional adapters monkeypatch fetch_composite_wv and
# thread the result through unchanged -- the flag rides along without touching
# every wrapper's signature.
_EUMETSAT_IN_FRAME = False


def _finish_composite(sector, result):
    """Vet a finished composite grid and record whether it carries EUMETSAT pixels.

    A grid whose brightness temperatures are ENTIRELY non-finite is treated as no
    grid at all (returns None). The mosaic builder happily reports success for a
    box its birds cannot see -- ask composite_conus for the West Pacific and it
    resamples GOES East+West into an all-NaN field -- and run_upper_air_pipeline
    only falls through to the single-bird fetch when this returns None. Without
    the check, an out-of-view composite silently wins: blank WV imagery, and a
    GOES credit on the banner for pixels no GOES bird produced. Partly-NaN grids
    are normal (limb gaps, one bird out of view) and pass through untouched."""
    global _EUMETSAT_IN_FRAME
    if result is not None and not np.any(np.isfinite(result[2])):
        logging.info("Composite WV: no satellite pixels over this box "
                     f"({sector} sees none of it); falling back to single-bird.")
        result = None
    _EUMETSAT_IN_FRAME = bool(result is not None and sector in _SEVIRI_COMPOSITE_SECTORS)
    # Same chokepoint names the imagery on the banner's source list — only when
    # a grid actually came back, since every bail-out above returns None and the
    # chart then falls through to the single bird or the RH simulation.
    if result is not None:
        fb_banner.note_source('GOES + METEOSAT CH9 WV' if _EUMETSAT_IN_FRAME
                              else 'GOES CH9 WV COMPOSITE')
    return result


def fetch_composite_wv(extent=None, sector='composite_conus'):
    """Composite Ch 9 Water Vapor over `extent` for the given sat.py sector
    (default: the GOES East+West CONUS blend; the Atlantic adapter passes
    'composite_atlantic' for GOES-East + Meteosat-0°). Returns
    (lon_1d, lat_1d, wv_degC_2d, timestamp) or None -> caller falls back to the
    single-bird fetch_goes_ch9, then the RH simulation.

    Runs sat.build_composite_grid in a SUBPROCESS on purpose: sat reads the GOES
    S3 netCDFs with the h5netcdf (h5py) engine, and this process has already loaded
    netCDF4 (via siphon/xarray-OPeNDAP). Both bundle their own libhdf5, and mixing
    them in one process corrupts HDF5 state ("H5DSget_num_scales" errors). A fresh
    interpreter isolates h5py's HDF5 from netCDF4's; the grid comes back via .npz.

    Same protections as the tropical scripts' fetch_composite_ir:
      * cross-agency sectors bail early without EUMETSAT creds, and honor the
        shared /tmp 403 memo (an NRT license-gate 403 that survives even
        fetch_seviri's aged-slot fallback parks ALL composite fetches on
        their fallbacks for 15 min);
      * the fetch window is padded ±4° so view aspect-padding never exposes
        bare strips;
      * the finished grid is cached (fb_comp_wv_<hash>.npz, 20 min TTL) --
        re-renders and animation reruns skip the subprocess entirely."""
    import subprocess, tempfile, json, hashlib, time as _time
    global _EUMETSAT_IN_FRAME
    _EUMETSAT_IN_FRAME = False      # clear first: every bail-out below draws no Meteosat
    if ANALYSIS_DT is not None:
        logging.info("Composite WV: archive hour requested (real satellite is "
                     "current-only); falling back to the RH simulation.")
        return None
    if extent is None: extent = EXTENT
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    temp_dir = tempfile.gettempdir()
    _memo = os.path.join(temp_dir, "fb_comp_ir_throttled")   # shared across products
    if sector in _SEVIRI_COMPOSITE_SECTORS:
        if not (os.environ.get('EUMETSAT_KEY') and os.environ.get('EUMETSAT_SECRET')):
            logging.info("Composite WV: EUMETSAT creds not set; falling back to single-bird.")
            return None
        try:
            if os.path.exists(_memo) and (_time.time() - os.path.getmtime(_memo) < 15 * 60):
                logging.info("Composite WV: EUMETSAT 403 memo fresh (NRT license gate); falling back to single-bird.")
                return None
        except OSError:
            pass

    # Pad the FETCH window (see tropical_atl.fetch_composite_ir): the grid covers
    # only what's asked, so aspect padding of the view needs margin. Pad before
    # the cache key so every caller with the same base extent shares one grid.
    _PAD = 4.0
    lon0, lon1 = max(-180.0, lon0 - _PAD), min(180.0, lon1 + _PAD)
    lat0, lat1 = max(-70.0, lat0 - _PAD), min(70.0, lat1 + _PAD)

    _key = hashlib.sha1(f"wv09|{sector}|{lon0:.2f},{lon1:.2f},{lat0:.2f},{lat1:.2f}"
                        .encode()).hexdigest()[:12]
    cache_path = os.path.join(temp_dir, f"fb_comp_wv_{_key}.npz")
    try:
        if os.path.exists(cache_path) and (_time.time() - os.path.getmtime(cache_path)
                                           < COMPOSITE_WV_TTL_MIN * 60):
            d = np.load(cache_path)
            res = (d['lon'].copy(), d['lat'].copy(), d['wv'].copy(), str(d['ets']))
            d.close()
            logging.info(f"Composite WV: grid cache hit ({os.path.basename(cache_path)}).")
            return _finish_composite(sector, res)
    except Exception as e:
        logging.info(f"Composite WV: unreadable grid cache ({e}); refetching.")

    logging.info(f"Fetching composite Ch 9 WV background ({sector}, isolated)...")
    proj_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = None
    prog = (
        "import sys, json, logging; logging.disable(logging.CRITICAL);"
        "import numpy as np, sat;"
        "ext = json.loads(sys.argv[1]); out = sys.argv[2]; sec = sys.argv[3];"
        "lon, lat, wv, chn, wts, ets, e = sat.build_composite_grid(9, sec, extent=ext);"
        "np.savez_compressed(out, lon=lon, lat=lat, wv=wv, ets=np.array(str(ets)))"
    )
    try:
        with tempfile.NamedTemporaryFile(suffix='.npz', delete=False) as tf:
            out_path = tf.name
        r = subprocess.run([sys.executable, '-c', prog,
                            json.dumps([lon0, lon1, lat0, lat1]), out_path, sector],
                           cwd=proj_dir, timeout=420, capture_output=True, text=True)
        if r.returncode != 0:
            logging.error(f"The water-vapor composite step failed: "
                          f"{r.stderr.strip()[-300:]}")
            if '403' in (r.stderr or '') and sector in _SEVIRI_COMPOSITE_SECTORS:
                try:
                    with open(_memo, 'w') as _mf:
                        _mf.write('403')
                except OSError:
                    pass
            return None
        d = np.load(out_path)
        res = (d['lon'].copy(), d['lat'].copy(), d['wv'].copy(), str(d['ets']))
        d.close()
        try:
            os.replace(out_path, cache_path)
            out_path = None
            _now = _time.time()
            for _fn in os.listdir(temp_dir):
                if _fn.startswith("fb_comp_wv_") and _fn.endswith(".npz"):
                    _p = os.path.join(temp_dir, _fn)
                    if _now - os.path.getmtime(_p) > 6 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        logging.info(f"✅ Composite WV fetched (valid {res[3]}).")
        return _finish_composite(sector, res)
    except Exception as e:
        logging.error(f"Composite WV fetch failed: {e}")
        return None
    finally:
        if out_path and os.path.exists(out_path):
            try: os.remove(out_path)
            except OSError: pass


# Best single bird per SPC mesoscale sector for the 500wv background. Mirrors
# sat.py's own split: the 3 WESTERN sectors sit near GOES-West's 137.2W nadir
# (GOES-East sees them ~55-65 deg off-nadir), everything from the Plains east is
# GOES-East's domain. So a sub-sector gets ONE clean, near-nadir bird instead of
# the two-bird composite (which the full-CONUS 500wv still uses -- no single bird
# images all of CONUS well).
_SPC_SECTOR_BIRD = {
    'nw': 'goes_west', 'sw': 'goes_west', 'gb': 'goes_west',
    'nplains': 'goes_east', 'cplains': 'goes_east', 'splains': 'goes_east',
    'mw': 'goes_east', 'gl': 'goes_east', 'ne': 'goes_east',
    'ec': 'goes_east', 'se': 'goes_east',
}
_GOES_BIRD_ID = {'goes_west': ('18', 'noaa-goes18'), 'goes_east': ('19', 'noaa-goes19')}
GOES_WV_SINGLE_TTL_MIN = 20    # reuse a fetched grid this long (GOES FD cadence is 10 min)


def fetch_goes_wv_single(extent, bird):
    """Single-bird GOES Ch9 Water Vapor (°C) over `extent`, resampled to a plain
    lon/lat (PlateCarree) grid -- the SPC sub-sector background, in place of the
    two-bird composite. `bird` is 'goes_west' or 'goes_east'. Returns
    (lon_1d, lat_1d, wv_degC_2d, timestamp) matching fetch_composite_wv's contract,
    so it renders through the SAME composite imshow path, or None -> caller falls
    back to fetch_goes_ch9 then the RH simulation.

    Always GOES-only, so it clears the EUMETSAT attribution flag: an SPC sector
    rendered after an Atlantic one in the same process must not inherit its credit.

    Reuses sat.py's per-side fetch + geostationary->lonlat resample
    (sat._composite_fetch_side / _resample_geos_to_lonlat) for JUST this bird: no
    second bird, no seam, no blend. Rides the FULL DISK feed index-cropped to the
    box (skip=1 -> full native 2 km Ch9) so the western sectors, which run east past
    the GOES-West PACUS limb, still fill -- same mechanism sat.py's west_nw/sw/gb use.

    Runs in a SUBPROCESS for the same HDF5 reason as fetch_composite_wv, caches the
    finished grid (fb_goes_wv_<hash>.npz, TTL GOES_WV_SINGLE_TTL_MIN) keyed by
    (bird, extent) so re-renders and animation reruns skip the subprocess."""
    import subprocess, tempfile, json, hashlib, time as _time
    global _EUMETSAT_IN_FRAME
    _EUMETSAT_IN_FRAME = False
    if ANALYSIS_DT is not None:
        logging.info("GOES-single WV: archive hour requested (real satellite is "
                     "current-only); falling back to the RH simulation.")
        return None
    sat_id, bucket = _GOES_BIRD_ID.get(bird, _GOES_BIRD_ID['goes_east'])
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)

    # Pad the FETCH window (same reason as fetch_composite_wv: the grid covers only
    # what's asked, so view aspect-padding needs margin). Pad before the cache key.
    _PAD = 4.0
    lon0, lon1 = max(-180.0, lon0 - _PAD), min(180.0, lon1 + _PAD)
    lat0, lat1 = max(-70.0, lat0 - _PAD), min(70.0, lat1 + _PAD)
    _RES = 0.02          # ~native 2 km Ch9 for a zoomed sub-sector

    temp_dir = tempfile.gettempdir()
    _key = hashlib.sha1(f"wv09|{bird}|{lon0:.2f},{lon1:.2f},{lat0:.2f},{lat1:.2f}"
                        .encode()).hexdigest()[:12]
    cache_path = os.path.join(temp_dir, f"fb_goes_wv_{_key}.npz")
    try:
        if os.path.exists(cache_path) and (_time.time() - os.path.getmtime(cache_path)
                                           < GOES_WV_SINGLE_TTL_MIN * 60):
            d = np.load(cache_path)
            res = (d['lon'].copy(), d['lat'].copy(), d['wv'].copy(), str(d['ets']))
            d.close()
            logging.info(f"GOES-single WV: grid cache hit ({os.path.basename(cache_path)}).")
            fb_banner.note_source(f"GOES-{sat_id} CH9 WV")
            return res
    except Exception as e:
        logging.info(f"GOES-single WV: unreadable grid cache ({e}); refetching.")

    logging.info(f"Fetching single-bird {bird} Ch 9 WV background (isolated)...")
    proj_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = None
    prog = (
        "import sys, json, logging; logging.disable(logging.CRITICAL);"
        "import numpy as np, sat;"
        "ext = json.loads(sys.argv[1]); out = sys.argv[2];"
        "sid = sys.argv[3]; bkt = sys.argv[4];"
        "lon0, lon1, lat0, lat1 = ext;"
        "x, y, proj, val, ts, chn = sat._composite_fetch_side(sid, bkt, '09', 'FullDisk', ext, 0, 1);"
        f"tlon = np.arange(lon0, lon1, {_RES}); tlat = np.arange(lat0, lat1, {_RES});"
        "wv = sat._resample_geos_to_lonlat(x, y, val, proj, tlon, tlat);"
        "np.savez_compressed(out, lon=tlon, lat=tlat, wv=wv.astype(np.float32), ets=np.array(str(ts)))"
    )
    try:
        with tempfile.NamedTemporaryFile(suffix='.npz', delete=False) as tf:
            out_path = tf.name
        r = subprocess.run([sys.executable, '-c', prog,
                            json.dumps([lon0, lon1, lat0, lat1]), out_path, sat_id, bucket],
                           cwd=proj_dir, timeout=300, capture_output=True, text=True)
        if r.returncode != 0:
            logging.error(f"The GOES water-vapor step failed: "
                          f"{(r.stderr or '').strip()[-300:]}")
            return None
        d = np.load(out_path)
        res = (d['lon'].copy(), d['lat'].copy(), d['wv'].copy(), str(d['ets']))
        d.close()
        try:
            os.replace(out_path, cache_path)
            out_path = None
            _now = _time.time()
            for _fn in os.listdir(temp_dir):
                if _fn.startswith("fb_goes_wv_") and _fn.endswith(".npz"):
                    _p = os.path.join(temp_dir, _fn)
                    if _now - os.path.getmtime(_p) > 6 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        logging.info(f"✅ Single-bird {bird} WV fetched (valid {res[3]}).")
        fb_banner.note_source(f"GOES-{sat_id} CH9 WV")
        return res
    except Exception as e:
        logging.error(f"GOES-single WV fetch failed: {e}")
        return None
    finally:
        if out_path and os.path.exists(out_path):
            try: os.remove(out_path)
            except OSError: pass


def fetch_goes_ch9():
    """Fetches real GOES-16 Ch 9 Water Vapor for the background overlay.

    NOAA imagery, so it clears the EUMETSAT attribution flag (the Mideast adapter
    replaces this function with a Meteosat fetcher that sets it instead)."""
    global _EUMETSAT_IN_FRAME
    _EUMETSAT_IN_FRAME = False
    if ANALYSIS_DT is not None:
        logging.info("Archive hour requested: real GOES imagery is current-only; "
                     "the 500wv product falls back to its RH-simulated WV.")
        return None, None
    logging.info("Fetching real GOES-16 Ch 9 Water Vapor for background overlay...")
    try:
        import metpy
        cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/products/CloudAndMoistureImagery/CONUS/Channel09/current/catalog.xml')
        datasets = sorted(list(cat.datasets.values()), key=lambda d: d.name)
        latest_url = datasets[-1].access_urls['OPeNDAP']
        
        ds = xr.open_dataset(latest_url)
        ds = ds.metpy.parse_cf()
        var = ds['Sectorized_CMI'] if 'Sectorized_CMI' in ds else ds['CMI']
        logging.info("✅ GOES-16 Data Fetched Successfully.")
        fb_banner.note_source('GOES-EAST CH9 WV')
        return ds, var
    except ImportError:
        logging.error("MetPy is required for real GOES overlays. Run: pip install metpy")
        return None, None
    except Exception as e:
        logging.error(f"Failed to fetch GOES data: {e}")
        return None, None
    
def fetch_hrrr_sfc(extent):
    logging.info("Fetching HRRR Surface Data & Surface Pressure...")
    try:
        buffer = 8.0
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]
        ncss = _tds_subset('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml')
        available = set(ncss.variables)

        def find(opts):
            for o in opts: 
                if o in available: return o
            return None

        t_var = find(['Temperature_height_above_ground', 'Temperature_surface'])
        dp_var = find(['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface'])
        u_var = find(['u-component_of_wind_height_above_ground', 'u-component_of_wind_surface'])
        v_var = find(['v-component_of_wind_height_above_ground', 'v-component_of_wind_surface'])
        sfc_p_var = find(['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl'])
        orog_var = find(['Geopotential_height_surface', 'HGT_surface'])
        pw_var = find(['Precipitable_water_entire_atmosphere_single_layer',
                       'Precipitable_water_entire_atmosphere'])

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)

        valid_vars = [v for v in [t_var, dp_var, u_var, v_var, sfc_p_var, orog_var, pw_var] if v]
        query.variables(*valid_vars)
        _apply_analysis_time(query)
        data = ncss.get_data(query)
        
        lat, lon = _latlon_arrays(data, valid_vars)

        def get(name):
            if not name: return np.zeros_like(lat)
            val = data.variables[name][:].squeeze()
            if val.ndim == 3: val = val[0]
            return val

        t_k = get(t_var)
        dp_k = get(dp_var) if dp_var else np.full_like(t_k, np.nan)
        p_sfc = get(sfc_p_var)
        elev = get(orog_var) if orog_var else np.zeros_like(t_k)
        
        calculated_mslp = p_sfc / 100.0

        return {
            'lat': lat, 'lon': lon,
            'temp': (t_k - 273.15) * 9/5 + 32,
            'dewpoint': (dp_k - 273.15) * 9/5 + 32,
            'u': get(u_var) * 1.94384, 'v': get(v_var) * 1.94384,
            'pressure': calculated_mslp,
            'pwat': get(pw_var) if pw_var else None   # kg/m^2 == mm
        }
    except Exception as e:
        logging.error(f"HRRR Surface Fetch Failed: {e}")
        _drop_last_model()
        return None

def fetch_rtma_sfc(extent):
    logging.info("Fetching RTMA 2.5km Surface Analysis...")
    try:
        buffer = 8.0
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]

        ncss = _tds_subset('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RTMA/CONUS_2p5km/latest.xml')
        available = set(ncss.variables)
        
        def get_best_match(keywords, fallback):
            for kw in keywords:
                if kw in available: return kw
            for var_name in available:
                if 'error' in var_name.lower() or 'uncertainty' in var_name.lower():
                    continue
                if all(k in var_name for k in keywords[0].split('_') if len(k)>3):
                    return var_name
            return fallback

        t_var = get_best_match(['Temperature_height_above_ground', 'Temperature_surface', 'tmp2m'], 'Temperature_height_above_ground')
        dp_var = get_best_match(['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface', 'dpt2m'], 'Dewpoint_temperature_height_above_ground')
        u_var = get_best_match(['u-component_of_wind_height_above_ground', 'u-component_of_wind_surface'], 'u-component_of_wind_height_above_ground')
        v_var = get_best_match(['v-component_of_wind_height_above_ground', 'v-component_of_wind_surface'], 'v-component_of_wind_height_above_ground')
        sfc_p_var = get_best_match(['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl'], None)
        orog_var = get_best_match(['Geopotential_height_surface', 'HGT_surface'], 'Geopotential_height_surface')

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        
        valid_vars = [v for v in [t_var, dp_var, u_var, v_var, sfc_p_var, orog_var] if v]
        query.variables(*valid_vars)
        _apply_analysis_time(query)
        data = ncss.get_data(query)
        
        lat, lon = _latlon_arrays(data, valid_vars)

        def get(name):
            if not name: return np.zeros_like(lat)
            val = data.variables[name][:].squeeze()
            if val.ndim == 3: val = val[0]
            return val

        t_k = get(t_var)
        dp_k = get(dp_var) if dp_var else np.full_like(t_k, np.nan)
        p_sfc = get(sfc_p_var)
        elev = get(orog_var) if orog_var else np.zeros_like(t_k)
        
        calculated_mslp = p_sfc / 100.0

        return {
            'lat': lat, 'lon': lon,
            'temp': (t_k - 273.15) * 9/5 + 32,
            'dewpoint': (dp_k - 273.15) * 9/5 + 32,
            'u': get(u_var) * 1.94384, 'v': get(v_var) * 1.94384,
            'pressure': calculated_mslp
        }
    except Exception as e:
        logging.error(f"RTMA Fetch Failed: {e}")
        _drop_last_model()
        return None

def _ncss_valid_time(data):
    """The hour an NCSS response actually answered with, or None.

    NCSS snaps a time request to the nearest step the dataset carries, so
    what was asked for and what arrived are two different facts — and the
    one worth putting on a plate is what arrived. The axis comes back named
    time / time1 / time2 depending on which variables shared the request,
    with its epoch in the units string ("Hour since 2026-09-08T18:00:00Z").

    Guarded to None throughout: this decorates a source line, and a field
    that arrived must never be thrown away over the label for it."""
    try:
        for name, var in data.variables.items():
            if not str(name).startswith('time'):
                continue
            units = str(getattr(var, 'units', '') or '')
            m = re.match(r'\s*(\w+)\s+since\s+(.+?)\s*$', units)
            if not m:
                continue
            step, epoch = m.group(1).lower(), m.group(2).strip()
            epoch = epoch.replace('Z', '+00:00').replace('T', ' ')
            base = datetime.fromisoformat(epoch)
            if base.tzinfo is None:
                base = base.replace(tzinfo=timezone.utc)
            off = float(np.ravel(np.asarray(var[:]))[0])
            per = {'hour': 3600.0, 'hours': 3600.0, 'minute': 60.0,
                   'minutes': 60.0, 'second': 1.0, 'seconds': 1.0,
                   'day': 86400.0, 'days': 86400.0}.get(step)
            if per is None:
                continue
            return base + timedelta(seconds=off * per)
    except Exception as e:                                     # noqa: BLE001
        logging.debug("NCSS time axis unreadable (%s)", e)
    return None


def fetch_gfs_sfc(extent, buffer=8.0):
    """GFS 0.25° surface fields (2 m T/Td, 10 m wind, MSLP) in the SAME dict
    shape as fetch_rap_full, for the surface blend's FRINGE tier.

    RAP, HRRR and RTMA are CONUS models on Lambert grids: their domains fall
    away at the corners of a lon/lat frame, which is why a full-CONUS chart
    opens a blank wedge over the eastern Pacific, the Gulf's southern reach
    and the Bahamas — the dewpoint fill, the isobars and the barbs are all
    distance-masked off there because there is no model data within 30 km.
    GFS is global and fills exactly that ring (see blend_surface_models, which
    drops every GFS point that lands near a CONUS-model one, so the coarse
    field never touches the interior).

    THE HOUR IT IS VALID AT is the hour the chart is drawing — analysis_stamp,
    the same clock the plate is stamped with — and NOT the run's f000, which
    is what this asked for until Evan caught it on the mesoanalysis globe:
    "the mesoanalysis lags behind - i know its a blend but it shouldnt lag
    behind that much". It was not the blending. UCAR's relay trails NCEP by
    hours, so on 09 Sep 2026 at 0507Z the newest posted run there was the
    PREVIOUS DAY'S 18Z and its f000 is what came back: an eleven-hour-old
    analysis, filling every ring outside the CONUS models on a page stamped
    05Z. Lowell's centre sat at 24.5N in that field and at 26.2N in the
    tropical tab's, a hundred and five miles apart, and both were labelled
    the current analysis.

    The run stays whatever the relay has — that is the feed's business — but
    the HOUR asked of it is ours, and a nine-hour forecast from an old run
    beats its own analysis by a wide margin when the question is "where is
    this low now". NCSS snaps to the nearest step it carries (three-hourly on
    this collection), and the returned `valid` says which one answered so a
    caller can put it on the plate rather than assume.

    An archive frame is unchanged: --past already pinned the Best series to
    its own hour, which was always the right idea -- it simply never applied
    to the live page."""
    valid_dt = ANALYSIS_DT
    logging.info("Fetching GFS 0.25 surface fields (fringe tier beyond the "
                 "CONUS models)...")
    try:
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]
        gfs_cat = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml'
        if ANALYSIS_DT is not None:
            ncss = _tds_subset(gfs_cat)
            ds_name = ''
        else:
            ds0 = latest_dataset(gfs_cat)
            ncss = ds0.subset()
            ds_name = ds0.name
        available = set(ncss.variables)

        def find_var(options):
            for opt in options:
                if opt in available:
                    return opt
            return None

        t_var = find_var(['Temperature_height_above_ground'])
        dp_var = find_var(['Dewpoint_temperature_height_above_ground'])
        rh_var = find_var(['Relative_humidity_height_above_ground'])
        u_var = find_var(['u-component_of_wind_height_above_ground'])
        v_var = find_var(['v-component_of_wind_height_above_ground'])
        p_var = find_var(['Pressure_reduced_to_MSL_msl',
                          'MSLP_Eta_model_reduction_msl'])
        if t_var is None or p_var is None:
            logging.info("GFS fringe: feed carries no 2 m temperature / MSLP; "
                         "the chart renders on the CONUS models alone.")
            _drop_last_model()
            return None

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*[v for v in (t_var, dp_var, rh_var, u_var, v_var, p_var) if v])
        # The hour the chart is drawing, from either road. Without a time
        # filter at all NCSS defaults to "present", which is a few forecast
        # hours into the run and nobody's stated hour.
        want = valid_dt if valid_dt is not None else analysis_stamp()
        want = want.replace(minute=0, second=0, microsecond=0)
        query.time(want.replace(tzinfo=None) if want.tzinfo else want)
        data = ncss.get_data(query)
        got = _ncss_valid_time(data)
        if got is not None:
            logging.info("GFS fringe: asked %s, served %s%s",
                         want.strftime('%d %HZ'), got.strftime('%d %HZ'),
                         f" (run {ds_name})" if ds_name else "")

        def get(name):
            """One field, squeezed to 2-D. A height_above_ground variable comes
            back with ALL its levels (T at 2/80/100 m, wind at 10..100 m) since
            NCSS takes one vertical filter for the whole request — index 0 is
            the lowest, i.e. the 2 m / 10 m level we want."""
            if not name:
                return None
            v = np.ma.filled(np.squeeze(data.variables[name][:]), np.nan)
            while v.ndim > 2:
                v = v[0]
            return np.asarray(v, dtype='float64')

        # rh_var is requested whenever the feed has no 2 m dewpoint, and
        # "Re-LAT-ive_humidity" outranks 'lat' on a substring scan — see
        # _latlon_arrays.
        lat, lon = _latlon_arrays(data, (t_var, dp_var, rh_var, u_var, v_var, p_var))
        if lat.ndim == 1:
            lon, lat = np.meshgrid(lon, lat)
        # GFS serves 0-360; the CONUS blend mesh is -180..180. Skipping this
        # wrap is the classic west-hemisphere failure (see fetch_gfs_pwat).
        if extent[0] < 0:
            lon = np.where(lon > 180.0, lon - 360.0, lon)

        t_k = get(t_var)
        dp_k = get(dp_var)
        if dp_k is None:
            rh = get(rh_var)
            dp_f = (compute_dewpoint(t_k, rh) * 9.0 / 5.0 + 32.0
                    if rh is not None else np.full_like(t_k, np.nan))
        else:
            dp_f = (dp_k - 273.15) * 9.0 / 5.0 + 32.0
        u_ms, v_ms = get(u_var), get(v_var)
        p_pa = get(p_var)

        logging.info(f"GFS fringe fetched ({np.asarray(t_k).shape}).")
        return {
            # WHEN this tier is for. The blend's other members are analyses
            # at the chart's own hour and this one is a short forecast from
            # a relayed run, so the two are not the same claim and the
            # source line is entitled to say which hour filled the ring.
            'valid': got,
            'lat': lat, 'lon': lon,
            'temp': (t_k - 273.15) * 9.0 / 5.0 + 32.0,
            'dewpoint': dp_f,
            'u': u_ms * 1.94384 if u_ms is not None else None,
            'v': v_ms * 1.94384 if v_ms is not None else None,
            'pressure': p_pa / 100.0,
        }
    except Exception as e:
        logging.warning(f"GFS fringe unavailable ({e}); the chart renders on "
                        f"the CONUS models alone.")
        _drop_last_model()
        return None


def fetch_gfs_pwat(extent, valid_dt=None, buffer=8.0, catalog=None,
                   reply_check=None):
    """GFS 0.25deg PWAT over ``extent``. With valid_dt=None (default) it asks
    for the hour the chart is drawing (analysis_stamp) — the same tier, the
    same fringe and the same correction as fetch_gfs_sfc, which is written up
    there: UCAR's relay can be most of a day behind NCEP, so the run's own
    f000 was arriving hours stale under a plate stamped now. Passing a
    ``valid_dt`` requests that FORECAST valid time instead (NCSS snaps to the
    nearest available step), which is how the overseas adapters serve their
    PWAT product at --fhr.

    ``catalog`` opens a pinned run's own catalog instead of latest.xml, and
    ``reply_check(data)`` is handed the raw NCSS reply before anything is read
    from it; raising there refuses the reply (logged, None returned). The
    polar disc engines use both, so a forecast frame is drawn from the run
    it is titled with and at the hour it is titled with."""
    if valid_dt is None and ANALYSIS_DT is not None:
        valid_dt = ANALYSIS_DT   # --past archive hour, served by the Best series
    logging.info("Fetching GFS 0.25 PWAT"
                 + (f" (valid {valid_dt:%Y-%m-%d %H%MZ})" if valid_dt
                    else f" (valid {analysis_stamp():%Y-%m-%d %HZ})")
                 + "...")
    try:
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]
        gfs_cat = catalog or 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml'
        if ANALYSIS_DT is not None:
            ncss = _tds_subset(gfs_cat)
            ds_name = ''
        else:
            ds0 = latest_dataset(gfs_cat)
            ncss = ds0.subset()
            ds_name = ds0.name

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables('Precipitable_water_entire_atmosphere_single_layer')
        want = valid_dt if valid_dt is not None else analysis_stamp()
        want = want.replace(minute=0, second=0, microsecond=0)
        query.time(want.replace(tzinfo=None) if want.tzinfo else want)
        data = ncss.get_data(query)
        if reply_check is not None:
            reply_check(data)
        _got = _ncss_valid_time(data)
        if _got is not None:
            logging.info("GFS PWAT: asked %s, served %s%s",
                         want.strftime('%d %HZ'), _got.strftime('%d %HZ'),
                         f" (run {ds_name})" if ds_name else "")

        pw = data.variables['Precipitable_water_entire_atmosphere_single_layer'][:].squeeze()
        if pw.ndim == 3: pw = pw[0]
        lat, lon = _latlon_arrays(
            data, ('Precipitable_water_entire_atmosphere_single_layer',))
        if lat.ndim == 1:
            lon, lat = np.meshgrid(lon, lat)
        # GFS serves 0-360 longitudes; normalize to -180..180 ONLY for
        # negative-convention extents (CONUS/ATL/EU), or the west-hemisphere
        # griddata goes zonal (see the surface-map regrid bug). Positive
        # extents that touch 180°E (WPac/AU) must KEEP 0-360 — wrapping a
        # few >180 columns to -179.x makes the mesh non-monotonic and
        # contourf smears horizontal streaks across the chart.
        if extent[0] < 0:
            lon = np.where(lon > 180, lon - 360, lon)
            # Extents crossing 0° (EU/ATL) can come back as two 0-360
            # segments that de-sort after the wrap; contourf needs a
            # monotonic mesh, so re-order the columns.
            if not np.all(np.diff(lon[0, :]) > 0):
                order = np.argsort(lon[0, :])
                lon, lat, pw = lon[:, order], lat[:, order], pw[:, order]
        return {'lat': lat, 'lon': lon, 'pwat': pw}
    except Exception as e:
        logging.error(f"GFS PWAT Fetch Failed: {e}")
        _drop_last_model()
        return None

def fetch_goes_tpw(extent):
    """Latest GOES-19 ABI L2 Total Precipitable Water (CONUS, 10 km, ~5-min
    cadence) from the NODD S3 bucket. Clear-sky only: keeps DQF_Overall == 0
    retrievals. Returns (lon_pts, lat_pts, pw_mm, scan_dt) or None.

    Read with netCDF4 on a downloaded temp file -- NOT h5netcdf/s3fs like
    sat.py -- so it stays on the libhdf5 already loaded by siphon/netCDF4
    (mixing h5py into this process corrupts HDF5 state; see fetch_composite_wv)."""
    import re, tempfile
    if ANALYSIS_DT is not None:
        logging.info("GOES TPW correction skipped for archive hours (the "
                     "clear-sky truth layer is current-only).")
        return None
    logging.info("Fetching GOES-19 L2 TPW (clear-sky truth layer)...")
    bucket = 'https://noaa-goes19.s3.amazonaws.com'
    now = datetime.now(timezone.utc)
    key = None
    try:
        for back in range(4):   # walk back up to 4 hours of prefixes
            t = now - timedelta(hours=back)
            prefix = f"ABI-L2-TPWC/{t.year}/{t.timetuple().tm_yday:03d}/{t.hour:02d}/"
            r = requests.get(f"{bucket}/?list-type=2&prefix={prefix}", timeout=30)
            keys = re.findall(r'<Key>([^<]+\.nc)</Key>', r.text)
            if keys:
                key = sorted(keys)[-1]
                break
        if key is None:
            logging.warning("GOES TPW: no recent ABI-L2-TPWC files found.")
            return None

        scan_dt = datetime.strptime(re.search(r'_s(\d{13})', key).group(1), '%Y%j%H%M%S')
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix='.nc', delete=False) as tf:
                tmp_path = tf.name
                tf.write(requests.get(f"{bucket}/{key}", timeout=60).content)

            import netCDF4
            d = netCDF4.Dataset(tmp_path)
            tpw = np.ma.filled(d.variables['TPW'][:], np.nan)          # mm
            dqf = np.ma.filled(d.variables['DQF_Overall'][:], 255)
            x = d.variables['x'][:].astype(np.float64)                 # radians
            y = d.variables['y'][:].astype(np.float64)
            p = d.variables['goes_imager_projection']
            lam0 = np.deg2rad(p.longitude_of_projection_origin)
            H = p.perspective_point_height + p.semi_major_axis
            req, rpol = p.semi_major_axis, p.semi_minor_axis
            d.close()
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

        # Standard GOES-R PUG fixed-grid -> lat/lon inversion
        xx, yy = np.meshgrid(x, y)
        with np.errstate(invalid='ignore'):
            a = np.sin(xx)**2 + np.cos(xx)**2 * (np.cos(yy)**2 + (req**2/rpol**2)*np.sin(yy)**2)
            b = -2.0 * H * np.cos(xx) * np.cos(yy)
            c = H**2 - req**2
            rs = (-b - np.sqrt(b**2 - 4*a*c)) / (2*a)
            sx = rs * np.cos(xx) * np.cos(yy)
            sy = -rs * np.sin(xx)
            sz = rs * np.cos(xx) * np.sin(yy)
            lat = np.rad2deg(np.arctan((req**2/rpol**2) * sz / np.sqrt((H - sx)**2 + sy**2)))
            lon = np.rad2deg(lam0 - np.arctan(sy / (H - sx)))

        good = ((dqf == 0) & np.isfinite(tpw) & np.isfinite(lat) & np.isfinite(lon)
                & (lon >= extent[0]-1) & (lon <= extent[1]+1)
                & (lat >= extent[2]-1) & (lat <= extent[3]+1)
                & (tpw >= 0) & (tpw <= 120))
        n = int(good.sum())
        if n < 500:
            logging.warning(f"GOES TPW: only {n} usable clear-sky pixels; skipping truth layer.")
            return None
        logging.info(f"GOES TPW: {n} clear-sky retrievals @ {scan_dt:%H:%M}Z ({os.path.basename(key)})")
        fb_banner.note_source('GOES-19 L2 TPW')
        return lon[good], lat[good], tpw[good], scan_dt
    except Exception as e:
        logging.error(f"GOES TPW Fetch Failed: {e}")
        return None

def fetch_upper_air_model(level):
    logging.info(f"Fetching RAP isobaric data for {level} Pa"
                 + (f" ({ANALYSIS_DT:%d %b %HZ} archive)" if ANALYSIS_DT else "")
                 + "...")
    try:
        ds = _tds_subset('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml')
        query = ds.query()
        query.lonlat_box(north=55, south=15, east=-60, west=-130)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables('Geopotential_height_isobaric', 'u-component_of_wind_isobaric',
                        'v-component_of_wind_isobaric', 'Temperature_isobaric', 'Relative_humidity_isobaric')
        query.vertical_level([level])
        _apply_analysis_time(query)

        data = ds.get_data(query)
        
        def get_var(name, fallbacks=None):
            if fallbacks is None:
                fallbacks = []
            for n in [name] + fallbacks:
                try:
                    var = data.variables[n][:].squeeze()
                    if var.ndim == 3:
                        var = var[0]
                    return var
                except:
                    continue
            return None

        result = {
            'lat': get_var('lat', ['latitude']),
            'lon': get_var('lon', ['longitude']),
            'hgt': get_var('Geopotential_height_isobaric'),
            'u': get_var('u-component_of_wind_isobaric'),
            'v': get_var('v-component_of_wind_isobaric'),
            'temp': get_var('Temperature_isobaric'),
            'rh': get_var('Relative_humidity_isobaric')
        }
        
        logging.info(f"✅ Successfully fetched RAP at {level} Pa")
        return result

    except Exception as e:
        logging.error(f"RAP fetch failed at {level} Pa: {e}")
        _drop_last_model()
        return None


# Reference to the native RAP CONUS fetcher. The OCONUS adapters and
# forecast_maps.py monkeypatch `fetch_upper_air_model` to their own GFS/NAM/HRRR
# fetch; blend_upper_air_models blends the NAM 3 km nest ONLY when this name is
# still the native RAP one, so the NAM tier never fires on an overseas region or
# a forecast model (where a CONUS nest would be wrong or just a wasted fetch).
_NATIVE_UA_FETCH = fetch_upper_air_model


# --- NAM 3 km CONUS nest upper-air (NOMADS grib filter) --------------------
# UCAR THREDDS does not carry the 3 km nest, so — like the HRRR-Smoke path — it
# comes from the NOMADS filter CGI (server-side var/level/box subset), decoded
# with _read_grib_msgs_small. blend_upper_air_models blends it as the high-res
# tier OVER RAP, feathered to RAP beyond the nest's CONUS domain so the
# limited-area edges (Mexico / the oceans) never reach the chart. Live uses the
# newest cycle+fhr that lands on 'now'; --past uses the cycle+fhr that lands on
# ANALYSIS_DT (NOMADS keeps the last few days, matching the --past window).
_NAM3K_CGI = 'https://nomads.ncep.noaa.gov/cgi-bin/filter_nam_conusnest.pl'
_NAM3K_PUB = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/nam/prod/nam.{ymd}/'
_NAM3K_FILE = 'nam.t{hh:02d}z.conusnest.hiresf{fhr:02d}.tm00.grib2'

# The CONUS nest's own footprint, rounded IN from the native grid corners.
# fetch_nam3k_upper intersects every request with this, so an oversized ask
# (a global frame layering the nest over GFS) requests the nest and not a
# box the model has never covered.
_NAM3K_DOMAIN = (-134.0, -60.0, 20.0, 53.0)
_NAM3K_CYCLES = (0, 6, 12, 18)
_NAM3K_MAX_FHR = 60
_NAM3K_STRIDE = 3          # ~9 km — plenty for the 0.1°/0.05° display mesh
_NAM_BLEND = True          # --no-nam turns the high-res tier off
_nam3k_run_cache = {}      # target top-of-hour -> (cycle_dt, fhr) | None


def _nam3k_resolve(target_dt):
    """(cycle_dt, fhr) for the NAM nest run that lands on target_dt: the newest
    cycle <= target with fhr = whole hours to target in [0, 60] whose file is
    actually posted (HEAD the tiny .idx). None if nothing reachable (NOMADS
    keeps only the last few days) -> caller falls back to RAP-only."""
    key = target_dt.replace(minute=0, second=0, microsecond=0)
    if key.tzinfo is None:
        key = key.replace(tzinfo=timezone.utc)
    if key in _nam3k_run_cache:
        return _nam3k_run_cache[key]
    result = None
    for back in range(0, 4):                 # up to ~3 days back (NOMADS depth)
        day = key - timedelta(days=back)
        for hh in sorted(_NAM3K_CYCLES, reverse=True):
            cycle = day.replace(hour=hh)
            if cycle > key:
                continue
            fhr = int(round((key - cycle).total_seconds() / 3600.0))
            if not (0 <= fhr <= _NAM3K_MAX_FHR):
                continue
            url = (_NAM3K_PUB.format(ymd=cycle.strftime('%Y%m%d'))
                   + _NAM3K_FILE.format(hh=hh, fhr=fhr) + '.idx')
            try:
                if requests.head(url, timeout=15,
                                 allow_redirects=True).status_code == 200:
                    result = (cycle, fhr)
                    break
            except Exception:
                continue
        if result:
            break
    _nam3k_run_cache[key] = result
    return result


def fetch_nam3k_upper(level, extent):
    """NAM 3 km CONUS nest isobaric fields (HGT/TMP/RH/UGRD/VGRD) at `level` Pa
    over `extent`, valid at the analysis/archive hour, as a dict shaped like
    fetch_upper_air_model (2-D lat/lon, so no regular-grid assumption). None on
    any failure so the caller simply keeps RAP-only."""
    if not _NAM_BLEND:
        return None
    target = ANALYSIS_DT if ANALYSIS_DT is not None else datetime.now(timezone.utc)
    run = _nam3k_resolve(target)
    if run is None:
        logging.info("NAM nest: no reachable cycle for this hour; RAP-only.")
        return None
    cycle, fhr = run
    mb = int(level / 100)
    # Intersect the ask with the nest's OWN footprint. The nest is a CONUS
    # grid; asking NOMADS for a box outside it is meaningless, and a global
    # frame (which layers this tier over GFS -- see UA_EXTRA_TIERS) would
    # otherwise request leftlon=-181. Every regional extent already sits
    # inside this box on the lon edges, and the lat clamp returns the same
    # grid either way, so no existing chart's request changes what it gets.
    w = max(_NAM3K_DOMAIN[0], extent[0] - 1.0)
    e = min(_NAM3K_DOMAIN[1], extent[1] + 1.0)
    s = max(_NAM3K_DOMAIN[2], extent[2] - 1.0)
    n = min(_NAM3K_DOMAIN[3], extent[3] + 1.0)
    if not (w < e and s < n):
        logging.info("NAM nest: this frame does not overlap the CONUS nest; "
                     "no 3 km tier here.")
        return None
    params = {
        'file': _NAM3K_FILE.format(hh=cycle.hour, fhr=fhr),
        'dir': f"/nam.{cycle:%Y%m%d}",
        'subregion': '',
        'leftlon': w, 'rightlon': e,
        'toplat': n, 'bottomlat': s,
        f'lev_{mb}_mb': 'on',
        'var_HGT': 'on', 'var_TMP': 'on', 'var_RH': 'on',
        'var_UGRD': 'on', 'var_VGRD': 'on',
    }
    logging.info(f"Fetching NAM 3 km nest {mb} hPa "
                 f"({cycle:%Y-%m-%d %HZ} F{fhr:03d})...")
    import tempfile
    path = None
    try:
        r = requests.get(_NAM3K_CGI, params=params, timeout=180)
        r.raise_for_status()
        if not r.content.startswith(b'GRIB'):
            logging.warning("The NAM 3 km data came back unreadable; using "
                            "the RAP alone for this chart.")
            return None
        tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
        tf.write(r.content); tf.close(); path = tf.name
        msgs = _read_grib_msgs_small(path)
        if 'gh' not in msgs:
            logging.warning("NAM nest reply missing geopotential height; RAP-only.")
            return None
        s = _NAM3K_STRIDE

        def clamp(name, lo, hi):
            if name not in msgs:
                return None
            v = np.asarray(msgs[name][0], dtype='float64')[::s, ::s]
            v[(v < lo) | (v > hi)] = np.nan
            return v

        _, la, lo = msgs['gh']
        # NOMADS CGI, not THREDDS — nothing registered this tier on the way in,
        # so the nest names itself here, on the success path only.
        fb_banner.note_source(f"NAM 3KM RUN {cycle:%H}Z")
        return {
            'lat': la[::s, ::s], 'lon': lo[::s, ::s],
            'hgt': clamp('gh', -800, 35000),
            'temp': clamp('t', 150, 340),
            'rh': clamp('r', 0, 105),
            'u': clamp('u', -200, 200),
            'v': clamp('v', -200, 200),
        }
    except Exception as e:
        logging.warning(f"NAM nest fetch failed ({e}); RAP-only.")
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


# --- ICON (DWD) high-res tier for the OCONUS adapters ---------------------
# The OCONUS adapters are GFS-only (0.25 deg ~25 km). ICON blends a higher-res
# tier over that GFS base:
#   * ICON global  — icosahedral (unstructured) ~13 km, POLE-SAFE (quasi-uniform
#     to +/-89.9 deg, no lat-lon singularity) — the only source that covers
#     WPac / AU / Arctic / Antarctica better than GFS. The grib carries NO
#     lat/lon, so the cell centres come from the one-time CLAT/CLON coordinate
#     files (cached for the process).
#   * ICON-EU      — regular lat-lon 6.5 km over the Europe box (carries its own
#     lat/lon), used where the chart sits inside that domain.
# Both are DWD open-data grib2.bz2. Returned as SCATTERED points subset to the
# chart extent, in the fetch_upper_air_model dict shape, so _interp_upper_to_grid
# triangulates them exactly like RAP/NAM. Blended by blend_upper_air_models.
_ICON_DIR = 'https://opendata.dwd.de/weather/nwp/{model}/grib/{hh:02d}/{var}/'
_ICON_EU_BOX = (-23.5, 62.5, 29.0, 70.5)      # ICON-EU regular-grid domain
_ICON_GLOBAL_CYCLES = (0, 6, 12, 18)
_ICON_EU_CYCLES = (0, 3, 6, 9, 12, 15, 18, 21)
_ICON_MAX_FHR = 180
_ICON_BLEND = True
_ICON_VALID_DT = None        # forecast valid time (adapters set it); None = now
# Forecast hour of the frame being rendered; the adapters set it per frame and
# analysis renders leave it 0. The ICON tier is an ANALYSIS device: at F000 both
# models are pinned to the same observations, so blending buys resolution for
# free. A forecast is a different thing — two models diverge with lead time —
# and a chart titled "GFS F096 Forecast" that is 97% ICON is simply mislabeled.
# So the tier is analysis-only, and a forecast frame stays single-model.
FORECAST_HOUR = 0
# One-shot flag: blend_icon_surface sets this to 'GFS/ICON Blend' when the ICON
# high-res SURFACE tier actually blended over GFS on the current render (global-
# ICON boxes only — CONUS/EU are left as-is), and draw_glass_map_header consumes
# it to relabel a trailing "(GFS)" surface title. 'GFS' = no blend this render.
_SFC_SOURCE_TAG = 'GFS'
_icon_coord_cache = {}       # 'global' -> (clat_deg, clon_deg)
_icon_run_cache = {}         # (model, target hour) -> (cycle_dt, fhr) | None


def _icon_url(model, run_dt, fhr, var_dir, var_up, level_mb=None):
    grid = 'regular-lat-lon' if model == 'icon-eu' else 'icosahedral'
    prefix = 'icon-eu_europe' if model == 'icon-eu' else 'icon_global'
    lvl = 'pressure-level' if level_mb is not None else 'single-level'
    lev = f"_{level_mb}" if level_mb is not None else ""
    fname = (f"{prefix}_{grid}_{lvl}_{run_dt:%Y%m%d%H}_{fhr:03d}{lev}_{var_up}"
             f".grib2.bz2")
    return _ICON_DIR.format(model=model, hh=run_dt.hour, var=var_dir) + fname


def _icon_download(url):
    """Download a DWD .grib2.bz2, decompress to a temp .grib2, return the path
    (or None on 404 / failure)."""
    import bz2 as _bz2
    import tempfile
    try:
        r = requests.get(url, timeout=150)
        if r.status_code != 200 or not r.content:
            return None
        raw = _bz2.decompress(r.content)
    except Exception:
        return None
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.write(raw); tf.close()
    return tf.name


def _icon_decode(path, want_coords):
    """1-D values (+ lat/lon in degrees when want_coords) from a single-message
    ICON grib. Regular grids carry lat/lon; the icosahedral global does not, so
    want_coords=False there and the cached CLAT/CLON are used instead."""
    import eccodes as ec
    with open(path, 'rb') as fh:
        gid = ec.codes_grib_new_from_file(fh)
        try:
            v = np.asarray(ec.codes_get_array(gid, 'values'), dtype='float64')
            try:
                mv = float(ec.codes_get(gid, 'missingValue')); v[v == mv] = np.nan
            except Exception:
                pass
            v[np.abs(v) > 1e14] = np.nan
            lat = lon = None
            if want_coords:
                lat = np.asarray(ec.codes_get_array(gid, 'latitudes'), 'float64')
                lon = np.asarray(ec.codes_get_array(gid, 'longitudes'), 'float64')
            return v, lat, lon
        finally:
            ec.codes_release(gid)


def _icon_global_coords():
    """Cell-centre (lat, lon) in degrees for the ICON global icosahedral mesh,
    from the DWD time-invariant CLAT/CLON files. Fetched once (the grid never
    changes) and cached for the process. None on failure -> global ICON off."""
    if 'global' in _icon_coord_cache:
        return _icon_coord_cache['global']
    coords = None
    target = _ICON_VALID_DT or ANALYSIS_DT or datetime.now(timezone.utc)
    run = _icon_resolve('icon', target)
    if run is not None:
        cyc, _ = run
        paths = []
        try:
            out = []
            for var in ('clat', 'clon'):
                url = (_ICON_DIR.format(model='icon', hh=cyc.hour, var=var)
                       + f"icon_global_icosahedral_time-invariant_{cyc:%Y%m%d%H}"
                       f"_{var.upper()}.grib2.bz2")
                p = _icon_download(url)
                if p is None:
                    raise RuntimeError(f"{var} unavailable")
                paths.append(p)
                out.append(_icon_decode(p, want_coords=False)[0])
            clat, clon = out
            clon = np.where(clon > 180, clon - 360, clon)
            coords = (clat, clon)
            logging.info(f"ICON global mesh coords cached ({clat.size} cells).")
        except Exception as e:
            logging.warning(f"ICON global coord fetch failed ({e}); global ICON off.")
        finally:
            for p in paths:
                try:
                    os.unlink(p)
                except OSError:
                    pass
    _icon_coord_cache['global'] = coords
    return coords


def _icon_resolve(model, target_dt):
    """(cycle_dt, fhr) whose valid hour == target_dt for `model` ('icon' or
    'icon-eu'): newest cycle <= target with fhr in [0, _ICON_MAX_FHR] whose FI
    500 file is posted (HEAD probe). None if nothing reachable."""
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=timezone.utc)
    key = (model, target_dt.replace(minute=0, second=0, microsecond=0))
    if key in _icon_run_cache:
        return _icon_run_cache[key]
    cycles = _ICON_EU_CYCLES if model == 'icon-eu' else _ICON_GLOBAL_CYCLES
    result = None
    base = key[1]
    for back_h in range(0, 30):
        cyc = base - timedelta(hours=back_h)
        if cyc.hour not in cycles:
            continue
        fhr = int(round((base - cyc).total_seconds() / 3600.0))
        if not (0 <= fhr <= _ICON_MAX_FHR):
            continue
        url = _icon_url(model, cyc, fhr, 'fi', 'FI', 500)
        try:
            if requests.head(url, timeout=15, allow_redirects=True).status_code == 200:
                result = (cyc, fhr)
                break
        except Exception:
            continue
    _icon_run_cache[key] = result
    return result


def fetch_icon_upper(level_pa, extent):
    """ICON high-res upper-air at `level_pa` over `extent`, valid at the chart
    time, as scattered points in the fetch_upper_air_model dict shape. Uses
    ICON-EU (6.5 km) when the extent sits inside the Europe box, else the
    pole-safe ICON global (13 km). None on any failure (caller keeps GFS)."""
    if not _ICON_BLEND or FORECAST_HOUR > 0:      # analysis-only tier
        return None
    # A tier that has to be thinned below the base it is meant to REFINE is
    # not a refinement, so a global frame declines this one BEFORE paying for
    # it. The subset there is the whole 2.9M-cell mesh, the decimation below
    # takes it to ~220k, and spread over the planet that is ~0.5 deg spacing
    # -- coarser than the 0.25 deg GFS base. Worse, ICON covers everything,
    # so the blend weight is ~1 nearly everywhere and the result would be a
    # SMOOTHER map than plain GFS. (Measured: a global 300 mb run blended
    # this at "95% of frame at full tier".)
    #
    # The global frame takes its detail from the BOUNDED regional models
    # instead -- ICON-EU over Europe, the NAM nest over CONUS -- which the
    # adapter layers on through UA_EXTRA_TIERS, each asked for its OWN box.
    # Same 150-degree threshold blend_grid_res uses to call a frame global.
    if (extent[1] - extent[0]) > 150:
        logging.info("ICON: a global frame cannot carry this tier at useful "
                     "density (the mesh would thin to ~0.5 deg, coarser than "
                     "the GFS base) — bounded regional tiers only.")
        return None
    model = 'icon-eu' if _extent_in_icon_eu(extent) else 'icon'
    target = _ICON_VALID_DT or ANALYSIS_DT or datetime.now(timezone.utc)
    run = _icon_resolve(model, target)
    if run is None:
        logging.info(f"ICON ({model}): no reachable cycle; GFS-only.")
        return None
    cyc, fhr = run
    mb = int(level_pa / 100)
    want = (('fi', 'FI'), ('t', 'T'), ('u', 'U'), ('v', 'V'), ('relhum', 'RELHUM'))
    is_global = (model == 'icon')
    coords = _icon_global_coords() if is_global else None
    if is_global and coords is None:
        return None
    logging.info(f"Fetching {model.upper()} {mb} hPa ({cyc:%Y-%m-%d %HZ} "
                 f"F{fhr:03d})...")
    raw = {}
    lat = lon = None
    try:
        for var_dir, var_up in want:
            p = _icon_download(_icon_url(model, cyc, fhr, var_dir, var_up, mb))
            if p is None:
                if var_up in ('FI', 'T'):
                    logging.warning(f"ICON {model} missing {var_up}; GFS-only.")
                    return None
                raw[var_up] = None
                continue
            try:
                vals, la, lo = _icon_decode(p, want_coords=not is_global)
            finally:
                try:
                    os.unlink(p)
                except OSError:
                    pass
            raw[var_up] = vals
            if not is_global and lat is None:
                lat, lon = la, np.where(lo > 180, lo - 360, lo)
        if is_global:
            lat, lon = coords
    except Exception as e:
        logging.warning(f"ICON {model} fetch failed ({e}); GFS-only.")
        return None
    # Subset the scattered points to the chart extent (+1 deg pad) BEFORE the
    # triangulation — a global field is 2.9M cells; the regional slice is ~100k.
    # Decimate huge slices (dense 6.5 km ICON-EU) to keep the Delaunay light —
    # the display mesh is only 0.1 deg, so ~220k points is already plenty.
    xmin, xmax, ymin, ymax = extent
    idx = np.where((lon >= xmin - 1) & (lon <= xmax + 1)
                   & (lat >= ymin - 1) & (lat <= ymax + 1))[0]
    if idx.size == 0:
        return None
    if idx.size > 260000:
        idx = idx[::int(np.ceil(idx.size / 220000.0))]

    def sub(name, lo_lim, hi_lim):
        a = raw.get(name)
        if a is None:
            return None
        a = a[idx].astype('float64')
        a[(a < lo_lim) | (a > hi_lim)] = np.nan
        return a

    hgt = sub('FI', -8000, 340000)
    if hgt is not None:
        hgt = hgt / 9.80665                    # geopotential (m2/s2) -> height (m)
    # DWD opendata, not THREDDS: the blend tier names itself for the chip.
    fb_banner.note_source(f"{model.upper()} RUN {cyc:%H}Z")
    return {
        'lat': lat[idx], 'lon': lon[idx],
        'hgt': hgt,
        'temp': sub('T', 150, 340),
        'u': sub('U', -200, 200),
        'v': sub('V', -200, 200),
        'rh': sub('RELHUM', 0, 105),
    }


def _extent_in_icon_eu(extent):
    """True when `extent` sits (mostly) inside the ICON-EU regular-grid domain,
    so the 6.5 km EU feed is preferable to 13 km global for that chart."""
    xmin, xmax, ymin, ymax = extent
    ex0, ex1, ey0, ey1 = _ICON_EU_BOX
    # overlap fraction of the chart extent that falls inside the EU box
    ox = max(0.0, min(xmax, ex1) - max(xmin, ex0))
    oy = max(0.0, min(ymax, ey1) - max(ymin, ey0))
    area = max(1e-6, (xmax - xmin) * (ymax - ymin))
    return (ox * oy) / area >= 0.9


def fetch_icon_surface(extent):
    """ICON high-res 2 m T/Td, 10 m wind and MSLP over `extent`, valid at the
    chart time, as scattered points already in the adapter surface units
    (degF, knots, hPa). ICON-EU (6.5 km) over Europe, pole-safe ICON global
    (13 km) elsewhere. None on any failure so the caller keeps its GFS grids."""
    if not _ICON_BLEND or FORECAST_HOUR > 0:      # analysis-only tier
        return None
    model = 'icon-eu' if _extent_in_icon_eu(extent) else 'icon'
    target = _ICON_VALID_DT or ANALYSIS_DT or datetime.now(timezone.utc)
    run = _icon_resolve(model, target)
    if run is None:
        return None
    cyc, fhr = run
    is_global = (model == 'icon')
    coords = _icon_global_coords() if is_global else None
    if is_global and coords is None:
        return None
    logging.info(f"Fetching {model.upper()} surface ({cyc:%Y-%m-%d %HZ} "
                 f"F{fhr:03d})...")
    want = (('t_2m', 'T_2M'), ('td_2m', 'TD_2M'), ('u_10m', 'U_10M'),
            ('v_10m', 'V_10M'), ('pmsl', 'PMSL'))
    raw = {}
    lat = lon = None
    try:
        for var_dir, var_up in want:
            p = _icon_download(_icon_url(model, cyc, fhr, var_dir, var_up))
            if p is None:
                raw[var_up] = None
                if var_up in ('T_2M', 'PMSL'):
                    logging.warning(f"ICON {model} missing {var_up}; GFS-only "
                                    f"surface.")
                    return None
                continue
            try:
                vals, la, lo = _icon_decode(p, want_coords=not is_global)
            finally:
                try:
                    os.unlink(p)
                except OSError:
                    pass
            raw[var_up] = vals
            if not is_global and lat is None:
                lat, lon = la, np.where(lo > 180, lo - 360, lo)
        if is_global:
            lat, lon = coords
    except Exception as e:
        logging.warning(f"ICON {model} surface fetch failed ({e}); GFS-only.")
        return None
    xmin, xmax, ymin, ymax = extent
    idx = np.where((lon >= xmin - 1) & (lon <= xmax + 1)
                   & (lat >= ymin - 1) & (lat <= ymax + 1))[0]
    if idx.size == 0:
        return None
    if idx.size > 260000:
        idx = idx[::int(np.ceil(idx.size / 220000.0))]

    def g(name, lo_lim, hi_lim):
        a = raw.get(name)
        if a is None:
            return None
        a = a[idx].astype('float64')
        a[(a < lo_lim) | (a > hi_lim)] = np.nan
        return a

    t_k = g('T_2M', 150, 340)
    td_k = g('TD_2M', 150, 340)
    u = g('U_10M', -150, 150)
    v = g('V_10M', -150, 150)
    p = g('PMSL', 87000, 109000)
    fb_banner.note_source(f"{model.upper()} RUN {cyc:%H}Z")
    return {
        'lat': lat[idx], 'lon': lon[idx],
        'temp_f': (t_k - 273.15) * 9 / 5 + 32 if t_k is not None else None,
        'dp_f': (td_k - 273.15) * 9 / 5 + 32 if td_k is not None else None,
        'u_kt': u * 1.94384 if u is not None else None,
        'v_kt': v * 1.94384 if v is not None else None,
        'mslp_hpa': p / 100.0 if p is not None else None,
    }


def blend_icon_surface(grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, extent):
    """Blend the ICON high-res surface tier over an adapter's GFS surface grids,
    feathered where ICON covers (so an ICON-EU domain edge fades to GFS). Same
    (grid_y, grid_x, temp, dp, u, v, mslp) 7-tuple back; a no-op returning the
    inputs unchanged when ICON is off / unavailable. The OCONUS adapters call
    this from fetch_gfs_surface so mslp/surfrh/surfdew all get the tier."""
    global _SFC_SOURCE_TAG
    _SFC_SOURCE_TAG = 'GFS'   # reset each render; set to the blend tag only on success
    if not _ICON_BLEND or g_temp is None:
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p
    icon = fetch_icon_surface(extent)
    if not icon or icon.get('temp_f') is None:
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p
    from scipy.spatial import Delaunay
    from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
    from scipy.ndimage import binary_erosion
    lon, lat = icon['lon'], icon['lat']
    valid = np.isfinite(lon) & np.isfinite(lat) & np.isfinite(icon['temp_f'])
    if valid.sum() < 50:
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p
    pts = np.column_stack((lon[valid], lat[valid]))
    try:
        tri = Delaunay(pts)
    except Exception:
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p

    def interp(field):
        v = field[valid]
        r = LinearNDInterpolator(tri, v)(grid_x, grid_y)
        cov = ~np.isnan(r)
        if np.any(~cov):
            r[~cov] = NearestNDInterpolator(pts, v)(grid_x[~cov], grid_y[~cov])
        return gaussian_filter(r, sigma=1.0), cov

    it, cov = interp(icon['temp_f'])
    res = blend_grid_res()
    er = binary_erosion(cov, iterations=max(2, int(round(0.4 / res))),
                        border_value=0)
    if not np.any(er):
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p
    w = np.clip(gaussian_filter(er.astype(np.float32),
                                sigma=max(1.5, 0.25 / res)), 0.0, 1.0)

    def mix(icon_field, gfs_field):
        if icon_field is None or gfs_field is None:
            return gfs_field
        ig, _ = interp(icon_field)
        return w * ig + (1.0 - w) * gfs_field

    g_temp = w * it + (1.0 - w) * g_temp
    g_dp = mix(icon['dp_f'], g_dp)
    g_u = mix(icon['u_kt'], g_u)
    g_v = mix(icon['v_kt'], g_v)
    g_p = mix(icon['mslp_hpa'], g_p)
    logging.info(f"Blended ICON surface over GFS "
                 f"({100.0 * np.mean(w > 0.5):.0f}% of frame at full ICON).")
    # Flag the blend for the surface-title relabel — global-ICON boxes only;
    # ICON-EU (EU) and CONUS keep their existing "(GFS)"/native labels.
    _SFC_SOURCE_TAG = 'GFS/ICON Blend' if not _extent_in_icon_eu(extent) else 'GFS'
    return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p


# ====================================================================
# 4. BLENDERS
# ====================================================================

# How far a GFS fringe point must sit from the nearest CONUS-model point to be
# used at all: inside that radius the CONUS models already own the pixel and a
# coarse global point would only drag their gradients.
#
# It also can't be too LARGE. Excluded points leave a void ring of (this + the
# 0.25° GFS spacing) between the two clouds, and any display pixel more than
# 0.3° from every point is masked out by interp_group — at 0.25° that left a
# handful of single-pixel holes stranded in the seam. 0.20 keeps the worst-case
# gap at 0.45°, so the farthest pixel in it sits 0.22° from a point and lives.
GFS_FRINGE_MIN_DEG = 0.20

# How far the TEMPERATURE background may be carried past real data.
#
# Temperature is the one field in the blend that bypasses interp_group's
# 0.3° extrapolation mask: the chart wants a filled background — the Gulf,
# the Atlantic shelf, Mexico — rather than a hole ringing every model
# domain, so beyond the hull it takes the nearest point's value outright.
#
# That is sound with a bound and a lie without one. On a CONUS extent the
# nearest real point is always a degree or two away, so the fill reads as
# what it is: the shore's air carried a little way out to sea. On the
# GLOBAL extent, the day the GFS fringe failed to arrive (07 Sep 2026 18Z),
# the same line carried a CONUS-only cloud across the whole planet — the
# edge nodes' values fanned out in Voronoi wedges from Kansas, and the
# globe painted the Eastern Hemisphere a flat 43 °F and the Southern a
# flat 85 °F. Every masked field went honestly blank; only temperature
# invented a world.
#
# 5° (~550 km) is chosen to be invisible to every bounded chart — the
# CONUS box sits entirely inside RAP's 13 km domain, and even RTMA alone
# leaves its farthest ocean corner under 4° from data — while making it
# impossible for one model's coastline to answer for an ocean it never
# saw. Past the cap the fill goes NaN and the viewer's rule takes over:
# ground with no data reads as ABSENT.
SFC_BACKGROUND_MAX_DEG = 5.0


def blend_surface_models(rap_data, hrrr_data, rtma_data, extent, gfs_data=None):
    """Unified surface analysis grid from the CONUS models, with GFS filling
    the ring beyond their domains.

    `gfs_data` (fetch_gfs_sfc) is a FRINGE tier only — every one of its points
    within GFS_FRINGE_MIN_DEG of a CONUS-model point is discarded, so RAP /
    HRRR / RTMA still own every pixel they cover and the 0.25° field appears
    only where the alternative is a hole."""
    from scipy.spatial import Delaunay, cKDTree
    from scipy.interpolate import LinearNDInterpolator
    logging.info("Blending Unified Surface Models (KDTree Spatial Masking)...")

    res = blend_grid_res()
    grid_lon = np.arange(extent[0]-0.5, extent[1]+0.5, res)
    grid_lat = np.arange(extent[2]-0.5, extent[3]+0.5, res)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
    
    # Flattened grid coordinates for KDTree spatial querying
    grid_points_flat = np.column_stack((grid_x.ravel(), grid_y.ravel()))
    
    pts_t, vals_t = [], []
    pts_dp, vals_dp = [], []
    pts_wind, vals_u, vals_v = [], [], []
    pts_p, vals_p = [], []
    
    def add_to_blend(data_dict, step, beyond=None):
        """Fold one source's native points into the shared cloud.

        `beyond` = min_deg turns this source into a FRINGE tier: for each
        field independently, only the points farther than min_deg from the
        points ALREADY collected for THAT field are kept.

        Per-field is the whole trick. The sources do not carry the same
        variables — RAP's 13 km feed has no 2 m dewpoint at all (it is derived
        from RH above), RTMA has no MSLP — so one shared coverage test would
        measure the fringe against the wrong field and leave real holes: a
        temperature-based test says 'RAP covers Mexico, skip it' and the
        dewpoint chart keeps the blank it was supposed to lose."""
        if not data_dict: return

        lon = data_dict['lon'][::step, ::step].flatten()
        lat = data_dict['lat'][::step, ::step].flatten()
        lon = np.where(lon > 180, lon - 360, lon)
        here = (np.column_stack((np.ma.getdata(lon), np.ma.getdata(lat)))
                if beyond is not None else None)

        def fringe_mask(pts_list, field):
            """True where this source sits beyond everything collected so far
            for `field`. No prior points at all -> the whole source is fringe."""
            if beyond is None:
                return None
            if not pts_list:
                logging.info(f"  GFS fringe [{field}]: no other source carries "
                             f"this field — GFS supplies all {here.shape[0]} points.")
                return np.ones(here.shape[0], dtype=bool)
            d, _ = cKDTree(np.ma.getdata(np.vstack(pts_list))).query(here, workers=-1)
            keep = d > beyond
            logging.info(f"  GFS fringe [{field}]: {int(keep.sum())} of "
                         f"{keep.size} points lie beyond the CONUS models "
                         f"(>{beyond}°).")
            return keep

        def extract(var_name, vmin, vmax, keep=None):
            if data_dict.get(var_name) is None: return None, None
            arr = np.ma.filled(data_dict[var_name][::step, ::step].flatten(), np.nan)
            valid = (~np.isnan(arr)) & (arr > vmin) & (arr < vmax)
            if keep is not None: valid &= keep
            if not np.any(valid): return None, None
            return np.column_stack((lon[valid], lat[valid])), arr[valid]

        p_t, v_t = extract('temp', -100, 150, fringe_mask(pts_t, 'temp'))
        if p_t is not None:
            pts_t.append(p_t)
            vals_t.append(v_t)

        p_dp, v_dp = extract('dewpoint', -100, 150, fringe_mask(pts_dp, 'dewpoint'))
        if p_dp is not None:
            pts_dp.append(p_dp)
            vals_dp.append(v_dp)

        p_p, v_p = extract('pressure', 800, 1150, fringe_mask(pts_p, 'mslp'))
        if p_p is not None:
            pts_p.append(p_p)
            vals_p.append(v_p)

        if data_dict.get('u') is not None and data_dict.get('v') is not None:
            keep_w = fringe_mask(pts_wind, 'wind')
            u_arr = np.ma.filled(data_dict['u'][::step, ::step].flatten(), np.nan)
            v_arr = np.ma.filled(data_dict['v'][::step, ::step].flatten(), np.nan)
            valid_w = (~np.isnan(u_arr)) & (np.abs(u_arr) < 200) & (~np.isnan(v_arr)) & (np.abs(v_arr) < 200)
            if keep_w is not None: valid_w &= keep_w
            if np.any(valid_w):
                pts_wind.append(np.column_stack((lon[valid_w], lat[valid_w])))
                vals_u.append(u_arr[valid_w])
                vals_v.append(v_arr[valid_w])

    add_to_blend(rap_data, 1)
    add_to_blend(hrrr_data, 3)
    add_to_blend(rtma_data, 3)

    # --- GFS fringe: the ring the CONUS models don't reach ---------------
    # Added LAST, and measured per field against the cloud that already
    # exists, so the global model can only ever fill holes. With no CONUS
    # model at all (every tier failed) GFS carries the chart outright rather
    # than the render aborting on an empty blend.
    if gfs_data:
        if not pts_t:
            logging.warning("Surface blend: no CONUS model available; the "
                            "chart is GFS 0.25° throughout.")
        add_to_blend(gfs_data, 1, beyond=GFS_FRINGE_MIN_DEG)

    def make_cloud(pts_list, *reuse):
        """Per-point-set geometry, built ONCE and shared by every field on the
        same points: one Delaunay triangulation, one KD-tree, one all-pixels
        query. griddata() would silently redo all three for every variable
        (~500k-pt cloud each time). Pass previously built clouds as *reuse —
        when the point set is bit-identical (the usual case: temp/dew/pressure
        survive their validity filters together), that cloud is returned
        instead of re-triangulating."""
        if not pts_list: return None
        # netCDF4 hands back MaskedArrays (mask usually all-False); griddata
        # used to np.asarray() them silently, but Delaunay/cKDTree reject the
        # TYPE outright — strip to the underlying data explicitly.
        pts = np.ma.getdata(np.vstack(pts_list))
        for c in reuse:
            if c is not None and c[0].shape == pts.shape and np.array_equal(c[0], pts):
                return c
        tri = Delaunay(pts)
        # distance -> extrapolation mask; index -> nearest-fill becomes a plain
        # array lookup instead of a second full interpolation pass.
        dists, idx = cKDTree(pts).query(grid_points_flat, workers=-1)
        return pts, tri, dists.reshape(grid_x.shape), idx.reshape(grid_x.shape)

    def interp_group(cloud, fields):
        """fields = [(vals_list, sigma, mask_extrapolated), ...], all on ONE
        cloud. A single multi-column interpolator evaluation covers every
        field — the simplex walk dominates the cost and is identical per
        column — then masking / nearest-fill / smoothing stay per-field."""
        if cloud is None:
            return [None] * len(fields)
        pts, tri, dists, near_idx = cloud
        cols = np.column_stack([np.ma.getdata(np.concatenate(v))
                                for v, _s, _m in fields])

        # 1. Standard linear interpolation (creates the bad convex hull bridge)
        raw = LinearNDInterpolator(tri, cols)(grid_x, grid_y)   # (ny, nx, nfields)

        out = []
        for k, (_v, sigma, mask_extrapolated) in enumerate(fields):
            res = np.ascontiguousarray(raw[..., k])
            vals = cols[:, k]
            if mask_extrapolated:
                # 2. If a pixel is more than 0.3 degrees (~30km) from a real point, kill it.
                # This instantly severs the convex hull bridge across the Gulf/Mexico.
                res[dists > 0.3] = np.nan
                mask_nan = np.isnan(res)
                if np.any(mask_nan):
                    # Safe blur technique so the edges don't shrink
                    res[mask_nan] = vals[near_idx[mask_nan]]
                    res = gaussian_filter(res, sigma=sigma)
                    res[mask_nan] = np.nan   # re-apply the strict distance mask
                else:
                    res = gaussian_filter(res, sigma=sigma)
            else:
                # Temperature bypasses the 0.3° mask so it seamlessly fills the
                # map background — but seamlessly is not without limit. Fill
                # first and blur, so the blur is well conditioned right out to
                # the edge, then cut at SFC_BACKGROUND_MAX_DEG: past there the
                # nearest real point is too far away to be answering for this
                # pixel at all. See the constant for the day that mattered.
                mask_nan = np.isnan(res)
                if np.any(mask_nan):
                    res[mask_nan] = vals[near_idx[mask_nan]]
                res = gaussian_filter(res, sigma=sigma)
                far = dists > SFC_BACKGROUND_MAX_DEG
                if np.any(far):
                    logging.warning(
                        "  Surface blend [temperature]: %.1f%% of the grid "
                        "lies more than %.1f° from any model point and is "
                        "left BLANK rather than filled from the nearest one.",
                        100.0 * far.mean(), SFC_BACKGROUND_MAX_DEG)
                    res[far] = np.nan
            out.append(res)
        return out

    try:
        cloud_t = make_cloud(pts_t)
        cloud_dp = make_cloud(pts_dp, cloud_t)
        cloud_p = make_cloud(pts_p, cloud_t, cloud_dp)

        if cloud_dp is cloud_t and cloud_p is cloud_t:
            # Usual case — identical point sets: ONE 3-column evaluation.
            # sigma=4.0 on every field, not just pressure: RAP/HRRR/RTMA ride
            # ONE shared triangulation (add_to_blend folds all three into the
            # same point cloud), and Delaunay connects points ACROSS sources
            # wherever they interleave. A triangle spanning a RAP vertex to
            # an HRRR vertex to an RTMA vertex linearly blends whatever those
            # three models simply disagree on — routine inter-model bias, not
            # real structure — into a small facet, and those facets tile the
            # whole domain in a lattice matching the grids' relative spacing.
            # sigma=1.0 barely touched it: a synthetic RAP/HRRR/RTMA blend
            # (same small constant bias offsets, zero noise otherwise) still
            # showed a repeating +/-0.3-0.5 deg lattice at sigma=1.0 and was
            # clean at sigma=4.0. Pressure was already here for the identical
            # reason — MSLP's isobars turn the same lattice into visibly
            # jagged contours — temperature and dewpoint just never had a
            # renderer smooth enough to make it visible before the meso
            # globe's per-pixel fill did.
            g_temp, g_dp, g_p = interp_group(cloud_t, [
                (vals_t, 4.0, False), (vals_dp, 4.0, True), (vals_p, 4.0, True)])
        else:
            g_temp, = interp_group(cloud_t, [(vals_t, 4.0, False)])
            g_dp, = interp_group(cloud_dp, [(vals_dp, 4.0, True)])
            g_p, = interp_group(cloud_p, [(vals_p, 4.0, True)])

        g_u, g_v = None, None
        if pts_wind:
            cloud_w = make_cloud(pts_wind, cloud_t)   # one triangulation for u AND v
            g_u, g_v = interp_group(cloud_w, [(vals_u, 1.0, True),
                                              (vals_v, 1.0, True)])

        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p
    except Exception as e:
        logging.error(f"Blending failed: {e}")
        return None, None, None, None, None, None, None

def _native_spacing(tree, pts, fallback):
    """Median distance between neighbouring native points, in degrees.

    Measured from the cloud itself rather than hardcoded per model, so it
    follows whatever `step` a tier was thinned by and needs no table to go
    stale. A subsample is plenty — the answer is a grid spacing, not a
    statistic — and it keeps this O(1) against the size of the source."""
    if pts.shape[0] < 200:
        return float(fallback)
    d = tree.query(pts[::97], k=2)[0][:, 1]
    d = d[np.isfinite(d) & (d > 0)]
    return float(np.median(d)) if d.size else float(fallback)


def blend_pwat_tiered(hrrr_data, rap_data, gfs_data, extent):
    """Priority-tiered PWAT blend: HRRR is authoritative wherever its domain
    reaches, RAP fills the ring beyond HRRR, and GFS only feathers in at the
    outer fringe past both CONUS models (it never touches the interior).

    Each source is gridded separately onto the shared 0.1 deg grid, then
    combined with weights that ramp from 1 to 0 over the last ~1.5 deg INSIDE
    each source's real coverage — the region griddata could actually
    interpolate — so a handoff is seamless and is made entirely out of data
    the models produced. Missing sources just drop out of the weighting.
    Returns (grid_y, grid_x, pwat_mm) or Nones."""
    from scipy.spatial import cKDTree
    logging.info("Blending Tiered PWAT (HRRR > RAP > GFS-fringe)...")

    res = blend_grid_res()
    grid_lon = np.arange(extent[0]-0.5, extent[1]+0.5, res)
    grid_lat = np.arange(extent[2]-0.5, extent[3]+0.5, res)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
    grid_points_flat = np.column_stack((grid_x.ravel(), grid_y.ravel()))

    def grid_source(data_dict, step):
        """-> (gridded_field, real_coverage_mask) or None."""
        if not data_dict or data_dict.get('pwat') is None:
            return None
        # SQUEEZE first, and insist the coordinates match the field. A tier's
        # coverage is decided by where its native points sit, so a mis-shaped
        # coordinate array does not fail here — it relocates the model, and a
        # HIGHER tier then outranks the global one over ground it never saw.
        # (RAP once arrived with "Re-LAT-ive_humidity" as its latitude: 5..100
        # "degrees", which handed it a wedge of Arctic Canada at a subtropical
        # 2.3 in. The shapes even agreed after .flatten() — (1, 1, ny, nx) has
        # exactly as many points as (ny, nx) — so only this check catches it.)
        lon2 = np.squeeze(np.asarray(data_dict['lon']))
        lat2 = np.squeeze(np.asarray(data_dict['lat']))
        pw2 = np.squeeze(np.asarray(data_dict['pwat']))
        if lat2.ndim == 1 and lon2.ndim == 1:
            lon2, lat2 = np.meshgrid(lon2, lat2)
        if lat2.shape != pw2.shape or lon2.shape != pw2.shape:
            logging.error("PWAT blend: coordinates %s/%s do not match the "
                          "field %s; tier dropped rather than misplaced.",
                          lat2.shape, lon2.shape, pw2.shape)
            return None
        # ...and it has to LOOK like a grid. Every mesh these tiers arrive on
        # — regular lat/lon (GFS) or Lambert (HRRR, RAP) — walks its latitude
        # monotonically down the rows, so the steps all share one sign. A
        # field that wandered in wearing the latitude's name does not, and
        # the shape check above cannot see it: (1, 1, ny, nx) squeezes to
        # exactly the grid's shape. This is the check that catches it.
        d = np.diff(lat2, axis=0)
        d = d[np.isfinite(d) & (d != 0)]
        if d.size and max((d > 0).mean(), (d < 0).mean()) < 0.9:
            logging.error("PWAT blend: the latitude array does not march down "
                          "the grid (only %.0f%% of its steps agree in sign); "
                          "tier dropped rather than misplaced.",
                          100 * max((d > 0).mean(), (d < 0).mean()))
            return None
        lon = np.ma.filled(lon2[::step, ::step].astype(np.float64), np.nan).flatten()
        lat = np.ma.filled(lat2[::step, ::step].astype(np.float64), np.nan).flatten()
        lon = np.where(lon > 180, lon - 360, lon)
        pw = np.ma.filled(pw2[::step, ::step], np.nan).flatten()
        valid = (np.isfinite(lon) & np.isfinite(lat) & np.isfinite(pw)
                 & (pw >= 0) & (pw <= 120) & (np.abs(lat) <= 90.0))
        if valid.sum() < 100:
            return None
        pts = np.column_stack((lon[valid], lat[valid]))
        vals = pw[valid]
        # Longitude is a CIRCLE, and the grid is padded half a degree past
        # each end (see grid_lon). A triangulation does not know that: it
        # stops at the source's easternmost point, so the padding lands
        # outside the hull. That used to be papered over by the nearest-fill
        # taking full weight — the very thing coverage_weight now refuses —
        # which would leave the wrap seam with no tier at all. So hand the
        # triangulation the seam columns a full turn round, on both sides.
        # A regional source contributes none of these: shift RAP's -140..-57
        # by a turn and it lands at 220..303, nowhere near the frame.
        extra_p, extra_v = [pts], [vals]
        for shift in (-360.0, 360.0):
            s = pts[:, 0] + shift
            m = (s >= grid_lon[0]) & (s <= grid_lon[-1])
            if m.any():
                extra_p.append(np.column_stack((s[m], pts[m, 1])))
                extra_v.append(vals[m])
        if len(extra_p) > 1:
            pts = np.vstack(extra_p)
            vals = np.concatenate(extra_v)
        tree = cKDTree(pts)
        spacing = _native_spacing(tree, pts, res)
        fld = griddata(pts, vals, (grid_x, grid_y), method='linear')
        dists, idx = tree.query(grid_points_flat, workers=-1)
        # Real coverage is the hull MINUS the parts of it that bridge nothing.
        # griddata fills the CONVEX hull, and a limited-area model's lat/lon
        # footprint is not convex: a Lambert domain has curved edges, and the
        # triangulation spans each concavity with long thin triangles. Linear
        # interpolation across one of those draws a straight line through open
        # water the model never saw — HRRR's hull reached 3.1 deg past its own
        # data, out into the eastern Pacific and down over the Caribbean. The
        # hull test alone cannot see it, because a bridged cell holds a finite
        # interpolated value like any other. Distance can: a cell more than a
        # couple of native grid steps from every native point is on a bridge,
        # whatever the hull says.
        real = np.isfinite(fld) & (dists.reshape(grid_x.shape) <= 2.0 * spacing)
        # Off the real coverage the nearest-neighbour fill keeps the array
        # defined so the arithmetic downstream stays simple; coverage_weight
        # is what keeps those fabricated values out of the blend.
        if not real.all():
            fld = np.where(real, fld, vals[idx.reshape(grid_x.shape)])
        return fld, real

    def coverage_weight(real):
        """1.0 well inside a source's own reach, feathering to 0 AT its edge.

        The feather runs INWARD, over data the model actually produced, rather
        than outward over the nearest-neighbour fill — and that is the whole
        point. Distance to the nearest native POINT cannot do this job: a cell
        just past the domain edge is still only half a grid step from the
        outermost native point, so it scored FULL weight while holding a
        fabricated value. Since that fill is piecewise constant — a Voronoi
        plateau, and Voronoi cells have straight edges — the thin ring of it
        just outside each limited-area model drew that model's domain boundary
        across the map as a faint straight line. Two of them, HRRR's western
        edge and RAP's, ran down the eastern Pacific on the global PWAT field.

        Measuring inward from the edge of real coverage is the same 1.5 deg
        feather, moved to the side of the boundary that has data. Smoothstep
        rather than a linear ramp so the handoff has no slope discontinuity
        at either end either.
        """
        if real.all():
            return np.ones_like(grid_x)     # covers the frame; nothing to feather
        # The mesh is equally spaced, so pixels * res == degrees, and
        # distance_transform_edt measures each covered cell's distance to the
        # nearest UNcovered one — exactly the distance in from the edge.
        inside = ndimage.distance_transform_edt(real) * res
        t = np.clip(inside / 1.5, 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    tiers = []   # highest priority first
    for name, data, step in [('HRRR', hrrr_data, 3), ('RAP', rap_data, 1), ('GFS', gfs_data, 1)]:
        g = grid_source(data, step)
        if g is not None:
            tiers.append((name, g[0], coverage_weight(g[1])))
        else:
            logging.warning(f"PWAT blend: {name} unavailable, tier skipped.")

    if not tiers:
        logging.error("PWAT blend: no sources available.")
        return None, None, None

    blend = np.zeros_like(grid_x)
    total_w = np.zeros_like(grid_x)
    remaining = np.ones_like(grid_x)   # weight not yet claimed by higher tiers
    for name, field, w in tiers:
        w = w * remaining * np.isfinite(field)
        blend += w * np.nan_to_num(field)
        total_w += w
        remaining = np.clip(1.0 - total_w, 0.0, 1.0)
        logging.info(f"PWAT blend: {name} mean weight {w.mean():.2f}")

    with np.errstate(invalid='ignore'):
        blend = np.where(total_w > 0.05, blend / np.maximum(total_w, 1e-6), np.nan)
    mask_nan = np.isnan(blend)
    if np.any(mask_nan) and not np.all(mask_nan):
        # Grid-to-grid nearest fill via EDT: the mesh is equally spaced, so
        # nearest-in-pixels == nearest-in-degrees, and one vectorized pass
        # replaces a full point-tree build + query over the whole grid.
        fill_idx = ndimage.distance_transform_edt(
            mask_nan, return_distances=False, return_indices=True)
        blend[mask_nan] = blend[tuple(i[mask_nan] for i in fill_idx)]
    blend = gaussian_filter(blend, sigma=1.0)
    return grid_y, grid_x, blend

def apply_goes_tpw_correction(grid_x, grid_y, pwat_mm, goes, gain=0.8, clamp_mm=6.0):
    """Nudge the model blend toward the GOES-19 L2 clear-sky TPW retrievals.

    Innovations (obs minus blend, sampled at each good retrieval) are gridded,
    masked beyond 0.6 deg of any retrieval (cloudy areas keep pure model),
    smoothed, clamped to +/-clamp_mm, and added at `gain` weight -- so the
    satellite corrects regional moisture bias without imprinting 10-km
    retrieval noise or clear/cloud boundary blotches on the field."""
    from scipy.spatial import cKDTree
    from scipy.interpolate import RegularGridInterpolator
    if goes is None or pwat_mm is None:
        return pwat_mm, None
    try:
        o_lon, o_lat, o_pw, scan_dt = goes
        interp = RegularGridInterpolator((grid_y[:, 0], grid_x[0, :]), pwat_mm,
                                         bounds_error=False, fill_value=np.nan)
        model_at_obs = interp(np.column_stack((o_lat, o_lon)))
        innov = o_pw - model_at_obs
        ok = np.isfinite(innov) & (np.abs(innov) < 25.0)   # toss pathological retrievals
        if ok.sum() < 500:
            logging.warning("GOES TPW correction: too few usable innovations; skipping.")
            return pwat_mm, None
        innov, o_lon, o_lat = innov[ok], o_lon[ok], o_lat[ok]
        logging.info(f"GOES TPW correction: median innovation {np.median(innov):+.1f} mm "
                     f"over {ok.sum()} px @ {scan_dt:%H:%M}Z")

        pts = np.column_stack((o_lon, o_lat))
        corr = griddata(pts, innov, (grid_x, grid_y), method='linear')
        dists, _ = cKDTree(pts).query(np.column_stack((grid_x.ravel(), grid_y.ravel())),
                                      workers=-1)
        corr[dists.reshape(grid_x.shape) > 0.6] = 0.0      # cloudy: pure model
        corr = np.nan_to_num(corr)
        corr = np.clip(gaussian_filter(corr, sigma=2.5), -clamp_mm, clamp_mm)
        return np.clip(pwat_mm + gain * corr, 0.0, None), scan_dt
    except Exception as e:
        logging.error(f"GOES TPW correction failed (using pure model blend): {e}")
        return pwat_mm, None

_UA_SOURCE_TAG = 'RAP'   # 'RAP' or 'NAM 3 km/RAP' — stamped into UA map titles

# Extra high-res tiers a regional adapter wants layered on top of its own, as
# an ordered (fetch_fn, tag) sequence applied COARSEST FIRST -- fetch_fn takes
# (level_pa, extent) and returns the fetch_upper_air_model dict shape, or None.
#
# Empty for every regional chart, and deliberately so: a regional frame sits
# inside ONE local model, so its blend is base + that one tier and nothing
# here changes it. The global adapter is the caller this exists for -- a world
# chart contains several local models at once, and "blend the local model in
# where it actually reaches" is only true if more than one can be layered.
UA_EXTRA_TIERS = ()


# Above this many source points, a Delaunay triangulation stops being
# practical: it is superlinear, and one fetch feeds five fields at every level
# of every product. Measured on this box -- 47k points (a CONUS GFS fetch)
# triangulates in 0.3 s, 166k (the US overview) in 1.4 s, and 1.04M (a global
# 0.25 deg fetch) does not finish inside a fifteen-minute budget. That is what
# a world frame asks for, so it needs the other path.
#
# The threshold sits ABOVE every regional fetch this suite makes on purpose:
# the fast path is bilinear on the source grid and the slow one is linear on
# Delaunay triangles, which agree closely but not exactly, and no existing
# chart should change its numbers because a performance fix landed.
_REGULAR_GRID_MIN_PTS = 300_000


def _regular_axes(model):
    """The (lon_axis, lat_axis) of a model on a REGULAR lat/lon grid, or None.

    GFS is such a grid; the NAM 3 km nest (Lambert-Conformal) is emphatically
    not, which is the whole reason the scattered path exists. Detected rather
    than declared so a fetcher cannot mislabel itself -- every row of lon must
    be the same axis, every column of lat likewise, and both evenly spaced."""
    lon, lat = model.get('lon'), model.get('lat')
    if lon is None or lat is None:
        return None
    lon = np.ma.filled(np.asarray(lon), np.nan)
    lat = np.ma.filled(np.asarray(lat), np.nan)
    if lon.ndim != 2 or lon.shape != lat.shape or min(lon.shape) < 2:
        return None
    if not (np.isfinite(lon).all() and np.isfinite(lat).all()):
        return None
    lon_ax, lat_ax = lon[0, :], lat[:, 0]
    if not (np.allclose(lon, lon_ax[None, :], atol=1e-6)
            and np.allclose(lat, lat_ax[:, None], atol=1e-6)):
        return None
    d_lon, d_lat = np.diff(lon_ax), np.diff(lat_ax)
    if d_lon.size == 0 or d_lat.size == 0:
        return None
    if not (np.allclose(d_lon, d_lon[0], atol=1e-6)
            and np.allclose(d_lat, d_lat[0], atol=1e-6)):
        return None
    if d_lon[0] == 0 or d_lat[0] == 0:
        return None
    return lon_ax, lat_ax


def _interp_regular_to_grid(model, grid_x, grid_y, axes):
    """The `_interp_upper_to_grid` contract for a source that is already a
    regular lat/lon grid: same 6-tuple, same smoothing, same coverage meaning.

    Bilinear on the source grid, which is what a regular grid actually wants
    -- and O(n) rather than a triangulation, which is the point. Coverage is
    the source's own box: a regular grid has no concave edge and no hull to
    bridge, so there is nothing here for the distance test to defend against."""
    from scipy.interpolate import RegularGridInterpolator
    lon_ax, lat_ax = axes
    # RegularGridInterpolator wants ascending axes; GFS ships lat either way.
    flip_lon, flip_lat = lon_ax[0] > lon_ax[-1], lat_ax[0] > lat_ax[-1]
    if flip_lon:
        lon_ax = lon_ax[::-1]
    if flip_lat:
        lat_ax = lat_ax[::-1]
    qy = np.clip(grid_y, lat_ax[0], lat_ax[-1])
    qx = np.clip(grid_x, lon_ax[0], lon_ax[-1])
    q = np.stack((qy, qx), axis=-1)
    cov = ((grid_x >= lon_ax[0]) & (grid_x <= lon_ax[-1])
           & (grid_y >= lat_ax[0]) & (grid_y <= lat_ax[-1]))

    def interp(field, sigma):
        a = np.ma.filled(np.asarray(field), np.nan).astype(float)
        if flip_lon:
            a = a[:, ::-1]
        if flip_lat:
            a = a[::-1, :]
        # A NaN in the source would poison every cell of its bilinear stencil;
        # fill from the nearest finite value first so the grid stays defined.
        if not np.isfinite(a).all():
            if not np.isfinite(a).any():
                return None
            from scipy.ndimage import distance_transform_edt
            idx = distance_transform_edt(~np.isfinite(a), return_distances=False,
                                         return_indices=True)
            a = a[tuple(idx)]
        fn = RegularGridInterpolator((lat_ax, lon_ax), a, method='linear',
                                     bounds_error=False, fill_value=None)
        return gaussian_filter(fn(q), sigma=sigma)

    hgt_g = interp(model['hgt'], 2.0)
    if hgt_g is None:
        return None
    zeros = np.zeros_like(np.asarray(model['hgt'], dtype=float))
    out = [hgt_g]
    for key, sigma in (('u', 1.5), ('v', 1.5), ('temp', 1.5), ('rh', 1.5)):
        field = model.get(key)
        r = interp(zeros if field is None else field, sigma)
        out.append(np.zeros_like(hgt_g) if r is None else r)
    return tuple(out) + (cov,)


def _interp_upper_to_grid(model, grid_x, grid_y):
    """Interpolate a fetched upper-air dict (native 2-D lat/lon points) onto the
    display grid. Returns (hgt, u, v, temp, rh, coverage) where `coverage` is
    the boolean mask of cells INSIDE the model's data hull (LinearND-valid,
    before any nearest-neighbour backfill) — the key to blending a limited-area
    model (the NAM nest) only where it actually has data. None on failure.

    One Delaunay triangulation + KD-tree is built and shared across all five
    fields (griddata would silently redo them per variable)."""
    from scipy.spatial import Delaunay
    from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
    if not model or model.get('hgt') is None:
        return None

    def strip(a):
        return None if a is None else np.ma.filled(np.asarray(a).flatten(), np.nan)

    try:
        # A regular lat/lon source too big to triangulate takes the bilinear
        # path instead (see _REGULAR_GRID_MIN_PTS). This is what makes a
        # global frame renderable at all.
        axes = None
        try:
            if np.asarray(model['hgt']).size >= _REGULAR_GRID_MIN_PTS:
                axes = _regular_axes(model)
        except Exception:
            axes = None
        if axes is not None:
            logging.info("Source is a regular %dx%d grid (%.2fM points) — "
                         "interpolating on the grid rather than triangulating.",
                         len(axes[0]), len(axes[1]),
                         len(axes[0]) * len(axes[1]) / 1e6)
            r = _interp_regular_to_grid(model, grid_x, grid_y, axes)
            if r is not None:
                return r
            logging.warning("Regular-grid interpolation failed; "
                            "falling back to the scattered path.")

        lon = strip(model['lon']); lon = np.where(lon > 180, lon - 360, lon)
        lat = strip(model['lat'])
        hgt_raw = strip(model['hgt']); temp_raw = strip(model['temp'])
        valid = ((~np.isnan(hgt_raw)) & (~np.isnan(temp_raw))
                 & (~np.isnan(lon)) & (~np.isnan(lat)))
        if not np.any(valid):
            return None
        pts = np.column_stack((lon[valid], lat[valid]))
        hgts, temps = hgt_raw[valid], temp_raw[valid]
        us, vs = strip(model['u'])[valid], strip(model['v'])[valid]
        rhs = (strip(model['rh'])[valid] if model.get('rh') is not None
               else np.zeros_like(hgts))
        tri = Delaunay(pts)

        # Coverage by DISTANCE to the nearest native point, not just the
        # Delaunay CONVEX HULL. A limited-area model on a Lambert-Conformal
        # grid (the NAM 3 km nest) has curved lat/lon edges and its corners
        # fall short of the rectangular map box, so its convex hull BRIDGES
        # those empty corners; LinearNDInterpolator fills the bridge triangles
        # with stretched values that read as diagonal skewed streaks — and
        # because they sit INSIDE the hull, the inward erosion downstream never
        # clears them. Gating coverage on proximity to real data (a few native
        # spacings) drops the bridges cleanly while keeping the true footprint.
        from scipy.spatial import cKDTree
        tree = cKDTree(pts)
        samp = pts[::max(1, len(pts) // 3000)]
        dnn, _ = tree.query(samp, k=2)
        native_sp = (float(np.median(dnn[:, 1])) if dnn.shape[0]
                     and dnn.shape[1] > 1 else 0.1)
        disp_sp = float(min(abs(grid_x[0, 1] - grid_x[0, 0]),
                            abs(grid_y[1, 0] - grid_y[0, 0])))
        cov_thresh = max(2.5 * native_sp, 1.5 * disp_sp)
        gd, _ = tree.query(np.column_stack((grid_x.ravel(), grid_y.ravel())))
        near_native = gd.reshape(grid_x.shape) < cov_thresh

        def interp(vals, sigma):
            # Repair NaN in THIS field before it reaches the interpolators.
            #
            # `valid` above admits a point on hgt and temp alone, so a point
            # with a good height and a missing WIND is kept and carries its
            # NaN into the values array. LinearNDInterpolator then spreads it
            # to every triangle touching that point -- and, far worse,
            # NearestNDInterpolator hands it to every grid cell whose nearest
            # native point is that one.
            #
            # On a regional chart the backfill reaches a few tenths of a
            # degree and the damage is invisible. On a GLOBAL grid with a
            # Europe-sized tier, the nearest ICON-EU point to the Southern
            # Ocean is on the box edge, so one NaN there blanked a third of
            # the southern hemisphere: measured hgt 0.0% NaN against u/v
            # 34.4% on a real 300 mb world analysis.
            #
            # Filling from the nearest finite NATIVE point keeps the single
            # shared triangulation (see the docstring) and costs nothing when
            # the field is clean, which is the usual case.
            vals = np.asarray(vals, dtype='float64')
            bad = ~np.isfinite(vals)
            if bad.any():
                if bad.all():
                    return None, np.zeros(grid_x.shape, dtype=bool)
                good = np.where(~bad)[0]
                _, nn = cKDTree(pts[good]).query(pts[bad])
                vals = vals.copy()
                vals[bad] = vals[good][nn]
            lin = LinearNDInterpolator(tri, vals)
            r = lin(grid_x, grid_y)
            cov = ~np.isnan(r)
            if np.any(~cov):
                # backfill outside the hull so the field is defined everywhere;
                # `cov` still records where the model truly reached
                near = NearestNDInterpolator(pts, vals)
                r[~cov] = near(grid_x[~cov], grid_y[~cov])
            return gaussian_filter(r, sigma=sigma), cov

        hgt_g, cov = interp(hgts, 2.0)
        if hgt_g is None:
            return None
        cov = cov & near_native            # drop convex-hull bridges

        def field(vals, sigma):
            g, _ = interp(vals, sigma)
            return np.zeros_like(hgt_g) if g is None else g

        u_g, v_g = field(us, 1.5), field(vs, 1.5)
        temp_g, rh_g = field(temps, 1.5), field(rhs, 1.5)
        return hgt_g, u_g, v_g, temp_g, rh_g, cov
    except Exception as e:
        logging.error(f"Upper-air interpolation failed: {e}")
        return None


def blend_upper_air_models(level, extent):
    """Base analysis + a higher-res tier, blended only where the tier truly has
    data (its hull eroded a hair to drop the noisy edge ring) and feathered to
    the base across the seam, so no skewed limited-area contours survive:

      * native CONUS  -> RAP base + NAM 3 km nest tier
      * OCONUS adapter -> GFS base + ICON tier (ICON-EU 6.5 km over Europe,
        pole-safe ICON global 13 km elsewhere)

    The base fetch is `fetch_upper_air_model` (patched to GFS by the adapters);
    the tier is chosen off that same identity. --no-nam / --no-icon, a fetch
    miss, or vanished coverage all fall back to the plain base. Returns
    (grid_x, grid_y, hgt, u, v, temp, rh) or a 7-tuple of None on base failure."""
    global _UA_SOURCE_TAG
    res = blend_grid_res()
    grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, res)
    grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, res)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)

    native = fetch_upper_air_model is _NATIVE_UA_FETCH
    # Adapters that patch fetch_upper_air_model can name the actual source
    # (forecast_maps sets this to the active model's label); the OCONUS GFS
    # adapters keep the historical 'GFS' default.
    base_tag = 'RAP' if native else (globals().get('_UA_BASE_TAG') or 'GFS')
    logging.info(f"Fetching and processing {base_tag} upper-air data...")
    base_i = _interp_upper_to_grid(fetch_upper_air_model(level), grid_x, grid_y)
    if base_i is None:
        logging.error(f"No valid {base_tag} upper-air data available")
        return None, None, None, None, None, None, None
    hgt, u, v, temp, rh, _ = base_i
    _UA_SOURCE_TAG = base_tag

    # High-res tiers, applied COARSEST FIRST so a finer model always wins where
    # it reaches: NAM nest for the native CONUS analysis, ICON for the OCONUS
    # adapters. Each returns scattered points _interp_upper_to_grid handles.
    #
    # A LIST rather than the single tier this used to carry, because a global
    # frame has more than one "local model" inside it -- ICON global 13 km
    # covers the world, and the NAM 3 km nest is still the better answer over
    # CONUS. Every regional path below yields exactly one tier, so their blend
    # is bit-for-bit what it was; only a caller that asks for several (the
    # global adapter, via UA_EXTRA_TIERS) sees the loop do more than one pass.
    tiers = []
    if native:
        tiers.append((fetch_nam3k_upper(level, extent), 'NAM 3 km/RAP'))
    elif FORECAST_HOUR > 0:
        # Analysis-only tier (see FORECAST_HOUR). Say so rather than going
        # quiet: "why is this frame not blended" should be answerable from
        # the log, and this is also most of a forecast frame's runtime back.
        logging.info(f"F{FORECAST_HOUR:03d} is a forecast frame — {base_tag} "
                     f"only (the ICON tier blends analyses, not forecasts).")
    else:
        tiers.append((fetch_icon_upper(level, extent),
                      'ICON-EU/GFS' if _extent_in_icon_eu(extent) else 'ICON/GFS'))
        # Finer nests the adapter wants layered on top of that (global sets
        # this to the NAM 3 km nest, so CONUS keeps its 3 km inside a world
        # chart). Fetched here, at the resolution ladder's fine end.
        for fetch, tag in (UA_EXTRA_TIERS or ()):
            tiers.append((fetch(level, extent), tag))

    from scipy.ndimage import binary_erosion
    for tier, tier_tag in tiers:
        tier_i = _interp_upper_to_grid(tier, grid_x, grid_y) if tier else None
        if tier_i is None:
            continue
        nh, nu, nv, nt, nr, cov = tier_i
        # Erode the tier coverage inward to drop its noisy edge ring, then
        # feather the tier->base seam into a 0..1 weight.
        er_it = max(2, int(round(0.4 / res)))
        cov_er = binary_erosion(cov, iterations=er_it, border_value=0)
        if not np.any(cov_er):
            logging.info(f"Tier coverage vanished after erosion; "
                         f"{_UA_SOURCE_TAG}-only.")
            continue
        w = np.clip(gaussian_filter(cov_er.astype(np.float32),
                                    sigma=max(1.5, 0.25 / res)), 0.0, 1.0)

        def mix(a_tier, a_base):
            return w * a_tier + (1.0 - w) * a_base

        hgt, u, v = mix(nh, hgt), mix(nu, u), mix(nv, v)
        temp, rh = mix(nt, temp), mix(nr, rh)
        _UA_SOURCE_TAG = tier_tag
        logging.info(f"Blended {tier_tag} "
                     f"({100.0 * np.mean(w > 0.5):.0f}% of frame at full tier).")
    logging.info("Upper-air data processed successfully")
    return grid_x, grid_y, hgt, u, v, temp, rh
    
# ==========================================
# --- NAVY / MARINE MODULE ---
# ==========================================

def calc_marine_physics(water_temp_k, water_u, water_v, air_temp_f, air_dew_f, wind_speed_kts):
    grad_v = np.gradient(np.ma.masked_invalid(water_v))
    dv_dx = grad_v[1]
    
    grad_u = np.gradient(np.ma.masked_invalid(water_u))
    du_dy = grad_u[0]
    
    vorticity = dv_dx - du_dy
    water_c = water_temp_k - 273.15
    air_c = (air_temp_f - 32) * 5/9
    flux_potential = (water_c - air_c) * (wind_speed_kts * 0.514) 
    
    return vorticity, flux_potential, water_c

def fetch_ocean_currents(extent):
    import netCDF4 as nc
    import time
    print("\n--- MARINE DATA FETCH (RTOFS Direct Download with Cache) ---")
    logging.info("Attempting to fetch RTOFS data via direct HTTPS...")

    cache_dir = fb_paths.CACHE_DIR
    os.makedirs(cache_dir, exist_ok=True)
    temp_file = os.path.join(cache_dir, "rtofs_today.nc")
    download_needed = True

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

    if download_needed:
        today = datetime.now(timezone.utc)
        dates_to_try = [today, today - timedelta(days=1), today - timedelta(days=2)]
        
        session = requests.Session()
        session.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})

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

        sst_candidates = ['sst', 'SST', 'temperature', 'temp', 'sea_surface_temperature', 'Temperature']
        u_candidates   = ['u_velocity', 'u', 'water_u', 'U', 'u_comp', 'velocity_u', 'surf_u', 'eastward_vel']
        v_candidates   = ['v_velocity', 'v', 'water_v', 'V', 'v_comp', 'velocity_v', 'surf_v', 'northward_vel']
        sal_candidates = ['sss', 'SSS', 'salinity', 'salt', 'Salinity', 'sea_surface_salinity']

        sst_var = next((v for v in sst_candidates if v in ds.variables), None)
        u_var   = next((v for v in u_candidates   if v in ds.variables), None)
        v_var   = next((v for v in v_candidates   if v in ds.variables), None)
        sal_var = next((v for v in sal_candidates if v in ds.variables), None)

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
        fb_banner.note_source('RTOFS')

        return lats, lons, w_temp, w_u, w_v, salinity

    except Exception as e:
        print(f"Error ({e}).")
        if 'ds' in locals():
            try: ds.close()
            except: pass
        return None, None, None, None, None, None

# ====================================================================
# 5. OVERLAYS & COLORBARS
# ====================================================================

# --- International major-road overlay (Natural Earth 10m) -------------------
# CONUS maps carry US Interstates from the TIGER primary-roads file
# (draw_interstates_from_shapefile below). The regional adapters have no US-only
# equivalent, so they pull their "interstate-equivalent" roads from Natural
# Earth's worldwide 10m roads set instead. We keep only the major classes --
# 'Major Highway', anything flagged expressway, and city 'Beltway' ring roads --
# which is the closest global analogue to the Interstate / primary-road network,
# and drop the Secondary Highway / generic Road / Track / Ferry clutter (~10k of
# 56k features survive). Same white-halo + thin-black-core styling as the
# Interstates so the whole suite reads alike.
INTL_ROADS_SHP = './shapefiles/ne_10m_roads.shp'
_MAJOR_ROAD_CACHE = None   # (geometry, bounds) list, built once per process


def _get_major_road_geoms():
    """Lazily load + cache the Natural Earth major-road geometries as a list of
    (geometry, bounds) tuples. Read once per process; the per-map cost is then
    just the bbox filter in draw_major_roads, not disk I/O or attribute parsing."""
    global _MAJOR_ROAD_CACHE
    if _MAJOR_ROAD_CACHE is not None:
        return _MAJOR_ROAD_CACHE
    geoms = []
    if not os.path.exists(INTL_ROADS_SHP):
        logging.warning(f"Natural Earth roads shapefile not found at {INTL_ROADS_SHP}; "
                        "international road overlay skipped.")
        _MAJOR_ROAD_CACHE = geoms
        return geoms
    try:
        for rec in shpreader.Reader(INTL_ROADS_SHP).records():
            a = rec.attributes
            if (a.get('type') in ('Major Highway', 'Beltway')
                    or a.get('expressway') == 1):
                g = rec.geometry
                if g is not None:
                    geoms.append((g, g.bounds))
    except Exception as e:
        logging.error(f"Failed to load international roads: {e}")
    _MAJOR_ROAD_CACHE = geoms
    logging.info(f"Loaded {len(geoms)} international major-road features.")
    return geoms


def draw_major_roads(ax, extent=None, casing_lw=2.18, core_lw=1.09,
                     zorder=9.5, max_span=150.0):
    """Overlay Natural Earth major highways -- the international interstate
    equivalent -- on `ax`, clipped to the current view for speed. Mirrors the
    CONUS Interstate styling (a chartreuse core rimmed in black) at ~0.78x the
    line weight, so the overseas net reads as the same family without
    out-shouting it.

    extent    [W, E, S, N]; taken from the axis (falling back to the module
              EXTENT) when None.
    max_span  skip if the view is wider/taller than this (deg): on hemispheric
              domains the roads collapse into unreadable clutter, so we bail
              and the call is a cheap no-op."""
    if not SHOW_ROADS:
        return
    if extent is None:
        try:
            x0, x1, y0, y1 = ax.get_extent(ccrs.PlateCarree())
            # An axis whose extent isn't set yet reports the whole globe; fall
            # back to the region EXTENT the adapters maintain in that case.
            extent = [x0, x1, y0, y1] if (x1 - x0) <= max_span else list(EXTENT)
        except Exception:
            extent = list(EXTENT)
    W, E, S, N = extent
    if (E - W) > max_span or (N - S) > max_span:
        return
    geoms = _get_major_road_geoms()
    if not geoms:
        return
    # bbox pre-filter: keep only roads whose bounds intersect the view (+ a small
    # pad so a road just off-screen still contributes its on-screen segment).
    pad = 0.5
    vis = [g for (g, b) in geoms
           if not (b[2] < W - pad or b[0] > E + pad or b[3] < S - pad or b[1] > N + pad)]
    if not vis:
        return
    st = ROAD_STYLE or {}
    if st:
        # Override widths are quoted for the heavier Interstate net; this one
        # runs ~0.78x that by default, so scale to keep the two in proportion.
        casing_c, core_c = st['casing_color'], st['core_color']
        c_lw, k_lw = st['casing_lw'] * 0.78, st['core_lw'] * 0.78
    else:
        casing_c, core_c, c_lw, k_lw = 'black', ROAD_ACCENT, casing_lw, core_lw
    ax.add_geometries(vis, ccrs.PlateCarree(), edgecolor=casing_c,
                      facecolor='none', linewidth=c_lw, zorder=zorder, alpha=0.85)
    ax.add_geometries(vis, ccrs.PlateCarree(), edgecolor=core_c,
                      facecolor='none', linewidth=k_lw, zorder=zorder + 0.1, alpha=0.9)


def draw_interstates_from_shapefile(ax, shapefile=INTERSTATES_SHP,
                                    casing_color='black', casing_lw=2.8,
                                    core_color=ROAD_ACCENT, core_lw=1.4):
    """US Interstates as a two-pass line: a wide `casing` with a narrower `core`
    drawn over it. The default is a chartreuse road RIMMED in black.

    It used to be the inverse -- a white road with a thin black centre -- which
    measured badly against every fill in the suite (see ROAD_ACCENT). A DARK
    casing is the robust choice: it separates the road from the light regions
    that swallowed white, and where the fill is dark and the casing disappears,
    the bright core still carries the line on its own.

    Per-chart overridable, both by argument and by the ROAD_STYLE global (which
    also reaches the international net)."""
    if not SHOW_ROADS:
        return
    st = ROAD_STYLE or {}
    casing_color = st.get('casing_color', casing_color)
    casing_lw = st.get('casing_lw', casing_lw)
    core_color = st.get('core_color', core_color)
    core_lw = st.get('core_lw', core_lw)
    if not os.path.exists(shapefile):
        logging.error(f"Shapefile not found: {shapefile}")
        return
    try:
        reader = shpreader.Reader(shapefile)
        road_geoms = list(reader.geometries())

        if road_geoms:
            ax.add_geometries(road_geoms, ccrs.PlateCarree(), edgecolor=casing_color,
                              facecolor='none', linewidth=casing_lw, zorder=10, alpha=0.85)
            ax.add_geometries(road_geoms, ccrs.PlateCarree(), edgecolor=core_color,
                              facecolor='none', linewidth=core_lw, zorder=11, alpha=0.95)
    except Exception as e:
        logging.error(f"Failed to draw interstates: {e}")

# --- On-map text placement (shared by CONUS + every regional adapter) --------
# Anchor registry for collision avoidance between the sparse point labels a map
# stamps (city/town names, jet-max "STJ 113 kt" tags). generate_upper_air_map
# clears it per figure; draw_major_cities fills it first, then the jet-stamp
# block places its tags dodging those anchors (and one another).
_LABEL_ANCHORS = []


def reset_label_anchors():
    """Clear the per-figure label-anchor registry. Call once, before the first
    place_map_label of a render."""
    _LABEL_ANCHORS.clear()


def register_label_anchors(points):
    """Pre-seed the collision registry with raw (lon, lat) POINTS — every city
    dot / jet-max star — BEFORE placing any labels. Without this, a label only
    dodges labels placed before it and can land squarely on a NEIGHBOURING
    city's dot, visually swapping the pair (Atlanta/Cartersville, 0.55° apart:
    Atlanta's dodge picked its NW diagonal, right beside Cartersville's dot)."""
    _LABEL_ANCHORS.extend((float(lo), float(la)) for lo, la in points)


def place_map_label(ax, lon, lat, text, color='white', extent=None, fontsize=11,
                    reach=0.5, zorder=6, avoid=True, path_effects=None,
                    fontweight='bold', stroke_lw=None):
    """Stamp a point label that (a) stays INSIDE the map — near an edge the
    label flips onto its inside flank, with clip_on as a backstop, so names
    never run off the sides onto the figure background (ported from sat.py's
    draw_city_labels) — and (b) dodges labels already placed this figure by
    choosing, among the four diagonal offsets, the one whose anchor is farthest
    from every point in _LABEL_ANCHORS (this is what keeps city names off the
    new jet-max stamps). Records the chosen anchor so later labels dodge it.
    Returns the (lon, lat) actually used, or None if the point is off-map."""
    if extent is None:
        extent = EXTENT
    if not (extent[0] <= lon <= extent[1] and extent[2] <= lat <= extent[3]):
        return None
    span_x = max(extent[1] - extent[0], 1e-6)
    span_y = max(extent[3] - extent[2], 1e-6)
    # Candidate offsets (dx, dy, ha, va): NE, NW, SE, SW.
    cands = [( reach,  reach, 'left',  'baseline'),
             (-reach,  reach, 'right', 'baseline'),
             ( reach, -reach, 'left',  'top'),
             (-reach, -reach, 'right', 'top')]
    m = 0.015

    def _inside(px, py):
        return (extent[0] + m * span_x <= px <= extent[1] - m * span_x and
                extent[2] + m * span_y <= py <= extent[3] - m * span_y)

    viable = [c for c in cands if _inside(lon + c[0], lat + c[1])]
    if not viable:
        viable = cands                      # clip_on backstops the overflow
    if avoid and _LABEL_ANCHORS:
        def _clearance(c):
            px, py = lon + c[0], lat + c[1]
            return min((px - ax_) ** 2 + (py - ay_) ** 2
                       for ax_, ay_ in _LABEL_ANCHORS)
        # Prefer the classic NE placement (then NW/SE/SW) and only fall
        # through to pure max-clearance when every candidate is crowded.
        # Threshold 0.6*reach: the label's OWN dot is registered too and
        # sits at 0.707*reach from every diagonal, so it must always pass —
        # only a genuinely foreign anchor closer than 0.6*reach forces a
        # dodge. Blind max-clearance picked near-arbitrary diagonals in
        # open country and caused the Atlanta/Cartersville label swap.
        _thresh2 = (0.6 * reach) ** 2
        dx = dy = ha = va = None
        for c in viable:
            if _clearance(c) >= _thresh2:
                dx, dy, ha, va = c
                break
        if dx is None:
            dx, dy, ha, va = max(viable, key=_clearance)
    else:
        dx, dy, ha, va = viable[0]
    if path_effects is None and stroke_lw is not None:
        path_effects = [pe.withStroke(linewidth=stroke_lw, foreground='black'),
                        pe.Normal()]
    ax.text(lon + dx, lat + dy, text, color=color, fontsize=fontsize,
            fontweight=fontweight, ha=ha, va=va, clip_on=True,
            path_effects=path_effects or TEXT_OUTLINE,
            transform=ccrs.PlateCarree(), zorder=zorder)
    _LABEL_ANCHORS.append((lon + dx, lat + dy))
    return (lon + dx, lat + dy)


def place_city_label(ax, lon, lat, name, extent, zorder=None,
                     color=None, fontsize=CITY_LABEL_FS, stroke_lw=1.4):
    """The suite-wide city NAME style, in one place.

    Every regional module keeps its own gazetteer (AUNZ_LOCATIONS, EU_CITIES,
    ...) but they all drew the name through place_map_label with the same three
    arguments copy-pasted, so restyling meant touching ten files and missing
    one. They call this instead; the knobs stay for a chart that needs an
    exception.

    The style: 10 pt at NORMAL weight behind a 1.4 px outline, in the dull warm
    off-white CITY_LABEL_COLOR. City names stay the LARGEST text on the map --
    they are the reader's geographic anchor, and everything else (heights,
    isotherms, isotach rungs) is an annotation on the field -- but bold white
    behind a 2.5 px halo made them the loudest as well as the largest, which
    put reference geography on top of the analysis."""
    return place_map_label(ax, lon, lat, name,
                           color=color or CITY_LABEL_COLOR, extent=extent,
                           fontsize=fontsize, fontweight='normal',
                           stroke_lw=stroke_lw,
                           zorder=Z_CITY_LABEL if zorder is None else zorder)


def draw_major_cities(ax):
    """Shared North-American reference overlay — primary roads, gold city
    dots+labels, and Interstate shields — IDENTICAL to the satellite and radar
    maps, because it delegates to the very same `sat.draw_us_overlays`. Every
    analysis and forecast product calls this (directly or via forecast_maps'
    `wm.draw_major_cities`), so they now carry the same reference layer the
    imagery does.

    Self-filters to the axis's CURRENT PlateCarree extent (not the module
    `EXTENT` global), so it's correct for CONUS and every SPC sector zoom. The
    visible city-dot anchors are registered FIRST so the jet-stamp collision
    system keeps dodging them, exactly as the old hardcoded-city version did.
    Degrades to a clean no-op if the shared overlay can't be imported."""
    try:
        import sat
    except Exception as e:
        logging.warning(f"Reference overlay unavailable (sat import failed: {e})")
        return
    try:
        bounds = tuple(ax.get_extent(ccrs.PlateCarree()))
    except Exception:
        bounds = tuple(EXTENT)
    # Pre-seed the jet-stamp registry with the city dots this overlay will draw,
    # before any labels are placed (same contract the old version relied on).
    try:
        vis = sat.select_visible_cities(sat.cities, bounds)
        register_label_anchors([(c['lon'], c['lat']) for c in vis])
    except Exception as e:
        logging.debug(f"City anchor registration skipped ({e})")
    try:
        # SHOW_ROADS clears the road LINES and the Interstate shields together;
        # city dots/labels are reference geography, not roads, so they stay.
        sat.draw_us_overlays(ax, bounds, roads=SHOW_ROADS, shields=SHOW_ROADS)
    except Exception as e:
        logging.warning(f"Reference overlay draw failed ({e})")

def draw_isobars(ax, grid_x, grid_y, grid_p, levels, fmt='%d mb',
                 line_color='black', casing_color='white',
                 linewidth=1.4, casing_lw=2.6,
                 fontsize=CONTOUR_LABEL_FS,
                 label_stroke_lw=CONTOUR_LABEL_STROKE,
                 label_weight=CONTOUR_LABEL_WEIGHT):
    """Black-on-white (NCEP style) is the suite-wide default for every
    isobar/height family: white lines vanished on pale fill ends (dry-white
    BuGn, seismic's center) and read as one more road among the white
    interstates, and one consistent rule -- the solid black-on-white line is
    always pressure/height -- beats per-chart conventions. The old
    white-on-black look remains available via the color knobs.

    THIN, matching the isotherm family (see draw_isotherms): 1.4 px of core
    inside a 2.6 px casing, down from 2.4/4.5, and 7 pt NORMAL labels behind a
    1.2 px outline rather than 10 pt bold behind 3 px. The old weight was sized
    for a chart where the height/pressure line was the only analysis on it; on
    a mesoanalysis panel it sits over frontogenesis, vorticity or moisture
    fill, and a 4.5 px cased line with bold plates every few degrees hid the
    field it was supposed to frame. It stays the HEAVIEST line family on the
    chart -- 1.4 over the isotherms' 0.8 -- so the reading order is unchanged.

    Colors are untouched, and all five weights are keyword args: a product that
    wants the old presentation back passes linewidth=2.4, casing_lw=4.5,
    fontsize=10, label_stroke_lw=3, label_weight='bold'.

    The caller's ``levels`` set the interval and phase only; the span is
    extended here to cover the smoothed field. Every product passes a fixed
    climatological band, and any center deeper (or higher) than the band's end
    simply lost its inner contours -- a sub-980 typhoon core drew as a blank
    eye on the WPac surface chart."""
    smoothed_p = gaussian_filter(grid_p, sigma=3.0)

    levels = np.asarray(levels, dtype=float)
    if levels.size >= 2 and np.isfinite(smoothed_p).any():
        step = levels[1] - levels[0]
        lo, hi = np.nanmin(smoothed_p), np.nanmax(smoothed_p)

        def _rungs(gap):
            # Beyond-band rungs keep the caller's step, doubling it while the
            # extension would run past 8 lines: a 946 mb typhoon core under a
            # 980-floored 2 mb band means 17 extra rings inside ~1.5 deg,
            # which merges into a solid disc at chart scale. Analysts drop
            # intermediate isobars in tight gradients; same rule here.
            s = step
            while gap / s > 8:
                s *= 2
            return s, int(np.ceil(gap / s))

        if lo < levels[0]:
            s, n = _rungs(levels[0] - lo)
            levels = np.concatenate([levels[0] - s * np.arange(n, 0, -1), levels])
        if hi > levels[-1]:
            s, n = _rungs(hi - levels[-1])
            levels = np.concatenate([levels, levels[-1] + s * np.arange(1, n + 1)])

    cs = ax.contour(grid_x, grid_y, smoothed_p, levels=levels,
                    colors=line_color, linewidths=linewidth, zorder=2.0, transform=ccrs.PlateCarree())
    cs.set_path_effects([pe.Stroke(linewidth=casing_lw, foreground=casing_color), pe.Normal()])

    clabels = ax.clabel(cs, fmt=fmt, inline=True, inline_spacing=4,
                        fontsize=fontsize, colors=line_color)
    for label in clabels:
        label.set_path_effects([pe.withStroke(linewidth=label_stroke_lw,
                                              foreground=casing_color), pe.Normal()])
        label.set_fontweight(label_weight)
    return cs

def draw_isotherms(ax, grid_x, grid_y, temp_c, levels_interval=2, alpha=1.0,
                   cold_color='#00BFFF', warm_color='#FF4500',
                   casing_color='black', linewidth=0.8, casing_lw=1.8,
                   fontsize=CONTOUR_LABEL_FS,
                   label_stroke_lw=CONTOUR_LABEL_STROKE):
    """alpha fades the LINES only (labels stay full-strength); the RH charts
    use it (with a 4 °C interval) to demote their isotherms to a background
    layer under the isohumes. Colors and the casing are per-chart overridable
    for fills that swallow the defaults (see generate_upper_air_map): the
    temperature charts keep cyan/red but flip the casing to DARK GREY (the halo
    carries the contrast where line hue == fill hue, same trick as the surface
    draw_labeled_isotherms), and the vorticity chart runs both tiers gold.

    THIN. At a 2 °C interval an upper-air chart carries dozens of these, and
    the old 1.5 px core inside a 3.0 px casing drew a 3 px band per line --
    wide enough that the isotherm family competed with the primary field
    (frontogenesis, vorticity, the height lines) instead of sitting behind it.
    The COLOURED CORE takes the bigger cut of the two: 0.8 px of hue inside a
    1.8 px casing keeps the same 0.5 px of halo on each side that makes the
    line legible over a saturated fill, while the line itself reads as the
    hairline a secondary field should be.

    The inline numbers are styled off the 300-hPa isotach labels (see the jet
    streak block in generate_upper_air_map): 8 pt, NORMAL weight, and a 1.2 px
    outline instead of 10 pt bold behind a 3 px halo. It is the WEIGHT that was
    shouting, not the size -- 6 pt tested too small to read at a glance, and a
    number you have to lean in for is worse than no number. Bold-in-a-halo is the
    treatment for a chart's headline field, and at a 2 °C interval a dozen
    '12°C' plates shouted louder than the frontogenesis or vorticity fill they
    were annotating. Only the WEIGHT changes -- each number still wears its own
    tier's colour, so the cold (cyan) / warm (orange-red) split across freezing
    reads exactly as before."""
    levels_cold = np.arange(-90, 1, levels_interval)
    levels_warm = np.arange(levels_interval, 60, levels_interval)

    cs_cold = ax.contour(grid_x, grid_y, temp_c, levels=levels_cold,
                         colors=cold_color, linestyles='--', linewidths=linewidth,
                         alpha=alpha, zorder=2.2, transform=ccrs.PlateCarree())
    cs_cold.set_path_effects([pe.Stroke(linewidth=casing_lw, foreground=casing_color), pe.Normal()])

    clabels_cold = ax.clabel(cs_cold, fmt='%d°C', inline=True, inline_spacing=2,
                             fontsize=fontsize, colors=cold_color)
    for label in clabels_cold:
        label.set_alpha(1.0)
        label.set_path_effects([pe.withStroke(linewidth=label_stroke_lw,
                                              foreground=casing_color), pe.Normal()])
        label.set_fontweight(CONTOUR_LABEL_WEIGHT)

    cs_warm = ax.contour(grid_x, grid_y, temp_c, levels=levels_warm,
                         colors=warm_color, linestyles='--', linewidths=linewidth,
                         alpha=alpha, zorder=2.2, transform=ccrs.PlateCarree())
    cs_warm.set_path_effects([pe.Stroke(linewidth=casing_lw, foreground=casing_color), pe.Normal()])

    clabels_warm = ax.clabel(cs_warm, fmt='%d°C', inline=True, inline_spacing=2,
                             fontsize=fontsize, colors=warm_color)
    for label in clabels_warm:
        label.set_alpha(1.0)
        label.set_path_effects([pe.withStroke(linewidth=label_stroke_lw,
                                              foreground=casing_color), pe.Normal()])
        label.set_fontweight(CONTOUR_LABEL_WEIGHT)

def draw_isodrosotherms(ax, grid_x, grid_y, dp_f, interval=5, linewidth=0.8,
                        casing_lw=1.8, fontsize=CONTOUR_LABEL_FS, alpha=1.0,
                        sigma=2.0, label_interval=None, label_zorder=None,
                        label_stroke_lw=CONTOUR_LABEL_STROKE):
    """Draws tiered, dashed dew point contours (isodrosotherms): blue < 65 °F,
    green 65–74 °F, orange ≥ 75 °F. The surface-dewpoint product is now the
    only caller, using a thin, 2 °F, SST-isotherm-style overlay to contour its
    own dewpoint fill.

    Same treatment as the isotherms it shares a map with (draw_isotherms): a
    0.8 px core in a 1.8 px casing, and CONTOUR_LABEL_* numbers. The defaults
    used to be the old 1.5/3.0 surface-analysis look with 10 pt bold labels,
    which the one caller then overrode line-by-line -- the override is the
    house style now, so it lives in the signature.

    Levels come off one even-anchored grid (…62, 64, 66…) rather than each
    tier's own np.arange(65,…)/np.arange(75,…). At the 2 °F interval the old
    per-tier starts produced ODD levels (65, 67, 69…) that fell in the MIDDLE
    of the dewpoint fill's even 2 °F bands, so the lines never traced the fill
    on the dewpoint product; anchoring to even values makes each line sit on a
    band boundary. Levels are also clipped to the field's range so a tier
    absent from the domain (e.g. no Td ≥ 75 °F over a cold map) draws nothing
    instead of emitting an empty-contour warning. (interval=5 is unchanged:
    the same -40,-35,…,90 set, so the MSLP/temperature map is untouched.)

    label_interval labels only levels that are a multiple of it (e.g. 4 → a
    number on every other 2 °F line, so the dense dewpoint overlay reads without
    overcrowding); None labels every line. label_zorder lifts the numbers above
    a layer that would otherwise clip them — the dewpoint overlay puts them over
    the 11.5/11.6 Interstate shields, just under the 12 city names."""
    smoothed_dp = gaussian_filter(dp_f, sigma=sigma)
    dmin, dmax = float(np.nanmin(smoothed_dp)), float(np.nanmax(smoothed_dp))
    if not (np.isfinite(dmin) and np.isfinite(dmax)):
        return

    def plot_tier(levels, color):
        levels = levels[(levels >= dmin) & (levels <= dmax)]
        if len(levels) == 0:
            return
        cs = ax.contour(grid_x, grid_y, smoothed_dp, levels=levels,
                        colors=color, linestyles='--', linewidths=linewidth,
                        alpha=alpha, zorder=2.3, transform=ccrs.PlateCarree())
        cs.set_path_effects([pe.Stroke(linewidth=casing_lw, foreground='black'), pe.Normal()])

        if label_interval is None:
            lab_levels = levels
        else:
            lab_levels = levels[np.round(levels).astype(int) % label_interval == 0]
        if len(lab_levels) == 0:
            return
        clabels = ax.clabel(cs, levels=lab_levels, fmt='%d°F', inline=True,
                            inline_spacing=2, fontsize=fontsize, colors=color)
        for label in clabels:
            label.set_path_effects([pe.withStroke(linewidth=label_stroke_lw,
                                                  foreground='black'), pe.Normal()])
            label.set_fontweight(CONTOUR_LABEL_WEIGHT)
            if label_zorder is not None:
                label.set_zorder(label_zorder)

    lv = np.arange(-40, 91, interval)                    # even-anchored → aligns with the 2 °F fill bands
    plot_tier(lv[lv < 65], '#87CEFA')                    # Light Blue  (< 65 °F)
    plot_tier(lv[(lv >= 65) & (lv < 75)], '#32CD32')     # Lime Green  (65–74 °F)
    plot_tier(lv[lv >= 75], '#FFA500')                   # Orange      (≥ 75 °F)


def draw_isohumes(ax, grid_x, grid_y, rh, interval=10, linewidth=0.8,
                  casing_lw=1.8, fontsize=CONTOUR_LABEL_FS, sigma=1.0,
                  label_interval=20, label_zorder=None, alpha=1.0,
                  label_stroke_lw=CONTOUR_LABEL_STROKE):
    """Tiered, dashed relative-humidity contours (isohumes) with inline '%'
    labels — the RH counterpart to draw_isodrosotherms, and the surface-RH
    product is its caller (tracing its own BuGn fill the way surfdew traces
    its dewpoint fill). Fixed tier colours rather than the temperature map's
    colorbar-hued lines: BuGn is near-white at its dry end, so cmap-coloured
    lines would vanish exactly where the map matters (fire weather).

      orange < 40 %  (critically dry)  ·  gold 40–60 %  ·  lime ≥ 70 %

    Levels every `interval` (10 %) sit on the 5 % fill-band boundaries; labels
    only on multiples of label_interval (20 % → every other line) so the
    overlay reads without crowding the isobar 'mb' numbers. Dashed hairlines
    keep them visually distinct from the solid white MSLP isobars sharing the
    map. label_zorder as in draw_isodrosotherms (lift above Interstate
    shields)."""
    smoothed = gaussian_filter(rh, sigma=sigma)
    rmin, rmax = float(np.nanmin(smoothed)), float(np.nanmax(smoothed))
    if not (np.isfinite(rmin) and np.isfinite(rmax)):
        return

    def plot_tier(levels, color):
        levels = levels[(levels >= rmin) & (levels <= rmax)]
        if len(levels) == 0:
            return
        cs = ax.contour(grid_x, grid_y, smoothed, levels=levels,
                        colors=color, linestyles='--', linewidths=linewidth,
                        alpha=alpha, zorder=2.3, transform=ccrs.PlateCarree())
        cs.set_path_effects([pe.Stroke(linewidth=casing_lw, foreground='black'), pe.Normal()])

        if label_interval is None:
            lab_levels = levels
        else:
            lab_levels = levels[np.round(levels).astype(int) % label_interval == 0]
        if len(lab_levels) == 0:
            return
        clabels = ax.clabel(cs, levels=lab_levels, fmt='%d%%', inline=True,
                            inline_spacing=2, fontsize=fontsize, colors=color)
        for label in clabels:
            label.set_path_effects([pe.withStroke(linewidth=label_stroke_lw,
                                                  foreground='black'), pe.Normal()])
            label.set_fontweight(CONTOUR_LABEL_WEIGHT)
            if label_zorder is not None:
                label.set_zorder(label_zorder)

    lv = np.arange(10, 100, interval)                    # 10…90, on the 5 % fill-band grid
    plot_tier(lv[lv < 40], '#FFA500')                    # Orange  (< 40 %, critically dry)
    plot_tier(lv[(lv >= 40) & (lv < 70)], '#FFD700')     # Gold    (40–60 %)
    plot_tier(lv[lv >= 70], '#32CD32')                   # Lime    (≥ 70 %, moist)


def draw_labeled_isotherms(ax, grid_x, grid_y, temp_f, cmap, norm, interval=5,
                           linewidth=0.8, halo_lw=1.8,
                           fontsize=CONTOUR_LABEL_FS,
                           label_stroke_lw=CONTOUR_LABEL_STROKE):
    """Surface isotherms with inline numeric labels — the temperature counterpart
    to the dew-point contours, but INVERSE: the line and the number both take
    their colour from the temperature colormap (so each isotherm matches its
    value on the colorbar), and they're outlined in WHITE instead of black.

    Run lighter than they once were (0.8/1.8, via 1.1/2.2, was 1.4/3.0): the
    white halo means every isotherm lays down a stroke of its own, and at a
    5 °F interval over a summer continent that white mesh was drowning the
    political boundaries underneath it. The boundaries won the zorder (3.0 vs
    2.25) but not the ink. Now on the same weights as the upper-air isotherms,
    and on CONTOUR_LABEL_* for the numbers -- the halo stays WHITE, which is
    this family's whole point."""
    smoothed = gaussian_filter(temp_f, sigma=1.5)
    levels = np.arange(-40, 121, interval)

    cs = ax.contour(grid_x, grid_y, smoothed, levels=levels, cmap=cmap, norm=norm,
                    linewidths=linewidth, zorder=2.25, transform=ccrs.PlateCarree())
    # White halo (the inverse of the dew points' black one) so the colorbar-hued
    # lines read against the same-hued temperature fill.
    cs.set_path_effects([pe.Stroke(linewidth=halo_lw, foreground='white'), pe.Normal()])

    white_outline = [pe.withStroke(linewidth=label_stroke_lw, foreground='white'),
                     pe.Normal()]
    clabels = ax.clabel(cs, fmt='%d°F', inline=True, inline_spacing=2,
                        fontsize=fontsize)
    for label in clabels:
        try:
            val = float(label.get_text().replace('°F', '').replace('\u2212', '-'))
            label.set_color(cmap(norm(val)))     # dynamic text colour == colorbar
        except Exception:
            pass
        label.set_path_effects(white_outline)
        label.set_fontweight(CONTOUR_LABEL_WEIGHT)
        label.set_zorder(4.0)                    # keep the numbers readable on top
    return cs

def draw_field_contours(ax, grid_x, grid_y, data, levels, cmap, norm,
                        fmt='%d', sigma=1.5, linewidth=0.8, halo_lw=1.8):
    """Colorbar-hued contours of a chart's OWN fill — draw_labeled_isotherms'
    treatment (line and number take the colormap at their own value, cased
    in a white halo) generalized to any field and ladder. The wind charts'
    isotach family and the theta-e rungs ride this; `cmap` is a Colormap
    object and `norm` the fill's own, so a line matches its rung on the
    colorbar exactly as the surface isotherms do."""
    smoothed = gaussian_filter(data, sigma=sigma) if sigma else data
    cs = ax.contour(grid_x, grid_y, smoothed, levels=levels, cmap=cmap,
                    norm=norm, linewidths=linewidth, zorder=2.25,
                    transform=ccrs.PlateCarree())
    cs.set_path_effects([pe.Stroke(linewidth=halo_lw, foreground='white'),
                         pe.Normal()])
    white_outline = [pe.withStroke(linewidth=CONTOUR_LABEL_STROKE,
                                   foreground='white'), pe.Normal()]
    clabels = ax.clabel(cs, fmt=fmt, inline=True, inline_spacing=2,
                        fontsize=CONTOUR_LABEL_FS)
    for label in clabels:
        try:
            val = float(re.sub(r'[^0-9.+-]', '',
                               label.get_text().replace('−', '-')))
            label.set_color(cmap(norm(val)))
        except Exception:
            pass
        label.set_path_effects(white_outline)
        label.set_fontweight(CONTOUR_LABEL_WEIGHT)
        label.set_zorder(4.0)
    return cs

def _cbar_rect_under_map(ax, y=0.08, h=0.025, inset=0.004):
    """Colorbar rect anchored to the map's ACTUAL drawn width (after cartopy's
    equal-aspect shrink), matching what add_clean_colorbar does. The WV-overlay
    colorbars used a hard-coded full-width rect ([0.06, y, 0.88, h]); on a domain
    whose map is narrower than the axes box (e.g. the square Mideast box) that
    left the bar hanging out past both map edges. Anchoring it here keeps the
    500wv bar flush with the map so the Mideast side-crop trims cleanly, and is a
    no-op where the map already fills the box (CONUS/WPac)."""
    try:
        ax.apply_aspect()
    except Exception:
        pass
    p = ax.get_position()
    return [p.x0 + inset, y, p.width - 2 * inset, h]


# ---- The key's band ---------------------------------------------------------
# A key in the map's lower-right corner is a panel parked on the Atlantic. It
# covers the ground it is describing, it sits wherever the corner happens to be
# rather than anywhere the eye goes looking for it, and it grows UP the frame on
# exactly the days it has the most to say — the surface plate's key is MSLP,
# four front types and two obs classes, stacked seven rows deep over the map.
#
# So it is plate furniture now, not map furniture: a strip under the frame,
# below the longitude labels and above whatever already occupies the bottom
# margin (the colorbar, or a hazard list panel), exactly as wide as the map,
# with the entries laid out ACROSS it rather than down the map. Same treatment
# the radar plate's hazard key got (see radar_mrms.wwa_map_layout).
KEY_LABEL_IN = 0.30      # the longitude labels' own room under the map frame
KEY_GAP_IN = 0.16        # clear air between the strip and whatever is below it
KEY_PAD_IN = 0.14        # the legend frame's own top + bottom padding
KEY_TITLE_IN = 0.22      # its title row
KEY_ROW_IN = 0.26        # each row of entries
KEY_FS_FLOOR = 6.5       # never shrink the type past this to make a row fit
CB_TOP_FRAC = 0.12       # add_clean_colorbar's bar: y=0.095 + h=0.025
UA_CB_TOP_FRAC = 0.105   # _cbar_rect_under_map's default: y=0.08 + h=0.025
SFC_MAP_RECT = (0.08, 0.16, 0.86, 0.75)   # the surface/CAPE/dust plate
UA_MAP_RECT = (0.06, 0.16, 0.88, 0.75)    # the upper-air / thickness plate
SFC_FIG_IN = (18.0, 11.0)
DUST_KEY_ROWS = 2        # the dust key carries sentence-length gate lines
WWA_KEY_ROWS = 2         # ...and the hazard key, a dozen warning names


def key_band_in(rows=1):
    """Inches of band a key needs: its frame padding, its title row, and `rows`
    rows of entries."""
    return KEY_PAD_IN + KEY_TITLE_IN + max(1, rows) * KEY_ROW_IN


def key_plate(extent, rect=SFC_MAP_RECT, figsize=SFC_FIG_IN, rows=1,
              floor_frac=CB_TOP_FRAC, floor_in=0.0):
    """(figsize, map_rect) for a plate whose key lives UNDER the map.

    The key needs its band plus the longitude labels' strip between the map and
    whatever is already parked at the bottom of the canvas — `floor_frac` for a
    colorbar (whose y is a figure FRACTION, so it rises as the canvas grows) and
    `floor_in` for furniture measured in inches (an outlook's city table, a
    hazard chart's list panel).

    A domain WIDER than its axes box brings some of that room with it: cartopy
    centres the shrunk map in the box, and the slack under it counts toward the
    band. A domain that fills the box top to bottom (every zoomed sector) has
    none. Either way the FIGURE grows by whatever is still short — nothing on
    the squattest domains, ~0.6 in on a sector, ~0.55 in on CONUS, which clears
    its box by only a hair.

    THE BAND COSTS THE MAP NOTHING either way. The map keeps its inches, its
    1:1 degree aspect and its clear air above; only the canvas gets taller, and
    the header rides up with it because it anchors to the map's drawn edge.
    """
    fig_w, fig_h = figsize
    x0, bottom_frac, w_frac, h_frac = rect
    box_w, box_h = w_frac * fig_w, h_frac * fig_h
    bottom = bottom_frac * fig_h

    lon_span = abs(extent[1] - extent[0]) or 1.0
    lat_span = abs(extent[3] - extent[2]) or 1.0
    drawn_h = min(box_h, box_w * (lat_span / lon_span))
    slack = (box_h - drawn_h) / 2.0        # cartopy centres the shrunk map

    # Solve for the growth that satisfies, on the TALLER figure:
    #   map_bottom - labels - band - gap >= floor
    # hence the (1 - floor_frac) divisor rather than a straight subtraction.
    need = KEY_LABEL_IN + key_band_in(rows) + KEY_GAP_IN
    grow = max(0.0, (floor_frac * fig_h + floor_in + need - bottom - slack)
               / (1.0 - floor_frac))
    new_h = fig_h + grow
    return (fig_w, new_h), [x0, (bottom + grow) / new_h, w_frac, box_h / new_h]


def key_band_box(fig, ax, rows=1, floor_frac=CB_TOP_FRAC, floor_in=0.0):
    """(x0, y0, w, h) in FIGURE coords for the strip under the map: the map's
    own drawn width, hung under the longitude labels, never allowed down onto
    whatever `floor_frac` / `floor_in` say is parked at the bottom of the canvas
    (a wide domain's map floats up off the bottom of its box; a tall one's does
    not, and that clamp is the case it is for)."""
    try:
        ax.apply_aspect()
    except Exception:
        pass
    pos = ax.get_position()
    fig_h = fig.get_size_inches()[1]
    band = key_band_in(rows) / fig_h
    y0 = max(pos.y0 - KEY_LABEL_IN / fig_h - band,
             floor_frac + (floor_in + KEY_GAP_IN) / fig_h)
    return pos.x0, y0, pos.width, band


def _key_fit_fontsize(handles, map_w_in, fontsize, ncol):
    """Point size at which `ncol` equal columns of `handles` fit across a map
    `map_w_in` wide. `mode="expand"` gives every column the SAME width, so the
    binding entry is the longest label, not the total: one 34-character jet-class
    label decides the whole row. Estimated from DejaVu Sans' ~0.55 em average
    glyph, plus the 4.1 em the handle, its pad and the column gap take."""
    try:
        widest = max(len(h.get_label() or '') for h in handles)
    except ValueError:
        return fontsize
    em_per_entry = 4.1 + 0.55 * widest
    want = ncol * em_per_entry * fontsize / 72.0
    if want <= map_w_in or want <= 0:
        return fontsize
    return max(KEY_FS_FLOOR, fontsize * map_w_in / want)


def draw_key_band(fig, ax, handles, title, *, handler_map=None, fontsize=9,
                  rows=1, floor_frac=CB_TOP_FRAC, floor_in=0.0):
    """Draw `handles` ACROSS the band under the map: under the longitude labels,
    above the colorbar (or whatever `floor_frac` / `floor_in` say is down there),
    spanning the map's ACTUAL drawn width after cartopy's equal-aspect shrink,
    so the key lines up with the frame above it.

    Call this AFTER draw_glass_map_header — the banner's clearance shrink can
    lift the map's bottom edge, and the band follows it. Pass the same `rows`
    the plate reserved with key_plate; the type shrinks to fit that many rows
    when a key's labels are long (see _key_fit_fontsize).

    `mode="expand"` is the part that matters: without it a legend is as wide as
    its longest label, and the whole point is that this one is as wide as the
    map. borderaxespad=0 too, or matplotlib's default inset leaves it a few
    pixels narrower on each side, which reads as a mistake rather than a margin.
    """
    if not handles:
        return None
    rows = max(1, rows)
    x0, y0, width, band = key_band_box(fig, ax, rows, floor_frac, floor_in)
    ncol = (len(handles) + rows - 1) // rows
    fs = _key_fit_fontsize(handles, width * fig.get_size_inches()[0],
                           fontsize, ncol)
    leg = fig.legend(handles=handles, handler_map=handler_map or {},
                     loc='upper left',
                     bbox_to_anchor=(x0, y0, width, band),
                     bbox_transform=fig.transFigure, mode='expand',
                     borderaxespad=0.0, ncol=ncol,
                     facecolor=LAND_COLOR, edgecolor='black', labelcolor='white',
                     fontsize=fs, framealpha=1.0, borderpad=0.5,
                     labelspacing=0.4, handlelength=2.0, handleheight=1.2,
                     handletextpad=0.5, columnspacing=1.6, fancybox=True,
                     title=title)
    leg.get_title().set_color('white')
    leg.get_title().set_fontweight('bold')
    # zorder 50: frosts the frame (cyan rim, translucent body) and lifts the key
    # clear of every in-map annotation and of the list panels drawn beside it.
    outline_legend(leg, zorder=50)
    return leg


def add_clean_colorbar(fig, ax, cf, label, ticks=None):
    """House colorbar under the map. `ticks` overrides the label-keyword tick
    ladder below — pass it when a product's units don't match any of the fixed
    ramps (the anomaly maps rescale their levels per run, so the ladder can't
    know them)."""
    if cf is not None:
        # Dynamically grab the map's exact position on the figure. apply_aspect()
        # first so the position reflects cartopy's equal-aspect shrink (matters
        # on domains whose aspect doesn't match the axes rect, e.g. AU/NZ).
        try:
            ax.apply_aspect()
        except Exception:
            pass
        pos = ax.get_position()
        
        # Shave off 0.4% from the edges so the triangular extensions don't stretch past the map
        cb_x0 = pos.x0 + 0.004
        cb_width = pos.width - 0.008
        
        # Bumped the Y-position up from 0.08 to 0.095 to clear the legend box
        cax = fig.add_axes([cb_x0, 0.095, cb_width, 0.025])
        cb = fig.colorbar(cf, cax=cax, orientation='horizontal', extend='both', extendfrac=0.012)
        
        cb.set_label(label, fontsize=13, fontweight='bold', color=GLASS_ACCENT, labelpad=10, path_effects=TEXT_OUTLINE)
        cb.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
        
        if ticks is not None: pass
        elif 'Temperature Advection' in label: ticks = np.arange(-3, 3.1, 1)
        elif 'g/kg' in label: ticks = np.arange(-3, 3.1, 1)
        elif 'Temperature' in label or 'Dewpoint' in label: ticks = np.arange(-40, 131, 10)
        elif 'Relative Humidity' in label: ticks = np.arange(10, 101, 10)
        elif 'Wind Speed' in label: ticks = np.arange(20, 201, 20)
        elif 'Advection' in label or 'Vorticity' in label or 'Divergence' in label: ticks = np.arange(-20, 21, 5)
        elif 'Precipitable Water' in label: ticks = np.arange(0, 3.01, 0.25)
        else: ticks = cb.get_ticks()
        
        vmin, vmax = cf.get_clim()
        valid_ticks = [t for t in ticks if vmin <= t <= vmax]
        
        cb.set_ticks(valid_ticks)
        cb.ax.tick_params(axis='x', length=0, colors='white')
        
        # %g keeps integer ticks rendering as before ("10") but preserves
        # fractional ticks (PWAT's 0.25") instead of collapsing them to 0.
        cb.ax.set_xticklabels([f'{t:g}' for t in valid_ticks], fontsize=11, fontweight='bold', color='white')
        
        for tick_label in cb.ax.get_xticklabels():
            tick_label.set_path_effects(TEXT_OUTLINE)

        glassify_colorbar(fig, cb)

# ====================================================================
# 6. CORE GENERATION PLOTS 
# ====================================================================

def generate_mslp_temp_map():
    import matplotlib.lines as mlines
    logging.info("Starting Clean 2mb Surface Analysis Generator...")
    run_date = analysis_stamp()
    
    rap_data = fetch_rap_full(EXTENT)
    hrrr_data = fetch_hrrr_sfc(EXTENT)
    rtma_data = fetch_rtma_sfc(EXTENT)
    gfs_data = fetch_gfs_sfc(EXTENT)      # fringe only, past the CONUS domains

    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = blend_surface_models(
        rap_data, hrrr_data, rtma_data, EXTENT, gfs_data=gfs_data)
    # The native source grids (RTMA 2.5 km especially) are dead once blended;
    # drop them BEFORE the figure work so they don't sit under the render peak.
    del rap_data, hrrr_data, rtma_data, gfs_data

    # --- SURFACE OBS: fold the measured marine (NDBC buoy / C-MAN) AND land
    #     (METAR) surface into the blended grids BEFORE anything is contoured,
    #     so the isobars / isotherms carry the obs without
    #     station-plot clutter. METARs are always masked; --buoy-plots
    #     re-enables the classic buoy plots. ---
    buoy_obs, metar_obs = ingest_surface_obs(
        grid_y, grid_x, g_temp, g_dp, g_p)

    # Room under the map for the surface key (see key_plate): a band between the
    # longitude labels and the colorbar. Bought from the canvas, not from the map.
    _fig_size, _map_rect = key_plate(EXTENT)
    fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

    draw_geo_cyan(ax)
    
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR, alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

    _tray = add_map_glass_tray(fig, ax)

    cf_temp = None
    if g_temp is not None:
        temp_cmap = get_ga_temp_cmap()
        temp_levels = np.arange(-40, 121, 2.0)
        cf_temp = ax.contourf(grid_x, grid_y, g_temp, levels=temp_levels, cmap=temp_cmap, 
                              norm=mcolors.Normalize(vmin=-40.0, vmax=120.0), 
                              transform=ccrs.PlateCarree(), extend='both', alpha=0.85, zorder=1.5)

    if g_p is not None:
        draw_isobars(ax, grid_x, grid_y, g_p, np.arange(950, 1050, 2), fmt='%d mb')
        
    if g_temp is not None:
        draw_labeled_isotherms(ax, grid_x, grid_y, g_temp, temp_cmap,
                               mcolors.Normalize(vmin=-40.0, vmax=120.0), interval=5)
        
    if g_u is not None and g_v is not None:
        skip = sector_barb_skip(13)
        u_kts, v_kts = g_u[::skip, ::skip], g_v[::skip, ::skip]
        barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                            u_kts, v_kts, transform=ccrs.PlateCarree(),
                            length=BARB_LEN, color='black', linewidth=BARB_LW,
                            zorder=2.5), 'black')

    draw_major_cities(ax)

    # --- ADD WPC FRONTS & PRESSURE CENTERS ---
    try:
        fetch_and_plot_wpc_fronts(ax, EXTENT)
    except Exception as e:
        logging.error(f"Failed to plot WPC Fronts on Surface Map: {e}")

    try:
        pressure_pack = (grid_y, grid_x, g_p)
        # WPC's hand-analysed centres where they exist -- North America, at
        # analysis time. Everywhere and everywhen else (every OCONUS region,
        # every forecast hour, every archived hour) that call draws nothing and
        # the centres come out of the pressure field the isobars were just
        # drawn from, so no chart is left with isobars and no H or L on them.
        #
        # The test is whether WPC put a centre ON THIS MAP, not whether it drew
        # at all: it queries a 15-degree buffer and CLAMPS what it finds to the
        # frame edge, so a sector zoom can come back "covered" by a system four
        # states away pinned to its border. See fb_pressure_centers.
        _hl_before = _fb_hl.artist_snapshot(ax)
        fetch_and_plot_wpc_pressure_centers(ax, EXTENT,
                                            pressure_data=pressure_pack)
        if not _fb_hl.added_in_frame(ax, _hl_before, EXTENT):
            mark_pressure_centers(ax, grid_x, grid_y, g_p)
    except Exception as e:
        logging.error(f"Failed to plot WPC Pressure Centers on Surface Map: {e}")

    # --- Optional NDBC station plots (obs are already IN the grids; this
    #     just draws them for anyone who wants the raw numbers visible) ---
    n_buoys = 0
    if _BUOY_PLOTS and buoy_obs:
        try:
            n_buoys = draw_buoy_obs(ax, EXTENT, obs=buoy_obs)
        except Exception as e:
            logging.error(f"Failed to plot NDBC buoy obs on Surface Map: {e}")

    # --- Optional METAR station models (--metar-plots). Same contract as the
    #     buoy plots: the obs are already IN the grids, this only draws them.
    n_metars = 0
    if _METAR_PLOTS:
        try:
            # Same list the blend assimilated -- these plots used to pull
            # the global cache a second time for obs this chart already had.
            n_metars = draw_metar_obs(ax, EXTENT, obs=metar_obs)
        except Exception as e:
            logging.error(f"Failed to plot METAR station models on Surface Map: {e}")

    # Temperature values over the fill, opt-in (--temp-stamps / the GUI's Temps
    # switch). LAST of the in-map furniture, and that is the whole contract: a
    # stamp drops itself where a label, a dot or an H/L already is, so
    # everything it has to miss has to be on the axes before it runs -- the
    # cities, the centres, and the optional station plots above.
    #
    # MEASURED first, model second. The METARs claim their slots, then the
    # lattice fills what is left: over land that is the gaps between stations,
    # over water it is everything, and the dot under a number is what says
    # which of the two you are reading.
    if DRAW_TEMP_STAMPS and g_temp is not None:
        # The ramp comes off the FILL ITSELF -- every number is coloured by its
        # own value, and reading cf_temp's own cmap/norm is the only way that
        # cannot drift from what was drawn.
        _ink = dict(cmap=getattr(cf_temp, 'cmap', None),
                    norm=getattr(cf_temp, 'norm', None))
        stamp_metar_temperatures(ax, obs=metar_obs, **_ink)
        stamp_temperatures(ax, grid_x, grid_y, g_temp, **_ink)

    # --- CUSTOM LEGEND ---
    isobar_line = mlines.Line2D([], [], color='black', linewidth=2.4, label='MSLP (mb)',
                                path_effects=[pe.Stroke(linewidth=4.5, foreground='white'), pe.Normal()])

    # Black line casing + normal colored symbols for the legend keys (the map's
    # multi-pass symbol halo can't be reproduced in a single legend line).
    cold_front_line = mlines.Line2D([], [], color='blue', lw=2.5, label='Cold Front', path_effects=[pe.Stroke(linewidth=5.0, foreground='black'), ColdFront(size=6, spacing=1.0)])
    warm_front_line = mlines.Line2D([], [], color='red', lw=2.5, label='Warm Front', path_effects=[pe.Stroke(linewidth=5.0, foreground='black'), WarmFront(size=6, spacing=1.0)])
    stat_front_line = mlines.Line2D([], [], color='red', lw=2.5, label='Stationary', path_effects=[pe.Stroke(linewidth=5.0, foreground='black'), StationaryFront(size=6, spacing=1.0)])
    occl_front_line = mlines.Line2D([], [], color='purple', lw=2.5, label='Occluded', path_effects=[pe.Stroke(linewidth=5.0, foreground='black'), OccludedFront(size=6, spacing=1.0)])

    # --- Front legend entries: use PNG symbol images when available, else fall
    #     back to the drawn line symbols (also fixes the missing Stationary line) ---
    front_icons = load_front_icons()
    front_handler_map = {}
    front_handles = []
    for key, label, fallback in [
        ('cold', 'Cold Front', cold_front_line),
        ('warm', 'Warm Front', warm_front_line),
        ('stationary', 'Stationary', stat_front_line),
        ('occluded', 'Occluded', occl_front_line),
    ]:
        if front_icons.get(key) is not None:
            h = mlines.Line2D([], [], linestyle='none', label=label)  # placeholder swatch
            front_handler_map[h] = HandlerImage(front_icons[key])
            front_handles.append(h)
        else:
            front_handles.append(fallback)

    legend_elements = [isobar_line] + front_handles
    if n_buoys:
        legend_elements.append(
            mlines.Line2D([], [], linestyle='none', marker='o', markersize=6,
                          markerfacecolor='#101820', markeredgecolor='white',
                          markeredgewidth=1.2, label='NDBC Buoy / C-MAN Obs'))
    if n_metars:
        legend_elements.append(
            mlines.Line2D([], [], linestyle='none', marker='o', markersize=6,
                          markerfacecolor='none', markeredgecolor='white',
                          markeredgewidth=1.2, label='METAR Obs (AWC style)'))

    draw_glass_map_header(fig, "CONUS Surface Analysis & High-Terrain Adjusted MSLP Gradient",
                          run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
                          width=_map_rect[2], tray=_tray, badge_text="FROSTBYTE", ax=ax)

    # The key goes in the band under the map — after the header, which is the
    # last thing that can move the map's bottom edge.
    draw_key_band(fig, ax, legend_elements, "Surface Analysis",
                  handler_map=front_handler_map)

    add_clean_colorbar(fig, ax, cf_temp, 'Surface Temperature (°F)')
    
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(f"mslp_temp_{run_date.strftime('%Y%m%d_%H%M')}.png"))
    plt.savefig(out_path, dpi=FIG_DPI, facecolor=fig.get_facecolor())
    if callable(POST_SAVE_HOOK):
        try:
            POST_SAVE_HOOK(out_path)
        except Exception as _e:
            logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
    logging.info(f"✅ Adjusted High-Terrain Map Saved: {out_path}")
    
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf, run_date

def get_dewpoint_cmap():
    """Surface-dewpoint ramp (°F): dry browns/tans -> comfortable greens ->
    muggy teals -> oppressive blues/purple. Reads intuitively for the wide 2 m
    Td range (arctic-dry through tropical). Anchors are placed at meaningful
    dewpoint values across the -20..85 °F fill span (pos = (Td + 20) / 105)."""
    anchors = [
        (0.00, '#4a3218'), (0.14, '#7a5230'), (0.29, '#b39364'),
        (0.43, '#d8cf9a'), (0.52, '#bcd98a'), (0.62, '#83c568'),
        (0.71, '#46a75c'), (0.79, '#1f9e7e'), (0.86, '#12939a'),
        (0.91, '#256fc0'), (0.97, '#3f45b8'), (1.00, '#6a3fb0'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_dewpoint', anchors, N=256)

def _render_surface_fill(grid_x, grid_y, field, u_kt, v_kt, mslp, run_date, title,
                         cmap, levels, norm, cb_label, extend='neither',
                         dewpoint_contours=False, rh_contours=False,
                         fill_alpha=0.85):
    """Shared surface-field renderer (FROSTBYTE glass theme): a filled 2 m field
    with MSLP isobars and hemisphere-aware 10 m wind barbs, over the module
    geography/cities. The surface RH and dewpoint products are thin wrappers over
    this — every caller (CONUS RAP/HRRR/RTMA analysis, the forecast models, the
    OCONUS GFS adapters) already blends these display-grid arrays for its MSLP
    chart. Uses the module-global EXTENT (adapters/--sector set it before calling,
    matching generate_upper_air_map). Returns a PNG BytesIO buffer; the caller
    writes it with its own filename."""
    try:
        fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
        ax = fig.add_axes([0.06, 0.16, 0.88, 0.75], projection=ccrs.PlateCarree())
        ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

        draw_geo_cyan(ax)

        gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                          alpha=0.4, linestyle='--')
        gl.top_labels = False; gl.right_labels = False
        gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

        _tray = add_map_glass_tray(fig, ax)

        cf = ax.contourf(grid_x, grid_y, field, levels=levels, cmap=cmap, norm=norm,
                         transform=ccrs.PlateCarree(), extend=extend,
                         alpha=fill_alpha, zorder=1.5)

        if mslp is not None:
            # 920–1064 spans deep Southern-Ocean/AU lows through continental
            # highs, so the one shared range covers every basin this renderer
            # serves (CONUS analysis + all OCONUS GFS adapters).
            draw_isobars(ax, grid_x, grid_y, mslp, np.arange(920, 1064, 4), fmt='%d mb')
            mark_pressure_centers(ax, grid_x, grid_y, mslp)

        # Dewpoint product: overlay hairline dashed contours of the dewpoint
        # fill itself (as the SST chart contours its SST), every 2 °F, tier-
        # colored exactly like the surface-analysis dew-point lines. Light
        # smoothing (sigma=1.0, vs the analysis map's 2.0) keeps each line
        # tracing its own fill band; labels only every 4 °F (declutter) and
        # lifted above the Interstate shields so they aren't clipped.
        if dewpoint_contours:
            draw_isodrosotherms(ax, grid_x, grid_y, field, interval=2,
                                sigma=1.0, label_interval=4, label_zorder=11.7)

        # RH product: same treatment — hairline dashed isohumes tracing the
        # RH fill, every 10 %, tier-colored, '%'-labeled every 20 %.
        if rh_contours:
            draw_isohumes(ax, grid_x, grid_y, field, interval=10,
                          sigma=1.0, label_interval=20, label_zorder=11.7)

        reset_label_anchors()
        draw_interstates_from_shapefile(ax)
        draw_major_cities(ax)

        if u_kt is not None and v_kt is not None:
            skip = sector_barb_skip(24)
            ys = grid_y[::skip, ::skip]
            # Hemisphere-aware barbs: flip in the Southern Hemisphere so the
            # ticks/flags sit on the low-pressure side (SH convention), matching
            # the AU/NZ adapter's run_mslp. Per-point (lat<0) rather than a basin
            # flag — a no-op for the NH basins and correct for any equator-
            # straddling domain. matplotlib accepts a bool array for flip_barb.
            barb_style(ax.barbs(grid_x[::skip, ::skip], ys,
                                u_kt[::skip, ::skip], v_kt[::skip, ::skip],
                                transform=ccrs.PlateCarree(), length=BARB_LEN,
                                color='black', linewidth=BARB_LW, zorder=4,
                                flip_barb=(ys < 0)), 'black')

        draw_glass_map_header(fig, f"{title}", run_date.strftime('%d %B %Y %H:%MZ'),
                              x0=0.06, width=0.88, tray=_tray, badge_text="FROSTBYTE", ax=ax)

        add_clean_colorbar(fig, ax, cf, cb_label)

        buf = io.BytesIO()
        plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception as e:
        fb_softfail.note("surface fill", e, label=cb_label)
        logging.error(f"Surface fill render error ({cb_label}): {e}", exc_info=True)
        return None

def render_surface_rh(grid_x, grid_y, temp_f, dp_f, u_kt, v_kt, mslp, run_date,
                      title, cb_label='Relative Humidity (%)'):
    """Shared 2 m relative-humidity surface renderer. RH (%) fill derived from
    2 m T + Td (both °F) via rh_from_temp_dewpoint(), on the shared surface
    scaffolding (MSLP isobars + 10 m barbs), overlaid with tiered dashed
    isohumes ('%'-labeled, every 10 %) tracing the fill the way the dewpoint
    product contours its own Td. See _render_surface_fill."""
    rh = rh_from_temp_dewpoint(temp_f, dp_f)
    return _render_surface_fill(
        grid_x, grid_y, rh, u_kt, v_kt, mslp, run_date, title,
        cmap='BuGn', levels=np.arange(0, 101, 5),
        norm=mcolors.Normalize(vmin=0.0, vmax=100.0), cb_label=cb_label,
        extend='neither', rh_contours=True, fill_alpha=0.70)

def render_surface_dewpoint(grid_x, grid_y, temp_f, dp_f, u_kt, v_kt, mslp, run_date,
                            title, cb_label='Surface Dewpoint (°F)'):
    """Shared 2 m dewpoint surface renderer. Fills the blended 2 m Td (°F)
    directly on the shared surface scaffolding (MSLP isobars + 10 m barbs), and
    overlays hairline dashed 2 m dewpoint contours every 2 °F — the way the SST
    charts contour their SST fill — tier-colored (blue < 65, green 65–74, orange
    ≥ 75 °F) to match the dew-point lines on the MSLP/temperature analysis. The
    signature mirrors render_surface_rh (temp_f accepted but unused) so every
    caller's run_surfdew is identical to its run_surfrh bar the title/cmap.
    -20..85 °F with extend='both' spans arctic-dry through tropical."""
    return _render_surface_fill(
        grid_x, grid_y, dp_f, u_kt, v_kt, mslp, run_date, title,
        cmap=get_dewpoint_cmap(), levels=np.arange(-20, 86, 2),
        norm=mcolors.Normalize(vmin=-20.0, vmax=85.0), cb_label=cb_label,
        extend='both', dewpoint_contours=True)

def generate_surface_rh_map():
    """CONUS surface 2 m relative-humidity analysis. Reuses the exact
    RAP/HRRR/RTMA blend the MSLP surface analysis uses, then renders RH derived
    from the blended 2 m T + Td. Honors --sector / --past via the shared blend
    and EXTENT globals. Returns (buf, run_date)."""
    logging.info("Starting Surface 2 m Relative Humidity Generator...")
    run_date = analysis_stamp()

    rap_data = fetch_rap_full(EXTENT)
    hrrr_data = fetch_hrrr_sfc(EXTENT)
    rtma_data = fetch_rtma_sfc(EXTENT)
    gfs_data = fetch_gfs_sfc(EXTENT)      # fringe only, past the CONUS domains

    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = blend_surface_models(
        rap_data, hrrr_data, rtma_data, EXTENT, gfs_data=gfs_data)
    del rap_data, hrrr_data, rtma_data, gfs_data   # dead post-blend; free before render
    if g_temp is None or g_dp is None:
        logging.error("Surface RH map aborted: blend produced no "
                      "temperature/dewpoint field.")
        return None, run_date

    # Same buoy + METAR assimilation as the MSLP surface analysis, so the RH
    # derived from T/Td (and the isobars) agree with it over water and land.
    ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p)

    buf = render_surface_rh(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p, run_date,
                            'CONUS Surface 2 m Relative Humidity')
    if buf:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        out_path = os.path.join(
            OUTPUT_DIR, sector_filename(f"surfrh_{run_date.strftime('%Y%m%d_%H%M')}.png"))
        with open(out_path, 'wb') as f:
            f.write(buf.getbuffer())
        fb_softfail.attach(out_path)   # not saved through save_map_buf
        if callable(POST_SAVE_HOOK):
            try:
                POST_SAVE_HOOK(out_path)
            except Exception as _e:
                logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
        logging.info(f"✅ Surface RH Map Saved: {out_path}")
        print(f"✅ Saved: {out_path}", flush=True)
    return buf, run_date

def generate_surface_dewpoint_map():
    """CONUS surface 2 m dewpoint analysis. Same RAP/HRRR/RTMA blend as the MSLP
    surface analysis, rendered here as a filled 2 m Td field — this chart is
    where dewpoint lives now; the MSLP map no longer draws Td contours. Honors --sector / --past via the shared blend and EXTENT
    globals. Returns (buf, run_date)."""
    logging.info("Starting Surface 2 m Dewpoint Generator...")
    run_date = analysis_stamp()

    rap_data = fetch_rap_full(EXTENT)
    hrrr_data = fetch_hrrr_sfc(EXTENT)
    rtma_data = fetch_rtma_sfc(EXTENT)
    gfs_data = fetch_gfs_sfc(EXTENT)      # fringe only, past the CONUS domains

    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = blend_surface_models(
        rap_data, hrrr_data, rtma_data, EXTENT, gfs_data=gfs_data)
    del rap_data, hrrr_data, rtma_data, gfs_data   # dead post-blend; free before render
    if g_dp is None:
        logging.error("Surface dewpoint map aborted: blend produced no "
                      "dewpoint field.")
        return None, run_date

    # Same buoy + METAR assimilation as the MSLP surface analysis, so the
    # filled Td (and the isobars) agree with it over water and land.
    ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p)

    buf = render_surface_dewpoint(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                  run_date, 'CONUS Surface 2 m Dewpoint')
    if buf:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        out_path = os.path.join(
            OUTPUT_DIR, sector_filename(f"surfdew_{run_date.strftime('%Y%m%d_%H%M')}.png"))
        with open(out_path, 'wb') as f:
            f.write(buf.getbuffer())
        fb_softfail.attach(out_path)   # not saved through save_map_buf
        if callable(POST_SAVE_HOOK):
            try:
                POST_SAVE_HOOK(out_path)
            except Exception as _e:
                logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
        logging.info(f"✅ Surface Dewpoint Map Saved: {out_path}")
        print(f"✅ Saved: {out_path}", flush=True)
    return buf, run_date

# ====================================================================
# --- SURFACE VISIBILITY / FLIGHT CATEGORY (FOG) ---------------------
# ====================================================================
# The fog chart. Surface visibility is a real analyzed field on all three
# CONUS feeds -- RTMA carries `Visibility_Analysis_surface` (its own
# obs-assimilated 2.5 km analysis), HRRR and RAP carry the model's
# `Visibility_surface` -- so this product ANALYZES visibility rather than
# inferring fog from a dewpoint-depression proxy.
#
# The ramp's band edges ARE the FAA/AWC flight-category thresholds, and each
# category's shades are built around the SAME anchor color the METAR station
# plots use (_FLTCAT_COLORS), so the fill and the station models on top of it
# agree by construction. Sub-bands crowd the low end (1/16 sm through 1 sm in
# six steps) because that is the half of the scale a fog forecast lives in --
# above 10 sm the fill goes fully transparent, so the chart paints only where
# visibility is actually restricted and clear air keeps the terrain.
#
# CATEGORY BY VISIBILITY ALONE, which is the honest label: AWC's flight
# category is the worse of visibility and ceiling, and this chart analyzes
# visibility. The --metar-plots station models carry the true (vis + ceiling)
# category in their sky-cover symbol, so the two read together.
_VIS_SM_PER_M = 1.0 / 1609.344

# Sanity ceiling for a decoded visibility, in statute miles. Deliberately well
# ABOVE the top of the display ladder: the fill's transparent over-side is what
# leaves unrestricted air unpainted, and `set_over` only fires on values that
# actually EXCEED the last boundary. Clipping the data to the ladder's top
# instead is the bug that washes out the whole map -- every clear pixel lands
# IN the top band rather than over it.
_VIS_MAX_SM = 20.0

# Boundaries in statute miles. The ladder stops at 6 because this is a FOG
# chart: 6 sm and better is unrestricted for any practical purpose, and leaving
# it unpainted is what lets the terrain, roads and cities read through on the
# (usually large) clear part of the map.
_VIS_BOUNDS = [0.0, 0.0625, 0.125, 0.25, 0.5, 0.75, 1.0,
               1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0]
# 13 bands: 6 LIFR (< 1), 4 IFR (1-3), 2 MVFR (3-5), 1 VFR (5-6). Each family
# is shaded around its _FLTCAT_COLORS anchor so the fill and the METAR station
# models agree. The dark end stays recognisably MAGENTA rather than running to
# near-black -- at 1/16 sm the reader still has to see which category it is.
_VIS_COLORS = ['#6B0F9C', '#8A1FB8', '#A730D4', '#C04AE8', '#D65CFF', '#E795FF',
               '#8C1111', '#C22222', '#FF4D4D', '#FF8A7A',
               '#0D5FA8', '#35A7FF',
               '#00D26A88']
# Ticks the eye actually reads off a visibility scale (the 1/16 and 1/8 edges
# are drawn but not labeled -- they would collide at this bar width).
_VIS_TICKS = [0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0]
_VIS_TICK_LABELS = ['¼', '½', '¾', '1', '1½', '2', '2½', '3', '4', '5', '6']
# (label, vis range, anchor color) -- the key band under the map.
_VIS_CATS = [('LIFR', '< 1 sm', '#C04AE8'), ('IFR', '1 – 3 sm', '#FF4D4D'),
             ('MVFR', '3 – 5 sm', '#35A7FF'),
             ('VFR', '> 5 sm — unshaded above 6', '#00D26A')]


# Self-consistency QC for a METAR visibility report (see ingest_vis_obs):
# below _VIS_QC_SM, a report needs either near-saturated air or one of these
# obscuration / precipitation groups behind it. The list is the WMO present-
# weather tokens that actually restrict visibility -- fog and mist through
# blowing dust, smoke, volcanic ash and every precipitation type (heavy snow
# and blowing dust both restrict visibility in air nowhere near saturated).
_VIS_QC_SM = 3.0          # only restricted reports are questioned at all
_VIS_QC_DEP_F = 6.0       # dewpoint depression that still counts as saturated
_VIS_OBSCURATIONS = ('FG', 'BR', 'HZ', 'FU', 'DU', 'SA', 'PY', 'VA', 'SS',
                     'DS', 'PO', 'RA', 'SN', 'DZ', 'SG', 'PL', 'GR', 'GS',
                     'IC', 'UP', 'SQ', 'TS')


def vis_flight_category(vis_sm):
    """FAA/AWC flight category from VISIBILITY alone (statute miles).

    'LIFR' < 1, 'IFR' 1–<3, 'MVFR' 3–≤5, 'VFR' > 5. Scalar in, string out;
    None for a missing/nonsense value. The true category is the worse of this
    and the ceiling category -- this is the visibility half, which is what the
    fill on the vis chart shows."""
    try:
        v = float(vis_sm)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v) or v < 0.0:
        return None
    if v < 1.0:
        return 'LIFR'
    if v < 3.0:
        return 'IFR'
    if v <= 5.0:
        return 'MVFR'
    return 'VFR'


def _fetch_vis_field(extent, catalog, var_names, label, buffer=8.0):
    """One feed's surface visibility over `extent` -> dict(lat, lon, vis_sm),
    or None. Shared by the RTMA / HRRR / RAP tiers: the three differ only in
    catalog and variable spelling. Metres on the wire (all three), converted
    here, clipped to the 10 sm display top. Honors --past through
    _apply_analysis_time exactly like every other analysis fetch."""
    logging.info(f"Fetching {label} surface visibility...")
    try:
        bbox = [extent[2] - buffer, extent[3] + buffer,
                extent[0] - buffer, extent[1] + buffer]
        ncss = _tds_subset(catalog)
        available = set(ncss.variables)
        var = next((v for v in var_names if v in available), None)
        if var is None:
            logging.info(f"{label}: feed carries no visibility field; tier skipped.")
            _drop_last_model()
            return None
        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(var)
        _apply_analysis_time(query)
        data = ncss.get_data(query)

        lat, lon = _latlon_arrays(data, (var,))
        vis_m = np.ma.filled(np.squeeze(data.variables[var][:]), np.nan)
        while np.ndim(vis_m) > 2:
            vis_m = vis_m[0]
        vis_m = np.asarray(vis_m, dtype='float64')
        # Coded-missing and the odd negative both mean 'no retrieval'.
        vis_m[~np.isfinite(vis_m) | (vis_m < 0.0) | (vis_m > 1e6)] = np.nan
        vis_sm = np.clip(vis_m * _VIS_SM_PER_M, 0.0, _VIS_MAX_SM)
        if np.ndim(lat) == 1:
            lon, lat = np.meshgrid(lon, lat)
        logging.info(f"✅ {label} visibility fetched ({vis_sm.shape}).")
        return {'lat': lat, 'lon': lon, 'vis_sm': vis_sm}
    except Exception as e:
        logging.error(f"{label} visibility fetch failed: {e}")
        _drop_last_model()
        return None


def fetch_rtma_vis(extent):
    """RTMA 2.5 km analyzed surface visibility — the authoritative tier."""
    return _fetch_vis_field(
        extent, 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RTMA/CONUS_2p5km/latest.xml',
        ['Visibility_Analysis_surface', 'Visibility_surface'], 'RTMA')


def fetch_hrrr_vis(extent):
    """HRRR 2.5 km surface visibility — fills where RTMA doesn't reach."""
    return _fetch_vis_field(
        extent, 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml',
        ['Visibility_surface'], 'HRRR')


def fetch_rap_vis(extent):
    """RAP 13 km surface visibility — the outer fringe tier."""
    return _fetch_vis_field(
        extent, 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml',
        ['Visibility_surface'], 'RAP')


def blend_vis_tiered(rtma_data, hrrr_data, rap_data, extent, res=None):
    """Priority-tiered visibility blend (RTMA > HRRR > RAP), the twin of
    blend_pwat_tiered with RTMA promoted to the top tier: it is a real
    obs-assimilated analysis of this very field, where HRRR/RAP only carry the
    model's diagnostic.

    BLENDED IN LOG SPACE. Visibility spans two and a half decades over the map
    and its useful resolution is multiplicative — the difference between 1/4
    and 1/2 sm matters as much as the one between 5 and 10 — so a linear
    average of a 1/4 sm tier against a 10 sm tier would erase the fog. The
    handoffs feather over ~1.65 deg beyond each source's native coverage, same
    as PWAT.

    `res` overrides the shared blend mesh spacing, for callers whose domain is
    smaller than anything blend_grid_res() was scaled for -- a single state's
    frame is a quarter the width of the narrowest --sector, and 0.05 deg there
    would draw fog banks as visible rectangles. Returns (grid_y, grid_x,
    vis_sm) or Nones."""
    from scipy.spatial import cKDTree
    logging.info("Blending Tiered Visibility (RTMA > HRRR > RAP)...")

    res = blend_grid_res() if res is None else float(res)
    grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, res)
    grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, res)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
    grid_points_flat = np.column_stack((grid_x.ravel(), grid_y.ravel()))
    # Floor the log at 1/32 sm — below that every value is 'zero visibility'
    # and the only thing a smaller floor buys is a longer tail to average over.
    vis_floor = 0.03125

    def grid_source(data_dict, step):
        """-> (gridded log10(vis), real_coverage_mask) or None."""
        if not data_dict or data_dict.get('vis_sm') is None:
            return None
        lon = np.ma.filled(data_dict['lon'][::step, ::step].astype(np.float64), np.nan).flatten()
        lat = np.ma.filled(data_dict['lat'][::step, ::step].astype(np.float64), np.nan).flatten()
        lon = np.where(lon > 180, lon - 360, lon)
        vs = np.ma.filled(data_dict['vis_sm'][::step, ::step], np.nan).flatten()
        valid = (np.isfinite(lon) & np.isfinite(lat) & np.isfinite(vs)
                 & (vs >= 0.0) & (vs <= _VIS_MAX_SM + 1e-6))
        if valid.sum() < 100:
            return None
        pts = np.column_stack((lon[valid], lat[valid]))
        vals = np.log10(np.maximum(vs[valid], vis_floor))
        tree = cKDTree(pts)
        spacing = _native_spacing(tree, pts, res)
        out = griddata(pts, vals, (grid_x, grid_y), method='linear')
        dists, idx = tree.query(grid_points_flat, workers=-1)
        # The convex hull bridges a Lambert footprint's concave edges — see
        # blend_pwat_tiered's grid_source.
        real = np.isfinite(out) & (dists.reshape(grid_x.shape) <= 2.0 * spacing)
        if not real.all():
            out = np.where(real, out, vals[idx.reshape(grid_x.shape)])
        return out, real

    def coverage_weight(real):
        """1.0 well inside a source's own reach, feathering to 0 AT its edge.

        The twin of blend_pwat_tiered's, for the same reason: distance to the
        nearest native POINT gives a cell just past the domain edge nearly full
        weight, and what it holds there is the nearest-neighbour fill below --
        fabricated, and piecewise constant, so its straight Voronoi edges draw
        each limited-area model's domain boundary onto the map. Feathering
        inward over real coverage keeps the handoff made of data.
        """
        if real.all():
            return np.ones_like(grid_x)
        inside = ndimage.distance_transform_edt(real) * res
        t = np.clip(inside / 1.5, 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    tiers = []
    for name, data, step in [('RTMA', rtma_data, 3), ('HRRR', hrrr_data, 3),
                             ('RAP', rap_data, 1)]:
        g = grid_source(data, step)
        if g is not None:
            tiers.append((name, g[0], coverage_weight(g[1])))
        else:
            logging.warning(f"Visibility blend: {name} unavailable, tier skipped.")
    if not tiers:
        logging.error("Visibility blend: no sources available.")
        return None, None, None

    blend = np.zeros_like(grid_x)
    total_w = np.zeros_like(grid_x)
    remaining = np.ones_like(grid_x)
    for name, field, w in tiers:
        w = w * remaining * np.isfinite(field)
        blend += w * np.nan_to_num(field)
        total_w += w
        remaining = np.clip(1.0 - total_w, 0.0, 1.0)
        logging.info(f"Visibility blend: {name} mean weight {w.mean():.2f}")

    with np.errstate(invalid='ignore'):
        blend = np.where(total_w > 0.05, blend / np.maximum(total_w, 1e-6), np.nan)
    mask_nan = np.isnan(blend)
    if np.any(mask_nan) and not np.all(mask_nan):
        fill_idx = ndimage.distance_transform_edt(
            mask_nan, return_distances=False, return_indices=True)
        blend[mask_nan] = blend[tuple(i[mask_nan] for i in fill_idx)]
    # Smooth in log space too, then come back to statute miles.
    blend = gaussian_filter(blend, sigma=1.0)
    return grid_y, grid_x, np.clip(10.0 ** blend, 0.0, _VIS_MAX_SM)


def ingest_vis_obs(grid_y, grid_x, g_vis, extent=None):
    """Fetch → QC → assimilate METAR visibility into `g_vis` IN PLACE (so call
    it before anything is contoured). The land twin of ingest_metar_obs for
    this one field, and the reason the chart can be trusted at 1/4 sm: an ASOS
    visibility sensor is the instrument the category is DEFINED by, while the
    model's diagnostic is an inference from hydrometeor and aerosol content.

    IN LOG SPACE, for the same reason the blend is: a station reporting 1/4 sm
    against a 6 sm background is a factor-24 innovation, and spreading that as
    '-5.75 sm' would drive every neighbor to zero.

    THE GROSS-ERROR GATE IS NOT A SPATIAL ONE, and that is the whole point.
    qc_buoy_obs drops any ob far from its neighbors' median residual, which is
    right for a smooth field and wrong for this one: visibility is PATCHY.
    Appalachian river-valley radiation fog is a sub-grid phenomenon, and a
    station legitimately reading 1/4 sm while the ridge station 20 km away
    reads 10 is the single most valuable ob on the chart. Run live against a
    spatial gate, this threw out a dozen genuine dense-fog reports on an
    August radiation-fog morning -- KSCX, KJAU, KGKT, KDNN and friends, every
    one of them a valley site, every one of them the thing the chart exists to
    show. A tighter buddy radius does not fix it; at any radius the buddies
    are on the ridge.

    So each ob is judged against ITSELF instead, the way a forecaster does it:
    visibility below 3 sm is physically possible only in saturated air or in
    an obscuration the station is also reporting. An ob restricted below 3 sm
    with a dewpoint depression above _VIS_QC_DEP_F and NO obscuration or
    precipitation in its weather group is not a fog report, it is a dirty
    lens, and only that is dropped. Nothing on the clear side is ever dropped:
    a station reporting 10 sm cannot corrupt an analysis, and above a fog bank
    it is simply right.

    The Cressman footprint is tighter than the temperature pass's for the same
    reason (sigma 25 km / cutoff 80 km): an isolated valley-fog report should
    sharpen its own neighborhood, not smear a quarter-mile across three
    counties.

    Returns the obs list for optional station plotting; [] when disabled
    (--no-metars) or anything fails, leaving the pure model blend."""
    if not _METAR_OBS:
        return []
    try:
        obs = fetch_metar_obs(extent if extent is not None else EXTENT)
        obs = [o for o in obs if o.get('vis_mi') is not None]
        if not obs:
            return []
        w_water = _water_weight(grid_y, grid_x)
        w_land = (np.clip(1.0 - w_water, 0.0, 1.0).astype(np.float32)
                  if w_water is not None else None)

        vis_floor = 0.03125
        log_bg = np.log10(np.maximum(g_vis, vis_floor))
        ys, xs = grid_y[:, 0], grid_x[0, :]
        res_deg = ys[1] - ys[0]
        # Both sides of the difference are capped at the METAR reporting top:
        # a station sending '10+' against a 15 sm model background agrees with
        # it, and must not read as a 1.5x innovation.
        ob_top = 10.0
        for o in obs:
            iy = int(np.clip(round((o['lat'] - ys[0]) / res_deg), 0, len(ys) - 1))
            ix = int(np.clip(round((o['lon'] - xs[0]) / (xs[1] - xs[0])), 0, len(xs) - 1))
            bg = float(log_bg[iy, ix])
            if not np.isfinite(bg):
                continue
            v = min(max(float(o['vis_mi']), vis_floor), ob_top)
            o['_v_res'] = np.log10(v) - min(bg, np.log10(ob_top))
            o['_land'] = True

        # Self-consistency check (see the docstring): a restricted report needs
        # either saturated air or a reported obscuration behind it. An ob
        # missing T/Td can't be judged and is kept -- absent data is not
        # evidence of a bad sensor.
        n_drop = 0
        for o in obs:
            if o.get('_v_res') is None or float(o['vis_mi']) >= _VIS_QC_SM:
                continue
            t, d = o.get('atmp_f'), o.get('dewp_f')
            if t is None or d is None:
                continue
            wx = (o.get('wx') or '').upper()
            if any(tok in wx for tok in _VIS_OBSCURATIONS):
                continue
            if t - d <= _VIS_QC_DEP_F:
                continue
            logging.info(f"METAR vis QC: dropped {o['id']} {o['vis_mi']:.2f} sm "
                         f"— {t - d:.0f}°F dewpoint depression and no "
                         f"obscuration reported.")
            o['_v_res'] = None
            n_drop += 1
        if n_drop:
            logging.info(f"METAR vis QC: {n_drop} of {len(obs)} reports failed "
                         f"the saturation/obscuration check.")

        used = apply_buoy_corrections(
            grid_y, grid_x, ((log_bg, '_v_res', 'visibility (log10 sm)'),),
            obs, sigma_km=25.0, cutoff_km=80.0,
            w_water=w_land, flag_key='_land')
        for label, (n, mx) in used.items():
            logging.info(f"METAR assimilation: {label} corrected with {n} obs, "
                         f"max adjustment {mx:.2f} decades.")
        # apply_buoy_corrections works on the array it is handed, so fold the
        # corrected log field back into the caller's grid.
        g_vis[:] = np.clip(10.0 ** log_bg, 0.0, _VIS_MAX_SM)
        return obs
    except Exception as e:
        logging.error(f"Visibility ob ingest failed; rendering the pure "
                      f"model blend: {e}")
        return []


# One flight-category plate, two quantities. Visibility and ceiling produce
# structurally identical charts -- a discrete category ladder with a
# transparent over-side, the same four-entry key band, the same glass
# colorbar -- differing only in their numbers and units, so the ladder is
# passed in rather than hard-coded and both products share one renderer.
_Ladder = collections.namedtuple(
    '_Ladder', 'bounds colors ticks ticklabels cats cb_label key_title what')


def render_ladder_chart(ladder, lon2d, lat2d, field, run_date, title, file_tag,
                        src_note=None, obs=None, overlay=None,
                        station_plots=None):
    """Shared flight-category renderer — visibility and ceiling, analysis and
    forecast, all four combinations route here.

    What is shared is the substance: the flight-category ladder, the fill on
    the caller's own mesh (`lon2d`/`lat2d` may be a blend grid or a model's
    native one), the category key band, the fractional-mile colorbar, the
    optional --metar-plots station models, the header and the save.

    OVERLAYS ARE THE CALLER'S, through the `overlay(ax)` callback, because the
    two sides draw them from different places: the analysis has MSLP and wind
    on the same blend grid as the fill, while the forecast side carries each
    layer on its own native model mesh and has its own isobar/H-L and arrow
    routines for them. A shared renderer that insisted on one mesh for all
    three would force one of them to regrid for no gain.

    `station_plots` defaults to the --metar-plots global, and the FORECAST
    caller passes False explicitly: those are CURRENT observations, and drawing
    them over a future valid time would state as observed fact something that
    has not happened yet. An explicit argument rather than trust in the global
    staying false, since main() sets it process-wide and never clears it.

    Uses the module-global EXTENT. Returns the saved path, or None."""
    import matplotlib.patches as mpatches
    import matplotlib.lines as mlines
    if field is None:
        logging.error(f"No {ladder.what} field; aborting {ladder.what} map.")
        return None
    try:
        cmap = mcolors.ListedColormap(ladder.colors)
        cmap.set_over((0, 0, 0, 0))     # past the ladder: unrestricted, unpainted
        cmap.set_bad((0, 0, 0, 0))
        norm = mcolors.BoundaryNorm(ladder.bounds, cmap.N)

        _fig_size, _map_rect = key_plate(EXTENT)
        fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
        ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
        ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

        draw_geo_cyan(ax)
        gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                          alpha=0.4, linestyle='--')
        gl.top_labels = False; gl.right_labels = False
        gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
        _tray = add_map_glass_tray(fig, ax)

        # pcolormesh, not contourf: the ladder is categorical and its lowest
        # bands are a sixteenth of a mile (or a hundred feet) wide —
        # contouring would round the fog edge off exactly where the chart is
        # read hardest.
        pm = ax.pcolormesh(lon2d, lat2d,
                           np.ma.masked_invalid(field),
                           cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                           zorder=1.6, shading='auto')

        if callable(overlay):
            try:
                overlay(ax)
            except Exception as e:
                logging.warning(f"{ladder.what.capitalize()} chart overlay "
                                f"failed ({e}); the fill is drawn without it.")

        reset_label_anchors()
        draw_interstates_from_shapefile(ax)
        draw_major_cities(ax)

        n_metars = 0
        want_plots = _METAR_PLOTS if station_plots is None else station_plots
        if want_plots:
            try:
                # `obs` is this chart's already-fetched list (filtered to the
                # stations that report the quantity), so the plots cost no
                # second fetch; draw_metar_obs fetches its own when None.
                n_metars = draw_metar_obs(ax, EXTENT, obs=obs)
            except Exception as e:
                logging.error(f"Failed to plot METAR station models on the "
                              f"{ladder.what} map: {e}")

        if src_note:
            ax.text(0.008, 0.012, src_note, transform=ax.transAxes, fontsize=8.5,
                    color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                    path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                    bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                              boxstyle='round,pad=0.35', alpha=0.85))

        draw_glass_map_header(fig, title, run_date.strftime('%d %B %Y %H:%MZ'),
                              x0=_map_rect[0], width=_map_rect[2], tray=_tray,
                              badge_text="FROSTBYTE", ax=ax)

        handles = [mpatches.Patch(facecolor=c, edgecolor='black',
                                  label=f"{name}  ({rng})")
                   for name, rng, c in ladder.cats]
        # draw_isobars is black-on-white suite-wide (see its docstring), so
        # the key swatch is too. Only drawn when an overlay actually ran.
        if callable(overlay):
            handles.append(mlines.Line2D(
                [], [], color='black', linewidth=2.4, label='MSLP (mb)',
                path_effects=[pe.Stroke(linewidth=4.5, foreground='white'),
                              pe.Normal()]))
        if n_metars:
            handles.append(
                mlines.Line2D([], [], linestyle='none', marker='o', markersize=6,
                              markerfacecolor='none', markeredgecolor='white',
                              markeredgewidth=1.2,
                              label='METAR Obs (category = vis + ceiling)'))
        draw_key_band(fig, ax, handles, ladder.key_title)

        # Custom bar: add_clean_colorbar forces extend='both', and this scale
        # wants a transparent over-side (unrestricted) and fractional ticks.
        try:
            ax.apply_aspect()
        except Exception:
            pass
        pos = ax.get_position()
        cax = fig.add_axes([pos.x0 + 0.004, 0.095, pos.width - 0.008, 0.025])
        cb = fig.colorbar(pm, cax=cax, orientation='horizontal', extend='neither')
        cb.set_label(ladder.cb_label, fontsize=13,
                     fontweight='bold', color=GLASS_ACCENT, labelpad=10,
                     path_effects=TEXT_OUTLINE)
        cb.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
        cb.set_ticks(ladder.ticks)
        cb.ax.set_xticklabels(ladder.ticklabels)
        cb.ax.tick_params(axis='x', length=0, colors='white')
        for tl in cb.ax.get_xticklabels():
            tl.set_fontsize(10); tl.set_fontweight('bold'); tl.set_color('white')
            tl.set_path_effects(TEXT_OUTLINE)
        glassify_colorbar(fig, cb)

        buf = io.BytesIO()
        plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
        plt.close(fig)
        buf.seek(0)
        out_path = os.path.join(OUTPUT_DIR, sector_filename(
            f"{file_tag}_{run_date.strftime('%Y%m%d_%H%MZ')}.png"))
        save_map_buf(buf, out_path)
        return out_path
    except Exception as e:
        fb_softfail.note("ladder map", e)
        logging.error(f"{ladder.what.capitalize()} map generation error: {e}",
                      exc_info=True)
        return None


def render_vis_chart(*args, **kw):
    """The visibility chart: render_ladder_chart on the visibility ladder.
    Kept as its own name because three callers (the CONUS analysis, the
    forecast product, and the state maps' palette import) reach for it."""
    return render_ladder_chart(VIS_LADDER, *args, **kw)


def render_ceil_chart(*args, **kw):
    """The ceiling chart: the same renderer on the ceiling ladder."""
    return render_ladder_chart(CEIL_LADDER, *args, **kw)


def generate_vis_map():
    """CONUS surface visibility / fog analysis. RTMA > HRRR > RAP visibility
    blended in log space, nudged onto the METAR visibility network, drawn on
    the flight-category ladder over MSLP isobars and 10 m barbs from the same
    surface blend the other analysis charts use. Honors --sector / --past."""
    logging.info("Starting Surface Visibility / Fog Generator...")
    run_date = analysis_stamp()

    rtma_vis = fetch_rtma_vis(EXTENT)
    hrrr_vis = fetch_hrrr_vis(EXTENT)
    rap_vis = fetch_rap_vis(EXTENT)
    grid_y, grid_x, g_vis = blend_vis_tiered(rtma_vis, hrrr_vis, rap_vis, EXTENT)
    tier_names = [n for n, d in (('RTMA', rtma_vis), ('HRRR', hrrr_vis),
                                 ('RAP', rap_vis)) if d is not None]
    del rtma_vis, hrrr_vis, rap_vis
    if g_vis is None:
        logging.error("Visibility map aborted: no source produced a field.")
        return None, run_date

    # Wind and MSLP ride the standard surface blend, so the barbs and isobars
    # on this chart are the same ones the surface analysis draws.
    g_u = g_v = g_p = None
    try:
        rap_data = fetch_rap_full(EXTENT)
        hrrr_data = fetch_hrrr_sfc(EXTENT)
        rtma_data = fetch_rtma_sfc(EXTENT)
        b_y, b_x, b_t, b_dp, b_u, b_v, b_p = blend_surface_models(
            rap_data, hrrr_data, rtma_data, EXTENT)
        del rap_data, hrrr_data, rtma_data
        # The surface blend and the visibility blend are built on the SAME
        # mesh (blend_grid_res over the same padded extent), so the fields
        # align cell for cell; guard anyway rather than trust it.
        if b_u is not None and np.shape(b_u) == np.shape(g_vis):
            g_u, g_v, g_p = b_u, b_v, b_p
        else:
            logging.info("Surface blend mesh differs from the visibility mesh; "
                         "the chart renders without barbs and isobars.")
    except Exception as e:
        logging.warning(f"Surface wind/MSLP unavailable for the visibility "
                        f"chart ({e}); fill only.")

    obs = ingest_vis_obs(grid_y, grid_x, g_vis, extent=EXTENT)

    def _overlay(ax):
        """MSLP isobars and 10 m barbs, both on the same blend grid as the
        fill. Fog lives or dies on the low-level wind, and the pressure
        pattern is what tells radiation fog from advection fog."""
        if g_p is not None:
            draw_isobars(ax, grid_x, grid_y, g_p, np.arange(920, 1064, 4),
                         fmt='%d mb')
            mark_pressure_centers(ax, grid_x, grid_y, g_p)
        if g_u is not None and g_v is not None:
            skip = sector_barb_skip(24)
            ys = grid_y[::skip, ::skip]
            barb_style(ax.barbs(grid_x[::skip, ::skip], ys,
                                g_u[::skip, ::skip], g_v[::skip, ::skip],
                                transform=ccrs.PlateCarree(), length=BARB_LEN,
                                color='black', linewidth=BARB_LW, zorder=4,
                                flip_barb=(ys < 0)), 'black')

    src = ' > '.join(tier_names) if tier_names else 'model'
    out = render_vis_chart(
        grid_x, grid_y, g_vis, run_date,
        'CONUS Surface Visibility & Flight Category', 'vis',
        src_note=f"{src} surface visibility"
                 + (f" · {len(obs)} METAR vis obs assimilated" if obs else ""),
        obs=obs,
        overlay=_overlay if (g_p is not None or g_u is not None) else None)
    return out, run_date


def run_vis():
    generate_vis_map()


# ====================================================================
# --- CEILING / FLIGHT CATEGORY --------------------------------------
# ====================================================================
# The other half of the flight category. The visibility chart above analyzes
# how far you can see along the ground; this one analyzes how low the deck is,
# and together they are what the FAA category is actually the worse of.
#
# THREE THINGS MAKE THIS CHART DIFFERENT FROM THE VISIBILITY ONE, and all
# three are the kind of thing that silently draws a wrong map:
#
#   1. THE GRIDDED FIELD IS MSL, THE CATEGORY IS AGL. `Geopotential_height_
#      cloud_ceiling` is exactly what its name says -- geopotential height
#      above MEAN SEA LEVEL -- while a ceiling is by definition height above
#      GROUND. The surface geopotential height is subtracted here. Validated
#      against 68 in-frame METAR ceilings on 2026-08-18: as MSL-minus-terrain
#      the median error is 183 m, taken raw it is 454 m.
#
#   2. NO CEILING IS NOT MISSING DATA. Where the model has no deck the field
#      is NaN -- 96 % of a clear domain -- and that NaN means 'unlimited', not
#      'unknown'. Interpolating across it would invent ceilings over clear
#      air, so NaN is mapped to the unlimited sentinel BEFORE any gridding.
#
#   3. RTMA'S CEILING IS ON NOMADS, NOT ON THE RELAY. The UCAR NOAAPort feed
#      that serves this module's other analysis fields carries RTMA's analyzed
#      VISIBILITY but not its analyzed CEILING, which is easy to read as 'RTMA
#      has no ceiling' -- it does, as CEIL:cloud ceiling:anl in its own
#      2dvaranl file, and unlike the model fields above it is ALREADY AGL and
#      needs no reduction. It is worth the extra grib-filter round trip: against
#      in-frame METARs on 2026-08-18 it scored a 136 m median error where the
#      HRRR diagnostic scored 183 m. So this chart leads with a real
#      observation analysis, exactly like its visibility twin, and falls back
#      to the model tiers only where RTMA does not reach.
_CEIL_M_PER_FT = 0.3048
# Hundreds of feet AGL throughout -- the unit a ceiling is reported, cleared
# and read in, and the one the METAR station model already prints.
_CEIL_MAX_HFT = 250.0        # 25,000 ft: the unlimited sentinel and sanity cap

# FAA thresholds: LIFR < 500 ft, IFR 500-<1000, MVFR 1000-3000, VFR > 3000.
# The ladder stops at 40 (4,000 ft) for the same reason the visibility one
# stops at 6 sm -- above it the sky is not the problem, and leaving it
# unpainted is what lets the map read underneath.
_CEIL_BOUNDS = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0,
                15.0, 20.0, 25.0, 30.0, 40.0]
# 13 bands: 5 LIFR (< 5), 3 IFR (5-10), 4 MVFR (10-30), 1 VFR (30-40). Same
# family anchors as the visibility ladder, so the two charts read as one pair
# and both agree with the METAR station models' category colors.
_CEIL_COLORS = ['#6B0F9C', '#8A1FB8', '#A730D4', '#C04AE8', '#D65CFF',
                '#8C1111', '#C22222', '#FF4D4D',
                '#0D5FA8', '#1E7FD0', '#35A7FF', '#7BC8FF',
                '#00D26A88']
_CEIL_TICKS = [1.0, 2.0, 3.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0]
_CEIL_TICK_LABELS = ['100', '200', '300', '500', '1000', '1500', '2000',
                     '2500', '3000', '4000']
_CEIL_CATS = [('LIFR', '< 500 ft', '#C04AE8'), ('IFR', '500 – 1000 ft', '#FF4D4D'),
              ('MVFR', '1000 – 3000 ft', '#35A7FF'),
              ('VFR', '> 3000 ft — unshaded above 4000', '#00D26A')]

VIS_LADDER = _Ladder(_VIS_BOUNDS, _VIS_COLORS, _VIS_TICKS, _VIS_TICK_LABELS,
                     _VIS_CATS, 'Surface Visibility (statute miles)',
                     'Flight Category by Visibility', 'visibility')
CEIL_LADDER = _Ladder(_CEIL_BOUNDS, _CEIL_COLORS, _CEIL_TICKS, _CEIL_TICK_LABELS,
                      _CEIL_CATS, 'Cloud Ceiling (feet AGL)',
                      'Flight Category by Ceiling', 'ceiling')


def ceil_flight_category(ceil_hft):
    """FAA/AWC flight category from CEILING alone, in hundreds of feet AGL.

    'LIFR' < 500 ft, 'IFR' 500–<1000, 'MVFR' 1000–3000, 'VFR' > 3000. None for
    a missing value — but note that None on an OB means 'no ceiling reported',
    which is VFR, not unknown; that distinction is the caller's to make, and
    ingest_ceil_obs makes it explicitly. The true category is the worse of this
    and the visibility category (see vis_flight_category)."""
    try:
        v = float(ceil_hft)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v) or v < 0.0:
        return None
    if v < 5.0:
        return 'LIFR'
    if v < 10.0:
        return 'IFR'
    if v <= 30.0:
        return 'MVFR'
    return 'VFR'


def _fetch_ceil_field(extent, catalog, label, buffer=8.0):
    """One feed's cloud ceiling over `extent` -> dict(lat, lon, ceil_hft), or
    None. Hundreds of feet AGL, converted here from the feed's MSL geopotential
    metres by subtracting the surface geopotential height (see the section
    note — this is the step that makes the field mean what its category
    claims). Cells with no deck come back as the unlimited sentinel rather than
    NaN, so downstream gridding cannot invent a ceiling over clear air.

    THE TWO FEEDS SPELL 'CLEAR' DIFFERENTLY, and both land in the same place.
    HRRR leaves a deckless cell NaN (96 % of a clear domain). GFS never does —
    it reports the highest cloud instead, so its field is finite everywhere and
    runs to ~20,000 m MSL, about 65,000 ft AGL. Either way the value ends up
    past the top of the ladder and is left unpainted, which is what 'no
    ceiling' should look like; the sentinel just makes HRRR's version explicit
    rather than letting an interpolator treat it as unknown."""
    logging.info(f"Fetching {label} cloud ceiling...")
    try:
        bbox = [extent[2] - buffer, extent[3] + buffer,
                extent[0] - buffer, extent[1] + buffer]
        ncss = _tds_subset(catalog)
        available = set(ncss.variables)
        c_var = next((v for v in ('Geopotential_height_cloud_ceiling',
                                  'Ceiling_cloud_ceiling') if v in available), None)
        g_var = next((v for v in ('Geopotential_height_surface',
                                  'HGT_surface') if v in available), None)
        if c_var is None:
            logging.info(f"{label}: feed carries no ceiling field; tier skipped.")
            _drop_last_model()
            return None
        if g_var is None:
            logging.warning(f"{label}: no surface geopotential height, so an MSL "
                            f"ceiling cannot be reduced to AGL; tier skipped "
                            f"rather than drawn wrong.")
            _drop_last_model()
            return None
        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(c_var, g_var)
        _apply_analysis_time(query)
        data = ncss.get_data(query)

        def get(name):
            v = np.ma.filled(np.squeeze(data.variables[name][:]), np.nan)
            while np.ndim(v) > 2:
                v = v[0]
            return np.asarray(v, dtype='float64')

        ceil_msl_m, terrain_m = get(c_var), get(g_var)
        lat, lon = _latlon_arrays(data, (c_var, g_var))
        if np.ndim(lat) == 1:
            lon, lat = np.meshgrid(lon, lat)
        if extent[0] < 0:
            lon = np.where(lon > 180.0, lon - 360.0, lon)

        no_deck = ~np.isfinite(ceil_msl_m) | (np.abs(ceil_msl_m) > 1e10)
        agl_m = ceil_msl_m - terrain_m
        # A deck the reduction puts below ground is a terrain/field mismatch at
        # the cell, not a basement ceiling: floor it at the surface.
        ceil_hft = np.clip(agl_m / _CEIL_M_PER_FT / 100.0, 0.0, _CEIL_MAX_HFT)
        ceil_hft[no_deck] = _CEIL_MAX_HFT          # unlimited, NOT unknown
        n_deck = int(np.sum(~no_deck))
        logging.info(f"✅ {label} ceiling fetched ({ceil_hft.shape}; "
                     f"{n_deck} of {ceil_hft.size} cells carry a deck).")
        return {'lat': lat, 'lon': lon, 'ceil_hft': ceil_hft}
    except Exception as e:
        logging.error(f"{label} ceiling fetch failed: {e}")
        _drop_last_model()
        return None


_RTMA_FILTER_CGI = 'https://nomads.ncep.noaa.gov/cgi-bin/filter_rtma2p5.pl'
_RTMA_PUB = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtma/prod/rtma2p5.{ymd}/'
_RTMA_FILE = 'rtma2p5.t{hh}z.2dvaranl_ndfd.grb2_wexp'
# RTMA codes an unrestricted ceiling as a flat 16 km, the same cap its
# visibility analysis saturates at. Anything at or above this is 'no ceiling'.
_RTMA_CEIL_UNLIMITED_M = 15999.0


def _resolve_rtma_run():
    """RTMA cycle serving the analysis hour: ANALYSIS_DT's own cycle under
    --past (RTMA runs hourly, so the archive hour IS a cycle), else the newest
    posted one. Mirrors _resolve_hrrr_smoke_run."""
    def posted(run):
        url = (_RTMA_PUB.format(ymd=run.strftime('%Y%m%d'))
               + _RTMA_FILE.format(hh=run.strftime('%H')) + '.idx')
        try:
            return requests.head(url, timeout=20,
                                 allow_redirects=True).status_code == 200
        except Exception:
            return False

    if ANALYSIS_DT is not None:
        run = ANALYSIS_DT.replace(minute=0, second=0, microsecond=0)
        if not posted(run):
            raise RuntimeError(f"RTMA {run:%Y-%m-%d %HZ} is no longer on NOMADS "
                               f"(~2-day retention); the ceiling analysis falls "
                               f"back to the model tiers for this hour.")
        return run
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for back in range(0, 5):
        run = now - timedelta(hours=back)
        if posted(run):
            return run
    raise RuntimeError("No recent RTMA cycle reachable on NOMADS.")


def fetch_rtma_ceil(extent):
    """RTMA 2.5 km ANALYZED cloud ceiling — the authoritative tier.

    Off the NOMADS grib filter rather than the UCAR relay, which does not carry
    this field (see the section note). Two things make it the tier to lead
    with: it is an observation analysis rather than a model diagnostic, and its
    CEIL parameter is ALREADY height above ground, so it skips the MSL
    reduction that every model tier here has to survive.

    Returns dict(lat, lon, ceil_hft) or None — never raises, so a NOMADS
    hiccup drops the chart to HRRR rather than losing it."""
    import tempfile
    logging.info("Fetching RTMA analyzed cloud ceiling (NOMADS)..."
                 + (f" ({ANALYSIS_DT:%d %b %HZ} archive)" if ANALYSIS_DT else ""))
    path = None
    try:
        run = _resolve_rtma_run()
        params = {'file': _RTMA_FILE.format(hh=run.strftime('%H')),
                  'dir': f'/rtma2p5.{run:%Y%m%d}',
                  'var_CEIL': 'on', 'lev_cloud_ceiling': 'on', 'subregion': '',
                  'leftlon': extent[0] - 1.0, 'rightlon': extent[1] + 1.0,
                  'toplat': extent[3] + 1.0, 'bottomlat': extent[2] - 1.0}
        r = requests.get(_RTMA_FILTER_CGI, params=params, timeout=180)
        r.raise_for_status()
        if not r.content.startswith(b'GRIB'):
            raise RuntimeError("NOMADS filter returned non-GRIB reply: "
                               + r.content[:160].decode('utf-8', 'replace'))
        tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
        tf.write(r.content)
        tf.close()
        path = tf.name
        msgs = _read_grib_msgs_small(path)
        got = next((msgs[k] for k in ('ceil', 'CEIL', 'unknown') if k in msgs),
                   None)
        if got is None and len(msgs) == 1:
            got = next(iter(msgs.values()))     # the request asked for one field
        if got is None:
            logging.error("RTMA reply carried no ceiling message.")
            return None
        ceil_m, la, lo = _grib_box_small(*got, list(extent))
        # Already AGL — no terrain to subtract. Unlimited is a flat cap, and
        # is mapped to the sentinel so it lands past the ladder unpainted.
        unlimited = ~np.isfinite(ceil_m) | (ceil_m >= _RTMA_CEIL_UNLIMITED_M)
        ceil_hft = np.clip(ceil_m / _CEIL_M_PER_FT / 100.0, 0.0, _CEIL_MAX_HFT)
        ceil_hft[unlimited] = _CEIL_MAX_HFT
        n_deck = int(np.sum(~unlimited))
        logging.info(f"✅ RTMA ceiling fetched (cycle {run:%Y-%m-%d %HZ}, "
                     f"{ceil_hft.shape}; {n_deck} of {ceil_hft.size} cells "
                     f"carry a deck).")
        fb_banner.note_source(f"RTMA CEIL {run:%H}Z")
        return {'lat': la, 'lon': lo, 'ceil_hft': ceil_hft}
    except Exception as e:
        logging.warning(f"RTMA ceiling unavailable ({e}); the chart falls back "
                        f"to the model tiers.")
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def fetch_hrrr_ceil(extent):
    """HRRR 2.5 km cloud ceiling — the model tier behind RTMA's analysis."""
    return _fetch_ceil_field(
        extent, 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml',
        'HRRR')


def fetch_gfs_ceil(extent):
    """GFS 0.25° cloud ceiling — the fringe tier past the HRRR domain."""
    return _fetch_ceil_field(
        extent, 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml',
        'GFS')


def blend_ceil_tiered(rtma_data, hrrr_data, gfs_data, extent, res=None):
    """Priority-tiered ceiling blend (RTMA > HRRR > GFS), the twin of
    blend_vis_tiered. Log space for the same reason: the difference between a
    200 ft and a 400 ft deck matters as much as the one between 2,000 and
    4,000, and a linear average of a low deck against clear air erases it.

    RTMA leads for the same reason it leads on the visibility chart — it is an
    analysis of the field rather than a forecast of it. NAM is absent because
    it genuinely publishes no ceiling anywhere, relay or NOMADS; the NAM 3 km
    nest does, but it is a forecast model and belongs on the forecast card.
    Returns (grid_y, grid_x, ceil_hft) or Nones."""
    from scipy.spatial import cKDTree
    logging.info("Blending Tiered Ceiling (RTMA > HRRR > GFS)...")

    res = blend_grid_res() if res is None else float(res)
    grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, res)
    grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, res)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
    grid_points_flat = np.column_stack((grid_x.ravel(), grid_y.ravel()))
    floor_hft = 0.1                     # 10 ft — below this it is all 'on the deck'

    def grid_source(data_dict, step):
        if not data_dict or data_dict.get('ceil_hft') is None:
            return None
        lon = np.ma.filled(data_dict['lon'][::step, ::step].astype(np.float64), np.nan).flatten()
        lat = np.ma.filled(data_dict['lat'][::step, ::step].astype(np.float64), np.nan).flatten()
        lon = np.where(lon > 180, lon - 360, lon)
        cv = np.ma.filled(data_dict['ceil_hft'][::step, ::step], np.nan).flatten()
        valid = (np.isfinite(lon) & np.isfinite(lat) & np.isfinite(cv)
                 & (cv >= 0.0) & (cv <= _CEIL_MAX_HFT + 1e-6))
        if valid.sum() < 100:
            return None
        pts = np.column_stack((lon[valid], lat[valid]))
        vals = np.log10(np.maximum(cv[valid], floor_hft))
        tree = cKDTree(pts)
        spacing = _native_spacing(tree, pts, res)
        out = griddata(pts, vals, (grid_x, grid_y), method='linear')
        dists, idx = tree.query(grid_points_flat, workers=-1)
        # The convex hull bridges a Lambert footprint's concave edges — see
        # blend_pwat_tiered's grid_source.
        real = np.isfinite(out) & (dists.reshape(grid_x.shape) <= 2.0 * spacing)
        if not real.all():
            out = np.where(real, out, vals[idx.reshape(grid_x.shape)])
        return out, real

    def coverage_weight(real):
        """Feathered inward over real coverage — see blend_pwat_tiered."""
        if real.all():
            return np.ones_like(grid_x)
        inside = ndimage.distance_transform_edt(real) * res
        t = np.clip(inside / 1.5, 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    tiers = []
    for name, data, step in [('RTMA', rtma_data, 3), ('HRRR', hrrr_data, 3),
                             ('GFS', gfs_data, 1)]:
        g = grid_source(data, step)
        if g is not None:
            tiers.append((name, g[0], coverage_weight(g[1])))
        else:
            logging.warning(f"Ceiling blend: {name} unavailable, tier skipped.")
    if not tiers:
        logging.error("Ceiling blend: no sources available.")
        return None, None, None

    blend = np.zeros_like(grid_x)
    total_w = np.zeros_like(grid_x)
    remaining = np.ones_like(grid_x)
    for name, field, w in tiers:
        w = w * remaining * np.isfinite(field)
        blend += w * np.nan_to_num(field)
        total_w += w
        remaining = np.clip(1.0 - total_w, 0.0, 1.0)
        logging.info(f"Ceiling blend: {name} mean weight {w.mean():.2f}")

    with np.errstate(invalid='ignore'):
        blend = np.where(total_w > 0.05, blend / np.maximum(total_w, 1e-6), np.nan)
    mask_nan = np.isnan(blend)
    if np.any(mask_nan) and not np.all(mask_nan):
        fill_idx = ndimage.distance_transform_edt(
            mask_nan, return_distances=False, return_indices=True)
        blend[mask_nan] = blend[tuple(i[mask_nan] for i in fill_idx)]
    blend = gaussian_filter(blend, sigma=1.0)
    return grid_y, grid_x, np.clip(10.0 ** blend, 0.0, _CEIL_MAX_HFT)


def ingest_ceil_obs(grid_y, grid_x, g_ceil, extent=None):
    """Fetch → assimilate METAR ceilings into `g_ceil` IN PLACE. The ceiling
    twin of ingest_vis_obs. Both charts now start from an RTMA analysis, so
    this is a refinement rather than a rescue — but it still matters most
    wherever RTMA does not reach and a model tier is carrying the pixel: the
    HRRR diagnostic's median error against in-frame METARs was 183 m,
    comfortably enough to cross the 500 ft LIFR/IFR line.

    A STATION REPORTING NO CEILING IS REPORTING AN UNLIMITED ONE, not a
    missing one, and both are `ceil_hft is None` on the parsed ob. Dropping
    those would assimilate only the cloudy half of the network and leave the
    model's spurious decks standing over stations that are looking at clear
    sky — so a clear report is folded in AT the unlimited sentinel instead.
    Whether a sky-cover group was decoded at all is what separates the two.

    NO PHYSICAL-CONSISTENCY GATE, unlike the visibility pass. A restricted
    visibility can be checked against the air it is reported in (fog needs
    saturation); a low deck cannot. Stratus over a dry surface layer is
    ordinary, not suspect — there is no surface measurement that contradicts a
    ceilometer, so inventing a gate here would only throw away good obs. The
    parsed value is already bounded, which is the whole of the QC this can
    honestly do."""
    if not _METAR_OBS:
        return []
    try:
        obs = fetch_metar_obs(extent if extent is not None else EXTENT)
        usable = []
        for o in obs:
            if o.get('ceil_hft') is not None:
                o['_c_val'] = min(float(o['ceil_hft']), _CEIL_MAX_HFT)
                usable.append(o)
            elif o.get('sky') is not None:
                # Sky cover decoded, no broken-or-worse layer: unlimited.
                o['_c_val'] = _CEIL_MAX_HFT
                usable.append(o)
        if not usable:
            return []
        w_water = _water_weight(grid_y, grid_x)
        w_land = (np.clip(1.0 - w_water, 0.0, 1.0).astype(np.float32)
                  if w_water is not None else None)
        if w_land is None:
            logging.info("Ceiling assimilation: land mask unavailable; the "
                         "correction is applied unscaled.")

        floor_hft = 0.1
        log_bg = np.log10(np.maximum(g_ceil, floor_hft))
        ys, xs = grid_y[:, 0], grid_x[0, :]
        res_deg = ys[1] - ys[0]
        top = np.log10(_CEIL_MAX_HFT)
        for o in usable:
            iy = int(np.clip(round((o['lat'] - ys[0]) / res_deg), 0, len(ys) - 1))
            ix = int(np.clip(round((o['lon'] - xs[0]) / (xs[1] - xs[0])), 0, len(xs) - 1))
            bg = float(log_bg[iy, ix])
            if not np.isfinite(bg):
                continue
            o['_c_res'] = np.log10(max(o['_c_val'], floor_hft)) - min(bg, top)
            o['_land'] = True

        used = apply_buoy_corrections(
            grid_y, grid_x, ((log_bg, '_c_res', 'ceiling (log10 hft)'),),
            usable, sigma_km=25.0, cutoff_km=80.0,
            w_water=w_land, flag_key='_land')
        for label, (n, mx) in used.items():
            logging.info(f"METAR assimilation: {label} corrected with {n} obs, "
                         f"max adjustment {mx:.2f} decades.")
        g_ceil[:] = np.clip(10.0 ** log_bg, 0.0, _CEIL_MAX_HFT)
        n_deck = sum(1 for o in usable if o['_c_val'] < _CEIL_MAX_HFT)
        logging.info(f"METAR ceilings: {n_deck} station(s) reporting a deck, "
                     f"{len(usable) - n_deck} reporting unlimited.")
        return usable
    except Exception as e:
        logging.error(f"Ceiling ob ingest failed; rendering the pure model "
                      f"blend: {e}")
        return []


def generate_ceil_map():
    """CONUS cloud ceiling / flight category analysis. RTMA's analyzed ceiling
    on top (already AGL), HRRR and GFS reduced from MSL behind it, blended in
    log space and corrected onto the METAR ceilometer network, drawn on the
    flight-category ladder over MSLP isobars and 10 m barbs. Honors
    --sector / --past."""
    logging.info("Starting Cloud Ceiling / Flight Category Generator...")
    run_date = analysis_stamp()

    rtma_ceil = fetch_rtma_ceil(EXTENT)
    hrrr_ceil = fetch_hrrr_ceil(EXTENT)
    gfs_ceil = fetch_gfs_ceil(EXTENT)
    grid_y, grid_x, g_ceil = blend_ceil_tiered(rtma_ceil, hrrr_ceil, gfs_ceil,
                                               EXTENT)
    tier_names = [n for n, d in (('RTMA', rtma_ceil), ('HRRR', hrrr_ceil),
                                 ('GFS', gfs_ceil)) if d is not None]
    analyzed = rtma_ceil is not None
    del rtma_ceil, hrrr_ceil, gfs_ceil
    if g_ceil is None:
        logging.error("Ceiling map aborted: no source produced a field.")
        return None, run_date

    g_u = g_v = g_p = None
    try:
        rap_data = fetch_rap_full(EXTENT)
        hrrr_data = fetch_hrrr_sfc(EXTENT)
        rtma_data = fetch_rtma_sfc(EXTENT)
        b_y, b_x, b_t, b_dp, b_u, b_v, b_p = blend_surface_models(
            rap_data, hrrr_data, rtma_data, EXTENT)
        del rap_data, hrrr_data, rtma_data
        if b_u is not None and np.shape(b_u) == np.shape(g_ceil):
            g_u, g_v, g_p = b_u, b_v, b_p
        else:
            logging.info("Surface blend mesh differs from the ceiling mesh; "
                         "the chart renders without barbs and isobars.")
    except Exception as e:
        logging.warning(f"Surface wind/MSLP unavailable for the ceiling "
                        f"chart ({e}); fill only.")

    obs = ingest_ceil_obs(grid_y, grid_x, g_ceil, extent=EXTENT)

    def _overlay(ax):
        """MSLP isobars and 10 m barbs on the same blend grid as the fill —
        the pressure pattern is what separates a stratus deck advecting in
        from one burning off in place."""
        if g_p is not None:
            draw_isobars(ax, grid_x, grid_y, g_p, np.arange(920, 1064, 4),
                         fmt='%d mb')
            mark_pressure_centers(ax, grid_x, grid_y, g_p)
        if g_u is not None and g_v is not None:
            skip = sector_barb_skip(24)
            ys = grid_y[::skip, ::skip]
            barb_style(ax.barbs(grid_x[::skip, ::skip], ys,
                                g_u[::skip, ::skip], g_v[::skip, ::skip],
                                transform=ccrs.PlateCarree(), length=BARB_LEN,
                                color='black', linewidth=BARB_LW, zorder=4,
                                flip_barb=(ys < 0)), 'black')

    src = ' > '.join(tier_names) if tier_names else 'model'
    # RTMA's CEIL is already AGL; the model tiers are reduced from MSL. Say
    # which of those actually drew rather than claiming one blanket provenance.
    prov = ('RTMA analysis, AGL' if analyzed
            else 'model diagnostic, MSL reduced to AGL')
    out = render_ceil_chart(
        grid_x, grid_y, g_ceil, run_date,
        'CONUS Cloud Ceiling & Flight Category', 'ceil',
        src_note=f"{src} ceiling · {prov}"
                 + (f" · {len(obs)} METAR ceilings assimilated" if obs else ""),
        obs=obs,
        overlay=_overlay if (g_p is not None or g_u is not None) else None)
    return out, run_date


def run_ceil():
    generate_ceil_map()


def get_pwat_cmap():
    """WPC-style PW ramp: earth browns (dry) -> greens -> blues -> purples (juicy)."""
    anchors = [
        (0.00, '#5a4327'), (0.10, '#8a6b3d'), (0.20, '#c2a878'), (0.27, '#ded7a3'),
        (0.33, '#b8d98a'), (0.40, '#7cc46a'), (0.47, '#3ba55f'), (0.53, '#1f9e8e'),
        (0.60, '#2f7fbf'), (0.67, '#2b55b8'), (0.73, '#5a3fbf'), (0.80, '#8e3fbf'),
        (0.87, '#c13fae'), (1.00, '#f06ad1'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_pwat', anchors, N=256)

def generate_pwat_map():
    import matplotlib.lines as mlines
    logging.info("Starting Tiered PWAT Analysis Generator...")
    run_date = analysis_stamp()

    hrrr_data = fetch_hrrr_sfc(EXTENT)
    rap_data = fetch_rap_full(EXTENT)
    gfs_data = fetch_gfs_pwat(EXTENT)
    goes_obs = fetch_goes_tpw(EXTENT)

    grid_y, grid_x, pwat_mm = blend_pwat_tiered(hrrr_data, rap_data, gfs_data, EXTENT)
    if pwat_mm is None:
        logging.error("PWAT map aborted: blend produced no field.")
        return None, run_date
    pwat_mm, goes_scan = apply_goes_tpw_correction(grid_x, grid_y, pwat_mm, goes_obs)
    pwat_in = pwat_mm / 25.4

    fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

    draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR, alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

    _tray = add_map_glass_tray(fig, ax)

    pw_cmap = get_pwat_cmap()
    pw_levels = np.arange(0.0, 3.01, 0.05)
    cf_pw = ax.contourf(grid_x, grid_y, pwat_in, levels=pw_levels, cmap=pw_cmap,
                        norm=mcolors.Normalize(vmin=0.0, vmax=3.0),
                        transform=ccrs.PlateCarree(), extend='max', alpha=0.85, zorder=1.5)

    c_lines = ax.contour(grid_x, grid_y, pwat_in, levels=np.arange(0.25, 3.01, 0.25),
                         colors='white', linewidths=0.8, alpha=0.9,
                         transform=ccrs.PlateCarree(), zorder=2.2)
    c_lines.set(path_effects=[pe.Stroke(linewidth=1.8, foreground='black'), pe.Normal()])
    labels = ax.clabel(c_lines, inline=True, fontsize=CONTOUR_LABEL_FS, fmt='%.2f"')
    for lb in labels:
        lb.set_color('white')
        lb.set_fontweight(CONTOUR_LABEL_WEIGHT)
        lb.set_path_effects([pe.Stroke(linewidth=CONTOUR_LABEL_STROKE,
                                       foreground='black'), pe.Normal()])

    draw_major_cities(ax)

    # --- SOURCE / TRUTH-LAYER ANNOTATION ---
    tier_names = []
    if hrrr_data and hrrr_data.get('pwat') is not None: tier_names.append('HRRR')
    if rap_data and rap_data.get('pwat') is not None: tier_names.append('RAP')
    if gfs_data and gfs_data.get('pwat') is not None: tier_names.append('GFS (fringe)')
    src_line = 'Blend: ' + ' ▸ '.join(tier_names) if tier_names else 'Blend: unavailable'
    # The banner chip has to agree with that line: a tier whose FETCH worked but
    # carried no PWAT variable never touched this field, so take it back off the
    # source list (the GOES correction stays on it only when goes_scan landed).
    for _m, _in_blend in (('HRRR', 'HRRR' in tier_names),
                          ('RAP', 'RAP' in tier_names),
                          ('GFS', any(t.startswith('GFS') for t in tier_names))):
        if not _in_blend:
            fb_banner.drop_source(_m)
    if goes_scan is None:
        fb_banner.drop_source('GOES-19 L2 TPW')
    if goes_scan is not None:
        src_line += f'  |  GOES-19 L2 TPW corrected ({goes_scan:%H:%M}Z clear-sky)'
    else:
        src_line += '  |  GOES-19 TPW correction unavailable'
    ax.text(0.008, 0.012, src_line, transform=ax.transAxes, fontsize=8.5,
            color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
            path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
            bbox=dict(facecolor=LAND_COLOR, edgecolor='black', boxstyle='round,pad=0.35', alpha=0.85))

    draw_glass_map_header(fig, "CONUS Precipitable Water Analysis",
                          run_date.strftime('%d %B %Y %H:%MZ'), x0=0.08, width=0.86,
                          tray=_tray, badge_text="FROSTBYTE", ax=ax)

    add_clean_colorbar(fig, ax, cf_pw, 'Total Precipitable Water (in)')

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(f"pwat_{run_date.strftime('%Y%m%d_%H%M')}.png"))
    plt.savefig(out_path, dpi=FIG_DPI, facecolor=fig.get_facecolor())
    if callable(POST_SAVE_HOOK):
        try:
            POST_SAVE_HOOK(out_path)
        except Exception as _e:
            logging.warning(f"POST_SAVE_HOOK failed on {out_path}: {_e}")
    logging.info(f"✅ PWAT Analysis Map Saved: {out_path}")

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf, run_date


def render_pwat_chart(grid_x, grid_y, pwat_mm, title, valid_date, file_tag,
                      src_line=None, smooth_sigma=1.0):
    """Shared PWAT chart renderer — the FrostByte styling of the CONUS
    analysis PWAT map (WPC-style ramp, 0.25\" white contours) for ANY single
    already-fetched PWAT field: the multi-model CONUS forecast product and
    the overseas adapters' GFS PWAT both route through here. ``grid_x/grid_y``
    are 2-D lon/lat meshes (any regular grid — contourf needs no regrid),
    ``pwat_mm`` in mm (kg/m^2). Frames to the module EXTENT (adapters mutate
    it in place; --sector zooms come free) and saves via save_map_buf, so the
    side-crop + GUI 'Saved:' line behave like every other product."""
    if pwat_mm is None:
        logging.error("PWAT chart aborted: no field.")
        return None
    pw = np.ma.filled(np.asarray(pwat_mm, dtype='float64'), np.nan)
    if smooth_sigma and smooth_sigma > 0:
        pw = _nan_gaussian(pw, smooth_sigma)
    pwat_in = pw / 25.4

    fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

    draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR, alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

    _tray = add_map_glass_tray(fig, ax)

    pw_cmap = get_pwat_cmap()
    pw_levels = np.arange(0.0, 3.01, 0.05)
    cf_pw = ax.contourf(grid_x, grid_y, pwat_in, levels=pw_levels, cmap=pw_cmap,
                        norm=mcolors.Normalize(vmin=0.0, vmax=3.0),
                        transform=ccrs.PlateCarree(), extend='max', alpha=0.85, zorder=1.5)

    c_lines = ax.contour(grid_x, grid_y, pwat_in, levels=np.arange(0.25, 3.01, 0.25),
                         colors='white', linewidths=0.8, alpha=0.9,
                         transform=ccrs.PlateCarree(), zorder=2.2)
    c_lines.set(path_effects=[pe.Stroke(linewidth=1.8, foreground='black'), pe.Normal()])
    labels = ax.clabel(c_lines, inline=True, fontsize=CONTOUR_LABEL_FS, fmt='%.2f"')
    for lb in labels:
        lb.set_color('white')
        lb.set_fontweight(CONTOUR_LABEL_WEIGHT)
        lb.set_path_effects([pe.Stroke(linewidth=CONTOUR_LABEL_STROKE,
                                       foreground='black'), pe.Normal()])

    reset_label_anchors()
    draw_major_cities(ax)

    if src_line:
        ax.text(0.008, 0.012, src_line, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    # NOTE: draw_glass_map_header applies sector_title() itself — pass raw.
    draw_glass_map_header(fig, title,
                          valid_date.strftime('%d %B %Y %H:%MZ'), x0=0.08, width=0.86,
                          tray=_tray, badge_text="FROSTBYTE", ax=ax)

    add_clean_colorbar(fig, ax, cf_pw, 'Total Precipitable Water (in)')

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{valid_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


# ====================================================================
# --- DUST / HABOOB POTENTIAL ----------------------------------------
# ====================================================================
# CONUS port of the Mideast shamal chart plus a convective sibling.
# Deliberately simple, legend-documented lofting proxies:
#   dust    strong surface gusts over DRY ground under DRY air — synoptic
#           blowing dust (Plains lee troughs, SW winter winds, pre-frontal).
#   haboob  the same dry-and-windy gate REQUIRED NEAR STORM CELLS (REFC >=
#           HABOOB_REFC_DBZ dilated ~HABOOB_NEAR_KM): thunderstorm outflow
#           lofting a dust wall (AZ/NM monsoon, TX/KS dryline storms).
# Thresholds live here so over-/under-flagging is a one-line tune.
DUST_GUST_MOD_KT = 25.0     # blowing dust possible
DUST_GUST_HIGH_KT = 35.0    # widespread dust / duststorm potential
DUST_RH_MAX_PCT = 35.0      # 2 m RH gate for SYNOPTIC dust
DUST_SOIL_MAX = 0.15        # 0-10 cm volumetric soil moisture gate (m3/m3)
HABOOB_RH_MAX_PCT = 45.0    # looser: outflow air moistens near the storm
HABOOB_SOIL_MAX = 0.18
HABOOB_REFC_DBZ = 35.0      # 'storm cell' reflectivity floor
HABOOB_NEAR_KM = 80.0       # outflow reach beyond the cell edge


def fetch_rap_dust_fields(extent, want_refc=False):
    """RAP fields for the dust/haboob charts, regridded to the 0.1 deg
    display mesh: 10 m gust (kt), 10 m u/v (kt), MSLP (hPa), 2 m RH (%),
    composite reflectivity (dBZ, haboob only). The NOAAPort RAP carries no
    soil moisture, so the CONUS analysis dryness gate is RH-only (the GFS
    forecast versions add the soil gate). Honors --past via _tds_subset.
    Returns dict or None."""
    logging.info("Fetching RAP dust/haboob fields"
                 + (f" ({ANALYSIS_DT:%d %b %HZ} archive)" if ANALYSIS_DT else "")
                 + "...")
    try:
        buffer = 4.0
        ncss = _tds_subset('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml')
        avail = set(ncss.variables)

        def find(opts):
            for o in opts:
                if o in avail:
                    return o
            return None

        gust_var = find(['Wind_speed_gust_surface'])
        u_var = find(['u-component_of_wind_height_above_ground'])
        v_var = find(['v-component_of_wind_height_above_ground'])
        p_var = find(['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl'])
        rh_var = find(['Relative_humidity_height_above_ground'])
        refc_var = find(['Composite_reflectivity_entire_atmosphere',
                         'Composite_reflectivity_entire_atmosphere_single_layer']) \
            if want_refc else None
        if gust_var is None:
            logging.error("RAP feed has no surface gust; dust/haboob map unavailable.")
            return None

        query = ncss.query()
        query.lonlat_box(north=extent[3] + buffer, south=extent[2] - buffer,
                         east=extent[1] + buffer, west=extent[0] - buffer)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*[x for x in (gust_var, u_var, v_var, p_var, rh_var,
                                      refc_var) if x])
        _apply_analysis_time(query)
        data = ncss.get_data(query)

        def get(name):
            if not name or name not in data.variables:
                return None
            v = data.variables[name][:].squeeze()
            if v.ndim == 3:
                v = v[0]     # first height level (10 m wind / 2 m RH)
            return np.ma.filled(np.ma.masked_invalid(v).astype('float64'), np.nan)

        gust_ms = get(gust_var)
        lat = get('lat') if 'lat' in data.variables else get('latitude')
        lon = get('lon') if 'lon' in data.variables else get('longitude')
        if gust_ms is None or lat is None:
            return None
        pts = np.column_stack((np.asarray(lon).ravel(), np.asarray(lat).ravel()))

        grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, 0.1)
        grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, 0.1)
        grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)

        from scipy.spatial import Delaunay
        from scipy.interpolate import LinearNDInterpolator
        coord_good = np.isfinite(pts).all(axis=1)
        tri_cache = {}   # one triangulation shared by every all-finite field

        def regrid(field, sigma=1.0):
            if field is None:
                return None
            vals = np.asarray(field, dtype='float64').ravel()
            good = coord_good & np.isfinite(vals)
            if not good.any():
                return None
            if good.sum() == coord_good.sum():
                # Field is finite at every native point (the usual case):
                # reuse ONE cached Delaunay instead of re-running Qhull per
                # field — this fetch regrids up to 6 fields on identical points.
                if 'tri' not in tri_cache:
                    tri_cache['tri'] = Delaunay(pts[coord_good])
                res = LinearNDInterpolator(tri_cache['tri'], vals[coord_good])(grid_x, grid_y)
            else:
                res = griddata(pts[good], vals[good], (grid_x, grid_y), method='linear')
            if sigma:
                res = gaussian_filter(np.ma.filled(np.ma.masked_invalid(res), np.nan),
                                      sigma=sigma)
            return res

        return dict(
            grid_x=grid_x, grid_y=grid_y,
            gust=regrid(gust_ms * 1.94384, 1.0),
            u=regrid(get(u_var) * 1.94384 if get(u_var) is not None else None, 1.0),
            v=regrid(get(v_var) * 1.94384 if get(v_var) is not None else None, 1.0),
            mslp=regrid(get(p_var) / 100.0 if get(p_var) is not None else None, 2.0),
            rh2m=regrid(get(rh_var), 1.0),
            soil=None,                                  # not in the RAP feed
            refc=regrid(get(refc_var), 0) if refc_var else None,
            gust_is_sustained=False)
    except Exception as e:
        logging.error(f"RAP dust/haboob fetch failed: {e}")
        _drop_last_model()
        return None


_LAND_MASK_CACHE = {}


def _land_mask(grid_x, grid_y):
    """Boolean land mask on the display mesh (True = land). Used when a feed
    has no soil-moisture field: the soil gate's NaN-over-water trick is what
    normally keeps dust hatching off the sea, so RH-only feeds (RAP, HRRR,
    ECMWF) get this geometric gate instead — otherwise a dry offshore Santa
    Ana would hatch open water. Cached per mesh (animations reuse it)."""
    key = (grid_x.shape, round(float(grid_x[0, 0]), 3), round(float(grid_y[0, 0]), 3))
    if key in _LAND_MASK_CACHE:
        return _LAND_MASK_CACHE[key]
    try:
        import shapely
        from shapely.geometry import box
        from shapely.ops import unary_union
        pad = box(float(np.nanmin(grid_x)) - 1, float(np.nanmin(grid_y)) - 1,
                  float(np.nanmax(grid_x)) + 1, float(np.nanmax(grid_y)) + 1)
        geoms = [g.intersection(pad) for g in
                 cfeature.LAND.with_scale('50m').geometries()
                 if g.envelope.intersects(pad)]
        land = unary_union([g for g in geoms if not g.is_empty])
        m = shapely.contains_xy(land, grid_x.ravel(), grid_y.ravel()) \
            .reshape(grid_x.shape)
    except Exception as e:
        logging.warning(f"Land mask unavailable ({e}); dust gate may hatch water.")
        m = np.ones(grid_x.shape, dtype=bool)
    _LAND_MASK_CACHE[key] = m
    return m


def render_dust_chart(f, kind, title, file_tag, run_date, src_note=None):
    """Shared dust/haboob renderer (CONUS analysis AND the forecast models
    route through here). ``f`` is fetch_rap_dust_fields' dict shape on ANY
    regular-ish mesh; ``kind`` is 'dust' or 'haboob'. Frames to the module
    EXTENT (--sector zooms come free) and saves via save_map_buf."""
    import matplotlib.patches as mpatches
    import matplotlib.lines as mlines
    from scipy.ndimage import binary_dilation
    if f is None or f.get('gust') is None:
        logging.error(f"No gust field; aborting {kind} map.")
        return None
    grid_x, grid_y = f['grid_x'], f['grid_y']
    g_gust, g_rh, g_soil, g_refc = f['gust'], f.get('rh2m'), f.get('soil'), f.get('refc')
    sustained = bool(f.get('gust_is_sustained'))
    # No-gust feeds (NAM) supply sustained 10 m speed instead; scale the
    # tier thresholds down so the categories keep their meaning.
    mod_kt = DUST_GUST_MOD_KT * (0.8 if sustained else 1.0)
    high_kt = DUST_GUST_HIGH_KT * (0.8 if sustained else 1.0)
    rh_max = HABOOB_RH_MAX_PCT if kind == 'haboob' else DUST_RH_MAX_PCT
    soil_max = HABOOB_SOIL_MAX if kind == 'haboob' else DUST_SOIL_MAX

    # Band under the map for the dust/haboob key (see key_plate).
    _fig_size, _map_rect = key_plate(EXTENT, rows=DUST_KEY_ROWS)
    fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
    _tray = add_map_glass_tray(fig, ax)

    # Start the fill at 0 so calm areas read pale cream, not dark holes.
    cf = ax.contourf(grid_x, grid_y, g_gust, levels=np.arange(0, 71, 5),
                     cmap='YlOrBr', transform=ccrs.PlateCarree(),
                     extend='max', alpha=0.85, zorder=1.5)

    # --- dryness gate ---
    dry = np.isfinite(g_gust)
    gates = []
    if g_rh is not None:
        dry &= ~(g_rh > rh_max)          # NaN-safe: NaN RH keeps the cell
        gates.append(f'RH₂ₘ ≤ {rh_max:.0f}%')
    else:
        logging.warning("No 2 m RH; dryness gate is wind-only (over-flags).")
    if g_soil is not None and np.isfinite(g_soil).any():
        dry &= (g_soil <= soil_max)      # NaN (water) -> False, masks the sea
        gates.append(f'soil ≤ {soil_max:.2f}')
    else:
        # No soil field on this feed: the soil gate's NaN-over-water masking
        # is gone too, so gate to land geometrically instead.
        dry &= _land_mask(np.asarray(grid_x), np.asarray(grid_y))
        gates.append('land only (no soil field)')
    # --- haboob storm-proximity gate ---
    near_note = None
    if kind == 'haboob':
        if g_refc is None or not np.isfinite(g_refc).any():
            logging.error("Haboob chart needs composite reflectivity and this "
                          "feed has none; use the dust product instead.")
            plt.close(fig)
            return None
        dcell = np.nanmedian(np.abs(np.diff(np.asarray(grid_y), axis=0)))
        if not np.isfinite(dcell) or dcell <= 0:
            dcell = 0.1
        iters = int(np.clip(round((HABOOB_NEAR_KM / 111.0) / dcell), 2, 40))
        cells = np.nan_to_num(g_refc, nan=-99.0) >= HABOOB_REFC_DBZ
        near = binary_dilation(cells, iterations=iters)
        dry &= near
        near_note = (f'within ~{HABOOB_NEAR_KM:.0f} km of ≥'
                     f'{HABOOB_REFC_DBZ:.0f} dBZ cells')
    risk_mod = dry & (g_gust >= mod_kt)
    risk_high = dry & (g_gust >= high_kt)

    # Storm cells (haboob): magenta cores over the gust fill, under hatching.
    if kind == 'haboob' and g_refc is not None:
        ax.contourf(grid_x, grid_y, np.ma.masked_invalid(g_refc),
                    levels=[HABOOB_REFC_DBZ, 90.0], colors=['#E040E0'],
                    transform=ccrs.PlateCarree(), alpha=0.55, zorder=2.0)
        cs_c = ax.contour(grid_x, grid_y, np.nan_to_num(g_refc, nan=-99.0),
                          levels=[HABOOB_REFC_DBZ], colors=['#FF66FF'],
                          linewidths=1.2, transform=ccrs.PlateCarree(), zorder=2.1)
        cs_c.set_path_effects([pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()])

    for mask, hatch, color, lw in ((risk_mod, '///', '#FFD700', 2.0),
                                   (risk_high, 'xxx', '#FF2020', 2.5)):
        if not mask.any():
            continue
        cs_h = ax.contourf(grid_x, grid_y, mask.astype(float), levels=[0.5, 1.5],
                           colors='none', hatches=[hatch],
                           transform=ccrs.PlateCarree(), zorder=2.2)
        cs_h.set_edgecolor(color)
        cs_h.set_linewidth(0.0)
        ax.contour(grid_x, grid_y, mask.astype(float), levels=[0.5], colors=[color],
                   linewidths=lw, transform=ccrs.PlateCarree(), zorder=2.3)

    if f.get('mslp') is not None:
        draw_isobars(ax, grid_x, grid_y, f['mslp'], np.arange(940, 1064, 4), fmt='%d mb')
        mark_pressure_centers(ax, grid_x, grid_y, f['mslp'])
    if f.get('u') is not None and f.get('v') is not None:
        skip = sector_barb_skip(13)
        barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                            f['u'][::skip, ::skip], f['v'][::skip, ::skip],
                            transform=ccrs.PlateCarree(), length=BARB_LEN,
                            color='black', linewidth=BARB_LW, zorder=2.5), 'black')

    reset_label_anchors()
    draw_major_cities(ax)

    wind_word = '10 m wind' if sustained else 'gust'
    handles = [mlines.Line2D([], [], color='black', linewidth=2.4, label='MSLP (mb)',
                             path_effects=[pe.Stroke(linewidth=4.5, foreground='white'),
                                           pe.Normal()]),
               mpatches.Patch(facecolor='none', hatch='///', edgecolor='#FFD700',
                              label=f'Blowing dust ({wind_word} ≥ {mod_kt:.0f} kt, dry)'),
               mpatches.Patch(facecolor='none', hatch='xxx', edgecolor='#FF2020',
                              label=('Dust wall / haboob risk' if kind == 'haboob'
                                     else 'Duststorm potential')
                                    + f' (≥ {high_kt:.0f} kt)')]
    if kind == 'haboob':
        handles.append(mpatches.Patch(facecolor='#E040E0', alpha=0.55,
                                      label=f'Storm cells (≥ {HABOOB_REFC_DBZ:.0f} dBZ)'))
        if near_note:
            handles.append(mlines.Line2D([], [], color='none', label=near_note))
    if gates:
        handles.append(mlines.Line2D([], [], color='none',
                                     label='dry = ' + ', '.join(gates)))
    if src_note:
        ax.text(0.008, 0.012, src_note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    draw_glass_map_header(fig, title, run_date.strftime('%d %B %Y %H:%MZ'),
                          x0=_map_rect[0], width=_map_rect[2], tray=_tray,
                          badge_text="FROSTBYTE", ax=ax)
    # Two rows: the gate line ('dry = RH ≤ 20%, soil ≤ ...') is a sentence, not
    # a label, and six of those across one row is unreadable at any point size.
    draw_key_band(fig, ax, handles,
                  'Haboob Potential' if kind == 'haboob' else 'Dust Potential',
                  fontsize=10, rows=DUST_KEY_ROWS)
    add_clean_colorbar(fig, ax, cf,
                       ('10 m Sustained Wind (knots)' if sustained
                        else '10 m Wind Gust (knots)'))

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{run_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


def run_dust():
    """CONUS dust / blowing-dust potential (RAP analysis; --sector and --past
    apply). Same recipe as the Mideast shamal chart: gust fill + hatched
    dry-and-windy risk tiers + MSLP/barbs. RAP has no soil moisture, so the
    dryness gate is 2 m RH-only here."""
    f = fetch_rap_dust_fields(EXTENT, want_refc=False)
    render_dust_chart(f, 'dust', 'RAP Analysis: Dust / Blowing-Dust Potential',
                      'dust', analysis_stamp(),
                      src_note='RAP · gust + 2 m RH gate (no soil field on this feed)')


def run_haboob():
    """CONUS haboob potential (RAP analysis): the dust gate confined to
    thunderstorm outflow range — hatched only where dry, gusty air sits
    within ~80 km of ≥35 dBZ cells (AZ/NM monsoon dust walls, dryline
    outflows)."""
    f = fetch_rap_dust_fields(EXTENT, want_refc=True)
    render_dust_chart(f, 'haboob', 'RAP Analysis: Haboob (Outflow Dust) Potential',
                      'haboob', analysis_stamp(),
                      src_note='RAP · gust + REFC storm proximity + 2 m RH gate')


# ====================================================================
# --- HRRR-SMOKE (NEAR-SURFACE + VERTICALLY INTEGRATED) --------------
# ====================================================================
# Real model smoke, not a proxy: the operational HRRR runs an inline smoke
# tracer (VIIRS/MODIS fire radiative power emissions, advected and mixed by
# the model) and ships it in the NOMADS wrfsfc files as MASSDEN (8 m mass
# density) and COLMD (vertically integrated). NEITHER rides the UCAR
# NOAAPort/THREDDS feed, so these products pull the grib-filter side door
# directly — the analysis is each cycle's F00, and --past archive hours
# fetch that hour's own cycle (NOMADS keeps ~2 days of runs).
#
# The tiny GRIB fetch/decode helpers below are compact copies of
# forecast_maps.py's (_nomads_grib / _read_grib_messages / _grib_subset):
# that module imports THIS one, so sharing them would be a circular import.
_HRRR_FILTER_CGI = 'https://nomads.ncep.noaa.gov/cgi-bin/filter_hrrr_2d.pl'
_HRRR_PUB = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hrrr/prod/hrrr.{ymd}/conus/'
# NOAA HRRR-Smoke display ramp: same numeric ladder for both products
# (near-surface reads it as ug/m3, column as mg/m2).
_SMOKE_BOUNDS = [1, 2, 4, 6, 8, 12, 16, 20, 25, 30, 40, 60, 100, 200]
_SMOKE_COLORS = ['#bfe2f0', '#86c9e6', '#4fb0dc', '#54bf6e', '#96cf50',
                 '#d9d94a', '#f2c53d', '#f0a03a', '#ea7434', '#e04a2b',
                 '#c62b24', '#a01c9c', '#5f1a96']


def _hrrr_smoke_grib(var_params, run_dt, fhr=0):
    """Server-side-subset GRIB2 from the HRRR 2-D grib filter -> temp path."""
    import tempfile
    params = {'file': f'hrrr.t{run_dt:%H}z.wrfsfcf{fhr:02d}.grib2',
              'dir': f'/hrrr.{run_dt:%Y%m%d}/conus', 'subregion': '',
              'leftlon': EXTENT[0] - 1.0, 'rightlon': EXTENT[1] + 1.0,
              'toplat': EXTENT[3] + 1.0, 'bottomlat': EXTENT[2] - 1.0}
    params.update(var_params)
    r = requests.get(_HRRR_FILTER_CGI, params=params, timeout=180)
    r.raise_for_status()
    if not r.content.startswith(b'GRIB'):
        raise RuntimeError("NOMADS filter returned non-GRIB reply: "
                           + r.content[:160].decode('utf-8', 'replace'))
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.write(r.content)
    tf.close()
    return tf.name


def _read_grib_msgs_small(path):
    """{shortName: (vals2d, lats, lons)} for every message in a small GRIB
    (eccodes, or pygrib where eccodes is not installed; coded-missing -> NaN)."""
    out = {}
    try:
        import eccodes as ec
    except ImportError:
        ec = None
    if ec is not None:
        with open(path, 'rb') as fh:
            while True:
                gid = ec.codes_grib_new_from_file(fh)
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
                    lats = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                    lons = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                    out[sn] = (vals, lats, lons)
                finally:
                    ec.codes_release(gid)
        if not out:
            # eccodes read the file and found nothing: an empty or cut-off
            # download. Falling through to pygrib (absent from the shipped
            # env) reported that as "No module named 'pygrib'".
            try:
                size = f"{os.path.getsize(path):,} bytes"
            except OSError:
                size = "unreadable"
            raise RuntimeError(f"no GRIB messages in {os.path.basename(path)} "
                               f"({size}) -- the download was empty or cut short")
        return out
    try:
        import pygrib
    except ImportError:
        raise RuntimeError("cannot read GRIB: neither eccodes nor pygrib is "
                           "installed") from None
    with pygrib.open(path) as g:
        for msg in g:
            lats, lons = msg.latlons()
            vals = np.ma.filled(np.ma.masked_invalid(
                np.ma.asarray(msg.values, dtype='float64')), np.nan)
            vals[np.abs(vals) > 1e15] = np.nan
            out[msg.shortName] = (vals, lats, lons)
    return out


def _grib_box_small(vals, lats, lons, extent):
    """Cut extent [W,E,S,N] out of a decoded GRIB field (2-D coords OK)."""
    lats, lons = np.asarray(lats), np.asarray(lons)
    if lats.ndim == 1 or lons.ndim == 1:
        lons, lats = np.meshgrid(np.ravel(lons), np.ravel(lats))
    lo = np.where(lons > 180.0, lons - 360.0, lons)
    inbox = ((lo >= extent[0]) & (lo <= extent[1])
             & (lats >= extent[2]) & (lats <= extent[3]))
    if not inbox.any():
        raise RuntimeError("Requested box does not intersect the GRIB grid.")
    rows = np.where(inbox.any(axis=1))[0]
    cols = np.where(inbox.any(axis=0))[0]
    j0, j1, i0, i1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    return vals[j0:j1, i0:i1], lats[j0:j1, i0:i1], lo[j0:j1, i0:i1]


def _resolve_hrrr_smoke_run():
    """Cycle whose F00 serves the analysis hour: ANALYSIS_DT's own cycle
    under --past (HRRR runs hourly, so the archive hour IS a cycle), else
    the newest cycle whose wrfsfcf00 is posted."""
    if ANALYSIS_DT is not None:
        run = ANALYSIS_DT
        url = (_HRRR_PUB.format(ymd=run.strftime('%Y%m%d'))
               + f'hrrr.t{run:%H}z.wrfsfcf00.grib2.idx')
        if requests.head(url, timeout=20, allow_redirects=True).status_code != 200:
            raise RuntimeError(f"HRRR {run:%Y-%m-%d %HZ} is no longer on NOMADS "
                               f"(~2-day retention); smoke archive ends there.")
        return run
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for back in range(0, 4):
        run = now - timedelta(hours=back)
        url = (_HRRR_PUB.format(ymd=run.strftime('%Y%m%d'))
               + f'hrrr.t{run:%H}z.wrfsfcf00.grib2.idx')
        try:
            if requests.head(url, timeout=20,
                             allow_redirects=True).status_code == 200:
                return run
        except Exception:
            continue
    raise RuntimeError("No recent HRRR cycle reachable on NOMADS.")


def fetch_hrrr_smoke(kind):
    """HRRR-Smoke analysis fields at the cycle's F00 -> dict(smoke, u_kt,
    v_kt, lat2d, lon2d, run) on the native 3 km mesh, or None. kind 'sfc'
    (MASSDEN 8 m, ug/m3) or 'col' (COLMD column, mg/m2). 10 m winds ride
    the same filter request (transport barbs)."""
    logging.info(f"Fetching HRRR-Smoke ({'8 m' if kind == 'sfc' else 'column'})"
                 + (f" ({ANALYSIS_DT:%d %b %HZ} archive)" if ANALYSIS_DT else "")
                 + "...")
    path = None
    try:
        run = _resolve_hrrr_smoke_run()
        var_params = {'var_UGRD': 'on', 'var_VGRD': 'on',
                      'lev_10_m_above_ground': 'on'}
        if kind == 'sfc':
            var_params.update({'var_MASSDEN': 'on', 'lev_8_m_above_ground': 'on'})
        else:
            # The HRRR filter page spells this level BOTH with and without
            # backslash-escaped parens depending on vintage; send both.
            var_params.update({
                'var_COLMD': 'on',
                'lev_entire_atmosphere_(considered_as_a_single_layer)': 'on',
                'lev_entire_atmosphere_\\(considered_as_a_single_layer\\)': 'on'})
        path = _hrrr_smoke_grib(var_params, run, fhr=0)
        msgs = _read_grib_msgs_small(path)
        wind_names = {'10u', 'u10', 'u', '10v', 'v10', 'v'}
        mu = next((msgs[n] for n in ('10u', 'u10', 'u') if n in msgs), None)
        mv = next((msgs[n] for n in ('10v', 'v10', 'v') if n in msgs), None)
        sm = next((msgs[n] for n in ('mdens', 'massden', 'colmd', 'tcolmd')
                   if n in msgs), None)
        if sm is None:   # NCEP-local param often decodes as 'unknown'
            sm = next((v for k, v in msgs.items() if k not in wind_names), None)
        if sm is None:
            logging.error("HRRR reply carried no smoke message.")
            return None
        smoke, la, lo = _grib_box_small(*sm, list(EXTENT))
        scale = 1e9 if kind == 'sfc' else 1e6     # kg/m3 -> ug/m3 | kg/m2 -> mg/m2
        smoke = np.where(np.isfinite(smoke) & (smoke >= 0.0), smoke * scale, np.nan)
        u_kt = v_kt = None
        if mu is not None and mv is not None:
            u_kt = _grib_box_small(*mu, list(EXTENT))[0] * 1.94384
            v_kt = _grib_box_small(*mv, list(EXTENT))[0] * 1.94384
        logging.info(f"✅ HRRR-Smoke F00 fetched (cycle {run:%Y-%m-%d %HZ}, "
                     f"{smoke.shape}).")
        fb_banner.note_source(f"HRRR-SMOKE RUN {run:%H}Z")
        return dict(smoke=smoke, u_kt=u_kt, v_kt=v_kt, lat2d=la, lon2d=lo, run=run)
    except Exception as e:
        logging.error(f"HRRR-Smoke fetch failed: {e}")
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def render_smoke_chart(f, kind, title, file_tag, run_date, src_note=None):
    """Shared HRRR-Smoke renderer (CONUS analysis and the hrrr forecast both
    route here): native-mesh pcolormesh through the NOAA smoke ladder
    (transparent below 1, so clear air keeps the dark FrostByte bed), 10 m
    transport barbs, cities. kind 'sfc' | 'col' picks the units label."""
    if f is None or f.get('smoke') is None:
        logging.error("No smoke field; aborting smoke map.")
        return None
    lon2d, lat2d, smoke = f['lon2d'], f['lat2d'], f['smoke']
    cmap = mcolors.ListedColormap(_SMOKE_COLORS)
    cmap.set_under((0, 0, 0, 0))
    cmap.set_bad((0, 0, 0, 0))
    cmap.set_over('#38095c')
    norm = mcolors.BoundaryNorm(_SMOKE_BOUNDS, cmap.N)

    fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
    _tray = add_map_glass_tray(fig, ax)

    pm = ax.pcolormesh(lon2d, lat2d,
                       np.ma.masked_invalid(np.ma.masked_less(smoke, _SMOKE_BOUNDS[0])),
                       cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                       zorder=1.6, shading='auto', alpha=0.95)

    if f.get('u_kt') is not None and f.get('v_kt') is not None:
        skip = max(1, int(round(lat2d.shape[1] / 42.0)))
        barb_style(ax.barbs(lon2d[::skip, ::skip], lat2d[::skip, ::skip],
                            f['u_kt'][::skip, ::skip], f['v_kt'][::skip, ::skip],
                            transform=ccrs.PlateCarree(), length=BARB_LEN,
                            color='black', linewidth=BARB_LW, zorder=2.5), 'black')
        ax.text(0.988, 0.018, 'barbs: 10 m wind (kt)', transform=ax.transAxes,
                ha='right', va='bottom', color='white', fontsize=10,
                fontweight='bold', path_effects=TEXT_OUTLINE, zorder=10)

    reset_label_anchors()
    draw_major_cities(ax)

    if src_note:
        ax.text(0.008, 0.012, src_note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    draw_glass_map_header(fig, title, run_date.strftime('%d %B %Y %H:%MZ'),
                          x0=0.08, width=0.86, tray=_tray,
                          badge_text="FROSTBYTE", ax=ax)

    # Custom bar (add_clean_colorbar forces extend='both'; smoke wants a
    # transparent under-side and the nonlinear NOAA tick ladder).
    try:
        ax.apply_aspect()
    except Exception:
        pass
    pos = ax.get_position()
    cax = fig.add_axes([pos.x0 + 0.004, 0.095, pos.width - 0.008, 0.025])
    cb = fig.colorbar(pm, cax=cax, orientation='horizontal', extend='max',
                      extendfrac=0.012)
    cb.set_label('Near-Surface Smoke (µg/m³)' if kind == 'sfc'
                 else 'Vertically Integrated Smoke (mg/m²)',
                 fontsize=13, fontweight='bold', color=GLASS_ACCENT, labelpad=10,
                 path_effects=TEXT_OUTLINE)
    cb.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
    cb.set_ticks(_SMOKE_BOUNDS)
    cb.ax.set_xticklabels([f'{t:g}' for t in _SMOKE_BOUNDS])
    cb.ax.tick_params(axis='x', length=0, colors='white')
    for tl in cb.ax.get_xticklabels():
        tl.set_fontsize(10); tl.set_fontweight('bold'); tl.set_color('white')
        tl.set_path_effects(TEXT_OUTLINE)
    glassify_colorbar(fig, cb)

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{run_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


def run_smoke():
    """CONUS near-surface smoke analysis (HRRR-Smoke MASSDEN @ 8 m, the
    cycle's F00 off NOMADS; --sector and --past apply)."""
    f = fetch_hrrr_smoke('sfc')
    if f is None:
        return
    render_smoke_chart(f, 'sfc',
                       'HRRR-Smoke Analysis: Near-Surface Smoke (8 m)',
                       'smoke_sfc', analysis_stamp(),
                       src_note=f"HRRR-Smoke cycle {f['run']:%d %b %HZ} F00 · "
                                f"MASSDEN 8 m (NOMADS wrfsfc)")


def run_smokecol():
    """CONUS vertically integrated smoke analysis (HRRR-Smoke COLMD)."""
    f = fetch_hrrr_smoke('col')
    if f is None:
        return
    render_smoke_chart(f, 'col',
                       'HRRR-Smoke Analysis: Vertically Integrated Smoke',
                       'smoke_col', analysis_stamp(),
                       src_note=f"HRRR-Smoke cycle {f['run']:%d %b %HZ} F00 · "
                                f"COLMD column (NOMADS wrfsfc)")


# ====================================================================
# --- CAPE / SEVERE-THERMO ENGINE ------------------------------------
# ====================================================================
# SB and MU CAPE ride the model's own gridded fields (RAP: surface +
# 255-0 mb layer; GFS adds 90-0 and 180-0 mb). ML CAPE, NCAPE and DCAPE
# do NOT exist in any grib -- they are computed here from the isobaric
# T/RH/Z profile stack with VECTORIZED parcel thermodynamics (Bolton
# 1980 formulas; pseudoadiabats inverted by Newton iteration over the
# whole grid at once). Validated against MetPy in test_cape.py.
_RD, _CP_D, _EPS_W = 287.04, 1005.7, 0.622


def _svp_pa(T):
    """Saturation vapor pressure (Pa), Bolton 1980 eq 10. T in K."""
    Tc = T - 273.15
    return 611.2 * np.exp(17.67 * Tc / (Tc + 243.5))


def _mix_ratio(p, e):
    return _EPS_W * e / np.maximum(p - e, 1.0)


def _dewpoint_K(T, rh):
    """Dewpoint (K) from T (K) and RH (%) by inverting Bolton's SVP."""
    e = np.clip(rh, 0.5, 100.0) / 100.0 * _svp_pa(T)
    ln = np.log(np.maximum(e, 1e-3) / 611.2)
    return 243.5 * ln / (17.67 - ln) + 273.15


def _dewpoint_from_r_K(p, r, T_cap=None):
    """Dewpoint (K) from mixing ratio r (kg/kg) at pressure p (Pa)."""
    e = p * r / (_EPS_W + r)
    ln = np.log(np.maximum(e, 1e-3) / 611.2)
    Td = 243.5 * ln / (17.67 - ln) + 273.15
    return Td if T_cap is None else np.minimum(Td, T_cap)


def _tlcl_K(T, Td):
    """LCL temperature (K), Bolton eq 15."""
    return 1.0 / (1.0 / (Td - 56.0) + np.log(np.maximum(T / Td, 1.0)) / 800.0) + 56.0


def _theta_e_K(T, p, r, Tlcl):
    """Equivalent potential temperature (K), Bolton eq 39. r in kg/kg."""
    rg = r * 1000.0
    th = T * (100000.0 / p) ** (0.2854 * (1.0 - 0.28e-3 * rg))
    return th * np.exp((3.376 / Tlcl - 0.00254) * rg * (1.0 + 0.81e-3 * rg))


def _theta_e_sat_K(T, p):
    """theta-e of a SATURATED parcel at (T, p) -- Tlcl == T."""
    return _theta_e_K(T, p, _mix_ratio(p, _svp_pa(T)), T)


def _pseudo_T(theta_e_target, p, T_guess, iters=6):
    """Invert the pseudoadiabat: temperature (K) at pressure p (Pa) along the
    theta-e = target moist adiabat. Vectorized Newton with a numeric
    derivative; ~6 iterations converge to <0.05 K everywhere sensible."""
    T = np.array(T_guess, dtype='float64', copy=True)
    np.clip(T, 160.0, 340.0, out=T)
    for _ in range(iters):
        f = _theta_e_sat_K(T, p) - theta_e_target
        df = _theta_e_sat_K(T + 0.5, p) - _theta_e_sat_K(T - 0.5, p)
        T -= f / np.maximum(df, 1e-3)
        np.clip(T, 150.0, 350.0, out=T)
    return T


def _moist_lapse_dTdp(T, p):
    """Pseudoadiabatic dT/dp (K/Pa). Temperature-dependent latent heat."""
    Lv = 2.501e6 - 2370.0 * (T - 273.15)
    rs = _mix_ratio(p, _svp_pa(T))
    num = _RD * T + Lv * rs
    den = _CP_D + (Lv * Lv * rs * _EPS_W) / (_RD * T * T)
    return num / (den * p)


def _moist_step(T, p0, p1, nsub=2):
    """RK2 (midpoint) integration of the pseudoadiabat from p0 to p1 (Pa),
    vectorized. Used for the DCAPE descent — Bolton theta-e inversion drifts
    ~1 K warm over a 400-hPa warm-moist descent (DCAPE came out 20% low vs
    MetPy's ODE); stepping the actual lapse equation matches it."""
    T = np.array(T, dtype='float64', copy=True)
    dp = (np.asarray(p1, dtype='float64') - np.asarray(p0, dtype='float64')) / nsub
    p = np.array(p0, dtype='float64', copy=True)
    for _ in range(nsub):
        k1 = _moist_lapse_dTdp(T, p)
        Th = T + 0.5 * dp * k1
        k2 = _moist_lapse_dTdp(Th, p + 0.5 * dp)
        T += dp * k2
        p += dp
    return T


def _parcel_areas(z, Tve, Tvp, lcl_z):
    """CAPE, CIN, NCAPE, LFC/EL heights from a parcel virtual-temp curve.
    Arrays (nlev, N), level 0 = lowest; NaN = below ground / below source.
    Positive area counts above the LCL only; CIN is the negative area below
    the LFC (0 where no LFC). Crossing heights are linearly interpolated."""
    with np.errstate(invalid='ignore'):
        B = G * (Tvp - Tve) / Tve
    Bpos = np.where(np.isfinite(B) & (z >= lcl_z[None, :]), B, np.nan)
    nlev, N = B.shape
    cape = np.zeros(N)
    cin = np.zeros(N)
    lfc_z = np.full(N, np.nan)
    el_z = np.full(N, np.nan)
    for k in range(nlev - 1):
        b0, b1 = Bpos[k], Bpos[k + 1]
        dz = z[k + 1] - z[k]
        seg = np.isfinite(b0) & np.isfinite(b1) & np.isfinite(dz) & (dz > 0)
        pos = seg & (b0 > 0) & (b1 > 0)
        cape[pos] += 0.5 * (b0[pos] + b1[pos]) * dz[pos]
        up = seg & (b0 <= 0) & (b1 > 0)          # entering positive area
        db = np.where(b1 - b0 == 0, 1.0, b1 - b0)
        frac = np.where(up, -b0 / db, 0.0)
        cape[up] += 0.5 * b1[up] * dz[up] * (1.0 - frac[up])
        zc = z[k] + frac * dz
        newlfc = up & np.isnan(lfc_z)
        lfc_z[newlfc] = zc[newlfc]
        dn = seg & (b0 > 0) & (b1 <= 0)          # leaving positive area
        db = np.where(b0 - b1 == 0, 1.0, b0 - b1)
        frac = np.where(dn, b0 / db, 0.0)
        cape[dn] += 0.5 * b0[dn] * dz[dn] * frac[dn]
        el_z[dn] = z[k][dn] + frac[dn] * dz[dn]
        first = seg & (b0 > 0) & np.isnan(lfc_z)  # buoyant from the start
        lfc_z[first] = z[k][first]
    # CIN: negative area below the LFC (parcel-relative; B NaN below source)
    for k in range(nlev - 1):
        b0, b1 = B[k], B[k + 1]
        dz = z[k + 1] - z[k]
        seg = (np.isfinite(b0) & np.isfinite(b1) & np.isfinite(dz) & (dz > 0)
               & np.isfinite(lfc_z) & (z[k + 1] <= lfc_z))
        neg = seg & (b0 < 0) & (b1 < 0)
        cin[neg] += 0.5 * (b0[neg] + b1[neg]) * dz[neg]
    ncape = np.where(np.isfinite(lfc_z) & np.isfinite(el_z) & (el_z > lfc_z),
                     cape / np.maximum(el_z - lfc_z, 1.0), 0.0)
    return cape, cin, ncape, lfc_z, el_z


def _lift_parcel(T0, r0, p0, z0, P, T):
    """Lift one parcel per column (source T0/r0/p0/z0, each (N,)) through the
    pressure stack P (nlev, N) and return its virtual-temperature curve Tvp
    (nlev, N; NaN below the source) plus the LCL height z_lcl (N,). Shared by
    _ascent_profile (full CAPE/CIN) and _cape_below (layer-limited CAPE)."""
    nlev, N = P.shape
    Td0 = _dewpoint_from_r_K(p0, r0, T_cap=T0)
    Tlcl = _tlcl_K(T0, Td0)
    th0 = T0 * (100000.0 / p0) ** 0.2854
    p_lcl = p0 * (Tlcl / T0) ** (1.0 / 0.2854)
    the0 = _theta_e_K(T0, p0, r0, Tlcl)
    Tp_dry = th0[None, :] * (P / 100000.0) ** 0.2854
    Tp_wet = _pseudo_T(np.broadcast_to(the0, (nlev, N)), P, T)
    wet = P <= p_lcl[None, :]
    Tp = np.where(wet, Tp_wet, Tp_dry)
    rp = np.where(wet, _mix_ratio(P, _svp_pa(Tp)), r0[None, :])
    Tvp = Tp * (1.0 + 0.608 * rp / (1.0 + rp))
    Tvp = np.where(P <= p0[None, :] + 1.0, Tvp, np.nan)  # above source only
    z_lcl = z0 + np.maximum(T0 - Tlcl, 0.0) * (_CP_D / G)
    return Tvp, z_lcl


def _ascent_profile(T0, r0, p0, z0, P, T, Tv_env, Zm):
    """Lift one parcel per column (source T0/r0/p0/z0, each (N,)) through the
    prepared environment stacks (nlev, N) and return the _parcel_areas
    5-tuple (cape, cin, ncape, lfc_z, el_z). Shared by compute_parcel_fields
    and the effective-inflow-layer scan in compute_effective_layer."""
    Tvp, z_lcl = _lift_parcel(T0, r0, p0, z0, P, T)
    return _parcel_areas(Zm, Tv_env, Tvp, z_lcl)


def _cape_below(z, Tve, Tvp, lcl_z, z_top):
    """Positive-buoyancy area (J/kg) between the LCL and z_top — the low-level
    0-3 km ("3CAPE") CAPE when z_top = z_sfc + 3000. Uses the same virtual-
    temperature buoyancy and below-LCL masking as _parcel_areas, but each
    column's integral is truncated at z_top, with the straddling top segment
    linearly clipped. Arrays (nlev, N); z / lcl_z / z_top in geopotential
    metres MSL. Reduces exactly to the _parcel_areas CAPE as z_top -> +inf."""
    with np.errstate(invalid='ignore'):
        B = G * (Tvp - Tve) / Tve
    Bpos = np.where(np.isfinite(B) & (z >= lcl_z[None, :]), B, np.nan)
    nlev, N = B.shape
    zt = np.asarray(z_top, dtype='float64').reshape(N)
    cape = np.zeros(N)
    for k in range(nlev - 1):
        b0, b1 = Bpos[k], Bpos[k + 1]
        z0, z1 = z[k], z[k + 1]
        dz = z1 - z0
        seg = (np.isfinite(b0) & np.isfinite(b1) & np.isfinite(dz)
               & (dz > 0) & (z0 < zt))
        if not seg.any():
            continue
        z_hi = np.minimum(z1, zt)                     # clip slab top to z_top
        frac = np.clip((z_hi - z0) / np.where(dz == 0, 1.0, dz), 0.0, 1.0)
        b_hi = b0 + (b1 - b0) * frac                  # buoyancy at clipped top
        span = z_hi - z0
        seg = seg & (span > 0)
        denom = np.where(b0 - b_hi == 0, 1.0, b0 - b_hi)
        fz = b0 / denom                               # zero-crossing frac of span
        both = seg & (b0 > 0) & (b_hi > 0)            # fully buoyant slab
        cape[both] += 0.5 * (b0[both] + b_hi[both]) * span[both]
        up = seg & (b0 <= 0) & (b_hi > 0)             # LFC inside the slab
        cape[up] += 0.5 * b_hi[up] * span[up] * (1.0 - fz[up])
        dn = seg & (b0 > 0) & (b_hi <= 0)             # EL inside the slab
        cape[dn] += 0.5 * b0[dn] * span[dn] * fz[dn]
    return cape


def compute_parcel_fields(p_lev, T_in, RH_in, Z_in, psfc):
    """Vectorized severe-thermo fields from an isobaric stack.

    p_lev (nlev,) Pa; T/RH/Z (nlev, ny, nx), RH in %; psfc (ny, nx) Pa.
    Returns dict of (ny, nx) grids:
      sbcape / sbcin : lowest above-ground level lifted as-is — the closest
                       an isobaric stack gets to a surface parcel. Used only
                       when the feed carries no native SBCAPE field of its
                       own (the model's is computed on its native levels and
                       is always the better number when it exists).
      mlcape / mlcin : 100-hPa mixed-layer parcel (mean theta & r)
      cape3          : 0-3 km AGL CAPE ("3CAPE") — same ML parcel, positive
                       area truncated at 3 km above ground (low-level buoyancy)
      mucape_calc    : most-unstable parcel (max theta-e, lowest 300 hPa)
                       -- used for validation; charts use the model's field
      mucin          : CIN of that same MU parcel -- pairs with ncape, which
                       is normalized off this parcel's own LFC->EL depth
      ncape          : MU CAPE normalized by the LFC->EL depth (J/kg/m)
      dcape          : downdraft CAPE, min-theta-e source in the 700-500
                       hPa layer brought down pseudo-moist-adiabatically
                       (MetPy convention: plain T, Rd * integral d ln p)
    Below-ground levels are masked via psfc."""
    nlev = len(p_lev)
    ny, nx = psfc.shape
    N = ny * nx
    order = np.argsort(np.asarray(p_lev, dtype="float64"))[::-1]
    p = np.asarray(p_lev, dtype="float64")[order]      # level 0 = lowest alt
    T = np.asarray(T_in, dtype="float64").reshape(nlev, N)[order]
    RH = np.clip(np.asarray(RH_in, dtype="float64").reshape(nlev, N)[order], 0.5, 100.0)
    Z = np.asarray(Z_in, dtype="float64").reshape(nlev, N)[order]
    ps = np.asarray(psfc, dtype="float64").reshape(N)

    P = np.repeat(p[:, None], N, axis=1)
    above = P <= ps[None, :] + 100.0                   # at/above ground (1 hPa slop)
    e = RH / 100.0 * _svp_pa(T)
    r = _mix_ratio(P, e)
    Tv_env = np.where(above, T * (1.0 + 0.608 * r / (1.0 + r)), np.nan)
    Td = _dewpoint_K(T, RH)
    th_e = np.where(above, _theta_e_K(T, P, r, _tlcl_K(T, Td)), np.nan)
    Zm = np.where(above, Z, np.nan)
    cols = np.arange(N)
    k_low = np.argmax(above, axis=0)                   # lowest valid level
    z_low = np.where(np.isfinite(Zm[k_low, cols]), Zm[k_low, cols], 0.0)

    def _ascent(T0, r0, p0, z0):
        return _ascent_profile(T0, r0, p0, z0, P, T, Tv_env, Zm)

    out = {}

    # --- SB parcel: the lowest above-ground level, lifted as it stands ----
    # NOT extrapolated down to psfc along a dry adiabat: at 25-hPa spacing
    # that level is within ~200 m of the ground, and under a nocturnal
    # inversion the extrapolation would invent a surface parcel several
    # degrees warmer than the model's own and hand back SBCAPE that isn't
    # there. The source line on the chart says which parcel this is.
    sbcape, sbcin, _n, _l, _e2 = _ascent(T[k_low, cols], r[k_low, cols],
                                         P[k_low, cols], z_low)
    out['sbcape'] = sbcape.reshape(ny, nx)
    out['sbcin'] = sbcin.reshape(ny, nx)

    # --- ML parcel: mean theta & r of the lowest 100 hPa -----------------
    in_ml = above & (P >= ps[None, :] - 10000.0)
    theta_all = T * (100000.0 / P) ** 0.2854
    nml = np.maximum(in_ml.sum(axis=0), 1)
    th_ml = np.where(in_ml, theta_all, 0.0).sum(axis=0) / nml
    r_ml = np.where(in_ml, r, 0.0).sum(axis=0) / nml
    T0 = th_ml * (ps / 100000.0) ** 0.2854
    tvp_ml, zlcl_ml = _lift_parcel(T0, r_ml, ps.copy(), z_low, P, T)
    cape, cin, _n, _l, _e2 = _parcel_areas(Zm, Tv_env, tvp_ml, zlcl_ml)
    out['mlcape'] = cape.reshape(ny, nx)
    out['mlcin'] = cin.reshape(ny, nx)
    # 0-3 km AGL CAPE ("3CAPE"): the SAME ML parcel, positive area capped at
    # 3 km above the lowest level — a low-level buoyancy / stretching proxy.
    out['cape3'] = _cape_below(Zm, Tv_env, tvp_ml, zlcl_ml,
                               z_low + 3000.0).reshape(ny, nx)

    # --- MU parcel: max theta-e in the lowest 300 hPa --------------------
    in_mu = above & (P >= ps[None, :] - 30000.0)
    k_mu = np.argmax(np.where(in_mu, th_e, -np.inf), axis=0)
    z0 = np.where(np.isfinite(Zm[k_mu, cols]), Zm[k_mu, cols], 0.0)
    mucape, mucin, ncape, _l, _e2 = _ascent(T[k_mu, cols], r[k_mu, cols],
                                            P[k_mu, cols], z0)
    out['mucape_calc'] = mucape.reshape(ny, nx)
    out['mucin'] = mucin.reshape(ny, nx)
    out['ncape'] = ncape.reshape(ny, nx)

    # --- DCAPE: min theta-e source in the 700-500 hPa layer --------------
    # (Evans & Doswell / MetPy convention — validated against
    # metpy.downdraft_cape in test_cape.py. High terrain: where the surface
    # is above 700 hPa the layer slides up to psfc .. psfc-200 hPa.)
    # Parcel = wet-bulb at the source (moist descent from the source's own
    # LCL), then pseudoadiabatic ODE descent through every grid level below
    # the source. Bolton inversion is NOT used here — see _moist_step.
    dc_bot = np.minimum(70000.0, ps)
    in_dc = above & (P <= dc_bot[None, :] + 1.0) & (P >= dc_bot[None, :] - 20000.0)
    k_dc = np.argmin(np.where(in_dc, th_e, np.inf), axis=0)
    T_src = T[k_dc, cols]
    Td_src = np.minimum(Td[k_dc, cols], T_src)
    p_src = P[k_dc, cols]
    Tlcl_s = _tlcl_K(T_src, Td_src)
    p_lcl_s = np.minimum(p_src * (Tlcl_s / T_src) ** (1.0 / 0.2854), p_src)
    Tw_src = _moist_step(Tlcl_s, p_lcl_s, p_src, nsub=6)   # wet-bulb at source
    # March downward level-by-level; each column activates at its own k_dc.
    Tp_dn = np.full((nlev, N), np.nan)
    Tp_dn[k_dc, cols] = Tw_src
    for k in range(nlev - 2, -1, -1):                  # toward higher pressure
        prev = Tp_dn[k + 1]
        active = np.isfinite(prev) & (k < k_dc)
        if active.any():
            stepped = _moist_step(np.where(active, prev, 273.0),
                                  p[k + 1], p[k], nsub=2)
            Tp_dn[k] = np.where(active, stepped, Tp_dn[k])
    below_src = above & (P >= p_src[None, :] - 1.0)
    Tdiff = np.where(below_src, T - Tp_dn, np.nan)
    dlnp = np.log(p[:-1] / p[1:])                      # 1-D, > 0
    dc = np.zeros(N)
    for k in range(nlev - 1):
        d0, d1 = Tdiff[k], Tdiff[k + 1]
        seg = np.isfinite(d0) & np.isfinite(d1)
        dc[seg] += 0.5 * (d0[seg] + d1[seg]) * _RD * dlnp[k]
    out['dcape'] = np.maximum(dc, 0.0).reshape(ny, nx)
    return out


# --- BULK WIND SHEAR ENGINE -----------------------------------------
# Fixed layers (sfc-1/3/6/8 km) are plain vector differences between the
# lowest above-ground isobaric level (~surface wind at RAP's 25-hPa
# spacing) and u/v interpolated to terrain + depth. Effective shear
# follows SPC (Thompson et al. 2007): the vector difference between the
# effective inflow base (lowest parcel with CAPE >= 100 J/kg and CIN >=
# -250 J/kg) and 50% of the depth up to the most-unstable parcel's
# equilibrium level. Validated against MetPy in test_shear.py.
MS_TO_KT = 1.94384


def _sorted_stack(p_lev, psfc, *fields):
    """Common shear-engine prep: sort levels bottom-up, flatten to (nlev, N)
    and NaN everything below ground (same psfc slop as the parcel engine).
    Returns (p_sorted, ps_flat, [masked fields])."""
    nlev = len(p_lev)
    order = np.argsort(np.asarray(p_lev, dtype='float64'))[::-1]
    p = np.asarray(p_lev, dtype='float64')[order]
    ps = np.asarray(psfc, dtype='float64').reshape(-1)
    above = p[:, None] <= ps[None, :] + 100.0
    out = []
    for f in fields:
        a = np.asarray(f, dtype='float64').reshape(nlev, ps.size)[order]
        out.append(np.where(above, a, np.nan))
    return p, ps, out


def _interp_uv_at_z(z_t, Zm, U, V):
    """u/v linearly interpolated in height to a per-column target (m MSL).
    Zm/U/V are (nlev, N) with NaN below ground; z_t is (N,). Targets below
    the lowest valid level clamp to it (the 'surface' wind); targets above
    the stack top clamp to the top level. NaN targets stay NaN."""
    nlev, N = Zm.shape
    u_out = np.full(N, np.nan)
    v_out = np.full(N, np.nan)
    for k in range(nlev - 1):
        z0, z1 = Zm[k], Zm[k + 1]
        hit = (np.isfinite(z0) & np.isfinite(z1) & (z1 > z0)
               & (z_t >= z0) & (z_t <= z1) & np.isnan(u_out))
        if not hit.any():
            continue
        w = (z_t - z0) / np.maximum(z1 - z0, 1.0)
        u_out[hit] = U[k][hit] + w[hit] * (U[k + 1][hit] - U[k][hit])
        v_out[hit] = V[k][hit] + w[hit] * (V[k + 1][hit] - V[k][hit])
    cols = np.arange(N)
    k_low = np.argmax(np.isfinite(Zm), axis=0)
    miss = np.isnan(u_out) & np.isfinite(z_t)
    lo = miss & (z_t <= np.where(np.isfinite(Zm[k_low, cols]),
                                 Zm[k_low, cols], -np.inf))
    u_out[lo] = U[k_low, cols][lo]
    v_out[lo] = V[k_low, cols][lo]
    hi = miss & np.isfinite(Zm[-1]) & (z_t >= Zm[-1])
    u_out[hi] = U[-1][hi]
    v_out[hi] = V[-1][hi]
    return u_out, v_out


def compute_bulk_shear(p_lev, U_in, V_in, Z_in, psfc, depths_m):
    """Fixed-layer bulk shear vectors from the isobaric wind stack.
    p_lev (nlev,) Pa; U/V/Z (nlev, ny, nx); psfc (ny, nx) Pa; depths_m an
    iterable of layer tops in metres AGL. Returns {depth: (du, dv)} in m/s
    on the (ny, nx) grid."""
    ny, nx = np.asarray(psfc).shape
    p, ps, (U, V, Zm) = _sorted_stack(p_lev, psfc, U_in, V_in, Z_in)
    cols = np.arange(ps.size)
    k_low = np.argmax(np.isfinite(Zm), axis=0)
    z_sfc = Zm[k_low, cols]
    u_sfc = U[k_low, cols]
    v_sfc = V[k_low, cols]
    out = {}
    for d in depths_m:
        ut, vt = _interp_uv_at_z(z_sfc + d, Zm, U, V)
        out[d] = ((ut - u_sfc).reshape(ny, nx), (vt - v_sfc).reshape(ny, nx))
    return out


def _eff_layer_scan(p_lev, T_in, RH_in, Z_in, psfc, scan=True):
    """Environment prep + the per-level parcel scan shared by the
    effective-layer products (effective shear, SCP/STP composites). A
    parcel is lifted from every isobaric level in the lowest 300 hPa; the
    effective base is the lowest with CAPE >= 100 J/kg and CIN >= -250
    J/kg, the top the last CONTIGUOUS level above it still meeting both (a
    later layer aloft never restarts it). Returns a dict of FLAT arrays:
    env stacks (p, P, T, r, th_e, Tv_env, Zm, above; (nlev, N)), ps/cols/
    k_low (N,), the scan results eff_base_z / eff_top_z / mu_el_z / mucape
    / mucin (N,), k_base / k_top (N, -1 = none), and shape=(ny, nx).
    scan=False skips the (expensive) per-level loop for callers that only
    need the prepared environment — the eff/MU fields come back NaN/-1."""
    nlev = len(p_lev)
    ny, nx = np.asarray(psfc).shape
    N = ny * nx
    order = np.argsort(np.asarray(p_lev, dtype='float64'))[::-1]
    p = np.asarray(p_lev, dtype='float64')[order]
    T = np.asarray(T_in, dtype='float64').reshape(nlev, N)[order]
    RH = np.clip(np.asarray(RH_in, dtype='float64').reshape(nlev, N)[order], 0.5, 100.0)
    Z = np.asarray(Z_in, dtype='float64').reshape(nlev, N)[order]
    ps = np.asarray(psfc, dtype='float64').reshape(N)
    P = np.repeat(p[:, None], N, axis=1)
    above = P <= ps[None, :] + 100.0
    e = RH / 100.0 * _svp_pa(T)
    r = _mix_ratio(P, e)
    Tv_env = np.where(above, T * (1.0 + 0.608 * r / (1.0 + r)), np.nan)
    Td = _dewpoint_K(T, RH)
    th_e = np.where(above, _theta_e_K(T, P, r, _tlcl_K(T, Td)), np.nan)
    Zm = np.where(above, Z, np.nan)
    cols = np.arange(N)
    k_low = np.argmax(above, axis=0)                   # lowest valid level

    in_src = above & (P >= ps[None, :] - 30000.0)      # MU search depth
    src_rows = np.nonzero(in_src.any(axis=1))[0]
    kmax = int(src_rows.max()) + 1 if (scan and src_rows.size) else 0
    cape_k = np.full((max(kmax, 1), N), np.nan)
    cin_k = np.full((max(kmax, 1), N), np.nan)
    el_k = np.full((max(kmax, 1), N), np.nan)
    for k in range(kmax):
        sel = in_src[k]
        if not sel.any():
            continue
        z0 = np.where(np.isfinite(Zm[k]), Zm[k], 0.0)
        cape, cin, _n, _l, el = _ascent_profile(T[k], r[k], P[k], z0,
                                                P, T, Tv_env, Zm)
        cape_k[k] = np.where(sel, cape, np.nan)
        cin_k[k] = np.where(sel, cin, np.nan)
        el_k[k] = np.where(sel, el, np.nan)

    ok = np.isfinite(cape_k) & (cape_k >= 100.0) & (cin_k >= -250.0)
    k_base = np.full(N, -1, dtype=int)
    k_top = np.full(N, -1, dtype=int)
    started = np.zeros(N, dtype=bool)
    ended = np.zeros(N, dtype=bool)
    for k in range(kmax):
        okk = ok[k]
        new = okk & ~started
        k_base[new] = k
        k_top[new] = k
        grow = okk & started & ~ended & (k_top == k - 1)
        k_top[grow] = k
        ended |= started & ~okk
        started |= okk
    has = k_base >= 0
    eff_base_z = np.where(has, Zm[np.maximum(k_base, 0), cols], np.nan)
    eff_top_z = np.where(has, Zm[np.maximum(k_top, 0), cols], np.nan)

    # MU parcel = max theta-e in the lowest 300 hPa; its EL/CAPE/CIN come
    # straight out of the same scan (every candidate was already lifted).
    k_mu = np.argmax(np.where(in_src[:max(kmax, 1)], th_e[:max(kmax, 1)],
                              -np.inf), axis=0)
    return {'p': p, 'P': P, 'T': T, 'r': r, 'th_e': th_e, 'Tv_env': Tv_env,
            'Zm': Zm, 'above': above, 'ps': ps, 'cols': cols, 'k_low': k_low,
            'k_base': k_base, 'k_top': k_top,
            'eff_base_z': eff_base_z, 'eff_top_z': eff_top_z,
            'mu_el_z': el_k[k_mu, cols], 'mucape': cape_k[k_mu, cols],
            'mucin': cin_k[k_mu, cols], 'shape': (ny, nx)}


def compute_effective_layer(p_lev, T_in, RH_in, Z_in, psfc):
    """SPC effective inflow layer + MU-parcel EL, vectorized (see
    _eff_layer_scan for the criteria). Returns dict(eff_base_z, eff_top_z,
    mu_el_z, mucape) — heights in geopotential metres MSL, NaN where no
    effective layer exists (Thompson et al. 2007)."""
    s = _eff_layer_scan(p_lev, T_in, RH_in, Z_in, psfc)
    ny, nx = s['shape']
    return {'eff_base_z': s['eff_base_z'].reshape(ny, nx),
            'eff_top_z': s['eff_top_z'].reshape(ny, nx),
            'mu_el_z': s['mu_el_z'].reshape(ny, nx),
            'mucape': s['mucape'].reshape(ny, nx)}


def compute_effective_shear(p_lev, T_in, RH_in, Z_in, psfc, U_in, V_in):
    """Effective bulk shear (SPC EBWD): vector wind difference between the
    effective inflow base and 50% of the depth from that base to the
    most-unstable parcel's EL. NaN where no effective inflow layer exists
    or the MU EL isn't meaningfully (>500 m) above the base.
    Returns (du, dv) in m/s plus the compute_effective_layer dict."""
    eff = compute_effective_layer(p_lev, T_in, RH_in, Z_in, psfc)
    ny, nx = np.asarray(psfc).shape
    p, ps, (U, V, Zm) = _sorted_stack(p_lev, psfc, U_in, V_in, Z_in)
    z_base = eff['eff_base_z'].reshape(-1)
    z_el = eff['mu_el_z'].reshape(-1)
    good = np.isfinite(z_base) & np.isfinite(z_el) & (z_el > z_base + 500.0)
    zb = np.where(good, z_base, np.nan)
    zt = np.where(good, z_base + 0.5 * (z_el - z_base), np.nan)
    ub, vb = _interp_uv_at_z(zb, Zm, U, V)
    ut, vt = _interp_uv_at_z(zt, Zm, U, V)
    return (ut - ub).reshape(ny, nx), (vt - vb).reshape(ny, nx), eff


def compute_mu_li(p_lev, T_in, RH_in, psfc):
    """Most-unstable Lifted Index (K, = °C difference): environment minus
    parcel temperature at 500 hPa for the max-theta-e parcel in the lowest
    300 hPa. Plain-T convention (no virtual correction) matching the
    classic LI / MetPy / SPC definition; negative = unstable. NaN where the
    source parcel sits at/above ~520 hPa (extreme terrain). Validated
    against MetPy in test_li.py."""
    nlev = len(p_lev)
    ny, nx = np.asarray(psfc).shape
    N = ny * nx
    order = np.argsort(np.asarray(p_lev, dtype='float64'))[::-1]
    p = np.asarray(p_lev, dtype='float64')[order]
    T = np.asarray(T_in, dtype='float64').reshape(nlev, N)[order]
    RH = np.clip(np.asarray(RH_in, dtype='float64').reshape(nlev, N)[order], 0.5, 100.0)
    ps = np.asarray(psfc, dtype='float64').reshape(N)
    P = np.repeat(p[:, None], N, axis=1)
    above = P <= ps[None, :] + 100.0
    e = RH / 100.0 * _svp_pa(T)
    r = _mix_ratio(P, e)
    Td = _dewpoint_K(T, RH)
    th_e = np.where(above, _theta_e_K(T, P, r, _tlcl_K(T, Td)), np.nan)
    cols = np.arange(N)
    in_mu = above & (P >= ps[None, :] - 30000.0)
    k_mu = np.argmax(np.where(in_mu, th_e, -np.inf), axis=0)
    T0, r0, p0 = T[k_mu, cols], r[k_mu, cols], P[k_mu, cols]
    Td0 = _dewpoint_from_r_K(p0, r0, T_cap=T0)
    Tlcl = _tlcl_K(T0, Td0)
    th0 = T0 * (100000.0 / p0) ** 0.2854
    p_lcl = p0 * (Tlcl / T0) ** (1.0 / 0.2854)
    k500 = int(np.argmin(np.abs(p - 50000.0)))
    T500 = T[k500]
    p500 = np.full(N, p[k500])
    Tp_wet = _pseudo_T(_theta_e_K(T0, p0, r0, Tlcl), p500, T500)
    Tp_dry = th0 * (p[k500] / 100000.0) ** 0.2854
    Tp = np.where(p_lcl >= p[k500], Tp_wet, Tp_dry)   # LCL below 500 -> moist
    li = np.where(p0 > 52000.0, T500 - Tp, np.nan)
    return li.reshape(ny, nx)


# --- SUPERCELL / SIG-TORNADO COMPOSITES -----------------------------
# Bunkers ID storm motion + storm-relative helicity feed the SPC-style
# composite parameters (Thompson et al. 2003/2012). Validated against
# MetPy (bunkers_storm_motion / storm_relative_helicity /
# significant_tornado / supercell_composite) in test_composites.py.
def _layer_mean_wind(Zm, U, V, z_bot, z_top):
    """Depth-weighted (trapezoidal) mean wind between two per-column height
    surfaces (m MSL); segment endpoints are interpolated, below-ground NaN
    levels are skipped. Returns (u_mean, v_mean), NaN where no overlap."""
    nlev, N = Zm.shape
    su = np.zeros(N); sv = np.zeros(N); sw = np.zeros(N)
    for k in range(nlev - 1):
        z0, z1 = Zm[k], Zm[k + 1]
        seg = (np.isfinite(z0) & np.isfinite(z1) & (z1 > z0)
               & np.isfinite(z_bot) & np.isfinite(z_top))
        lo = np.maximum(z0, z_bot)
        hi = np.minimum(z1, z_top)
        w = np.where(seg & (hi > lo), hi - lo, 0.0)
        if not (w > 0).any():
            continue
        f0 = np.where(seg, (lo - z0) / np.maximum(z1 - z0, 1.0), 0.0)
        f1 = np.where(seg, (hi - z0) / np.maximum(z1 - z0, 1.0), 0.0)
        u_lo = U[k] + f0 * (U[k + 1] - U[k]); u_hi = U[k] + f1 * (U[k + 1] - U[k])
        v_lo = V[k] + f0 * (V[k + 1] - V[k]); v_hi = V[k] + f1 * (V[k + 1] - V[k])
        su += np.where(w > 0, 0.5 * (u_lo + u_hi) * w, 0.0)
        sv += np.where(w > 0, 0.5 * (v_lo + v_hi) * w, 0.0)
        sw += w
    return (np.where(sw > 0, su / np.maximum(sw, 1e-6), np.nan),
            np.where(sw > 0, sv / np.maximum(sw, 1e-6), np.nan))


def _srh_layer(Zm, U, V, z_bot, z_top, cu, cv):
    """Storm-relative helicity (m^2/s^2) between two per-column height
    surfaces (m MSL) for storm motion (cu, cv) — MetPy's discrete form
    with interpolated layer endpoints. NaN where the layer is empty."""
    nlev, N = Zm.shape
    srh = np.zeros(N)
    any_seg = np.zeros(N, dtype=bool)
    for k in range(nlev - 1):
        z0, z1 = Zm[k], Zm[k + 1]
        seg = (np.isfinite(z0) & np.isfinite(z1) & (z1 > z0)
               & np.isfinite(z_bot) & np.isfinite(z_top))
        lo = np.maximum(z0, z_bot)
        hi = np.minimum(z1, z_top)
        use = seg & (hi > lo)
        if not use.any():
            continue
        f0 = (lo - z0) / np.maximum(z1 - z0, 1.0)
        f1 = (hi - z0) / np.maximum(z1 - z0, 1.0)
        u0 = U[k] + f0 * (U[k + 1] - U[k]); u1 = U[k] + f1 * (U[k + 1] - U[k])
        v0 = V[k] + f0 * (V[k + 1] - V[k]); v1 = V[k] + f1 * (V[k + 1] - V[k])
        term = (u1 - cu) * (v0 - cv) - (u0 - cu) * (v1 - cv)
        srh[use] += term[use]
        any_seg |= use
    return np.where(any_seg, srh, np.nan)


def compute_composites(p_lev, T_in, RH_in, Z_in, psfc, U_in, V_in, lat=None):
    """SPC-style supercell/tornado composite parameters, vectorized.

    Returns dict of (ny, nx) grids:
      scp     : effective-layer Supercell Composite, Bunkers right-mover
                (MUCAPE/1000 · ESRH/50 · EBWD-term · min(1, -40/MUCIN))
      scplm   : same for the left-mover (ESRH w.r.t. LM motion, sign
                flipped so favorable anticyclonic SRH counts positive)
      sigtor  : effective-layer Significant Tornado Parameter (Thompson
                2012: MLCAPE/1500 · LCL · ESRH/150 · EBWD · CIN terms;
                zeroed where the effective inflow base is off the ground)
      sigtorf : fixed-layer STP (Thompson 2003: SBCAPE/1500 · LCL ·
                0-1 km SRH/150 · 0-6 km shear term, no CIN weight)
      + ingredients (rm_u/rm_v/lm_u/lm_v, srh1, esrh, ebwd, sbcape,
      sblcl_agl, mlcape, mlcin, mllcl_agl, mucape, mucin) for tests.

    lat makes the kinematics hemisphere-aware: south of the equator the
    Bunkers deviation and the favorable-SRH sign flip, so 'scp' reads as
    the dynamically dominant (cyclonic) mover there and 'scplm' its
    mirror. EBWD-term clips: 0 below 10 m/s, capped at 1 above 20 m/s
    (SCP) / 0 below 12.5 m/s, capped at 1.5 above 30 m/s (STP)."""
    s = _eff_layer_scan(p_lev, T_in, RH_in, Z_in, psfc)
    ny, nx = s['shape']
    P, T, r, Zm = s['P'], s['T'], s['r'], s['Zm']
    Tv_env, above, ps = s['Tv_env'], s['above'], s['ps']
    cols, k_low = s['cols'], s['k_low']
    N = ps.size
    _p, _ps, (U, V) = _sorted_stack(p_lev, psfc, U_in, V_in)
    hemi = (np.where(np.asarray(lat, dtype='float64').reshape(-1) >= 0, 1.0, -1.0)
            if lat is not None else np.ones(N))

    # --- Bunkers ID storm motion (0-6 km mean wind ± 7.5 m/s across the
    # 0-6 km shear vector; deviation sign flips in the SH) --------------
    z_sfc = Zm[k_low, cols]
    u_sfc, v_sfc = U[k_low, cols], V[k_low, cols]
    u6, v6 = _interp_uv_at_z(z_sfc + 6000.0, Zm, U, V)
    um, vm = _layer_mean_wind(Zm, U, V, z_sfc, z_sfc + 6000.0)
    su, sv = u6 - u_sfc, v6 - v_sfc
    smag = np.maximum(np.hypot(su, sv), 1e-6)
    du, dv = 7.5 * hemi * sv / smag, -7.5 * hemi * su / smag
    rm_u, rm_v = um + du, vm + dv
    lm_u, lm_v = um - du, vm - dv

    # --- Helicity ------------------------------------------------------
    srh1 = _srh_layer(Zm, U, V, z_sfc, z_sfc + 1000.0, rm_u, rm_v)
    esrh = _srh_layer(Zm, U, V, s['eff_base_z'], s['eff_top_z'], rm_u, rm_v)
    esrh_lm = _srh_layer(Zm, U, V, s['eff_base_z'], s['eff_top_z'], lm_u, lm_v)

    # --- Effective bulk shear (base -> 50% of MU-parcel EL depth) -------
    good = (np.isfinite(s['eff_base_z']) & np.isfinite(s['mu_el_z'])
            & (s['mu_el_z'] > s['eff_base_z'] + 500.0))
    zb = np.where(good, s['eff_base_z'], np.nan)
    zt = np.where(good, s['eff_base_z'] + 0.5 * (s['mu_el_z'] - s['eff_base_z']), np.nan)
    ub, vb = _interp_uv_at_z(zb, Zm, U, V)
    ut, vt = _interp_uv_at_z(zt, Zm, U, V)
    ebwd = np.where(good, np.hypot(ut - ub, vt - vb), 0.0)

    # --- SB / ML parcels (CAPE, CIN, LCL height AGL) --------------------
    T0 = T[k_low, cols]; r0 = r[k_low, cols]; p0 = P[k_low, cols]
    z0 = np.where(np.isfinite(z_sfc), z_sfc, 0.0)
    sbcape, _sbcin, _n, _l, _e = _ascent_profile(T0, r0, p0, z0, P, T, Tv_env, Zm)
    sblcl = np.maximum(T0 - _tlcl_K(T0, _dewpoint_from_r_K(p0, r0, T_cap=T0)),
                       0.0) * (_CP_D / G)
    in_ml = above & (P >= ps[None, :] - 10000.0)
    theta_all = T * (100000.0 / P) ** 0.2854
    nml = np.maximum(in_ml.sum(axis=0), 1)
    th_ml = np.where(in_ml, theta_all, 0.0).sum(axis=0) / nml
    r_ml = np.where(in_ml, r, 0.0).sum(axis=0) / nml
    T0m = th_ml * (ps / 100000.0) ** 0.2854
    mlcape, mlcin, _n, _l, _e = _ascent_profile(T0m, r_ml, ps.copy(), z0,
                                                P, T, Tv_env, Zm)
    mllcl = np.maximum(T0m - _tlcl_K(T0m, _dewpoint_from_r_K(ps, r_ml, T_cap=T0m)),
                       0.0) * (_CP_D / G)

    # --- SPC term clipping + products -----------------------------------
    mucape = np.nan_to_num(s['mucape'], nan=0.0)
    mucin = np.nan_to_num(s['mucin'], nan=0.0)
    esrh_rm_fav = np.maximum(hemi * np.nan_to_num(esrh, nan=0.0), 0.0)
    esrh_lm_fav = np.maximum(-hemi * np.nan_to_num(esrh_lm, nan=0.0), 0.0)
    srh1_fav = np.maximum(hemi * np.nan_to_num(srh1, nan=0.0), 0.0)
    ebwd_scp = np.where(ebwd < 10.0, 0.0, np.clip(ebwd / 20.0, 0.0, 1.0))
    ebwd_stp = np.where(ebwd < 12.5, 0.0, np.clip(ebwd / 20.0, 0.0, 1.5))
    bwd6 = np.nan_to_num(np.hypot(su, sv), nan=0.0)
    bwd6_t = np.where(bwd6 < 12.5, 0.0, np.clip(bwd6 / 20.0, 0.0, 1.5))
    cin_w = np.where(mucin >= -40.0, 1.0, -40.0 / np.minimum(mucin, -1e-6))
    scp_base = mucape / 1000.0 * ebwd_scp * cin_w
    scp = scp_base * esrh_rm_fav / 50.0
    scplm = scp_base * esrh_lm_fav / 50.0

    lcl_t_ml = np.clip((2000.0 - mllcl) / 1000.0, 0.0, 1.0)
    cin_t_ml = np.clip((200.0 + mlcin) / 150.0, 0.0, 1.0)
    sfc_based = (s['k_base'] >= 0) & (s['k_base'] == k_low)
    sigtor = np.where(sfc_based,
                      mlcape / 1500.0 * lcl_t_ml * esrh_rm_fav / 150.0
                      * ebwd_stp * cin_t_ml, 0.0)
    lcl_t_sb = np.clip((2000.0 - sblcl) / 1000.0, 0.0, 1.0)
    sigtorf = sbcape / 1500.0 * lcl_t_sb * srh1_fav / 150.0 * bwd6_t

    out = {'scp': scp, 'scplm': scplm, 'sigtor': sigtor, 'sigtorf': sigtorf,
           'rm_u': rm_u, 'rm_v': rm_v, 'lm_u': lm_u, 'lm_v': lm_v,
           'srh1': srh1, 'esrh': esrh, 'ebwd': ebwd,
           'sbcape': sbcape, 'sblcl_agl': sblcl,
           'mlcape': mlcape, 'mlcin': mlcin, 'mllcl_agl': mllcl,
           'mucape': mucape, 'mucin': mucin}
    return {k: np.nan_to_num(v, nan=0.0).reshape(ny, nx)
            if k in ('scp', 'scplm', 'sigtor', 'sigtorf')
            else v.reshape(ny, nx) for k, v in out.items()}


RAP_CATALOG = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml'
GFS_CATALOG = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml'


def _maybe_normalize_lons(lon, lat, fields, extent):
    """GFS-style regular grids serve 0-360 longitudes; wrap/sort them for
    negative-convention extents (same rules as fetch_gfs_pwat). Curvilinear
    grids (RAP Lambert) are left untouched — sorting columns would scramble
    them; their lon values are already -180..180."""
    regular = np.allclose(lon[0, :], lon[-1, :], atol=1e-3)
    if not regular:
        return lon, lat, fields
    if extent[0] < 0:
        lon = np.where(lon > 180, lon - 360, lon)
        if not np.all(np.diff(lon[0, :]) > 0):
            order = np.argsort(lon[0, :])
            lon = lon[:, order]
            lat = lat[:, order]
            fields = [f[..., order] if f is not None else None for f in fields]
    return lon, lat, fields


def fetch_cape_layers(extent, catalog=RAP_CATALOG, valid_dt=None):
    """Model-native CAPE/CIN grids: surface (SB) + every pressure-difference
    layer the feed carries (RAP: 255-0 mb only; GFS: 90/180/255-0 mb).
    Returns {'lon','lat','sbcape','sbcin', 'layers': {depth_pa: (cape, cin)}}
    or None. valid_dt -> forecast step off the latest run (GFS adapters)."""
    logging.info("Fetching model CAPE/CIN layers"
                 + (f" (valid {valid_dt:%Y-%m-%d %H%MZ})" if valid_dt else "") + "...")
    try:
        import re as _re
        if valid_dt is None and ANALYSIS_DT is not None:
            valid_dt = ANALYSIS_DT   # --past archive hour via the Best series
            ncss = _tds_subset(catalog)
            ds_name = ''
        else:
            ds0 = latest_dataset(catalog)
            ncss = ds0.subset()
            ds_name = ds0.name
        q = ncss.query()
        q.lonlat_box(north=extent[3] + 1, south=extent[2] - 1,
                     east=extent[1] + 1, west=extent[0] - 1)
        q.accept('netcdf4')
        q.add_lonlat(True)
        q.variables('Convective_available_potential_energy_surface',
                    'Convective_available_potential_energy_pressure_difference_layer',
                    'Convective_inhibition_surface',
                    'Convective_inhibition_pressure_difference_layer')
        if valid_dt is not None:
            q.time(valid_dt.replace(tzinfo=None) if valid_dt.tzinfo else valid_dt)
        else:
            m = _re.search(r'(\d{8})_(\d{4})', ds_name)
            if m:
                q.time(datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M'))
        data = ncss.get_data(q)

        def grab(name):
            if name not in data.variables:
                return None
            v = np.ma.filled(data.variables[name][:], np.nan).squeeze()
            return v

        lat = grab('lat') if 'lat' in data.variables else grab('latitude')
        lon = grab('lon') if 'lon' in data.variables else grab('longitude')
        sb = grab('Convective_available_potential_energy_surface')
        sbcin = grab('Convective_inhibition_surface')
        if lat.ndim == 1:
            lon, lat = np.meshgrid(lon, lat)

        layers = {}
        lv = 'Convective_available_potential_energy_pressure_difference_layer'
        cv = 'Convective_inhibition_pressure_difference_layer'
        if lv in data.variables:
            var = data.variables[lv]
            cvar = data.variables.get(cv)
            layer_dim = next((d for d in var.dimensions if 'layer' in d.lower()), None)
            coord = data.variables[layer_dim] if layer_dim else None
            raw = np.ma.filled(var[:], np.nan)
            craw = np.ma.filled(cvar[:], np.nan) if cvar is not None else None
            while raw.ndim > 3:                    # drop time
                raw = raw[0]
                craw = craw[0] if craw is not None else None
            if raw.ndim == 2:                      # single layer squeezed
                raw = raw[None]
                craw = craw[None] if craw is not None else None
            depths = []
            if coord is not None:
                b = getattr(coord, 'bounds', None)
                if b and b in data.variables:
                    bb = np.ma.filled(data.variables[b][:], np.nan)
                    depths = [int(abs(bb[i, 0] - bb[i, 1])) for i in range(bb.shape[0])]
                else:                              # midpoint -> depth = 2x
                    depths = [int(2 * v) for v in np.atleast_1d(coord[:])]
            for i, d in enumerate(depths[:raw.shape[0]]):
                layers[d] = (raw[i], craw[i] if craw is not None else None)

        fields = [sb, sbcin] + [g for pair in layers.values() for g in pair]
        lon, lat, fields = _maybe_normalize_lons(lon, lat, fields, extent)
        sb, sbcin = fields[0], fields[1]
        it = iter(fields[2:])
        layers = {d: (next(it), next(it)) for d in layers}
        return {'lon': lon, 'lat': lat, 'sbcape': sb, 'sbcin': sbcin,
                'layers': layers}
    except Exception as e:
        logging.error(f"CAPE layer fetch failed: {e}")
        _drop_last_model()
        return None


def fetch_profile_stack(extent, catalog=RAP_CATALOG, valid_dt=None, stride=2,
                        want_thermo=True, want_winds=False):
    """Isobaric profiles + surface pressure for the parcel/shear engines, on
    a strided grid (13-km RAP / 0.25° GFS is overkill for these displays;
    stride=2 halves each dimension). want_thermo pulls T/RH (parcel engine),
    want_winds pulls u/v (shear engine) — kept separate so the shear-only
    fetch never pays for thermo. Requested variables are intersected with
    what the dataset actually carries (NCSS 400s the whole request on one
    absent name); feeds that post dewpoint instead of RH (HRRR NOAAPort)
    get RH reconstructed exactly from T + Td. Level sets can differ per
    variable (feeds vary), so they're intersected. Returns dict(p, T, RH,
    Z, U, V, psfc, lon, lat); unrequested stacks come back None. NOTE:
    callers doing parcel/EL math must check _profile_reaches — a stack that
    tops at 500 hPa (HRRR) fetches fine but can't support CAPE integrals."""
    logging.info("Fetching isobaric profile stack ("
                 + ("T/RH/" if want_thermo else "") + ("u/v/" if want_winds else "")
                 + "Z + psfc)"
                 + (f" (valid {valid_dt:%Y-%m-%d %H%MZ})" if valid_dt else "") + "...")
    try:
        import re as _re
        if valid_dt is None and ANALYSIS_DT is not None:
            valid_dt = ANALYSIS_DT   # --past archive hour via the Best series
            ncss = _tds_subset(catalog)
            ds_name = ''
        else:
            ds0 = latest_dataset(catalog)
            ncss = ds0.subset()
            ds_name = ds0.name
        q = ncss.query()
        q.lonlat_box(north=extent[3] + 1, south=extent[2] - 1,
                     east=extent[1] + 1, west=extent[0] - 1)
        q.accept('netcdf4')
        q.add_lonlat(True)
        # Intersect the wish list with what the dataset ACTUALLY carries —
        # NCSS 400s the ENTIRE request if any one variable is absent (the
        # HRRR isobaric-RH case). Feeds that post dewpoint instead of RH
        # (HRRR NOAAPort) get RH reconstructed exactly from T + Td below.
        avail = set(getattr(ncss, 'variables', []) or [])
        want = {'Z': 'Geopotential_height_isobaric'}
        if want_thermo:
            want['T'] = 'Temperature_isobaric'
            want['RH'] = 'Relative_humidity_isobaric'
        if want_winds:
            want['U'] = 'u-component_of_wind_isobaric'
            want['V'] = 'v-component_of_wind_isobaric'
        rh_from_td = False
        if avail:
            if want_thermo and 'Relative_humidity_isobaric' not in avail:
                if 'Dewpoint_temperature_isobaric' in avail:
                    want['RH'] = 'Dewpoint_temperature_isobaric'
                    rh_from_td = True
                    logging.info("    No isobaric RH on this feed; fetching "
                                 "dewpoint and reconstructing RH from T + Td.")
                else:
                    logging.error("This model's data has no humidity or "
                                  "dewpoint on the upper-air levels, so the "
                                  "temperature/moisture profile this chart "
                                  "needs can't be built. Switch the model "
                                  "to GFS or NAM.")
                    return None
            missing = [v for v in want.values() if v not in avail]
            if missing or 'Pressure_surface' not in avail:
                logging.error("Profile stack unavailable on this feed "
                              f"(missing: "
                              + ", ".join(missing
                                          + ([] if 'Pressure_surface' in avail
                                             else ['Pressure_surface'])) + ").")
                return None
        q.variables('Pressure_surface', *want.values())
        if stride and stride > 1:
            q.add_query_parameter(horizStride=int(stride))
        if valid_dt is not None:
            q.time(valid_dt.replace(tzinfo=None) if valid_dt.tzinfo else valid_dt)
        else:
            m = _re.search(r'(\d{8})_(\d{4})', ds_name)
            if m:
                q.time(datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M'))
        data = ncss.get_data(q)

        def coord_of(vname):
            v = data.variables[vname]
            iso = next(d for d in v.dimensions if 'isobaric' in d.lower())
            return np.atleast_1d(np.ma.filled(data.variables[iso][:], np.nan)), v

        # Pa vs hPa guard
        def to_pa(p):
            return p * 100.0 if np.nanmax(p) < 2000 else p

        coords = {k: coord_of(v) for k, v in want.items()}
        plevs = {k: to_pa(pv) for k, (pv, _v) in coords.items()}
        common = None
        for pv in plevs.values():
            s = set(np.round(pv, 0))
            common = s if common is None else common & s
        common = sorted(common, reverse=True)
        common = [c for c in common if c >= 10000.0]      # troposphere only

        def stack(k):
            pv, v = coords[k]
            idx = [int(np.argmin(np.abs(plevs[k] - c))) for c in common]
            a = np.ma.filled(v[:], np.nan).squeeze()
            if a.ndim == 4:
                a = a[0]
            return a[idx]

        stacks = {k: stack(k) for k in want}
        if rh_from_td:
            # Exact RH from T + Td (Bolton 1980) — same reconstruction the
            # upper-air forecast path uses for this feed.
            t_k, td_k = stacks['T'], stacks['RH']
            es = 6.112 * np.exp(17.67 * (t_k - 273.15) / (t_k - 29.65))
            e = 6.112 * np.exp(17.67 * (td_k - 273.15) / (td_k - 29.65))
            stacks['RH'] = np.clip(100.0 * e / np.maximum(es, 1e-6), 0.0, 105.0)
        psfc = np.ma.filled(data.variables['Pressure_surface'][:], np.nan).squeeze()
        lat = np.ma.filled(data.variables['lat' if 'lat' in data.variables
                                          else 'latitude'][:], np.nan).squeeze()
        lon = np.ma.filled(data.variables['lon' if 'lon' in data.variables
                                          else 'longitude'][:], np.nan).squeeze()
        if lat.ndim == 1:
            lon, lat = np.meshgrid(lon, lat)
        keys = list(stacks)
        fields = [stacks[k] for k in keys] + [psfc]
        lon, lat, fields = _maybe_normalize_lons(lon, lat, fields, extent)
        stacks = dict(zip(keys, fields[:-1]))
        return {'p': np.asarray(common, dtype='float64'),
                'T': stacks.get('T'), 'RH': stacks.get('RH'),
                'Z': stacks['Z'], 'U': stacks.get('U'), 'V': stacks.get('V'),
                'psfc': fields[-1], 'lon': lon, 'lat': lat}
    except Exception as e:
        logging.error(f"Profile stack fetch failed: {e}")
        _drop_last_model()
        return None


def _profile_reaches(prof, need_pa, what):
    """Parcel/shear math silently truncates when the profile stack stops
    short (a CAPE integral ending at 500 hPa misses most of the positive
    area; an 'effective' EL search never finds the EL). Refuse loudly
    instead of rendering a plausible-looking wrong chart."""
    top = float(np.nanmin(np.asarray(prof['p'], dtype='float64')))
    if top > need_pa:
        logging.error(f"{what}: this model's data stops at "
                      f"{int(top / 100)} mb, and this chart needs it up to "
                      f"{int(need_pa / 100)} mb. Switch the model to GFS "
                      f"or NAM.")
        return False
    return True


# --- CAPE chart styling / renderer ----------------------------------
def get_cape_cmap():
    """SPC-mesoanalysis-flavored CAPE ramp: pale green -> green -> yellow ->
    orange -> red -> magenta -> violet."""
    anchors = [
        (0.00, '#d9f0d3'), (0.12, '#8fd08f'), (0.28, '#38a800'),
        (0.42, '#ffff73'), (0.55, '#ffaa00'), (0.68, '#ff2a00'),
        (0.82, '#d4009f'), (1.00, '#7a0fbf'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_cape', anchors, N=256)


CAPE_KINDS = {
    'sbcape': dict(levels=[100, 250, 500, 750, 1000, 1500, 2000, 2500, 3000,
                           4000, 5000, 6000, 7000],
                   label='SBCAPE (J/kg)', mask=100.0, fmt='%.0f'),
    'mlcape': dict(levels=[100, 250, 500, 750, 1000, 1500, 2000, 2500, 3000,
                           4000, 5000],
                   label='MLCAPE (J/kg)', mask=100.0, fmt='%.0f'),
    'mucape': dict(levels=[100, 250, 500, 750, 1000, 1500, 2000, 2500, 3000,
                           4000, 5000, 6000, 7000],
                   label='MUCAPE (J/kg)', mask=100.0, fmt='%.0f'),
    'ncape':  dict(levels=[0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40],
                   label='NCAPE (J/kg/m)', mask=0.05, fmt='%.2f'),
    'dcape':  dict(levels=[200, 400, 600, 800, 1000, 1200, 1400, 1600, 2000],
                   label='DCAPE (J/kg)', mask=200.0, fmt='%.0f'),
    # 0-3 km AGL mixed-layer CAPE ("3CAPE") — low-level buoyancy; values are
    # an order smaller than full-column CAPE, so its own finer ramp.
    'cape3':  dict(levels=[25, 50, 100, 150, 200, 250, 300, 400, 500],
                   label='0-3 km MLCAPE (J/kg)', mask=25.0, fmt='%.0f'),
    # Supercell/tornado composites ride the same renderer (masked fill on
    # the SPC-ish ramp); computed by compute_composites.
    'scp':     dict(levels=[0.5, 1, 2, 4, 6, 8, 12, 16, 20],
                    label='Right-Moving Supercell Composite (SCP)',
                    mask=0.5, fmt='%.1f'),
    'scplm':   dict(levels=[0.5, 1, 2, 4, 6, 8, 12, 16, 20],
                    label='Left-Moving Supercell Composite (SCP)',
                    mask=0.5, fmt='%.1f'),
    'sigtor':  dict(levels=[0.25, 0.5, 1, 2, 3, 4, 6, 8, 10],
                    label='Effective-Layer Significant Tornado (STP)',
                    mask=0.25, fmt='%.2f'),
    'sigtorf': dict(levels=[0.25, 0.5, 1, 2, 3, 4, 6, 8, 10],
                    label='Fixed-Layer Significant Tornado (STP)',
                    mask=0.25, fmt='%.2f'),
    # CAPE + effective-shear combo charts (CAPE fill, EBWD barb overlay).
    'mueshear': dict(levels=[100, 250, 500, 750, 1000, 1500, 2000, 2500,
                             3000, 4000, 5000, 6000, 7000],
                     label='MUCAPE (J/kg)', mask=100.0, fmt='%.0f'),
    'mleshear': dict(levels=[100, 250, 500, 750, 1000, 1500, 2000, 2500,
                             3000, 4000, 5000],
                     label='MLCAPE (J/kg)', mask=100.0, fmt='%.0f'),
    'sbshear':  dict(levels=[100, 250, 500, 750, 1000, 1500, 2000, 2500,
                             3000, 4000, 5000, 6000, 7000],
                     label='SBCAPE (J/kg)', mask=100.0, fmt='%.0f'),
}


def render_cape_chart(grid_x, grid_y, field, kind, valid_date, title, file_tag,
                      cin=None, src_line=None, smooth_sigma=1.0,
                      barbs=None, barb_note=None):
    """Shared CAPE-family renderer: masked fill on the FrostByte base map,
    optional CIN overlay (dashed blue -25 / hatched <= -100 J/kg), optional
    wind/shear barb overlay (barbs=(u_kt, v_kt), grid-aware thinning, with
    a barb_note legend chip), max-value stamp, glass header + colorbar.
    Frames to the module EXTENT (sectors and adapters come free).

    The CIN overlay is CLIPPED to the CAPE fill footprint: inhibition over
    ground with no buoyancy has nothing to inhibit, and drawing it there
    buries the terrain/roads under hatching across half the map (worst on
    the small-magnitude fills — 3CAPE's 25 J/kg mask leaves a sparse fill
    while MLCIN blankets the whole capped West)."""
    if field is None:
        logging.error(f"{kind} chart aborted: no field.")
        return None
    spec = CAPE_KINDS[kind]
    fld = np.ma.filled(np.asarray(field, dtype='float64'), np.nan)
    if smooth_sigma and smooth_sigma > 0:
        fld = _nan_gaussian(fld, smooth_sigma)
    show = np.where(fld >= spec['mask'], fld, np.nan)

    # Band under the map for the CIN key, reserved whenever inhibition was
    # HANDED to us -- whether any of it survives the fill-footprint clip isn't
    # known until it is drawn, and a chart that ends up uncapped just carries a
    # slightly deeper bottom margin.
    _fig_size, _map_rect = (key_plate(EXTENT) if cin is not None
                            else (SFC_FIG_IN, list(SFC_MAP_RECT)))
    fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
    _tray = add_map_glass_tray(fig, ax)

    cf = ax.contourf(grid_x, grid_y, show, levels=spec['levels'],
                     cmap=get_cape_cmap(), transform=ccrs.PlateCarree(),
                     extend='max', alpha=0.85, zorder=1.5)
    cl = ax.contour(grid_x, grid_y, show, levels=spec['levels'][::2],
                    colors='black', linewidths=0.6, alpha=0.5,
                    transform=ccrs.PlateCarree(), zorder=2.0)

    cin_drawn = False
    if cin is not None:
        cin_f = _nan_gaussian(np.ma.filled(np.asarray(cin, dtype='float64'),
                                           np.nan), smooth_sigma)
        # Clip to the fill footprint -- see the docstring. `show` is already
        # NaN wherever CAPE fell under spec['mask'], so it IS the footprint.
        cin_f = np.where(np.isfinite(show), cin_f, np.nan)
        cin_drawn = bool(np.isfinite(cin_f).any() and (cin_f <= -25.0).any())
        # hatch strong inhibition, dash the -25 rim
        hf = ax.contourf(grid_x, grid_y, cin_f, levels=[-9999, -100, -25],
                         colors='none', hatches=['xxx', '..'],
                         transform=ccrs.PlateCarree(), zorder=2.1)
        try:
            hf.set_edgecolor('#1E90FF'); hf.set_linewidth(0.0)
        except Exception:
            for c in getattr(hf, 'collections', []):
                c.set_edgecolor('#1E90FF'); c.set_linewidth(0.0)
        ccin = ax.contour(grid_x, grid_y, cin_f, levels=[-100, -25],
                          colors='#1E90FF', linewidths=1.2, linestyles='--',
                          transform=ccrs.PlateCarree(), zorder=2.2)
        ccin.set_path_effects([pe.Stroke(linewidth=2.2, foreground='black'), pe.Normal()])

    if barbs is not None:
        bu, bv = barbs
        dxg = float(np.nanmedian(np.abs(np.diff(grid_x, axis=1))))
        skip = max(2, int(round((EXTENT[1] - EXTENT[0]) / 20.0 / max(dxg, 1e-6))))
        b = ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                     np.ma.masked_invalid(bu[::skip, ::skip]),
                     np.ma.masked_invalid(bv[::skip, ::skip]),
                     transform=ccrs.PlateCarree(), length=BARB_LEN, color='white',
                     linewidth=BARB_LW, zorder=2.5)
        try:
            b.set_path_effects([pe.Stroke(linewidth=1.8, foreground='black'),
                                pe.Normal()])
        except Exception:
            pass
        if barb_note:
            ax.text(0.992, 0.012, barb_note, transform=ax.transAxes,
                    fontsize=9, color='white', fontweight='bold', va='bottom',
                    ha='right', zorder=10,
                    path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                                  pe.Normal()],
                    bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                              boxstyle='round,pad=0.3', alpha=0.85))

    reset_label_anchors()
    draw_major_cities(ax)

    # CIN key -- the dash/hatch conventions mean nothing unspoken. Only built
    # when inhibition actually survived the fill-footprint clip, so charts
    # with an uncapped warm sector don't carry a legend for absent contours.
    # (Drawn below the map, after the header — see the draw_key_band call.)
    cin_handles = []
    if cin_drawn:
        import matplotlib.lines as mlines
        import matplotlib.patches as mpatches
        cin_handles = [
            mlines.Line2D([], [], color='#1E90FF', lw=1.4, linestyle='--',
                          path_effects=[pe.Stroke(linewidth=2.6, foreground='black'),
                                        pe.Normal()],
                          label='CIN −25 / −100 J/kg'),
            mpatches.Patch(facecolor='none', edgecolor='#1E90FF', hatch='..',
                           linewidth=0.0, label='−25 to −100 J/kg (capped)'),
            mpatches.Patch(facecolor='none', edgecolor='#1E90FF', hatch='xxx',
                           linewidth=0.0, label='≤ −100 J/kg (strong cap)'),
        ]

    # max-value stamp (inside the frame)
    inframe = ((grid_x >= EXTENT[0]) & (grid_x <= EXTENT[1]) &
               (grid_y >= EXTENT[2]) & (grid_y <= EXTENT[3]))
    vals = np.where(inframe, fld, np.nan)
    if np.isfinite(vals).any():
        vmax = float(np.nanmax(vals))
        note = f"Max: {spec['fmt'] % vmax} {spec['label'].split('(')[1].rstrip(')')}"
        if src_line:
            note = f"{src_line}   |   {note}"
        ax.text(0.008, 0.012, note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    draw_glass_map_header(fig, title, valid_date.strftime('%d %B %Y %H:%MZ'),
                          x0=_map_rect[0], width=_map_rect[2], tray=_tray,
                          badge_text="FROSTBYTE", ax=ax)
    draw_key_band(fig, ax, cin_handles, 'Convective Inhibition', fontsize=8)
    add_clean_colorbar(fig, ax, cf, spec['label'])

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{valid_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


def _closest_layer(layers, depth_pa):
    """Pick the layer whose depth is nearest depth_pa; None if empty."""
    if not layers:
        return None, None
    d = min(layers, key=lambda k: abs(k - depth_pa))
    return d, layers[d]


def generate_cape_map(kind, catalog=RAP_CATALOG, valid_dt=None, title=None,
                      file_tag=None, model_label='RAP Analysis'):
    """One entry point for all five CAPE products, reused verbatim by the
    GFS adapters (catalog/valid_dt/model_label swapped).

    SB/MU/ML prefer the model's OWN layer fields — those are computed on the
    model's native levels at full vertical resolution, which no isobaric
    reconstruction can match. When the feed carries no suitable layer (RAP's
    NOAAPort feed has only 255-0 mb, so its 'mixed layer' is 255 hPa deep;
    the NAM 3 km nest has no NCSS collection at all), they fall through to
    compute_parcel_fields off the isobaric stack rather than refusing. The
    chart's source line always names which of the two produced it."""
    valid = valid_dt or analysis_stamp()
    if kind in ('sbcape', 'mucape', 'mlcape'):
        data = fetch_cape_layers(EXTENT, catalog=catalog, valid_dt=valid_dt)
        layers = (data or {}).get('layers') or {}
        fld = cin = src = None
        if kind == 'sbcape' and data:
            fld, cin = data['sbcape'], data['sbcin']
            src = f"{model_label.split(' ')[0]} surface-based parcel"
        elif kind == 'mucape':
            d, pair = _closest_layer(layers, 25500.0)
            if pair is not None:
                fld, cin = pair
                src = (f"{model_label.split(' ')[0]} {int(d/100)}-0 mb layer "
                       f"(most-unstable parcel)")
        elif kind == 'mlcape':
            # Only a genuinely shallow layer counts as "mixed layer" (GFS:
            # 90-0 mb). A 255-0 mb layer is a different parcel wearing the
            # same name, so that falls through to the computed 100-hPa ML.
            d, pair = _closest_layer(layers, 9000.0)
            if pair is not None and d <= 12000:
                fld, cin = pair
                src = f"{model_label.split(' ')[0]} {int(d/100)}-0 mb mixed layer"
        if fld is not None:
            # NOTE: draw_glass_map_header applies sector_title() itself.
            return render_cape_chart(data['lon'], data['lat'], fld, kind, valid,
                                     title, file_tag, cin=cin, src_line=src)
    # computed products
    prof = fetch_profile_stack(EXTENT, catalog=catalog, valid_dt=valid_dt)
    if not prof:
        return None
    if not _profile_reaches(prof, 30000.0, kind):
        return None
    out = compute_parcel_fields(prof['p'], prof['T'], prof['RH'],
                                prof['Z'], prof['psfc'])
    src = {'sbcape': 'Computed: lowest above-ground level parcel · virtual-T corrected',
           'mucape': 'Computed: max-θe parcel, lowest 300 hPa · virtual-T corrected',
           'mlcape': 'Computed: 100-hPa mixed-layer parcel · virtual-T corrected',
           'ncape': 'Computed: MU CAPE / (EL−LFC depth)',
           'dcape': 'Computed: min θe 700-500 hPa · pseudoadiabatic descent',
           'cape3': 'Computed: 100-hPa ML parcel · positive area 0-3 km AGL'}[kind]
    # CIN overlay pairs with the parcel the fill was lifted from: the ML
    # parcel for mlcape/cape3 (cape3 IS that parcel, just truncated at 3 km),
    # the MU parcel for ncape (which is normalized off its own LFC→EL depth).
    # dcape is deliberately absent — a descending parcel has no ascent to
    # inhibit, so CIN carries no meaning there.
    cin = out.get({'sbcape': 'sbcin', 'mucape': 'mucin', 'mlcape': 'mlcin',
                   'cape3': 'mlcin', 'ncape': 'mucin'}.get(kind))
    # compute_parcel_fields names the computed MU field 'mucape_calc' —
    # the charts normally plot the model's own, so the computed one is
    # deliberately not allowed to shadow it.
    fld = out['mucape_calc'] if kind == 'mucape' else out[kind]
    return render_cape_chart(prof['lon'], prof['lat'], fld, kind, valid,
                             title, file_tag, cin=cin, src_line=src)


# --- TROPOSPHERIC DUCTING (VHF/UHF radio propagation) ---------------
def get_tropo_cmap():
    """Refraction ramp: steel/teal through the superrefraction greens and
    yellows into hot trapping reds/magenta — reads differently from both
    the CAPE and shear ramps so the radio product stands on its own."""
    anchors = [
        (0.00, '#3d5a80'), (0.14, '#2e8ba8'), (0.28, '#27a884'),
        (0.42, '#7ec850'), (0.55, '#ffff73'), (0.68, '#ffaa00'),
        (0.82, '#ff2a00'), (1.00, '#d4009f'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_tropo', anchors, N=256)


# Refractivity-lapse bands (DI = -dN/dz, N-units/km). Standard atmosphere
# sits near 40; 79+ is superrefraction, 157+ traps (duct). Bean & Dutton
# (1966) thresholds — the same ladder Hepburn-style tropo charts bin on.
TROPO_SPEC = dict(levels=[55, 70, 79, 100, 120, 140, 157, 200, 260, 330, 420],
                  label='Refractivity Lapse  −dN/dz (N-units/km)',
                  mask=55.0, fmt='%.0f', duct=157.0)


def compute_ducting_index(p, T, RH, Z, psfc, depth_pa=20000.0):
    """Max refractivity lapse (-dN/dz, N-units/km) across the boundary-layer
    isobaric layers: N = 77.6 P/T + 3.73e5 e/T^2 (P, e in hPa; T in K;
    Bean & Dutton 1966). A layer counts when its bottom level is above
    ground (P <= psfc + 100, the parcel-engine convention) and within
    depth_pa (~2 km) of the surface, so terrain columns use their own
    ladder instead of below-ground fiction. Columns with no qualifying
    layer come back NaN."""
    p = np.asarray(p, dtype='float64')
    nlev = p.size
    Tc = T - 273.15
    es = 6.112 * np.exp(17.67 * Tc / (Tc + 243.5))     # Bolton, hPa
    e = es * np.clip(RH, 0.0, 100.0) / 100.0
    p3 = p[:, None, None] / 100.0                      # hPa
    N = 77.6 * p3 / T + 3.73e5 * e / T ** 2
    di = np.full(psfc.shape, np.nan)
    for k in range(nlev - 1):                          # k: lower level (p desc)
        above = p[k] <= psfc + 100.0
        shallow = p[k] >= psfc - depth_pa
        dz = (Z[k + 1] - Z[k]) / 1000.0                # km
        with np.errstate(invalid='ignore', divide='ignore'):
            lapse = np.where(dz > 0.05, -(N[k + 1] - N[k]) / dz, np.nan)
        lapse = np.where(above & shallow, lapse, np.nan)
        di = np.fmax(di, lapse)
    return di


def render_tropo_chart(grid_x, grid_y, field, valid_date, title, file_tag,
                       src_line=None, smooth_sigma=1.0):
    """Ducting-index renderer on the FrostByte base map: masked fill,
    emphasized dashed trapping contour at -157 N/km, max-value stamp,
    glass header + colorbar. Frames to the module EXTENT (sectors and
    adapters come free)."""
    if field is None:
        logging.error("tropo chart aborted: no field.")
        return None
    spec = TROPO_SPEC
    fld = np.ma.filled(np.asarray(field, dtype='float64'), np.nan)
    if smooth_sigma and smooth_sigma > 0:
        fld = _nan_gaussian(fld, smooth_sigma)
    show = np.where(fld >= spec['mask'], fld, np.nan)

    fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
    _tray = add_map_glass_tray(fig, ax)

    cf = ax.contourf(grid_x, grid_y, show, levels=spec['levels'],
                     cmap=get_tropo_cmap(), transform=ccrs.PlateCarree(),
                     extend='max', alpha=0.85, zorder=1.5)
    ax.contour(grid_x, grid_y, show, levels=spec['levels'][::2],
               colors='black', linewidths=0.6, alpha=0.5,
               transform=ccrs.PlateCarree(), zorder=2.0)
    # trapping threshold: anything inside this rim bends harder than Earth
    # curvature — a duct
    cd = ax.contour(grid_x, grid_y, show, levels=[spec['duct']],
                    colors='#FF40FF', linewidths=1.6, linestyles='--',
                    transform=ccrs.PlateCarree(), zorder=2.2)
    cd.set_path_effects([pe.Stroke(linewidth=2.8, foreground='black'),
                         pe.Normal()])
    ax.text(0.992, 0.012, 'magenta dash: trapping (duct) ≥157 N/km',
            transform=ax.transAxes, fontsize=9, color='white',
            fontweight='bold', va='bottom', ha='right', zorder=10,
            path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                          pe.Normal()],
            bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                      boxstyle='round,pad=0.3', alpha=0.85))

    reset_label_anchors()
    draw_major_cities(ax)

    inframe = ((grid_x >= EXTENT[0]) & (grid_x <= EXTENT[1]) &
               (grid_y >= EXTENT[2]) & (grid_y <= EXTENT[3]))
    vals = np.where(inframe, fld, np.nan)
    if np.isfinite(vals).any():
        vmax = float(np.nanmax(vals))
        note = f"Max: {spec['fmt'] % vmax} N-units/km"
        if src_line:
            note = f"{src_line}   |   {note}"
        ax.text(0.008, 0.012, note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    draw_glass_map_header(fig, title, valid_date.strftime('%d %B %Y %H:%MZ'),
                          x0=0.08, width=0.86, tray=_tray,
                          badge_text="FROSTBYTE", ax=ax)
    add_clean_colorbar(fig, ax, cf, spec['label'])

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{valid_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


def generate_tropo_map(kind='tropo', catalog=RAP_CATALOG, valid_dt=None,
                       title=None, file_tag=None, model_label='RAP Analysis'):
    """Tropospheric ducting index off the isobaric T/RH/Z stack, reused by
    the forecast engine and GFS adapters (catalog/valid_dt/model_label
    swapped). HRRR's NOAAPort feed has no isobaric RH — fails cleanly
    there, same as the parcel products."""
    valid = valid_dt or analysis_stamp()
    stride = 2 if (EXTENT[1] - EXTENT[0]) > 40 else 1
    prof = fetch_profile_stack(EXTENT, catalog=catalog, valid_dt=valid_dt,
                               stride=stride, want_thermo=True,
                               want_winds=False)
    if not prof:
        return None
    di = compute_ducting_index(prof['p'], prof['T'], prof['RH'],
                               prof['Z'], prof['psfc'])
    src = (f"Computed: max −dN/dz, sfc→~2 km AGL "
           f"({model_label.split(' ')[0]} isobaric T/RH/Z)")
    return render_tropo_chart(prof['lon'], prof['lat'], di, valid,
                              title, file_tag, src_line=src)


# --- BULK SHEAR chart styling / renderer ----------------------------
def get_shear_cmap():
    """Kinematics ramp for bulk shear: pale steel -> blue -> teal -> green
    -> yellow -> orange -> red -> magenta (distinct from the CAPE ramp so
    the two families read differently at a glance)."""
    anchors = [
        (0.00, '#d3e3f4'), (0.14, '#8ab6e4'), (0.28, '#3f7fcf'),
        (0.42, '#2aa198'), (0.55, '#5fc84d'), (0.68, '#ffe066'),
        (0.80, '#ff9a00'), (0.91, '#ff2a00'), (1.00, '#c800c8'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_shear', anchors, N=256)


SHEAR_KINDS = {
    'eshear': dict(depth=None,
                   levels=[20, 25, 30, 35, 40, 45, 50, 60, 70, 80],
                   label='Effective Bulk Shear (kt)', mask=20.0, fmt='%.0f'),
    'shear1': dict(depth=1000.0,
                   levels=[10, 15, 20, 25, 30, 35, 40, 45, 50, 60],
                   label='Sfc-1 km Bulk Shear (kt)', mask=10.0, fmt='%.0f'),
    'shear3': dict(depth=3000.0,
                   levels=[15, 20, 25, 30, 35, 40, 45, 50, 60, 70],
                   label='Sfc-3 km Bulk Shear (kt)', mask=15.0, fmt='%.0f'),
    'shear6': dict(depth=6000.0,
                   levels=[20, 25, 30, 35, 40, 45, 50, 60, 70, 80],
                   label='Sfc-6 km Bulk Shear (kt)', mask=20.0, fmt='%.0f'),
    'shear8': dict(depth=8000.0,
                   levels=[25, 30, 35, 40, 45, 50, 60, 70, 80, 90],
                   label='Sfc-8 km Bulk Shear (kt)', mask=25.0, fmt='%.0f'),
}


def render_shear_chart(grid_x, grid_y, mag_kt, kind, valid_date, title,
                       file_tag, du_kt=None, dv_kt=None, src_line=None,
                       smooth_sigma=1.0):
    """Shared bulk-shear renderer: masked magnitude fill + shear-vector
    barbs on the FrostByte base map, max-value stamp, glass header +
    colorbar. Frames to the module EXTENT (sectors and the forecast charts
    come free) and saves via save_map_buf."""
    if mag_kt is None:
        logging.error(f"{kind} chart aborted: no field.")
        return None
    spec = SHEAR_KINDS[kind]
    fld = np.ma.filled(np.asarray(mag_kt, dtype='float64'), np.nan)
    if smooth_sigma and smooth_sigma > 0:
        fld = _nan_gaussian(fld, smooth_sigma)
    show = np.where(fld >= spec['mask'], fld, np.nan)

    fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
    _tray = add_map_glass_tray(fig, ax)

    cf = ax.contourf(grid_x, grid_y, show, levels=spec['levels'],
                     cmap=get_shear_cmap(), transform=ccrs.PlateCarree(),
                     extend='max', alpha=0.85, zorder=1.5)
    ax.contour(grid_x, grid_y, show, levels=spec['levels'][::2],
               colors='black', linewidths=0.6, alpha=0.5,
               transform=ccrs.PlateCarree(), zorder=2.0)

    if du_kt is not None and dv_kt is not None:
        # Grid-aware thinning (unlike sector_barb_skip, which assumes the
        # fixed blend-grid res): the shear stack rides each model's native
        # strided grid (RAP ~0.3°, GFS 0.5°), so aim for ~20 barbs across
        # the frame whatever the spacing.
        dx = float(np.nanmedian(np.abs(np.diff(grid_x, axis=1))))
        skip = max(1, int(round((EXTENT[1] - EXTENT[0]) / 20.0 / max(dx, 1e-6))))
        # White over the shear charts' dark terrain/ocean, black-rimmed so the
        # barb still reads where a pale shear fill sits under it.
        barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                            np.ma.masked_invalid(du_kt[::skip, ::skip]),
                            np.ma.masked_invalid(dv_kt[::skip, ::skip]),
                            transform=ccrs.PlateCarree(), length=BARB_LEN,
                            color='white', linewidth=BARB_LW, zorder=2.5),
                   'white')

    reset_label_anchors()
    draw_major_cities(ax)

    # max-value stamp (inside the frame)
    inframe = ((grid_x >= EXTENT[0]) & (grid_x <= EXTENT[1]) &
               (grid_y >= EXTENT[2]) & (grid_y <= EXTENT[3]))
    vals = np.where(inframe, fld, np.nan)
    if np.isfinite(vals).any():
        vmax = float(np.nanmax(vals))
        note = f"Max: {spec['fmt'] % vmax} {spec['label'].split('(')[1].rstrip(')')}"
        if src_line:
            note = f"{src_line}   |   {note}"
        ax.text(0.008, 0.012, note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    draw_glass_map_header(fig, title, valid_date.strftime('%d %B %Y %H:%MZ'),
                          x0=0.08, width=0.86, tray=_tray,
                          badge_text="FROSTBYTE", ax=ax)
    add_clean_colorbar(fig, ax, cf, spec['label'])

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{valid_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


def generate_shear_map(kind, catalog=RAP_CATALOG, valid_dt=None, title=None,
                       file_tag=None, model_label='RAP Analysis'):
    """One entry point for the five bulk-shear products (sfc-1/3/6/8 km +
    SPC effective shear), reused by the forecast charts (catalog/valid_dt/
    model_label swapped). All come from the isobaric u/v/Z stack; effective
    shear additionally runs the T/RH parcel scan, which HRRR's NOAAPort
    feed can't supply (no isobaric RH) — it fails cleanly there."""
    valid = valid_dt or analysis_stamp()
    spec = SHEAR_KINDS[kind]
    # Full-resolution grid on mesoscale sectors (same span test as
    # blend_grid_res) — the stride-2 stack reads blocky at sector zooms.
    stride = 2 if (EXTENT[1] - EXTENT[0]) > 40 else 1
    prof = fetch_profile_stack(EXTENT, catalog=catalog, valid_dt=valid_dt,
                               stride=stride,
                               want_thermo=(kind == 'eshear'), want_winds=True)
    if not prof:
        return None
    if kind == 'eshear' and not _profile_reaches(prof, 30000.0, 'eshear'):
        return None
    if kind == 'eshear':
        du, dv, _eff = compute_effective_shear(prof['p'], prof['T'], prof['RH'],
                                               prof['Z'], prof['psfc'],
                                               prof['U'], prof['V'])
        src = 'Computed: eff. inflow base (CAPE≥100, CIN≥-250) → 50% of MU-parcel EL'
    else:
        d = spec['depth']
        du, dv = compute_bulk_shear(prof['p'], prof['U'], prof['V'], prof['Z'],
                                    prof['psfc'], [d])[d]
        src = (f"Computed: lowest model level → +{d / 1000:g} km AGL "
               f"({model_label.split(' ')[0]} isobaric winds)")
    mag = np.hypot(du, dv) * MS_TO_KT
    return render_shear_chart(prof['lon'], prof['lat'], mag, kind, valid,
                              title, file_tag, du * MS_TO_KT, dv * MS_TO_KT,
                              src_line=src)


# --- MOST-UNSTABLE LIFTED INDEX chart -------------------------------
def get_li_cmap():
    """Instability ramp for negative LI: pale yellow at 0 deepening through
    orange and red to violet at the most unstable values."""
    anchors = [
        (0.00, '#7a0fbf'), (0.20, '#d4009f'), (0.45, '#ff2a00'),
        (0.70, '#ffaa00'), (0.88, '#ffe066'), (1.00, '#fdf5b0'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_li', anchors, N=256)


LI_LEVELS = [-14, -12, -10, -8, -6, -4, -2, 0]
LI_BARB_850 = '#3FD9FF'      # cyan 850 mb barbs
LI_BARB_500 = '#FFFFFF'      # white 500 mb barbs


def render_muli_chart(grid_x, grid_y, li, valid_date, title, file_tag,
                      u850=None, v850=None, u500=None, v500=None,
                      src_line=None, smooth_sigma=1.0):
    """MU Lifted Index renderer: unstable (LI <= 0) fill + interleaved
    850 mb (cyan) / 500 mb (white) wind barbs on the FrostByte base map.
    Frames to the module EXTENT (sectors come free)."""
    if li is None:
        logging.error("muli chart aborted: no field.")
        return None
    fld = np.ma.filled(np.asarray(li, dtype='float64'), np.nan)
    if smooth_sigma and smooth_sigma > 0:
        fld = _nan_gaussian(fld, smooth_sigma)
    show = np.where(fld <= 0.0, fld, np.nan)

    fig = plt.figure(figsize=(18, 11), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE
    _tray = add_map_glass_tray(fig, ax)

    cf = ax.contourf(grid_x, grid_y, show, levels=LI_LEVELS,
                     cmap=get_li_cmap(), transform=ccrs.PlateCarree(),
                     extend='min', alpha=0.85, zorder=1.5)
    ax.contour(grid_x, grid_y, show, levels=LI_LEVELS[::2],
               colors='black', linewidths=0.6, alpha=0.5,
               transform=ccrs.PlateCarree(), zorder=2.0)

    # Dual-level barbs, BOTH ANCHORED AT THE SAME POINT so the two levels share
    # a barb head and you read the directional change between them at a glance
    # -- the way the skew-T's hodograph stacks its 1/6 km AGL barbs. (They used
    # to ride a half-skip offset from each other, which put the same grid
    # point's two winds a half-cell apart and left them looking unrelated.)
    dx = float(np.nanmedian(np.abs(np.diff(grid_x, axis=1))))
    skip = max(2, int(round((EXTENT[1] - EXTENT[0]) / 20.0 / max(dx, 1e-6))))
    for uu, vv, color in ((u850, v850, LI_BARB_850),
                          (u500, v500, LI_BARB_500)):
        if uu is None or vv is None:
            continue
        b = ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                     np.ma.masked_invalid(uu[::skip, ::skip]),
                     np.ma.masked_invalid(vv[::skip, ::skip]),
                     transform=ccrs.PlateCarree(), length=BARB_LEN, color=color,
                     linewidth=BARB_LW, zorder=2.5)
        barb_style(b, color)

    reset_label_anchors()
    draw_major_cities(ax)

    # min-value stamp (most unstable inside the frame) + barb color key
    inframe = ((grid_x >= EXTENT[0]) & (grid_x <= EXTENT[1]) &
               (grid_y >= EXTENT[2]) & (grid_y <= EXTENT[3]))
    vals = np.where(inframe, fld, np.nan)
    if np.isfinite(vals).any():
        note = f"Min LI: {np.nanmin(vals):.0f} °C"
        if src_line:
            note = f"{src_line}   |   {note}"
        ax.text(0.008, 0.012, note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))
    for i, (txt, color) in enumerate((("500 mb wind", LI_BARB_500),
                                      ("850 mb wind", LI_BARB_850))):
        ax.text(0.992, 0.012 + i * 0.034, txt, transform=ax.transAxes,
                fontsize=9, color=color, fontweight='bold', va='bottom',
                ha='right', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.3', alpha=0.85))

    draw_glass_map_header(fig, title, valid_date.strftime('%d %B %Y %H:%MZ'),
                          x0=0.08, width=0.86, tray=_tray,
                          badge_text="FROSTBYTE", ax=ax)
    add_clean_colorbar(fig, ax, cf, 'Most-Unstable Lifted Index (°C)')

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{file_tag}_{valid_date.strftime('%Y%m%d_%H%MZ')}.png"))
    save_map_buf(buf, out_path)
    return out_path


def generate_muli_map(catalog=RAP_CATALOG, valid_dt=None, title=None,
                      file_tag=None, model_label='RAP Analysis'):
    """Most-unstable Lifted Index + 850/500 mb winds, all from one
    isobaric-stack fetch. Same signature family as generate_cape_map /
    generate_shear_map, so forecast charts or the GFS adapters could reuse
    it with a catalog swap if ever wanted (needs isobaric T+RH -> not
    HRRR's NOAAPort feed)."""
    valid = valid_dt or analysis_stamp()
    stride = 2 if (EXTENT[1] - EXTENT[0]) > 40 else 1
    prof = fetch_profile_stack(EXTENT, catalog=catalog, valid_dt=valid_dt,
                               stride=stride, want_thermo=True, want_winds=True)
    if not prof:
        return None
    if not _profile_reaches(prof, 50000.0, 'muli'):
        return None
    li = compute_mu_li(prof['p'], prof['T'], prof['RH'], prof['psfc'])
    p = prof['p']
    k850 = int(np.argmin(np.abs(p - 85000.0)))
    k500 = int(np.argmin(np.abs(p - 50000.0)))
    # 850 winds are extrapolated fiction under high terrain; blank the barbs
    # where the surface sits above ~870 hPa.
    grounded = prof['psfc'] >= 87000.0
    u850 = np.where(grounded, prof['U'][k850], np.nan) * MS_TO_KT
    v850 = np.where(grounded, prof['V'][k850], np.nan) * MS_TO_KT
    u500 = prof['U'][k500] * MS_TO_KT
    v500 = prof['V'][k500] * MS_TO_KT
    src = (f"Computed: max-θe parcel in lowest 300 hPa lifted to 500 hPa "
           f"({model_label.split(' ')[0]} profiles)")
    return render_muli_chart(prof['lon'], prof['lat'], li, valid, title,
                             file_tag, u850, v850, u500, v500, src_line=src)


COMP_SRC_LINES = {
    'scp': 'Computed: MUCAPE/1000 · ESRH/50 · EBWD · −40/MUCIN — Bunkers right-mover',
    'scplm': 'Computed: MUCAPE/1000 · ESRH/50 · EBWD · −40/MUCIN — Bunkers left-mover',
    'sigtor': 'Computed: eff-layer STP — MLCAPE/1500 · LCL · ESRH/150 · EBWD · CIN (Thompson 2012)',
    'sigtorf': 'Computed: fixed STP — SBCAPE/1500 · LCL · 0-1 km SRH/150 · 0-6 km shear (Thompson 2003)',
}


def generate_composite_map(kind, catalog=RAP_CATALOG, valid_dt=None, title=None,
                           file_tag=None, model_label='RAP Analysis'):
    """Supercell Composite (RM/LM) and Significant Tornado (effective/fixed)
    maps from one isobaric-stack fetch, rendered with the CAPE-family
    styling. Same signature family as generate_cape_map, so the forecast
    charts and GFS adapters reuse it with a catalog swap (needs isobaric
    T+RH+winds — not HRRR's NOAAPort feed). Hemisphere-aware via lat."""
    valid = valid_dt or analysis_stamp()
    stride = 2 if (EXTENT[1] - EXTENT[0]) > 40 else 1
    prof = fetch_profile_stack(EXTENT, catalog=catalog, valid_dt=valid_dt,
                               stride=stride, want_thermo=True, want_winds=True)
    if not prof:
        return None
    if not _profile_reaches(prof, 30000.0, kind):
        return None
    out = compute_composites(prof['p'], prof['T'], prof['RH'], prof['Z'],
                             prof['psfc'], prof['U'], prof['V'],
                             lat=prof['lat'])
    return render_cape_chart(prof['lon'], prof['lat'], out[kind], kind, valid,
                             title, file_tag, cin=None,
                             src_line=COMP_SRC_LINES[kind])


def generate_cape_shear_map(kind, catalog=RAP_CATALOG, valid_dt=None,
                            title=None, file_tag=None,
                            model_label='RAP Analysis'):
    """CAPE + bulk-shear combo charts: MUCAPE ('mueshear') or 100-hPa ML
    CAPE ('mleshear') fill with effective-shear barbs (inflow base → 50%
    of the MU-parcel EL depth; absent barbs = no effective layer), or the
    fixed-layer pairing SBCAPE + sfc-6 km shear ('sbshear' — SB parcels
    belong with fixed layers, hence no eff-shear variant). One isobaric-
    stack fetch; same signature family as generate_cape_map, reusable by
    the forecast charts and GFS adapters (needs isobaric T+RH+winds — not
    HRRR's NOAAPort feed)."""
    valid = valid_dt or analysis_stamp()
    stride = 2 if (EXTENT[1] - EXTENT[0]) > 40 else 1
    prof = fetch_profile_stack(EXTENT, catalog=catalog, valid_dt=valid_dt,
                               stride=stride, want_thermo=True, want_winds=True)
    if not prof:
        return None
    if not _profile_reaches(prof, 30000.0, kind):
        return None
    s = _eff_layer_scan(prof['p'], prof['T'], prof['RH'], prof['Z'],
                        prof['psfc'], scan=(kind != 'sbshear'))
    ny, nx = s['shape']
    _p, _ps, (U, V) = _sorted_stack(prof['p'], prof['psfc'],
                                    prof['U'], prof['V'])
    P, T, Zm = s['P'], s['T'], s['Zm']
    cols, k_low = s['cols'], s['k_low']
    z_sfc = Zm[k_low, cols]
    z0 = np.where(np.isfinite(z_sfc), z_sfc, 0.0)
    if kind == 'sbshear':
        # fixed pairing: SB parcel CAPE + sfc-6 km bulk shear
        ut, vt = _interp_uv_at_z(z_sfc + 6000.0, Zm, U, V)
        du = ((ut - U[k_low, cols]) * MS_TO_KT).reshape(ny, nx)
        dv = ((vt - V[k_low, cols]) * MS_TO_KT).reshape(ny, nx)
        cape, _c, _n, _l, _e = _ascent_profile(T[k_low, cols], s['r'][k_low, cols],
                                               P[k_low, cols], z0,
                                               P, T, s['Tv_env'], Zm)
        src = 'Computed: SB parcel CAPE fill · barbs = sfc → 6 km AGL bulk shear'
        note = 'Sfc-6 km Shear (kt)'
    else:
        good = (np.isfinite(s['eff_base_z']) & np.isfinite(s['mu_el_z'])
                & (s['mu_el_z'] > s['eff_base_z'] + 500.0))
        zb = np.where(good, s['eff_base_z'], np.nan)
        zt = np.where(good, s['eff_base_z'] + 0.5 * (s['mu_el_z'] - s['eff_base_z']), np.nan)
        ub, vb = _interp_uv_at_z(zb, Zm, U, V)
        ut, vt = _interp_uv_at_z(zt, Zm, U, V)
        du = ((ut - ub) * MS_TO_KT).reshape(ny, nx)
        dv = ((vt - vb) * MS_TO_KT).reshape(ny, nx)
        note = 'Eff. Bulk Shear (kt)'
        if kind == 'mleshear':
            r, above, ps = s['r'], s['above'], s['ps']
            in_ml = above & (P >= ps[None, :] - 10000.0)
            theta_all = T * (100000.0 / P) ** 0.2854
            nml = np.maximum(in_ml.sum(axis=0), 1)
            th_ml = np.where(in_ml, theta_all, 0.0).sum(axis=0) / nml
            r_ml = np.where(in_ml, r, 0.0).sum(axis=0) / nml
            T0m = th_ml * (ps / 100000.0) ** 0.2854
            cape, _c, _n, _l, _e = _ascent_profile(T0m, r_ml, ps.copy(), z0,
                                                   P, T, s['Tv_env'], Zm)
            src = 'Computed: 100-hPa ML CAPE fill · barbs = eff. inflow base → 50% MU-EL shear'
        else:
            cape = np.nan_to_num(s['mucape'], nan=0.0)
            src = 'Computed: MUCAPE (max-θe parcel) fill · barbs = eff. inflow base → 50% MU-EL shear'
    return render_cape_chart(prof['lon'], prof['lat'], cape.reshape(ny, nx),
                             kind, valid, title, file_tag, cin=None,
                             src_line=src, barbs=(du, dv), barb_note=note)


# ====================================================================
# --- NWS OUTLOOK CHARTS: SPC convective d1-3, WPC excessive rain
#     (ERO) d1-3, SPC fire weather d1.  CONUS + --sector zooms.
# ====================================================================
# Sources (probed 2026-07-14):
#  * SPC convective: the .lyr.geojson per day carries LABEL/LABEL2 AND the
#    official fill/stroke hex per feature — colors ride the data.
#  * WPC ERO: no geojson on wpc.ncep.noaa.gov; served from the NOAA IDP
#    vector MapServer (hazards/wpc_precip_hazards, layers 0-2 = Day 1-3).
#    Category = 'dn' 1-4; colors below are the service renderer's own.
#  * SPC fire: the old day1firewx_cat.lyr.geojson is DEAD (404) — the
#    fire_weather/SPC_firewx MapServer replaces it. Layer 1 = Day-1 wind/RH
#    categorical (dn 5/8/10 = Elevated/Critical/Extreme), layer 2 = Day-1
#    dry thunderstorm (dn 5/8 = Isolated/Scattered), drawn as a hatched
#    overlay since it legitimately overlaps the wind/RH areas.
_NOAA_VECTOR = 'https://mapservices.weather.noaa.gov/vector/rest/services'

SPC_CONV_CATS = {   # LABEL -> (long label, fallback fill, rank)
    'TSTM': ('General Thunderstorms', '#C1E9C1', 1),
    'MRGL': ('Marginal (1/5)',        '#66A366', 2),
    'SLGT': ('Slight (2/5)',          '#FFE066', 3),
    'ENH':  ('Enhanced (3/5)',        '#FFA366', 4),
    'MDT':  ('Moderate (4/5)',        '#E06666', 5),
    'HIGH': ('High (5/5)',            '#EE99EE', 6),
}
WPC_ERO_CATS = {    # dn -> (label, fill, rank); the service renderer's colors
    1: ('Marginal (≥5%)',  '#38A800', 1),
    2: ('Slight (≥15%)',   '#FFFE00', 2),
    3: ('Moderate (≥40%)', '#F50000', 3),
    4: ('High (≥70%)',     '#FF69C5', 4),
}
SPC_FIRE_CATS = {   # dn -> (label, fill, rank); FrostByte GA-map convention
    5:  ('Elevated', '#FFB90F', 1),
    8:  ('Critical', '#FF0000', 2),
    10: ('Extreme',  '#FF00FF', 3),
}
SPC_FIRE_DRYT = {   # dn -> (label, edge color) — hatched overlay, no fill cut
    5: ('Iso Dry T-storm', '#A0522D'),
    8: ('Sct Dry T-storm', '#CD853F'),
}
# SPC probabilistic hazard outlooks (day{N}otlk_{torn|hail|wind}.lyr.geojson
# days 1-2; day3otlk_prob = combined any-severe). Probability contours carry
# their own fill hex like the categorical product; the fallback ladders below
# are SPC's standard colors. Hatched overlays, fire-chart style: CIG* tornado
# conditional-intensity groups ride the main file, but SIGN (significant
# severe) lives in COMPANION files — day{N}otlk_sig{torn|hail|wind|prob} —
# whose no-area state is one empty-LABEL feature. GOTCHA (2026-07-18): the
# sig files can run MONTHS stale (last touched 2026-03, around the CIG
# product change), so their VALID must match the main product's VALID or
# the overlay is dropped — a stale sig area once painted a phantom hatch
# over Texas on a Minnesota severe day.
SPC_PROB_HAZARDS = {   # kind -> (name, prob fallback fills, SIGN legend label)
    'torn': ('Tornado', {0.02: '#79BA7A', 0.05: '#BD998A', 0.10: '#FFEB7F',
                         0.15: '#FF7F7F', 0.30: '#FF7FFF', 0.45: '#B08FDF',
                         0.60: '#7F7FFF'}, 'Sig Tornado (EF2+)'),
    'hail': ('Hail', {0.05: '#C5A392', 0.15: '#FFEB7F', 0.30: '#FF7F7F',
                      0.45: '#FF7FFF', 0.60: '#B08FDF'}, 'Sig Hail (≥2 in)'),
    'wind': ('Wind', {0.05: '#C5A392', 0.15: '#FFEB7F', 0.30: '#FF7F7F',
                      0.45: '#FF7FFF', 0.60: '#B08FDF'}, 'Sig Wind (≥65 kt)'),
    'prob': ('Severe Weather', {0.05: '#C5A392', 0.15: '#FFEB7F',
                                0.30: '#FF7F7F', 0.45: '#FF7FFF',
                                0.60: '#B08FDF'}, 'Sig Severe (≥10%)'),
}
_OUTLOOK_HATCH = True   # --no-hatch / the GUI switch clears this: outlook
                        # charts then skip every hatched overlay (SIGN, CIG,
                        # fire dry-thunder, categorical sig-severe).
_OUTLOOK_CITIES = True  # --no-cities clears this: the SPC-issued outlook
                        # charts then skip the impacted-cities table under
                        # the map.
_HAZARD_RADAR = False   # --radar sets this: the CONUS/sector WWA and Mesoscale
                        # Discussions products then underlay live MRMS
                        # reflectivity beneath their polygons.


def _outlook_json(url):
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    return r.json()


def _geojson_polys(geom):
    """GeoJSON geometry dict -> list of valid shapely Polygons."""
    if not geom:
        return []
    if geom.get('type') == 'Polygon':
        rings_list = [geom['coordinates']]
    elif geom.get('type') == 'MultiPolygon':
        rings_list = geom['coordinates']
    else:
        return []
    polys = []
    for rings in rings_list:
        try:
            p = Polygon(rings[0], rings[1:])
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty:
                polys.append(p)
        except Exception:
            continue
    return polys


def _shapely_to_path(poly):
    """Shapely Polygon (with holes) -> matplotlib Path."""
    from matplotlib.path import Path as MplPath
    verts, codes = [], []
    for ring in [poly.exterior] + list(poly.interiors):
        xy = np.asarray(ring.coords)
        verts.extend(xy)
        codes.extend([MplPath.MOVETO] + [MplPath.LINETO] * (len(xy) - 2)
                     + [MplPath.CLOSEPOLY])
    return MplPath(verts, codes)


def _extent_box():
    """Shapely box of the ACTIVE map frame (module EXTENT — sector-aware)."""
    from shapely.geometry import box as _box
    return _box(EXTENT[0], EXTENT[2], EXTENT[1], EXTENT[3])


def _exclusive_outlook_bands(by_key, cat_table):
    """Union each category's polygons and cut every HIGHER-ranked category out
    of the lower ones (categorical outlooks nest, so a plain alpha fill would
    stack and muddy). ``by_key`` maps category key -> [shapely polys];
    ``cat_table`` maps key -> (label, color, rank). Returns [(key, label,
    color, rank, geom)] sorted low->high rank, empties dropped. Shared by the
    band painter and the city-impact table so both agree on which single band
    'owns' any given point."""
    from shapely.ops import unary_union
    keys = sorted(by_key, key=lambda k: cat_table[k][2])
    unions = {}
    for k in keys:
        try:
            unions[k] = unary_union(by_key[k]).buffer(0)
        except Exception:
            continue
    bands = []
    for i, k in enumerate(keys):
        area = unions.get(k)
        if area is None:
            continue
        for k2 in keys[i + 1:]:
            try:
                area = area.difference(unions[k2])
            except Exception:
                pass
        if area.is_empty:
            continue
        label, color, rank = cat_table[k]
        bands.append((k, label, color, rank, area))
    return sorted(bands, key=lambda b: b[3])


def _draw_outlook_bands(ax, by_key, cat_table, fill_alpha=0.45, frame=None):
    """Fill each exclusive risk band (see _exclusive_outlook_bands) + solid
    rim. Returns the list of (rank, label, color) actually drawn, sorted by
    rank. Bands that never enter the frame (module EXTENT unless a shapely
    ``frame`` is passed — the CPC insets pass their own panel boxes) are
    skipped entirely, so each frame's legend contribution only lists
    categories visible in it."""
    from matplotlib.patches import PathPatch
    if frame is None:
        frame = _extent_box()
    drawn = []
    for _k, label, color, rank, area in _exclusive_outlook_bands(by_key, cat_table):
        if not area.intersects(frame):
            continue
        geoms = [area] if area.geom_type == 'Polygon' else list(getattr(area, 'geoms', []))
        any_drawn = False
        for g in geoms:
            if getattr(g, 'is_empty', True) or g.geom_type != 'Polygon':
                continue
            ax.add_patch(PathPatch(_shapely_to_path(g), transform=ccrs.PlateCarree(),
                                   facecolor=mcolors.to_rgba(color, fill_alpha),
                                   edgecolor=color, linewidth=2.0 if rank >= 3 else 1.5,
                                   zorder=3.2 + rank * 0.03))
            any_drawn = True
        if any_drawn:
            drawn.append((rank, label, color))
    return sorted(drawn)


# --- SPC-style impacted-cities table (under the SPC outlook charts) --------
# Mirrors the population-impact listing under SPC's own outlook maps: one row
# per in-frame risk band, highest first, naming the larger population centers
# whose HIGHEST category is that band (the exclusive cut means a city inside
# a Moderate never re-lists under the surrounding Slight). City source is
# sat.cities filtered to the US entries (the new 'st' state tags), ranked by
# metro population — so the table names exactly the cities the map labels.
_CT_LABEL_W = 2.85      # inches: chip + category-label column width
_CT_LINE_H = 0.245      # inches per wrapped city line
_CT_CAPTION_H = 0.34    # inches: caption + hairline rule
_CT_CITY_FS = 10.5      # city-list font size (pt)
_CT_CAPTION_TOP_IN = 0.10   # clear air above the caption (see the `y` in
                            # _draw_outlook_city_table) -- the table block's
                            # top edge, which the risk key's band sits above


def _fmt_metro_pop(p):
    return (f"≈ {p / 1e6:.1f}M metro pop" if p >= 1e6
            else f"≈ {p / 1e3:.0f}K metro pop")


def _city_row(label, color, hits, max_names, hatch=None, ftint=0.0):
    """One table row: cities ranked by metro population, 'Name ST' formatted
    (names that already carry their state — 'Portland ME' — aren't doubled)."""
    hits = sorted(hits, key=lambda c: -c.get('pop', 0))
    names = []
    for c in hits[:max_names]:
        n, st = c['name'], c['st']
        names.append(n if (n == st or n.endswith(' ' + st)) else f"{n} {st}")
    return {'label': label, 'color': color, 'hatch': hatch, 'ftint': ftint,
            'names': names, 'more': max(len(hits) - max_names, 0),
            'pop': sum(c.get('pop', 0) for c in hits)}


def _outlook_city_rows(by_key, cat_table, overlays=None, max_names=12):
    """Build the impact rows for the active frame, highest risk first. Skips
    general-thunder (TSTM) like SPC's own impact table — it would list half
    the country — and the tornado-CIG overlays (they only restate the sig
    areas); sig-severe + dry-thunder overlays DO contribute rows. Every band
    that made the map keeps a row even with no metro inside, so the table
    always mirrors the legend."""
    try:
        import sat
    except Exception as e:
        logging.warning(f"City table skipped (sat import failed: {e})")
        return []
    from shapely.geometry import Point
    frame = _extent_box()
    cand = []
    for c in sat.cities:
        if not c.get('st'):
            continue                      # US entries only, SPC-style
        pt = Point(c['lon'], c['lat'])
        if frame.covers(pt):
            cand.append((c, pt))
    rows = []
    for key, label, color, _rank, area in reversed(
            _exclusive_outlook_bands(by_key, cat_table)):
        if key == 'TSTM' or not area.intersects(frame):
            continue
        rows.append(_city_row(label, color,
                              [c for c, pt in cand if area.covers(pt)],
                              max_names))
    for item in (overlays or []):
        label, color, polys = item[:3]
        if 'CIG' in str(label):
            continue
        inframe = [g for g in polys if g.intersects(frame)]
        if not inframe:
            continue
        rows.append(_city_row(
            label, color,
            [c for c, pt in cand if any(g.covers(pt) for g in inframe)],
            max_names,
            hatch=item[3] if len(item) > 3 else '//',
            ftint=item[4] if len(item) > 4 else 0.0))
    return rows


def _layout_city_table(rows):
    """Pre-measure the impact table (wrap each city list at whole-name
    boundaries, sum row heights) BEFORE the figure exists, so
    generate_outlook_map can stretch the canvas by the returned height. The
    wrap width comes from the drawn map's width, which for the equal-aspect
    PlateCarree axes is exactly min(box width, box height * extent aspect)
    of the shared 15.48x9.46in outlook map box."""
    aspect = (EXTENT[1] - EXTENT[0]) / max(EXTENT[3] - EXTENT[2], 1e-6)
    map_w = min(15.48, 9.46 * aspect)
    text_w = max(map_w - _CT_LABEL_W - 0.15, 3.0)
    chars = max(int(text_w / (_CT_CITY_FS * 0.55 / 72.0)), 28)
    height = _CT_CAPTION_H
    for r in rows:
        toks = list(r['names'])
        if r['more']:
            toks.append(f"+{r['more']} more")
        lines, cur = [], ''
        for tok in toks:
            trial = f"{cur}, {tok}" if cur else tok
            if cur and len(trial) > chars:
                lines.append(cur + ',')
                cur = tok
            else:
                cur = trial
        lines.append(cur if cur else 'no major population centers in this area')
        r['lines'] = lines
        r['h'] = max(0.44, len(lines) * _CT_LINE_H + 0.06) + 0.12
        height += r['h']
    return {'rows': rows, 'height': height + 0.16, 'map_w': map_w}


def _draw_outlook_city_table(fig, ax, tbl):
    """Render the pre-measured impact table into the figure's bottom strip,
    x-aligned to the drawn map frame (ax position after the equal-aspect
    settle — the same trick the glass header uses). All figure coords; the
    post-save row compactor closes whatever gap the map leaves above it."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle
    fw, fh = fig.get_size_inches()
    try:
        ax.apply_aspect()
        x0 = ax.get_position().x0 * fw
    except Exception as e:
        logging.warning(f"City table ax-alignment failed, using margin: {e}")
        x0 = 0.08 * fw
    xf, yf = (lambda xi: xi / fw), (lambda yi: yi / fh)
    y = tbl['height'] + _CT_CAPTION_TOP_IN   # table top edge, inches above bottom
    fig.text(xf(x0), yf(y), "LARGER POPULATION CENTERS BY RISK AREA",
             color=GLASS_ACCENT, fontsize=10, fontweight='bold',
             ha='left', va='top', zorder=33)
    fig.add_artist(Line2D([xf(x0), xf(x0 + tbl['map_w'])],
                          [yf(y - _CT_CAPTION_H + 0.10)] * 2,
                          transform=fig.transFigure, color=GLASS_ACCENT,
                          alpha=0.45, linewidth=1.0, zorder=33))
    y -= _CT_CAPTION_H
    chip_w, chip_h = 0.30, 0.17
    for r in tbl['rows']:
        ry = y - 0.02                   # row top
        if r['hatch']:
            face = mcolors.to_rgba(r['color'], r['ftint']) if r['ftint'] else 'none'
            edge = 'black' if r['ftint'] else r['color']
        else:
            face = mcolors.to_rgba(r['color'], 0.85)
            edge = r['color']
        fig.add_artist(Rectangle((xf(x0), yf(ry - chip_h)), xf(chip_w), yf(chip_h),
                                 transform=fig.transFigure, facecolor=face,
                                 edgecolor=edge, hatch=r['hatch'] or None,
                                 linewidth=1.4, zorder=33))
        fs = 11.5
        while fs > 8 and len(r['label']) * fs * 0.62 / 72.0 > _CT_LABEL_W - 0.55:
            fs -= 1
        fig.text(xf(x0 + chip_w + 0.12), yf(ry), r['label'], color='white',
                 fontsize=fs, fontweight='bold', ha='left', va='top', zorder=33,
                 path_effects=[pe.withStroke(linewidth=2.2, foreground='black')])
        if r['pop']:
            fig.text(xf(x0 + chip_w + 0.12), yf(ry - 0.235),
                     _fmt_metro_pop(r['pop']), color='#9FB6C6', fontsize=9,
                     ha='left', va='top', zorder=33)
        fig.text(xf(x0 + _CT_LABEL_W), yf(ry), '\n'.join(r['lines']),
                 color='#E6EEF4' if r['names'] else '#8A97A3',
                 fontsize=_CT_CITY_FS,
                 fontstyle='normal' if r['names'] else 'italic',
                 ha='left', va='top', zorder=33, linespacing=1.45)
        y -= r['h']


def _fmt_spc_time(s):
    """'202607141700' -> '17Z 14 Jul'."""
    try:
        dt = datetime.strptime(str(s), '%Y%m%d%H%M')
        return f"{dt:%H}Z {dt.day} {dt:%b}"
    except Exception:
        return str(s)


def _official_stamp(meta):
    """Pull the issuing center's own time out of an outlook's meta line for the
    broadcast banner's chip: 'Issued 19Z 28 Jul · Valid ...' -> 'ISSUED 19Z'.
    Falls back to the VALID window's start for the centers that don't publish an
    issue time (SPC fire), and to None when the line has neither."""
    if not meta:
        return None
    for key in ('Issued', 'Valid'):
        m = re.search(rf'{key}\s+([^·–]+)', str(meta))
        if not m:
            continue
        val = m.group(1).strip()
        t = re.match(r'(\d{2,4}Z)', val)
        return f"{key.upper()} {t.group(1) if t else val}".strip()
    return None


def fetch_spc_convective_outlook(day):
    """SPC Day-N categorical outlook -> (by_key, cat_table, meta_line,
    raw VALID stamp — the sig-overlay staleness gate keys off it). The
    geojson's own fill colors override the fallback table so the chart always
    matches SPC's published palette."""
    gj = _outlook_json(f"https://www.spc.noaa.gov/products/outlook/day{day}otlk_cat.lyr.geojson")
    by_key, cat_table, meta, valid_raw = {}, dict(SPC_CONV_CATS), None, None
    for feat in gj.get('features', []):
        props = feat.get('properties') or {}
        label = props.get('LABEL')
        if label not in SPC_CONV_CATS:
            continue
        polys = _geojson_polys(feat.get('geometry'))
        if not polys:
            continue
        by_key.setdefault(label, []).extend(polys)
        long_lbl, fb_fill, rank = SPC_CONV_CATS[label]
        cat_table[label] = (props.get('LABEL2') or long_lbl,
                            props.get('fill') or fb_fill, rank)
        if meta is None and props.get('VALID'):
            valid_raw = str(props.get('VALID'))
            meta = (f"Issued {_fmt_spc_time(props.get('ISSUE'))} · "
                    f"Valid {_fmt_spc_time(props.get('VALID'))} – "
                    f"{_fmt_spc_time(props.get('EXPIRE'))}")
    return by_key, cat_table, meta, valid_raw


def _vivid_overlay_color(*candidates):
    """First candidate color bright enough to read on the dark base map
    (SPC strokes its overlay features near-black for white paper); white
    backstop."""
    for c in candidates:
        if not c:
            continue
        try:
            r, g, b = mcolors.to_rgb(c)
        except ValueError:
            continue
        if 0.299 * r + 0.587 * g + 0.114 * b >= 0.35:
            return c
    return '#FFFFFF'


def fetch_spc_prob_outlook(day, hazard):
    """SPC Day-N probabilistic tornado/hail/wind outlook -> (by_key,
    cat_table, overlays, meta). Probability contours ride the band stack
    (the geojson's own fills, ranked by percent); non-numeric features —
    SIGN (significant severe) and the CIG* tornado conditional-intensity
    groups — come back as [(label, color, polys)] hatched overlays, the
    same shape the fire chart's dry-thunder areas use."""
    hz_name, fallback, sig_label = SPC_PROB_HAZARDS[hazard]
    gj = _outlook_json("https://www.spc.noaa.gov/products/outlook/"
                       f"day{day}otlk_{hazard}.lyr.geojson")
    by_key, cat_table, meta, valid_raw = {}, {}, None, None
    over_by, over_style = {}, {}
    for feat in gj.get('features', []):
        props = feat.get('properties') or {}
        label = props.get('LABEL')
        if not label:           # '' = the sig-file style "no areas" feature
            continue
        polys = _geojson_polys(feat.get('geometry'))
        if not polys:
            continue
        if meta is None and props.get('VALID'):
            valid_raw = str(props.get('VALID'))
            meta = (f"Issued {_fmt_spc_time(props.get('ISSUE'))} · "
                    f"Valid {_fmt_spc_time(props.get('VALID'))} – "
                    f"{_fmt_spc_time(props.get('EXPIRE'))}")
        try:
            p = float(label)
        except (TypeError, ValueError):
            # Overlay styles: SIGN = frosted white + dense hatch; CIG =
            # opposite-slant hatch + gray wash, so a SIGN∩CIG overlap
            # reads as crosshatch. Faint face tints keep the regions
            # legible where the z10 road net chops the hatch lines.
            if label == 'SIGN':
                over_style[label] = (sig_label, '#FFFFFF', '///', 0.10)
            else:               # CIG1-3 today; future labels ride LABEL2
                name = (props.get('LABEL2') or label).replace(
                    'Tornado Conditional Intensity Group', 'Tornado CIG')
                name = name[:-5] if name.endswith(' Risk') else name
                color = _vivid_overlay_color(props.get('fill'), props.get('stroke'))
                over_style[label] = (name, color, '\\\\', 0.15)
            over_by.setdefault(label, []).extend(polys)
            continue
        by_key.setdefault(p, []).extend(polys)
        cat_table[p] = (f"{p * 100:g}%", props.get('fill') or fallback.get(p, '#AAAAAA'),
                        int(round(p * 100)))
    if _OUTLOOK_HATCH:
        for sp in _fetch_spc_sig_polys(day, hazard, valid_raw):
            over_by.setdefault('SIGN', []).append(sp)
            over_style.setdefault('SIGN', (sig_label, '#FFFFFF', '///', 0.10))
    overlays = [(n, c, over_by[k], h, t)
                for k, (n, c, h, t) in over_style.items()]
    return by_key, cat_table, overlays, meta


def _fetch_spc_sig_polys(day, hazard, expect_valid):
    """SIGN polygons from the companion day{N}otlk_sig{hazard} file, [] when
    nothing is significant (its no-area state is one empty-LABEL feature),
    the file is unavailable, or — the big one — its VALID doesn't match the
    main product's (the sig files can run months stale; see the family
    comment above)."""
    try:
        gj = _outlook_json("https://www.spc.noaa.gov/products/outlook/"
                           f"day{day}otlk_sig{hazard}.lyr.geojson")
    except Exception as e:
        logging.warning(f"Day-{day} sig{hazard} overlay unavailable: {e}")
        return []
    polys = []
    for feat in gj.get('features', []):
        props = feat.get('properties') or {}
        if props.get('LABEL') != 'SIGN':
            continue
        sig_valid = str(props.get('VALID') or '')
        if not expect_valid or sig_valid != str(expect_valid):
            logging.info(f"Day-{day} sig{hazard} skipped: stale/mismatched "
                         f"VALID {sig_valid or '?'} (product {expect_valid})")
            return []
        polys.extend(_geojson_polys(feat.get('geometry')))
    return polys


def fetch_spc_sig_overlay(day, expect_valid):
    """Union of the day's significant-severe areas across the sig companion
    files (d1-2: sigtorn+sighail+sigwind, d3: sigprob) -> one fire-style
    hatched-overlay entry for the CATEGORICAL charts, TV-graphic style; []
    when nothing is significant (or the sig files are stale — VALID must
    match the categorical product's). The per-hazard charts carry their own
    hazard's SIGN natively instead."""
    from shapely.ops import unary_union
    polys = []
    for hz in (('torn', 'hail', 'wind') if day <= 2 else ('prob',)):
        polys.extend(_fetch_spc_sig_polys(day, hz, expect_valid))
    if not polys:
        return []
    u = unary_union(polys).buffer(0)
    geoms = [g for g in (list(getattr(u, 'geoms', [])) or [u])
             if g.geom_type == 'Polygon']
    return [('Sig Severe (≥10%)', '#FFFFFF', geoms, '///', 0.10)]


def _mapserver_features(service, layer):
    url = (f"{_NOAA_VECTOR}/{service}/MapServer/{layer}/query"
           f"?where=1%3D1&outFields=*&outSR=4326&f=geojson")
    return _outlook_json(url).get('features', [])


def fetch_wpc_ero(day):
    """WPC Day-N Excessive Rainfall Outlook -> (by_key, cat_table, meta_line)."""
    by_key, meta = {}, None
    for feat in _mapserver_features('hazards/wpc_precip_hazards', day - 1):
        props = feat.get('properties') or {}
        dn = props.get('dn')
        if dn not in WPC_ERO_CATS:
            continue
        polys = _geojson_polys(feat.get('geometry'))
        if not polys:
            continue
        by_key.setdefault(dn, []).extend(polys)
        if meta is None and props.get('valid_time'):
            meta = f"Valid {props['valid_time']}"
            if props.get('issue_time'):
                meta = f"Issued {props['issue_time']}Z · " + meta
    return by_key, WPC_ERO_CATS, meta


def fetch_spc_fire_outlook():
    """SPC Day-1 Fire Weather Outlook -> (by_key, cat_table, dryt_geoms, meta).
    dryt_geoms: [(label, color, [polys])] for the hatched dry-thunder overlay."""
    by_key, meta = {}, None
    for feat in _mapserver_features('fire_weather/SPC_firewx', 1):
        props = feat.get('properties') or {}
        dn = props.get('dn')
        if dn not in SPC_FIRE_CATS:
            continue
        polys = _geojson_polys(feat.get('geometry'))
        if not polys:
            continue
        by_key.setdefault(dn, []).extend(polys)
        if meta is None and props.get('valid'):
            meta = (f"Valid {_fmt_spc_time(props.get('valid'))} – "
                    f"{_fmt_spc_time(props.get('expire'))}")
    dryt = []
    try:
        dry_by = {}
        for feat in _mapserver_features('fire_weather/SPC_firewx', 2):
            props = feat.get('properties') or {}
            dn = props.get('dn')
            if dn not in SPC_FIRE_DRYT:
                continue
            polys = _geojson_polys(feat.get('geometry'))
            if polys:
                dry_by.setdefault(dn, []).extend(polys)
        for dn in sorted(dry_by):
            label, color = SPC_FIRE_DRYT[dn]
            dryt.append((label, color, dry_by[dn]))
    except Exception as e:
        logging.warning(f"SPC dry-thunderstorm layer unavailable: {e}")
    return by_key, SPC_FIRE_CATS, dryt, meta


# --- CPC 6-10 / 8-14 day temperature & precipitation outlooks --------
# Served from the same NOAA IDP vector MapServer as the ERO/fire charts
# (outlooks/cpc_6_10_day_outlk + cpc_8_14_day_outlk; layer 0 = temp,
# 1 = precip). Each feature: cat 'Above'|'Below'|'Normal' + prob = the
# FLOOR of its probability bin (33/40/50/...); Normal rides a flat 36
# and is one class on the official chart. Bands nest like SPC risk
# categories, so they go through the same exclusive-cut renderer.
CPC_SERVICES = {'610': ('6-10 Day', 'outlooks/cpc_6_10_day_outlk'),
                '814': ('8-14 Day', 'outlooks/cpc_8_14_day_outlk')}
CPC_LAYERS = {'temp': ('Temperature', 0), 'prcp': ('Precipitation', 1)}
CPC_PROB_BINS = (33, 40, 50, 60, 70, 80, 90)
# FrostByte ramps (official CPC hues run washed on the dark base):
# warm amber->deep red / ice->indigo for temperature, spring->forest
# green / sand->umber for precipitation, frosted steel for Near Normal.
CPC_RAMPS = {
    ('temp', 'Above'): {33: '#FFC978', 40: '#FFA245', 50: '#FF7C2A',
                        60: '#F2542D', 70: '#D93025', 80: '#B01B20', 90: '#7E0E1D'},
    ('temp', 'Below'): {33: '#A5D8FF', 40: '#6CB8FF', 50: '#3D93F7',
                        60: '#2A6FDE', 70: '#2450C4', 80: '#2334A6', 90: '#1D1F7B'},
    ('prcp', 'Above'): {33: '#B5E8A9', 40: '#7FD47C', 50: '#4BBB55',
                        60: '#2C9E3E', 70: '#177F2F', 80: '#0B6323', 90: '#054718'},
    ('prcp', 'Below'): {33: '#F2DFA4', 40: '#E4BE6C', 50: '#D19A44',
                        60: '#B87730', 70: '#985A24', 80: '#774019', 90: '#552B10'},
}
CPC_NORMAL_FILL = '#8E9BA8'


def _fmt_epoch_ms(ms, fmt='%d %b %Y'):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime(fmt)


def fetch_cpc_outlook(lead, var):
    """CPC 6-10/8-14 day temp or precip outlook -> (by_key, cat_table, meta).
    Keys are (cat, prob-bin-floor); ranks order the legend like CPC's own
    (Above stack low->high chance, Near Normal, Below stack) while keeping
    higher-probability bands cutting out of the lower ones they nest in."""
    by_key, cat_table, meta = {}, {}, None
    for feat in _mapserver_features(CPC_SERVICES[lead][1], CPC_LAYERS[var][1]):
        props = feat.get('properties') or {}
        cat = (props.get('cat') or '').title()
        if cat == 'Normal':
            key = ('Normal', 0)
            cat_table[key] = ('Near Normal', CPC_NORMAL_FILL, 1 + len(CPC_PROB_BINS))
        elif cat in ('Above', 'Below'):
            try:
                p = max(b for b in CPC_PROB_BINS if b <= float(props.get('prob')))
            except (TypeError, ValueError):
                continue
            key = (cat, p)
            hi = 40 if p == 33 else p + 10
            label = f"{'Likely' if p >= 50 else 'Leaning'} {cat} {p}-{hi}%"
            rank = CPC_PROB_BINS.index(p) + 1
            if cat == 'Below':
                rank += 1 + len(CPC_PROB_BINS) + 1
            cat_table[key] = (label, CPC_RAMPS[(var, cat)][p], rank)
        else:
            continue
        polys = _geojson_polys(feat.get('geometry'))
        if not polys:
            continue
        by_key.setdefault(key, []).extend(polys)
        if meta is None and props.get('start_date') and props.get('end_date'):
            meta = (f"Valid {_fmt_epoch_ms(props['start_date'], '%d %b')} – "
                    f"{_fmt_epoch_ms(props['end_date'])}")
            if props.get('fcst_date'):
                meta = f"Issued {_fmt_epoch_ms(props['fcst_date'])} · " + meta
    return by_key, cat_table, meta


# Official-chart panel trio: a tight mainland-AK box (Lambert conformal —
# PlateCarree pancakes AK at 60N+), a wide Aleutian strip picking up the
# rest of the chain through the dateline to Attu (173E), and Hawaii.
CPC_AK_PROJ = dict(central_longitude=-150, central_latitude=62,
                   standard_parallels=(55, 65))
CPC_AK_EXTENT = [-172.5, -129.0, 53.0, 71.8]
CPC_ALEUT_LL = (166.0, -163.0, 49.5, 55.8)   # lon W (E-hemi), lon E, lat S, lat N
CPC_HI_EXTENT = [-160.8, -154.5, 18.6, 22.6]


def _inset_geo(axi, scale='50m', counties_ll=None):
    """FrostByte cyan-over-halo geography for the small panels — the 110 m
    default the CONUS base rides turns the Aleutians and Hawaii into
    scattered blobs (HI gets 10 m; even 50 m is chunky at its size). The
    axes patch doubles as the ocean fill so no OCEAN feature is needed.

    ``counties_ll`` (lon W, lon E, lat S, lat N) adds the county layer the main
    map carries, hand-fed because these panels set xlim/ylim in projected
    coordinates rather than set_extent. Thinner and fainter than the main map's
    — at a fifth of the size the CONUS setting reads as a smear."""
    axi.patch.set_facecolor(OCEAN_COLOR)
    axi.add_feature(cfeature.LAND.with_scale(scale), facecolor=LAND_COLOR, zorder=0)
    axi.add_feature(cfeature.COASTLINE.with_scale(scale), edgecolor='black',
                    linewidth=2.4, zorder=2.9)
    axi.add_feature(cfeature.BORDERS.with_scale(scale), edgecolor='black',
                    linestyle=':', linewidth=2.4, zorder=2.9)
    axi.add_feature(cfeature.COASTLINE.with_scale(scale), edgecolor=GLASS_ACCENT,
                    linewidth=1.1, zorder=3)
    axi.add_feature(cfeature.BORDERS.with_scale(scale), edgecolor=GLASS_ACCENT,
                    linestyle=':', linewidth=1.0, zorder=3)
    axi.add_feature(cfeature.STATES.with_scale(scale), edgecolor=GLASS_ACCENT,
                    linestyle=':', linewidth=0.8, zorder=3)
    if counties_ll:
        # Forced to the coarse set: at panel size the span-derived tier would
        # hand the little HI box the full '500k' shapefile for lines that are
        # island-coincident anyway.
        # alpha/lw sized so the >26-deg tier's 0.82/0.62 scaling lands on the
        # inset's long-standing look (~0.34 alpha, 0.28 lw); halo_lw=0 keeps
        # the panel-sized mesh un-cased now that the main charts always case.
        _draw_us_counties(axi, alpha=0.42, linewidth=0.45, extent=counties_ll,
                          scale='20m', halo_lw=0.0)


def _add_cpc_insets(fig, ax, by_key, cat_table, drawn_main):
    """AK + Aleutian-strip + HI panels on the CPC national charts, official-
    map style. Parked over the Mexico / e-Pacific dead space, clear of the
    corner emblem and the issued/valid box; each panel's width follows its
    own data aspect so the glass rim hugs the map exactly. Band cutting
    reuses _draw_outlook_bands with a per-panel frame. Returns (drawn,
    panels_ll): the merged (rank, label, color) list so the legend covers
    categories visible in ANY frame, and each panel's footprint in the MAIN
    map's lon/lat (for reference-city suppression). Skipped by the caller
    in --sector mode."""
    from shapely.geometry import box as _box
    ax.apply_aspect()                    # true (aspect-applied) CONUS box
    pos = ax.get_position()
    fig_w, fig_h = fig.get_size_inches()
    map_h_in = pos.height * fig_h
    drawn = {(r, l): (r, l, c) for r, l, c in drawn_main}
    panels_ll = []

    def _panel(x0, y0, h, proj, xlim, ylim, frame, tag, scale='50m', tag_size=8,
               counties_ll=None):
        # x0/y0/h are fractions of the CONUS map box.
        h_in = h * map_h_in
        w_in = h_in * (xlim[1] - xlim[0]) / (ylim[1] - ylim[0])
        axi = fig.add_axes([pos.x0 + x0 * pos.width, pos.y0 + y0 * pos.height,
                            w_in / fig_w, h_in / fig_h], projection=proj)
        axi.set_xlim(xlim)
        axi.set_ylim(ylim)
        _inset_geo(axi, scale, counties_ll)
        for band in _draw_outlook_bands(axi, by_key, cat_table, frame=frame):
            drawn[band[:2]] = band
        sp = axi.spines['geo']
        sp.set_edgecolor(GLASS_ACCENT)
        sp.set_linewidth(1.4)
        sp.set_zorder(10)
        sp.set_path_effects([pe.Stroke(linewidth=3.0, foreground='black'), pe.Normal()])
        axi.text(0.03, 0.94, tag, transform=axi.transAxes, fontsize=tag_size,
                 color='white', fontweight='bold', va='top', ha='left', zorder=10,
                 path_effects=[pe.Stroke(linewidth=2.2, foreground='black'), pe.Normal()])
        wf = w_in / fig_w / pos.width          # width as a map-box fraction
        panels_ll.append((EXTENT[0] + x0 * (EXTENT[1] - EXTENT[0]),
                          EXTENT[0] + (x0 + wf) * (EXTENT[1] - EXTENT[0]),
                          EXTENT[2] + y0 * (EXTENT[3] - EXTENT[2]),
                          EXTENT[2] + (y0 + h) * (EXTENT[3] - EXTENT[2])))
        return axi

    # Mainland Alaska — projected bounding box sampled off the lat/lon quad.
    aw, ae, as_, an = CPC_AK_EXTENT
    ak_proj = ccrs.LambertConformal(**CPC_AK_PROJ)
    grid = np.meshgrid(np.linspace(aw, ae, 60), np.linspace(as_, an, 30))
    p = ak_proj.transform_points(ccrs.PlateCarree(), grid[0].ravel(), grid[1].ravel())
    p = p[np.isfinite(p[:, 0]) & np.isfinite(p[:, 1])]
    # Boroughs / counties come in per panel via counties_ll: the axes are set
    # by projected xlim/ylim, so _draw_us_counties can't read the view off
    # them (and the Aleutian strip's dateline centering fools get_extent).
    ax_ak = _panel(0.075, 0.118, 0.20, ak_proj,
                   (p[:, 0].min(), p[:, 0].max()), (p[:, 1].min(), p[:, 1].max()),
                   _box(aw, as_, ae, an), 'ALASKA',
                   counties_ll=(aw, ae, as_, an))

    # Aleutian strip below it — PlateCarree recentered on the dateline.
    lw, le, ls, ln = CPC_ALEUT_LL
    ax_al = _panel(0.075, 0.048, 0.058, ccrs.PlateCarree(central_longitude=180.0),
                   (lw - 180.0, le + 360.0 - 180.0), (ls, ln),
                   _box(-180, ls, le, ln).union(_box(lw, ls, 180, ln)),
                   'ALEUTIAN IS.', tag_size=6.5,
                   counties_ll=(lw, le + 360.0, ls, ln))

    w, e, s, n = CPC_HI_EXTENT
    x_hi = 0.075 + 0.015 + max(ax_ak.get_position().width,
                               ax_al.get_position().width) / pos.width
    _panel(x_hi, 0.048, 0.155, ccrs.PlateCarree(), (w, e), (s, n),
           _box(w, s, e, n), 'HAWAII', scale='10m', counties_ll=(w, e, s, n))
    return sorted(drawn.values()), panels_ll


def _cities_clear_of_panels(city_list, panels):
    """Drop reference cities whose dot or label footprint could peek out
    half-covered from under a CPC inset panel. ``panels`` are (w, e, s, n)
    boxes in the MAIN map's lon/lat; the label span is estimated generously
    both ways since near-edge labels flip sides."""
    kept = []
    for c in city_list:
        half = 0.45 * len(c.get('name', '')) + 0.5
        lo, la = c['lon'], c['lat']
        if any(lo + half >= pw - 0.5 and lo - half <= pe + 0.5 and
               la >= ps - 1.2 and la <= pn + 1.2 for pw, pe, ps, pn in panels):
            continue
        kept.append(c)
    return kept


def generate_outlook_map(kind, day=1, lead=None, var=None):
    """Render one outlook chart ('spc' | 'ero' | 'fire' | 'cpc' | a
    SPC_PROB_HAZARDS key) on the FrostByte CONUS base map. Honors --sector
    via the module EXTENT + sector_title/sector_filename, and saves through
    save_map_buf (side-crop + GUI line). 'cpc' takes lead ('610'|'814') +
    var ('temp'|'prcp'); 'torn'/'hail'/'wind' take day 1-2."""
    import matplotlib.patches as mpatches
    from matplotlib.patches import PathPatch

    if kind == 'spc':
        title = f"SPC Day {day} Convective Outlook"
        tag = f"spc_day{day}_outlook"
        by_key, cat_table, meta, _valid = fetch_spc_convective_outlook(day)
        dryt = fetch_spc_sig_overlay(day, _valid) if _OUTLOOK_HATCH else []
    elif kind in SPC_PROB_HAZARDS:
        title = f"SPC Day {day} {SPC_PROB_HAZARDS[kind][0]} Outlook"
        tag = f"spc_{kind}_day{day}"
        by_key, cat_table, dryt, meta = fetch_spc_prob_outlook(day, kind)
    elif kind == 'ero':
        title = f"WPC Day {day} Excessive Rainfall Outlook"
        tag = f"wpc_ero_day{day}"
        by_key, cat_table, meta = fetch_wpc_ero(day)
        dryt = []
    elif kind == 'fire':
        title = f"SPC Day {day} Fire Weather Outlook"
        tag = f"spc_fire_day{day}"
        by_key, cat_table, dryt, meta = fetch_spc_fire_outlook()
    elif kind == 'cpc':
        title = f"CPC {CPC_SERVICES[lead][0]} {CPC_LAYERS[var][0]} Outlook"
        tag = f"cpc{lead}_{var}"
        by_key, cat_table, meta = fetch_cpc_outlook(lead, var)
        dryt = []
    else:
        raise ValueError(f"Unknown outlook kind '{kind}'")

    if not _OUTLOOK_HATCH:
        dryt = []

    # Broadcast banner chip: these charts are stamped with the render time
    # (run_date below is 'now'), so the chip carries the ISSUING CENTER's own
    # time instead — the only official clock on an outlook — plus the product
    # it was drawn from. An outlook is one agency's polygons and nothing else,
    # so that pair IS the whole source list.
    set_banner_stamp(_official_stamp(meta))
    if by_key:
        if kind == 'spc':
            fb_banner.note_source(f"SPC DAY {day} CATEGORICAL")
            if dryt:
                fb_banner.note_source('SPC SIG-SEVERE HATCH')
        elif kind == 'ero':
            fb_banner.note_source(f"WPC DAY {day} ERO")
        elif kind == 'fire':
            fb_banner.note_source(f"SPC DAY {day} FIRE WX")
        elif kind == 'cpc':
            fb_banner.note_source(f"CPC {CPC_SERVICES[lead][0]} {var.upper()}")
        else:
            fb_banner.note_source(f"SPC DAY {day} {SPC_PROB_HAZARDS[kind][0].upper()} PROB")

    # SPC-style impacted-cities table under the map (the SPC-issued families
    # only — categorical, prob hazards, fire). Measured BEFORE the figure
    # exists so the canvas can stretch DOWNWARD by its height: the map keeps
    # the same 15.48x9.46in box, the table rides the reclaimed strip, and the
    # post-save row compactor closes the dead gap between them.
    tbl = None
    if _OUTLOOK_CITIES and (kind in ('spc', 'fire') or kind in SPC_PROB_HAZARDS):
        try:
            city_rows = _outlook_city_rows(by_key, cat_table, dryt)
            if city_rows:
                tbl = _layout_city_table(city_rows)
        except Exception as e:
            logging.warning(f"Outlook city table skipped: {e}")
    table_h = tbl['height'] if tbl else 0.0

    run_date = datetime.now(timezone.utc)
    # No colorbar on outlook charts -> the map uses the bottom band the other
    # products reserve for one, and the risk key's band is measured from the
    # CITY TABLE's top edge (caption included) instead of from a colorbar.
    _fig_size, _map_rect = key_plate(
        EXTENT, figsize=(18.0, 11.0 + table_h),
        rect=(0.08, (0.55 + table_h) / (11 + table_h),
              0.86, 9.46 / (11 + table_h)),
        floor_frac=0.0, floor_in=(table_h + _CT_CAPTION_TOP_IN) if tbl else 0.0)
    fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

    # Shared accent geography: the translucent risk fills sit ON the map, so
    # the boundaries must stay legible through them.
    draw_geo_cyan(ax)

    # (Counties ride along inside _draw_geo_features; the CPC AK/Aleutian/HI
    # insets get their own pass through _inset_geo, which doesn't call here.)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

    _tray = add_map_glass_tray(fig, ax)

    drawn = _draw_outlook_bands(ax, by_key, cat_table)

    # CPC national charts carry the official map's AK + Aleutian + HI panels
    # (the service polygons cover them); sector zooms stay CONUS-only.
    inset_panels = []
    if kind == 'cpc' and not SECTOR_KEY:
        drawn, inset_panels = _add_cpc_insets(fig, ax, by_key, cat_table, drawn)

    # Hatched overlays — fire's dry-thunderstorm areas, the prob charts'
    # SIGN (significant severe) + tornado CIG areas. They overlap the
    # filled bands by design, so no exclusive cutting; drawn ABOVE the
    # tallest band stack (60% prob = z5.0). Skip polygons that never
    # enter the active frame (sector legends stay honest).
    # Overlay tuples are (label, color, polys[, hatch[, face tint]]) — the
    # fire dry-thunder 3-tuples keep their classic '//' no-fill look.
    # Tinted overlays (SIGN/CIG) hatch in BLACK over their faint wash —
    # light hatch lines vanished among the white road net (Evan 2026-07-18);
    # black cuts through the wash + prob fills, SPC-paper style.
    dry_drawn = []
    _frame = _extent_box()
    for item in dryt:
        label, color, polys = item[:3]
        hstyle = item[3] if len(item) > 3 else '//'
        ftint = item[4] if len(item) > 4 else 0.0
        ok = False
        for g in polys:
            if not g.intersects(_frame):
                continue
            ax.add_patch(PathPatch(_shapely_to_path(g), transform=ccrs.PlateCarree(),
                                   facecolor=mcolors.to_rgba(color, ftint) if ftint else 'none',
                                   edgecolor='black' if ftint else color, hatch=hstyle,
                                   linewidth=1.8, zorder=5.1))
            ok = True
        if ok:
            dry_drawn.append((label, color, hstyle, ftint))

    draw_interstates_from_shapefile(ax)
    reset_label_anchors()
    if inset_panels:
        # Reference cities whose labels would peek half-covered from under
        # the AK/HI panels are dropped for this render only (sat.cities is
        # the overlay's source list; restored like the theme globals above).
        try:
            import sat as _sat
            _prev_cities = _sat.cities
            _sat.cities = _cities_clear_of_panels(_sat.cities, inset_panels)
            try:
                draw_major_cities(ax)
            finally:
                _sat.cities = _prev_cities
        except ImportError:
            draw_major_cities(ax)
    else:
        draw_major_cities(ax)

    # --- Legend: only categories present today ---
    handles = [mpatches.Patch(facecolor=mcolors.to_rgba(color, 0.45), edgecolor=color,
                              linewidth=1.6, label=label)
               for _rank, label, color in drawn]
    handles += [mpatches.Patch(facecolor=mcolors.to_rgba(color, ftint) if ftint else 'none',
                               edgecolor='black' if ftint else color, hatch=h,
                               linewidth=1.6, label=label)
                for label, color, h, ftint in dry_drawn]
    if not handles:
        handles = [mpatches.Patch(facecolor=mcolors.to_rgba('gray', 0.3),
                                  edgecolor='gray', linewidth=1.5,
                                  label='No areas outlooked')]
    if kind == 'cpc':
        leg_title = "Probability (% Chance)"
    elif kind in SPC_PROB_HAZARDS:
        leg_title = f"{SPC_PROB_HAZARDS[kind][0]} Probability"
    else:
        leg_title = "Risk Categories"
    if meta:
        ax.text(0.008, 0.012, meta, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='bottom', ha='left', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))

    if tbl:
        _draw_outlook_city_table(fig, ax, tbl)

    # NOTE: draw_glass_map_header applies sector_title() itself — pass raw.
    draw_glass_map_header(fig, title,
                          run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
                          width=_map_rect[2],
                          tray=_tray, badge_text="FROSTBYTE", ax=ax)
    # The risk key rides between the map and the city table.
    draw_key_band(fig, ax, handles, leg_title, fontsize=10, floor_frac=0.0,
                  floor_in=(tbl['height'] + _CT_CAPTION_TOP_IN) if tbl else 0.0)

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{tag}_{run_date.strftime('%Y%m%d_%H%MZ')}.png"))
    # No colorbar on this product -> also collapse the vertical dead bands
    # (between header and map, and below the map) that the shared 18x11
    # figure leaves around the wide CONUS box. Save/restore around the one
    # save so sectors/other products keep their own hook.
    global POST_SAVE_HOOK
    _prev_hook = POST_SAVE_HOOK
    POST_SAVE_HOOK = _crop_sides_and_rows
    try:
        save_map_buf(buf, out_path)
    finally:
        POST_SAVE_HOOK = _prev_hook
    return out_path


def generate_upper_air_map(grid_x, grid_y, hgt, u, v, temp, rh, run_date, level, variable, cmap, title, cb_label, levels=None, wv_background=False, plot_vort_max=False, sat_ds=None, sat_var=None, temp_500=None, wv_composite=None):
    try:
        # Stamp the actual source into the title when a high-res tier was
        # blended in ('NAM 3 km/RAP', 'ICON/GFS', ...): replace the base model
        # name (the token after the slash) with the full tag.
        if _UA_SOURCE_TAG and '/' in _UA_SOURCE_TAG:
            _base = _UA_SOURCE_TAG.split('/')[-1]
            if _base in title:
                # OCONUS global-ICON blend reads "GFS/ICON Blend" (base first);
                # CONUS (NAM 3 km/RAP) and EU (ICON-EU/GFS) keep their own tag.
                _disp = 'GFS/ICON Blend' if _UA_SOURCE_TAG == 'ICON/GFS' else _UA_SOURCE_TAG
                title = title.replace(_base, _disp, 1)
        heights_dam = hgt / 10.0
        
        u_wind_knots = u * 1.94384
        v_wind_knots = v * 1.94384
        
        if variable == 'wind_speed': data = compute_wind_speed(u, v)
        elif variable == 'vorticity': data = compute_vorticity(u, v, grid_y, grid_x)
        elif variable == 'relative_humidity': data = rh
        elif variable == 'temp_advection': data = temperature_advection_khr(temp, u, v, grid_x, grid_y)
        elif variable == 'moisture_advection': data = moisture_advection_gkghr(temp, rh, u, v, grid_x, grid_y, level)
        elif variable == 'dewpoint': data = compute_dewpoint(temp, rh)
        elif variable == 'temperature': data = temp - 273.15
        elif variable == 'theta_e': data = compute_theta_e(temp, rh, level)
        elif variable == 'divergence': data = compute_divergence(u, v, grid_y, grid_x)
        elif variable == 'frontogenesis': data = frontogenesis_700hPa(temp, u, v, grid_y, grid_x, level_pa=level)
        else: data = np.zeros_like(grid_x)

        # Which key this chart carries decides whether it reserves a band for
        # one: the jet-core key on the 200/300 wind charts, the trough/ridge key
        # on 500/700. Every other upper-air chart (RH, temp, advection) has no
        # key and lays out exactly as it always did.
        _key_jets = level in (30000, 20000) and variable == 'wind_speed'
        _key_axes = level in [50000, 70000] and _axes_engine_takes_key()
        _fig_size, _map_rect = (
            key_plate(EXTENT, rect=UA_MAP_RECT, floor_frac=UA_CB_TOP_FRAC)
            if (_key_jets or _key_axes) else (SFC_FIG_IN, list(UA_MAP_RECT)))
        fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
        ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
        ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
        key_handles, key_title = [], None

        # Shared accent geography, except on the 200/300-hPa jet charts and any
        # WV-satellite background, which go RED over the black halo — the same
        # treatment sat.py's WV charts use. The bright cyan->magenta wind fill
        # washes out cyan specifically (the fill IS cyan at its low end), and a
        # greyscale WV image gives cyan nothing to bite on; nothing else on
        # either chart is a red line. Both cases are decided HERE — the caller
        # (run_upper_air_pipeline) no longer has to pre-set the globals.
        _jet_level = _key_jets
        draw_geo_cyan(ax, color='red' if (_jet_level or wv_background) else None)

        gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR, alpha=0.4, linestyle='--')
        gl.top_labels = False; gl.right_labels = False
        gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

        _tray = add_map_glass_tray(fig, ax)

        reset_label_anchors()
        draw_interstates_from_shapefile(ax)
        draw_major_cities(ax)

        if wv_background and wv_composite is not None:
            # Single near-nadir bird on an SPC sub-sector, the two-bird composite on
            # full CONUS/adapters -- both arrive here as one lon/lat grid.
            logging.info(f"Plotting {'single-bird' if SECTOR_KEY is not None else 'composite'} "
                         f"WV overlay (lon/lat grid)...")
            comp_lon, comp_lat, comp_wv, _comp_ts = wv_composite

            wv_levels = np.array([0, -15.5, -30, -47, -75, -100, -109])
            C_RED = (1.0, 0.0, 0.0); C_YELLOW = (1.0, 1.0, 0.0); C_BLUE = (0.0, 0.0, 1.0)
            C_WHITE = (1.0, 1.0, 1.0); C_GREEN = (0.0, 0.5, 0.0); C_TEAL = (0.0, 1.0, 1.0); C_LB = (0.5, 0.5, 1.0)
            span = wv_levels.max() - wv_levels.min()
            nodes = np.flip((wv_levels - wv_levels.min()) / span)
            node_colors = [C_RED, C_YELLOW, C_BLUE, C_WHITE, C_GREEN, C_TEAL, C_LB][::-1]
            nodes[0] = 0.0; nodes[-1] = 1.0
            wv_cmap = LinearSegmentedColormap.from_list('custom_wv_cmap', list(zip(nodes, node_colors)))
            norm = mcolors.Normalize(vmin=-109, vmax=0)

            # Composite is already a regular lon/lat grid -> a plain PlateCarree
            # imshow (no geostationary reprojection needed). origin='lower' since
            # build_composite_grid's latitude axis runs south -> north.
            comp_extent = [float(comp_lon.min()), float(comp_lon.max()),
                           float(comp_lat.min()), float(comp_lat.max())]
            main_cf = ax.imshow(comp_wv, origin='lower', extent=comp_extent,
                                transform=ccrs.PlateCarree(), cmap=wv_cmap, norm=norm,
                                zorder=1.5, alpha=0.90, interpolation='nearest')

            # EUMETSAT license para. 6: the Atlantic sectors blend a Meteosat pane
            # into this grid (flag set by fetch_composite_wv, which is the one place
            # that knows the sector -- the ATL adapter monkeypatches the wrapper but
            # still calls through). GOES-only grids stay uncredited.
            if _EUMETSAT_IN_FRAME:
                ax.text(0.005, 0.006, eumetsat_credit(), transform=ax.transAxes,
                        fontsize=6.5, color='#D8DCE0', ha='left', va='bottom',
                        zorder=12, path_effects=[pe.withStroke(
                            linewidth=2, foreground='black')])

            cax = fig.add_axes(_cbar_rect_under_map(ax))
            cbar = fig.colorbar(main_cf, cax=cax, orientation='horizontal', extend='both')
            cbar.set_label('Temp (°C)', fontsize=13, fontweight='bold', color=GLASS_ACCENT, labelpad=10, path_effects=TEXT_OUTLINE)
            cbar.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
            cb_ticks = np.sort(wv_levels)
            cbar.set_ticks(cb_ticks)
            cbar.ax.set_xticklabels([f"{t:g}" for t in cb_ticks], fontsize=11, fontweight='bold', color='white')
            for tick in cbar.ax.get_xticklabels(): tick.set_path_effects(TEXT_OUTLINE)
            glassify_colorbar(fig, cbar)

        elif wv_background and sat_ds is not None and sat_var is not None:
            # Whichever bird the region's fetch_goes_ch9 returned -- GOES-East/West
            # on CONUS, Meteosat over the Mideast, Himawari-9 over the WPac/AU.
            # The banner's source list names it; don't hardcode one here.
            logging.info("Plotting single-bird satellite overlay...")
            sat_proj = sat_var.metpy.cartopy_crs
            x = sat_ds['x'].values
            y = sat_ds['y'].values
            
            grid_mapping = sat_var.attrs.get('grid_mapping')
            if grid_mapping and grid_mapping in sat_ds:
                proj_var = sat_ds[grid_mapping]
                if getattr(proj_var, 'grid_mapping_name', '') == 'geostationary' and sat_ds['x'].attrs.get('units') == 'rad':
                    height = getattr(proj_var, 'perspective_point_height', 35786023.0)
                    x = x * height
                    y = y * height

            sat_data = sat_var.metpy.magnitude
            if getattr(sat_var.metpy, 'units', None) == 'K' or np.nanmax(sat_data) > 150:
                sat_data = sat_data - 273.15

            wv_levels = np.array([0, -15.5, -30, -47, -75, -100, -109])
            C_RED = (1.0, 0.0, 0.0); C_YELLOW = (1.0, 1.0, 0.0); C_BLUE = (0.0, 0.0, 1.0)
            C_WHITE = (1.0, 1.0, 1.0); C_GREEN = (0.0, 0.5, 0.0); C_TEAL = (0.0, 1.0, 1.0); C_LB = (0.5, 0.5, 1.0)

            span = wv_levels.max() - wv_levels.min()
            nodes = np.flip((wv_levels - wv_levels.min()) / span)
            node_colors = [C_RED, C_YELLOW, C_BLUE, C_WHITE, C_GREEN, C_TEAL, C_LB][::-1]
            nodes[0] = 0.0; nodes[-1] = 1.0
            wv_cmap = LinearSegmentedColormap.from_list('custom_wv_cmap', list(zip(nodes, node_colors)))
            norm = mcolors.Normalize(vmin=-109, vmax=0)
            
            # imshow (inverse-warp resampling), NOT pcolormesh. Reprojecting a
            # geostationary grid onto this PlateCarree axis with pcolormesh makes
            # cartopy forward-map every quad; for off-nadir / full-disk sources
            # (e.g. Himawari over the WPac) the cells degenerate and the image
            # collapses into horizontal smears. imshow warps each output pixel
            # back into the source instead, which is correct for both GOES
            # (CONUS, near nadir) and Himawari (full disk). Mirrors sat.py's own
            # plot_goes, which likewise uses imshow for the regular sat grid.
            img_extent = [float(np.min(x)), float(np.max(x)),
                          float(np.min(y)), float(np.max(y))]
            y_origin = 'upper' if y[0] > y[-1] else 'lower'
            main_cf = ax.imshow(sat_data, origin=y_origin, extent=img_extent,
                                transform=sat_proj, cmap=wv_cmap, norm=norm,
                                zorder=1.5, alpha=0.90, interpolation='nearest',
                                regrid_shape=2000)

            # Same single-bird slot serves GOES Ch9 (CONUS) and Meteosat IODC (the
            # Mideast adapter patches fetch_goes_ch9); only the latter sets the flag,
            # so only the latter earns the EUMETSAT license para. 6 attribution.
            if _EUMETSAT_IN_FRAME:
                ax.text(0.005, 0.006, eumetsat_credit(), transform=ax.transAxes,
                        fontsize=6.5, color='#D8DCE0', ha='left', va='bottom',
                        zorder=12, path_effects=[pe.withStroke(
                            linewidth=2, foreground='black')])

            cax = fig.add_axes(_cbar_rect_under_map(ax))
            cbar = fig.colorbar(main_cf, cax=cax, orientation='horizontal', extend='both')
            cbar.set_label('Temp (°C)', fontsize=13, fontweight='bold', color=GLASS_ACCENT, labelpad=10, path_effects=TEXT_OUTLINE)
            cbar.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
            cb_ticks = np.sort(wv_levels)
            cbar.set_ticks(cb_ticks)
            cbar.ax.set_xticklabels([f"{t:g}" for t in cb_ticks], fontsize=11, fontweight='bold', color='white')
            for tick in cbar.ax.get_xticklabels(): tick.set_path_effects(TEXT_OUTLINE)
            glassify_colorbar(fig, cbar)
            
        elif wv_background and rh is not None:
            logging.warning("Satellite overlay failed. Falling back to RH simulation...")
            rh_points = [0, 15, 30, 50, 70, 85, 100]
            temp_points = [0, -15.5, -30, -47, -75, -100, -109]
            sim_wv_temp = np.interp(np.clip(rh, 0, 100), rh_points, temp_points)

            wv_levels = np.array([0, -15.5, -30, -47, -75, -100, -109])
            C_RED = (1.0, 0.0, 0.0); C_YELLOW = (1.0, 1.0, 0.0); C_BLUE = (0.0, 0.0, 1.0)
            C_WHITE = (1.0, 1.0, 1.0); C_GREEN = (0.0, 0.5, 0.0); C_TEAL = (0.0, 1.0, 1.0); C_LB = (0.5, 0.5, 1.0)
            span = wv_levels.max() - wv_levels.min()
            nodes = np.flip((wv_levels - wv_levels.min()) / span)
            node_colors = [C_RED, C_YELLOW, C_BLUE, C_WHITE, C_GREEN, C_TEAL, C_LB][::-1]
            nodes[0] = 0.0; nodes[-1] = 1.0
            wv_cmap = LinearSegmentedColormap.from_list('custom_wv_cmap', list(zip(nodes, node_colors)))
            norm = mcolors.Normalize(vmin=-109, vmax=0)
            
            main_cf = ax.pcolormesh(grid_x, grid_y, sim_wv_temp, cmap=wv_cmap, norm=norm, alpha=0.85, transform=ccrs.PlateCarree(), shading='auto', zorder=1.5)

            cax = fig.add_axes(_cbar_rect_under_map(ax))
            cbar = fig.colorbar(main_cf, cax=cax, orientation='horizontal', extend='both')
            cbar.set_label('Temp (°C)', fontsize=13, fontweight='bold', color=GLASS_ACCENT, labelpad=10, path_effects=TEXT_OUTLINE)
            cbar.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
            cb_ticks = np.sort(wv_levels)
            cbar.set_ticks(cb_ticks)
            cbar.ax.set_xticklabels([f"{t:g}" for t in cb_ticks], fontsize=11, fontweight='bold', color='white')
            for tick in cbar.ax.get_xticklabels(): tick.set_path_effects(TEXT_OUTLINE)
            glassify_colorbar(fig, cbar)
        else:
            if variable in ('temp_advection', 'moisture_advection') and levels is not None:
                # Smooth continuous wash: pcolormesh (no contour banding) so 0
                # advection reads as the pale colorbar center and the whole map
                # is shaded across the full colorbar range.
                anorm = mcolors.Normalize(vmin=float(np.min(levels)), vmax=float(np.max(levels)))
                cf = ax.pcolormesh(grid_x, grid_y, data, cmap=cmap, norm=anorm,
                                   transform=ccrs.PlateCarree(), shading='auto', alpha=0.85, zorder=1.5)
            else:
                # RH fill runs lighter than the rest (0.70 vs 0.85): the BuGn
                # wash reads better with the terrain shading showing through,
                # and the overlay families sit on top more cleanly.
                _fill_alpha = 0.70 if variable == 'relative_humidity' else 0.85
                if levels is None:
                    cf = ax.contourf(grid_x, grid_y, data, cmap=cmap, transform=ccrs.PlateCarree(), extend='both', alpha=_fill_alpha)
                else:
                    cf = ax.contourf(grid_x, grid_y, data, cmap=cmap, transform=ccrs.PlateCarree(), levels=levels, extend='both', alpha=_fill_alpha)
                try:
                    cf.set_edgecolor('face')
                except Exception:
                    for _c in getattr(cf, 'collections', []):
                        _c.set_edgecolor('face')
            main_cf = cf
            add_clean_colorbar(fig, ax, main_cf, cb_label)

        h_levels = upper_air_height_levels(level)

        if h_levels is not None:
            draw_isobars(ax, grid_x, grid_y, heights_dam, h_levels, fmt='%i dam')

        # The fill's OWN contour family on the charts that read by rung —
        # mirroring the globe (fb_meso_global._field_isolines): isotachs
        # every 20 kt from 40 up on the plain wind charts (300/200 carry
        # the per-class streak ladders instead, and 850 keeps the LLJ
        # family as its wind ink), theta-e every 5 K. Colorbar-hued in a
        # white halo — draw_labeled_isotherms' treatment, generalized.
        if levels is not None and variable in ('wind_speed', 'theta_e') \
                and level not in (30000, 20000):
            from matplotlib import colormaps as _cmaps
            _fcm = _cmaps[cmap] if isinstance(cmap, str) else cmap
            _fnorm = mcolors.Normalize(vmin=float(np.min(levels)),
                                       vmax=float(np.max(levels)))
            if variable == 'theta_e':
                draw_field_contours(
                    ax, grid_x, grid_y, data,
                    np.arange(float(np.min(levels)),
                              float(np.max(levels)) + 1.0, 5.0),
                    _fcm, _fnorm, fmt='%dK')
            elif level != 85000:
                draw_field_contours(
                    ax, grid_x, grid_y, data,
                    np.arange(40.0, float(np.max(levels)) + 1.0, 20.0),
                    _fcm, _fnorm, fmt='%d kt')

        # ... except on theta-e, whose 5 K family IS the thermal read —
        # air-temperature isotherms over it would ink the same chart twice.
        if level in [92500, 85000, 70000, 50000] and variable != 'theta_e':
            temp_c = temp - 273.15
            if variable == 'relative_humidity':
                # RH charts: the isotherms are the secondary field here, and at
                # 2 °C they buried the isohumes over Western terrain. 4 °C +
                # faded lines (labels stay bold) demote them to background.
                draw_isotherms(ax, grid_x, grid_y, temp_c, levels_interval=4,
                               alpha=0.6)
            elif variable == 'temperature':
                # Same-hue trap: cyan/red lines + labels vanish into the
                # RdYlBu_r fill's own blue/red ends, so the CASING carries the
                # contrast. It used to be white, which failed across the ramp's
                # pale-yellow middle -- measured in CIE L*, white sits within
                # dL*<20 of 40% of RdYlBu_r. This dark grey clears the fill
                # (which bottoms out at L*28) over all but 15% of the ramp, and
                # stays dL* 49/34 from the cyan/orange lines it has to separate.
                # Mid greys are NOT usable here: #909090 lands dL* 2-13 from
                # those same line colours and swallows them. Kept off pure black
                # (dL* 24) so the isotherm family still reads apart from the
                # white-SOLID-black-cased heights.
                draw_isotherms(ax, grid_x, grid_y, temp_c,
                               casing_color='#383838')
            elif variable == 'vorticity':
                # Seismic fill is saturated blue/red everywhere the chart
                # matters; the (all-cold at 500 hPa) cyan tier sank into the
                # blue. Gold contrasts against BOTH lobes; black casing.
                draw_isotherms(ax, grid_x, grid_y, temp_c,
                               cold_color='#FFD700', warm_color='#FFD700')
            else:
                draw_isotherms(ax, grid_x, grid_y, temp_c, levels_interval=2)

        # RH charts (any level, analysis + forecast + adapters): tiered dashed
        # isohumes tracing the BuGn fill with inline '%' labels, mirroring the
        # surface RH product. Same knobs as there; the orange/gold/lime tiers
        # stay distinct from the cyan/red dashed isotherms sharing the map.
        if variable == 'relative_humidity':
            draw_isohumes(ax, grid_x, grid_y, data, interval=10,
                          sigma=1.0, label_interval=20, label_zorder=11.7,
                          alpha=0.55)

        # =========================================================
        # --- DERIVED JET DYNAMICS & SHORTWAVES ---
        # =========================================================
        
        # 1. Low Level Jet (850mb)
        if level == 85000 and variable == 'wind_speed':
            wind_kts = compute_wind_speed(u, v)
            # The LLJ is a NAMED FEATURE, not a background analysis, so it
            # stays the heaviest wind family on the chart -- but heaviest now
            # means 1.4-2.0 px against the isotach ladder's 0.6-1.2, not 2.5-4.0
            # px under a 5 px casing with a 12 pt bold plate on it. That was
            # larger than a city name for a line that annotates the fill.
            cs_llj = ax.contour(grid_x, grid_y, wind_kts, levels=[45, 55, 65],
                                colors=['#FFD700', '#FF8C00', '#FF0000'],
                                linewidths=[1.4, 1.7, 2.0], zorder=4.2)
            cs_llj.set_path_effects([pe.Stroke(linewidth=2.8, foreground='black'), pe.Normal()])

            clabels_llj = ax.clabel(cs_llj, fmt='LLJ %d kt', inline=True,
                                    inline_spacing=2, fontsize=CONTOUR_LABEL_FS)
            for lbl in clabels_llj:
                # A shade more outline than the house 1.2: this one is white on
                # a bright cyan-magenta wind fill, where 1.2 px of black is not
                # enough to hold the glyphs apart from it.
                lbl.set_path_effects([pe.withStroke(linewidth=1.6, foreground='black'), pe.Normal()])
                lbl.set_fontweight(CONTOUR_LABEL_WEIGHT)
                lbl.set_color('white')

        # 2. Jet Streaks (300/200 hPa) — per-class isotach ladders
        # A tropical cyclone carries its own >=90 kt wind ring at 300 hPa, so the
        # streak contours (and, below, the axis tracer) are gated by two
        # independent vortex tests before anything is drawn:
        #   (a) closed-low test — closed height minimum + strong cyclonic vort
        #       core, the same detector draw_shortwave_axes already uses;
        #   (b) turning-radius test — >=45 kt flow curving CYCLONICALLY tighter
        #       than TC_CURV_RADIUS is a vortex ring, not a jet. Direction alone
        #       ("no easterly jets") is NOT sufficient: an NH TC's southern
        #       flank blows westerly, so half of every TC ring would survive a
        #       pure u > 0 filter.
        tc_zone_300, cyc_curv_300, vortex_cell_300 = None, None, None
        gw_factor_300, cls_grid_300, t500_c, _tc_centres = None, None, None, []
        _jca = None
        # 20000 Pa joins the gate for the Mideast adapter's 200-hPa STJ chart,
        # with its own threshold column in JET_CLASS_PARAMS (the STJ cores AT
        # 200 hPa and runs 20-40 kt hotter there; the PFJ/AJ sit above theirs).
        if level in (30000, 20000) and variable == 'wind_speed':
            # The COMPUTE half — classification, vortex gates, gradient-wind
            # scaling, core seeding — lives in jet_core_analysis: one body,
            # two callers (this chart and fb_meso_global's world view), so
            # the meteorology cannot fork. Everything from here on only
            # DRAWS what that seam handed back. Its narration (the sweaty
            # block) now prints before the streaks are drawn rather than
            # after; nothing in between printed, so the log reads the same.
            _jca = jet_core_analysis(grid_x, grid_y, hgt, u, v,
                                     temp_500, level)
            jp = _jca["jp"]
            wind_kts = _jca["wind_kts"]
            tc_zone_300 = _jca["tc_zone"]
            _tc_centres = _jca["tc_centres"]
            cyc_curv_300 = _jca["cyc_curv"]
            vortex_cell_300 = _jca["vortex_cell"]
            gw_factor_300 = _jca["gw_factor"]
            t500_c = _jca["t500_c"]
            cls_grid_300 = _jca["cls_grid"]
            _d_deg = _jca["d_deg"]     # the axis-seed clamp reads it below

            if cls_grid_300 is not None:
                # Per-class ladders. The masked field comes off the seam
                # (see jet_core_analysis's streak_base note), so the world
                # view's streak lines and these drawn ones mask identically.
                streak_base = _jca["streak_base"]
                # NaN = unhatched; a hatched cell carries its oval's bounding
                # level. Filled by the CORE block (hatch_jet_max runs per
                # star, and stars exist only once the cores are seeded), then
                # read back to turn the inline label on each oval's own ring
                # green -- so the streak labels are collected here and
                # recoloured there.
                _hatch_rung_300 = np.full(grid_x.shape, np.nan)
                _streak_lbls_300 = []
                for _cid in (JET_AJ, JET_PFJ, JET_STJ):
                    _fld = np.where(cls_grid_300 == _cid, streak_base, np.nan)
                    # EVERY interval the colorbar carries, not a sparse jet
                    # ladder. `levels` is the same array the fill and the
                    # colorbar are built from, so an isotach is drawn wherever
                    # the bar has a step -- which is what an isotach analysis
                    # is. jet_streak_levels picked three or four rungs off the
                    # CORE floor, so a jet with 60 and 70 and 80 kt in it drew
                    # one line and looked like it had one isotach.
                    #
                    # Trimmed to what this class's field actually spans, or
                    # contour spends its time on levels that cannot close.
                    if np.isfinite(_fld).any():
                        _lo, _hi = float(np.nanmin(_fld)), float(np.nanmax(_fld))
                        _lv = [float(v) for v in (levels if levels is not None
                                                  else jet_streak_levels(level, _cid, _hi))
                               if _lo < float(v) <= _hi]
                    else:
                        _lv = []
                    if not _lv:
                        continue
                    # GRAY, dashed. These are ISOTACHS -- the speed field --
                    # and they are not the jet stream line. Colouring them by
                    # class had them competing with the axis for the same
                    # meaning; grayscale says "this is speed" and leaves the
                    # red-outlined axis to say "this is the jet".
                    _grays = streak_line_grays(_lv)
                    # No hatching here. The green jet max ovals are drawn in
                    # the core block, one per STAR -- the seeder decides what
                    # a jet max is, not the isotach field. Hatching closed
                    # field maxima from here was tried and reverted twice:
                    # bounding at the top rung starved the secondary cores,
                    # and bounding every closed rung grew ovals on 30 kt
                    # terrain bumps. See hatch_jet_max.
                    # DASHED, so the ladder leading up to the core reads as
                    # a run-up rather than as a stack of equal rings -- and so
                    # the one SOLID oval on the chart is unambiguously the
                    # hatched jet max (drawn by hatch_jet_max).
                    cs_streak = ax.contour(grid_x, grid_y, _fld, levels=_lv,
                                           colors=_grays, linestyles='--',
                                           linewidths=np.linspace(0.6, 1.2, len(_lv)).tolist(),
                                           zorder=4.2)
                    # A THIN halo in the opposite tone. This is what actually
                    # buys the contrast (see JET_CLASS_COLORS): the fill is
                    # bright everywhere, so a white AJ ring on cyan is 1.3:1 on
                    # its own. 1.6 px is deliberately narrower than the 2.0 px
                    # thinnest ring -- a halo WIDER than the line fills the gaps
                    # between dashes and the ring comes back reading solid,
                    # which is what the 5 px casing did before.
                    # No halo. A stroke wider than the line fills the dash
                    # gaps, and gray carries itself on the bright fill.
                    # INLINE now, which reverses an old decision on purpose.
                    # It was inline=False because an inline label DELETES the
                    # contour under itself -- measured 108 of 1131 path
                    # vertices gone for ONE label -- and on a SOLID ring that
                    # gap read as a broken streak.
                    #
                    # The rings are dashed now, so a gap where the number sits
                    # is indistinguishable from the gaps the dash pattern
                    # already puts there. The reason to avoid inline is gone,
                    # and inline is what an isotach is supposed to look like:
                    # the number in the line, not floating on top of it.
                    # "60 kt" -- small, gray, no class prefix. The prefix
                    # belonged to a sparse jet ladder where each ring was a
                    # named feature; on a full isotach analysis it is three
                    # extra characters on every line, repeated dozens of times.
                    clabels_streak = ax.clabel(cs_streak, fmt='%d kt',
                                               inline=True, inline_spacing=2,
                                               fontsize=CONTOUR_LABEL_FS)
                    # Each number wears its own ring's colour, so the label
                    # and the line read as one object -- EXCEPT where the ring
                    # is the one that closes around a hatched jet max. That
                    # number is the max's speed, so it wears the max's green.
                    # The green half happens in the CORE block (the ovals do
                    # not exist yet); the labels are collected for it here.
                    for lbl in clabels_streak:
                        _m = re.search(r'(\d+)\s*kt', lbl.get_text() or '')
                        _lvl_gray = dict(zip([float(v) for v in _lv], _grays))
                        lbl.set_color(_lvl_gray.get(float(_m.group(1)), (0.3,) * 3)
                                      if _m else (0.3,) * 3)
                        _streak_lbls_300.append(lbl)
                        lbl.set_fontweight(CONTOUR_LABEL_WEIGHT)
                        # A THIN BLACK outline. Thin is the operative word: a
                        # heavy halo at 7 pt swallows the glyphs and the number
                        # reads as the halo's colour instead of its own.
                        lbl.set_path_effects([
                            pe.withStroke(linewidth=CONTOUR_LABEL_STROKE,
                                          foreground='black'),
                            pe.Normal()])
            else:
                # Legacy single ladder (no 500-hPa temp -> no classification)
                streak_field = np.where(vortex_cell_300, np.nan, wind_kts)
                _legacy_lv = [90, 110, 130, 150]
                # Styled like the per-class ladder above, which is the same
                # analysis drawn from a classified field: the legacy branch was
                # still on 2.0-4.0 px rings with 12 pt bold WHITE numbers, so
                # losing the 500 hPa temperature fetch changed how the chart
                # LOOKED, not just how much it knew.
                _legacy_grays = streak_line_grays(_legacy_lv)
                cs_streak = ax.contour(grid_x, grid_y, streak_field, levels=_legacy_lv,
                                       colors=_legacy_grays,
                                       linestyles='--',
                                       linewidths=np.linspace(0.6, 1.2,
                                                              len(_legacy_lv)).tolist(),
                                       zorder=4.2)

                clabels_streak = ax.clabel(cs_streak, fmt='%d kt', inline=True,
                                           inline_spacing=2,
                                           fontsize=CONTOUR_LABEL_FS)
                _legacy_gray = dict(zip([float(v) for v in _legacy_lv], _legacy_grays))
                for lbl in clabels_streak:
                    lbl.set_path_effects([pe.withStroke(linewidth=CONTOUR_LABEL_STROKE,
                                                        foreground='black'), pe.Normal()])
                    lbl.set_fontweight(CONTOUR_LABEL_WEIGHT)
                    _m = re.search(r'(\d+)\s*kt', lbl.get_text() or '')
                    lbl.set_color(_legacy_gray.get(float(_m.group(1)), (0.3,) * 3)
                                  if _m else (0.3,) * 3)

        # 3. Jet Axes Tracing (Core Seeding Algorithm)
        # Classification, per-class thresholds, curvature gates and the
        # gradient-wind factor all come from the shared block above; this
        # block only runs when it produced a class grid (wind_speed chart at
        # 30000/20000 Pa with a 500-hPa temperature fetch).
        if level in (30000, 20000) and cls_grid_300 is not None:
            import matplotlib.lines as mlines

            # The legend block far below asks which classes actually reached
            # jet grade inside the frame; the mask is one comparison, so it
            # is recomputed here rather than shipped across the seam.
            jet_mask = wind_kts >= _jca["mask_eff"]

            # The TRACING lives in trace_jet_axes now — one body, two
            # callers, same rule as jet_core_analysis: this chart passes its
            # own axes and keeps every drawn artist exactly as before; the
            # world view passes a throwaway axes and takes the geometry.
            trace_jet_axes(ax, grid_x, grid_y, _jca, list(EXTENT))
            cores = _jca["cores"]

            # --- jet max markers -------------------------------------------
            # Stars stay at the true core. (No "STJ 113 kt" tag any more --
            # see the comment at the end of the loop -- so the old tag-reach
            # scaling went with it.)
            # Register every star position first so a label can't sit on a
            # neighbouring core's star (same rule as the city dots).
            register_label_anchors((c['lon'], c['lat']) for c in cores)
            for c in cores:
                _col = JET_SUP_COLOR if c['superposed'] else JET_CLASS_COLORS[c['cls']]
                ax.plot(c['lon'], c['lat'], marker='*', markersize=17,
                        color=_col, markeredgecolor='black', markeredgewidth=1.5,
                        zorder=5.2, transform=ccrs.PlateCarree(), clip_on=True)
                # No text tag on the core. The jet max identifies itself:
                # the innermost dashed ring closes around it and carries its
                # own inline label in the max's green, so the number at the
                # middle of the hatched oval IS the statement that this is
                # the max. A second annotation beside it repeated that in a
                # colour belonging to no scale.

            # The green jet max ovals: one per STAR, drawn here and only
            # here, because the seeder is the single authority on what a jet
            # max is -- hatching closed field maxima directly grew ovals on
            # every 30 kt terrain bump (Evan: "there should only be a green
            # oval around a jet max"). The CLASS-BLIND field goes in on
            # purpose: the airmass boundaries slice straight through real
            # jets, and an oval cut by one is an open arc, which scattered
            # green fragments along every class edge. `levels` is the fill
            # ladder; hatch_jet_max grows off it when a rung will not close.
            for c in cores:
                hatch_jet_max(ax, grid_x, grid_y, streak_base,
                              c['lon'], c['lat'],
                              levels if levels is not None else [],
                              JET_MAX_HATCH_COLOR,
                              rung_out=_hatch_rung_300)

            # Now that the ovals exist, the promise deferred by the streak
            # block: the number on an oval's own bounding ring wears the
            # max's green, so the hatch and the figure inside it read as one
            # statement. Position-tested against _hatch_rung_300, not
            # level-tested, because the same rung can bound an oval at one
            # max and run as an open corridor two states away.
            for lbl in _streak_lbls_300:
                _m = re.search(r'(\d+)\s*kt', lbl.get_text() or '')
                if _m is None:
                    continue
                _lx, _ly = lbl.get_position()
                _lj = int(np.argmin(np.abs(grid_x[0, :] - _lx)))
                _li = int(np.argmin(np.abs(grid_y[:, 0] - _ly)))
                # 2-cell window: the label sits ON the boundary, and the
                # rung grid marks the area inside it.
                _win = _hatch_rung_300[max(_li - 2, 0):_li + 3,
                                       max(_lj - 2, 0):_lj + 3]
                if np.any(_win == float(_m.group(1))):
                    lbl.set_color(JET_MAX_HATCH_COLOR)

            # Legend entries only for classes actually PRESENT in-frame at
            # jet grade (the AJ, gated to |lat|>=50, is structurally
            # unreachable inside the CONUS/AU/ME frames — a permanent AJ
            # entry there advertises a class that can never plot).
            _fx = [pe.Stroke(linewidth=4, foreground='black'), pe.Normal()]
            _inframe = ((grid_x >= EXTENT[0]) & (grid_x <= EXTENT[1]) &
                        (grid_y >= EXTENT[2]) & (grid_y <= EXTENT[3]))
            handles = []
            _cls_labels = (
                (JET_STJ, f"STJ ≥{jp['mask'][JET_STJ]} kt · anticyclonic only"),
                (JET_PFJ, f"PFJ ≥{jp['mask'][JET_PFJ]} kt · both curvatures"),
                (JET_AJ,  f"AJ ≥{jp['mask'][JET_AJ]} kt · cyclonic only"),
            )
            for _cid, _lbl in _cls_labels:
                if (jet_mask & (cls_grid_300 == _cid) & _inframe).any():
                    handles.append(mlines.Line2D([], [], color=JET_CLASS_COLORS[_cid],
                                                 lw=3, label=_lbl, path_effects=_fx))
            if any(c['superposed'] for c in cores):
                handles.append(mlines.Line2D([], [], color=JET_SUP_COLOR, lw=3,
                                             label='STJ/PFJ superposed (shared energy)',
                                             path_effects=_fx))
            if cores:
                handles.append(mlines.Line2D([], [], color='white', marker='*',
                                             markersize=12, lw=0,
                                             markeredgecolor='black',
                                             label='Jet max (kt)', path_effects=_fx))

            if handles:
                # Into the band under the map, drawn after the header.
                key_handles, key_title = handles, "Jet Stream Cores"

            print("="*50 + "\n")

        # 4. Shortwave Troughs & Ridges (plane height-curvature spine)
        if level in [50000, 70000]:
            _axes_kw = {}
            if SECTOR_KEY is None \
                    and draw_shortwave_axes is _NATIVE_AXES_ENGINE:
                # Native full-CONUS chart: floor SEEDS at 28N — the summer
                # subtropical shear band SW of Baja grows zonal 500-hPa eddy
                # valleys (TUTT-ish) that read as junk trough stubs in the
                # bottom-left ocean corner (Evan vetoed them). Seed-only, so
                # a real winter trough seeded in the midlatitudes may still
                # dig south of the floor. Skipped for SPC sub-sectors (a
                # Florida sector legitimately seeds below 28N) and for any
                # adapter-patched engine (they bind their own belt floors).
                # tc_suppress ON here too (was tropical-adapters-only):
                # a Gulf/Atlantic hurricane inside the CONUS frame must
                # not grow trough axes (Evan: nothing barotropic).
                _axes_kw = dict(min_seed_lat=28.0, seed_lat_only=True,
                                tc_suppress=True)
            if _key_axes:
                # Hand the trough/ridge key back instead of letting the engine
                # park it in the map's corner; it goes in the band below.
                key_handles, key_title = [], "Kinematic Axes"
                _axes_kw['key_into'] = key_handles
            draw_shortwave_axes(ax, grid_x, grid_y, u, v, hgt, level, variable,
                                **_axes_kw)

        # =========================================================

        if plot_vort_max and variable == 'vorticity':
            from scipy.ndimage import maximum_filter
            vort_max = maximum_filter(data, size=15)
            local_max = (data == vort_max) & (data > 10)
            y_idx, x_idx = np.where(local_max)
            
            for i in range(len(y_idx)):
                lon_val = grid_x[y_idx[i], x_idx[i]]
                lat_val = grid_y[y_idx[i], x_idx[i]]
                
                if (EXTENT[0] <= lon_val <= EXTENT[1]) and (EXTENT[2] <= lat_val <= EXTENT[3]):
                    ax.plot(lon_val, lat_val, 'X',
                            color='yellow', markersize=14, markeredgecolor='black', 
                            markeredgewidth=2, zorder=6, transform=ccrs.PlateCarree(), clip_on=True)
                    ax.text(lon_val + 0.4, lat_val + 0.4,
                            f"{data[y_idx[i], x_idx[i]]:.0f}", color='yellow', fontsize=10,
                            fontweight='bold', path_effects=TEXT_OUTLINE, zorder=7, 
                            transform=ccrs.PlateCarree(), clip_on=True)

        skip = sector_barb_skip(24 if not plot_vort_max else 16)
        barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                            u_wind_knots[::skip, ::skip], v_wind_knots[::skip, ::skip],
                            transform=ccrs.PlateCarree(), length=BARB_LEN,
                            color='black', linewidth=BARB_LW, zorder=4), 'black')

        # Gridded values over the fill, opt-in (--temp-stamps / the GUI's
        # Temps switch). Last of the in-map furniture, after the isotherm
        # labels and the jet/vort annotations the stamps have to miss. `data`
        # IS the Celsius field on this branch (see the dispatch at the top).
        if DRAW_TEMP_STAMPS and variable == 'temperature':
            # CELSIUS up here, so the unit override -- and the ramp off the
            # fill, which is RdYlBu_r over this level's own level ladder.
            stamp_temperatures(ax, grid_x, grid_y, data, fmt='{:.0f}°C',
                               cmap=getattr(main_cf, 'cmap', None),
                               norm=getattr(main_cf, 'norm', None))

        draw_glass_map_header(fig, f"{title}", run_date.strftime('%d %B %Y %H:%MZ'),
                              x0=_map_rect[0], width=_map_rect[2], tray=_tray,
                              badge_text="FROSTBYTE", ax=ax)
        # Jet cores or kinematic axes — whichever this level carries — in the
        # band under the map. The colorbar here sits a notch lower than the
        # house one (_cbar_rect_under_map's y=0.08), hence UA_CB_TOP_FRAC.
        draw_key_band(fig, ax, key_handles, key_title, fontsize=10,
                      floor_frac=UA_CB_TOP_FRAC)

        buf = io.BytesIO()
        plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception as e:
        fb_softfail.note("upper air map", e)
        logging.error(f"Upper Air Generation Error: {e}", exc_info=True)
        return None
    
# ====================================================================
# 7. UNIFIED PIPELINE RUNNERS
# ====================================================================

def run_upper_air_pipeline(level, variable, cmap, title, cb_label, levels=None, wv_background=False, plot_vort_max=False, file_tag=None, run_date=None):
    """RAP-only pipeline with actual GOES-16 overlay integration.

    ``run_date`` (optional): stamp for the header + filename. Defaults to now
    (analysis). Forecast adapters (WPac/AU --fhr, forecast_maps.py) pass the
    forecast VALID time here so the map header and filename reflect it."""
    if run_date is None:
        run_date = analysis_stamp()

    grid_x, grid_y, hgt, u, v, temp, rh = blend_upper_air_models(level, EXTENT)
    
    sat_ds, sat_var, wv_composite = None, None, None
    if wv_background:
        if SECTOR_KEY is not None:
            # SPC sub-sector: a single near-nadir bird (GOES-West for the 3 western
            # sectors, GOES-East for the rest) reprojected to PlateCarree, INSTEAD of
            # the two-bird composite -- one clean shot with no seam over a box small
            # enough that one bird sees all of it well.
            _bird = _SPC_SECTOR_BIRD.get(SECTOR_KEY, 'goes_east')
            wv_composite = fetch_goes_wv_single(EXTENT, _bird)
        else:
            # Full CONUS (or an adapter region): the GOES East+West composite --
            # nadir-quality coast to coast, since no single bird images all of CONUS well.
            wv_composite = fetch_composite_wv(EXTENT)
        # Either way, fall back to the single GOES-East fetch, then the RH simulation.
        if wv_composite is None:
            sat_ds, sat_var = fetch_goes_ch9()

    if grid_x is not None:
        # WV products (every region -- CONUS + all adapters route through here)
        # draw geography RED over a black halo: the usual theme colors disappear
        # into the WV palette -- its cold end IS teal/light-blue (kills cyan),
        # most of the map is blue (kills black), and white reads as height
        # contours. That decision now lives in generate_upper_air_map, which
        # passes the accent straight to draw_geo_cyan, so nothing here has to
        # pre-set (and restore) the module globals.
        buf = generate_upper_air_map(grid_x, grid_y, hgt, u, v, temp, rh, run_date,
                                     level, variable, cmap, title, cb_label, levels,
                                     wv_background=wv_background, plot_vort_max=plot_vort_max,
                                     sat_ds=sat_ds, sat_var=sat_var, wv_composite=wv_composite)
        if buf:
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            stem = file_tag if file_tag else variable
            filename = sector_filename(f"{stem}_{int(level/100)}mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png")
            out_path = os.path.join(OUTPUT_DIR, filename)
            with open(out_path, 'wb') as f: 
                f.write(buf.getbuffer())
            logging.info(f"✅ Generated {filename}")
            fb_softfail.attach(out_path)   # not saved through save_map_buf
            # Optional per-adapter post-processing (e.g. Mideast side-crop). Runs
            # BEFORE the 'Saved' line so the GUI never previews an un-cropped file.
            if callable(POST_SAVE_HOOK):
                try:
                    POST_SAVE_HOOK(out_path)
                except Exception as _e:
                    logging.warning(f"POST_SAVE_HOOK failed on {filename}: {_e}")
            # Full-path line so the GUI's DYNAMIC preview regex ('✅ ... Saved:
            # <path>.png') resolves the file. A bare 'Generated <filename>' does
            # not exist relative to the GUI's CWD (the PNG lives in OUTPUT_DIR).
            print(f"✅ Saved: {out_path}", flush=True)

def run_wind300():
    logging.info("Starting 300mb pipeline with Dual-Level Jet Axis fetch...")
    
    # Standard 300mb fetch
    grid_x, grid_y, hgt, u, v, temp, rh = blend_upper_air_models(30000, EXTENT)
    
    # Dual-fetch: Get 500mb solely for the Jet Axes thermal masking
    _, _, _, _, _, temp_500, _ = blend_upper_air_models(50000, EXTENT)
    
    if grid_x is not None:
        run_date = analysis_stamp()
        buf = generate_upper_air_map(grid_x, grid_y, hgt, u, v, temp, rh, run_date, 
                                     30000, 'wind_speed', 'cool', 
                                     'RAP Analysis: 300-hPa Jet Stream, Streaks & Axes',
                                     'Wind Speed (knots)',
                                     jet_fill_levels(compute_wind_speed(u, v), 200),
                                     temp_500=temp_500)
        if buf:
            filename = sector_filename(f"wind_speed_300mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png")
            save_map_buf(buf, os.path.join(OUTPUT_DIR, filename))

def run_wind200():
    logging.info("Starting 200mb pipeline with Dual-Level Jet Axis fetch...")

    # Standard 200mb fetch (the level where the subtropical/polar jet cores peak)
    grid_x, grid_y, hgt, u, v, temp, rh = blend_upper_air_models(20000, EXTENT)

    # Dual-fetch: Get 500mb solely for the Jet Axes thermal masking
    _, _, _, _, _, temp_500, _ = blend_upper_air_models(50000, EXTENT)

    if grid_x is not None:
        run_date = analysis_stamp()
        buf = generate_upper_air_map(grid_x, grid_y, hgt, u, v, temp, rh, run_date,
                                     20000, 'wind_speed', 'cool',
                                     'RAP Analysis: 200-hPa Jet Stream, Streaks & Axes',
                                     'Wind Speed (knots)',
                                     jet_fill_levels(compute_wind_speed(u, v), 230),
                                     temp_500=temp_500)
        if buf:
            filename = sector_filename(f"wind_speed_200mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png")
            save_map_buf(buf, os.path.join(OUTPUT_DIR, filename))

def run_wind500():
    run_upper_air_pipeline(50000, 'wind_speed', 'YlOrBr', 'RAP Analysis: 500-hPa Wind Speeds and Heights', 'Wind Speed (knots)', np.arange(20, 181, 10))

def run_vort500():
    run_upper_air_pipeline(50000, 'vorticity', 'seismic', 'RAP Analysis: 500-hPa Relative Vorticity and Heights', 'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41), plot_vort_max=True)

def run_temp500():
    run_upper_air_pipeline(50000, 'temperature', 'RdYlBu_r', 'RAP Analysis: 500-hPa Temperature and Heights', 'Temperature (°C)', np.arange(-54, 7, 3))

def run_temp700():
    run_upper_air_pipeline(70000, 'temperature', 'RdYlBu_r', 'RAP Analysis: 700-hPa Temperature and Heights', 'Temperature (°C)', np.arange(-33, 22, 3))

def run_temp850():
    run_upper_air_pipeline(85000, 'temperature', 'RdYlBu_r', 'RAP Analysis: 850-hPa Temperature and Heights', 'Temperature (°C)', np.arange(-27, 31, 3))

def run_thetae850():
    run_upper_air_pipeline(85000, 'theta_e', 'turbo', 'RAP Analysis: 850-hPa Theta-E and Heights', 'Theta-E (K)', np.arange(240, 381, 5))

def run_thetae700():
    run_upper_air_pipeline(70000, 'theta_e', 'turbo', 'RAP Analysis: 700-hPa Theta-E and Heights', 'Theta-E (K)', np.arange(250, 361, 5))

def run_500wv():
    run_upper_air_pipeline(50000, 'vorticity', 'RdBu_r',
                           'RAP 500mb Analysis — Water Vapor / Heights / Vort Max',
                           'Vorticity (10⁻⁵ s⁻¹)', np.linspace(-25, 25, 51),
                           wv_background=True, plot_vort_max=True, file_tag='vorticity_wv')


def _fetch_precip_rate_ncss(catalog_url, extent, fhr_hook=None):
    """Surface precip RATE in mm/hr over `extent` from any TDS NCSS dataset.
    Prefers an instantaneous Precipitation_rate variable (kg m-2 s-1 -> x3600);
    falls back to a 1-hr (then any) precipitation Accumulation, whose mm over
    the interval reads as ~mm/hr. `fhr_hook(query)` lets adapters inject their
    forecast-hour selection so --fhr charts get precip at the VALID time.
    Returns (lon2d, lat2d, rate_mmhr) or None -- callers treat None as
    'no precip layer', never an error."""
    try:
        ds = _tds_subset(catalog_url)
        avail = set(ds.variables)
        var, scale = None, 3600.0
        if 'Precipitation_rate_surface' in avail:
            var = 'Precipitation_rate_surface'
        else:
            var = next((v for v in sorted(avail) if v.startswith('Precipitation_rate')), None)
        if var is None:
            var = next((v for v in sorted(avail)
                        if 'precipitation' in v.lower() and '1hr_Accumulation' in v), None) \
                  or next((v for v in sorted(avail)
                           if 'precipitation' in v.lower() and 'Accumulation' in v), None)
            scale = 1.0
        if var is None:
            logging.info("Precip layer: dataset has no precipitation variable; skipping.")
            _drop_last_model()
            return None
        q = ds.query()
        q.lonlat_box(north=extent[3] + 2, south=extent[2] - 2,
                     east=extent[1] + 2, west=extent[0] - 2)
        q.accept('netcdf4'); q.add_lonlat(True); q.variables(var)
        if fhr_hook:
            fhr_hook(q)
        else:
            _apply_analysis_time(q)
        data = ds.get_data(q)
        v = np.ma.filled(np.squeeze(data.variables[var][:]), np.nan).astype('float64')
        if v.ndim == 3:
            v = v[0]
        lon = data.variables['lon' if 'lon' in data.variables else 'longitude'][:]
        lat = data.variables['lat' if 'lat' in data.variables else 'latitude'][:]
        lon = np.ma.filled(np.squeeze(lon), np.nan).astype('float64')
        lat = np.ma.filled(np.squeeze(lat), np.nan).astype('float64')
        lon = np.where(lon > 180.0, lon - 360.0, lon)   # GFS serves 0-360 (see adapters)
        # ...and on a GLOBAL ask that fold CUTS the axis: 0..180 followed by
        # -179.75..-0.25. Roll it (and the field with it) back into one
        # ascending run. A mesh that jumps 180 -> -179.75 mid-array hands
        # contourf a quad 360 degrees wide, so a single wet cell at the
        # dateline fills its band straight across the map -- and a
        # nearest-neighbor resampler downstream (fb_meso_global's globe
        # layer) gets a non-monotonic axis, which np.interp does not
        # reject, it misreads.
        # A no-op for a regional ask: its axis never crosses the dateline.
        if lon.ndim == 1 and lon.size > 1 and v.shape[-1] == lon.size:
            _cut = np.flatnonzero(np.diff(lon) < 0)
            if _cut.size == 1:
                _k = int(_cut[0]) + 1
                lon = np.roll(lon, -_k)
                v = np.roll(v, -_k, axis=-1)
        if lon.ndim == 1:
            lon2d, lat2d = np.meshgrid(lon, lat)
        else:
            lon2d, lat2d = lon, lat
        logging.info(f"Precip layer: {var} fetched ({v.shape}).")
        return lon2d, lat2d, v * scale
    except Exception as e:
        logging.warning(f"Precip layer unavailable ({e}).")
        _drop_last_model()
        return None


def fetch_precip_rate(extent):
    """Default (CONUS) precip source for the thickness chart: RAP surface rate.
    Regional adapters repoint this name at their own model in their patch
    block, e.g.
        wm.fetch_precip_rate = lambda ext: wm._fetch_precip_rate_ncss(
            GFS_CATALOG, ext, _apply_fhr)
    run_thickness_pipeline resolves it from wm's globals at call time."""
    return _fetch_precip_rate_ncss(
        'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml',
        extent)


def run_thickness_pipeline(title=None, file_tag='thickness', run_date=None):
    """MSLP & 1000–500 hPa thickness — the classic rain/snow-line panel.

    Dual-level fetch through blend_upper_air_models (both calls resolve
    fetch_upper_air_model from module globals, so every regional adapter's
    model patch applies automatically — RAP here, GFS in the adapters):
    thickness = (Z500 − Z1000)/10 dam. MSLP is approximated from the 1000 hPa
    height (p ≈ 1000 + Z1000/8 hPa, the standard ~8 m-per-hPa near-surface
    conversion) so the product needs NO per-region surface fetch and no
    satellite imagery — one data path for every region.

    Rendering follows the classic convention: thickness fill anchored on
    540 dam (blue = cold/snow side everywhere on Earth), dashed thickness
    contours blue below / red above, with three accented reference lines —
    528 (purple, deep-cold/reliable-snow), 540 (bold blue, rain/snow line)
    and 570 (orange, warm-side airmass edge) — plus a small key, and the
    house white isobars (draw_isobars) on top. Called directly by the
    regional adapters' run_thickness() with their own title/file_tag/time."""
    if run_date is None:
        run_date = analysis_stamp()
    if title is None:
        title = 'RAP Analysis: MSLP & 1000–500 hPa Thickness'

    grid_x, grid_y, hgt500, _u, _v, _t, _r = blend_upper_air_models(50000, EXTENT)
    _gx, _gy, hgt1000, _u1, _v1, _t1, _r1 = blend_upper_air_models(100000, EXTENT)
    if grid_x is None or hgt500 is None or hgt1000 is None:
        logging.error("Thickness needs both the 500 mb and 1000 mb height "
                      "fields, and at least one of them didn't download.")
        return

    thk = gaussian_filter((np.asarray(hgt500) - np.asarray(hgt1000)) / 10.0, sigma=1.5)  # dam
    mslp = 1000.0 + np.asarray(hgt1000) / 8.0                                            # hPa

    # 850 mb flow: barbs crossing the thickness isopleths read directly as
    # warm/cold advection (thickness lines are column isotherms). Optional --
    # a failed fetch just drops the barbs, never the chart.
    u850 = v850 = None
    try:
        _g8x, _g8y, _h8, u850, v850, _t8, _r8 = blend_upper_air_models(85000, EXTENT)
    except Exception as _e:
        logging.warning(f"Thickness: 850 mb winds unavailable ({_e}).")

    # Precip-rate layer: where the weather actually is (essential in summer,
    # when the thickness field itself is nearly flat). Adapter-patchable.
    precip = None
    try:
        precip = fetch_precip_rate(EXTENT)
    except Exception as _e:
        logging.warning(f"Thickness: precip layer unavailable ({_e}).")

    try:
        # Band under the map for the reference-line key (see key_plate). This
        # plate's bars are the house pair at y=0.095, not the upper-air one.
        # Boxology adds a second row to that band (see DRAW_BOXOLOGY below) --
        # key_plate has to know the row count before the figure is built, since
        # it is what decides how tall the canvas grows to fit it.
        _key_rows = 2 if DRAW_BOXOLOGY else 1
        _fig_size, _map_rect = key_plate(EXTENT, rect=UA_MAP_RECT, rows=_key_rows)
        fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
        ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
        ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

        draw_geo_cyan(ax)

        gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR, alpha=0.4, linestyle='--')
        gl.top_labels = False; gl.right_labels = False
        gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

        _tray = add_map_glass_tray(fig, ax)

        draw_interstates_from_shapefile(ax)
        draw_major_cities(ax)

        # Fill: anchored at 540 dam so blue always reads "cold sector", with a
        # range wide enough for arctic CONUS outbreaks (~480) through the deep
        # tropics (~595) without per-region tuning.
        fill_levels = np.arange(474, 601, 3)
        norm = mcolors.TwoSlopeNorm(vmin=474, vcenter=540, vmax=600)
        cf = ax.contourf(grid_x, grid_y, thk, levels=fill_levels, cmap='RdYlBu_r',
                         norm=norm, alpha=0.60, zorder=1.2, extend='both',
                         transform=ccrs.PlateCarree())

        # Boxology: crosshatched warm/cold thermal advection read off where the
        # isobars cross the thickness lines (see fb_boxology's module doc for
        # the derivation). Opt-in (--boxology / the GUI's Boxology switch) --
        # it is a genuinely different reading of the chart, not a default one,
        # and a hand analyst's own shading is exactly this dense only over a
        # sharpening wave, so it stays quiet everywhere else. Sits on the fill
        # and under the precip layer and the contour lines (its own zorder is
        # already tuned to fall there); a failure here drops the overlay, never
        # the chart.
        _boxology_adv = None
        if DRAW_BOXOLOGY:
            try:
                import fb_boxology
                # shade_boxES, not shade_boxology: the boxes the two contour
                # families actually cut the map into, each filled flat the way
                # a hand analyst shades one. The smooth per-pixel field the
                # hatch version draws is the same quantity, but it is not the
                # technique -- and at chart scale it read as a faint wash.
                # elev_m feeds the terrain taper off the same ETOPO cache the
                # hillshade fills; a None (offline first render) skips the
                # taper, not the shading.
                _boxology_adv = fb_boxology.shade_boxes(
                    ax, grid_x, grid_y, mslp, thk,
                    elev_m=fb_boxology.sample_dem(grid_x, grid_y))
            except Exception as _e:
                logging.warning(f"Thickness: boxology shading skipped ({_e}).")

        # Precip rate over the thickness fill, under the contour lines. Masked
        # below 0.2 mm/hr so dry air keeps the thickness coloring.
        pf = None
        p_levels = [0.2, 0.5, 1, 2, 4, 8, 16, 32]
        if precip is not None:
            plon, plat, prate = precip
            pr = np.ma.masked_invalid(np.ma.masked_less(prate, 0.2))
            if pr.count() > 0:
                p_cmap = mcolors.ListedColormap(['#9BE29B', '#4FCB4F', '#1FA81F',
                                                 '#F7F754', '#F7B32B', '#EE5A2A',
                                                 '#C21F1F'])
                p_cmap.set_over('#7A0F0F')
                p_norm = mcolors.BoundaryNorm(p_levels, p_cmap.N)
                pf = ax.contourf(plon, plat, pr, levels=p_levels, cmap=p_cmap,
                                 norm=p_norm, alpha=0.9, zorder=1.6, extend='max',
                                 transform=ccrs.PlateCarree())

        # Classic dashed thickness lines, 6 dam apart: blue cold of 540, red
        # warm of it. Three reference lines are pulled out of the generic sets
        # and drawn bold in their own colors — the canonical trio a forecaster
        # eyeballs first: 528 (deep-cold core; snow accumulates at low
        # elevation / sea level), 540 (the classic rain/snow line), and 570
        # (warm-side airmass boundary; ~poleward edge of the warm sector).
        # Thinned onto the house scale (was 1.6 background / 3.0-3.4 accent).
        # The HIERARCHY is the point of this family and survives intact: the
        # three reference lines still run at roughly twice the background
        # weight, they are just no longer twice the weight of a height contour.
        _accent = {528, 540, 570}
        blue_bg = [v for v in np.arange(438, 540, 6) if v not in _accent]
        red_bg  = [v for v in np.arange(546, 649, 6) if v not in _accent]
        line_specs = [
            (blue_bg, '#2E7DFF', 0.9),   # ordinary cold-side lines
            (red_bg,  '#FF4536', 0.9),   # ordinary warm-side lines
            ([528],   '#B84DFF', 1.8),   # purple: deep-cold / reliable-snow line
            ([540],   '#2E7DFF', 2.0),   # blue (bold): classic rain/snow line
            ([570],   '#FF8C1A', 1.8),   # orange: warm-side airmass boundary
        ]
        for lv, color, lw in line_specs:
            cs = ax.contour(grid_x, grid_y, thk, levels=lv, colors=color,
                            linewidths=lw, linestyles='dashed', zorder=2.2,
                            transform=ccrs.PlateCarree())
            cs.set_path_effects([pe.Stroke(linewidth=lw + 1.0, foreground='black'), pe.Normal()])
            labels = ax.clabel(cs, fmt='%d', inline=True, inline_spacing=2,
                               fontsize=CONTOUR_LABEL_FS)
            for lb in labels:
                lb.set_fontweight(CONTOUR_LABEL_WEIGHT)
                lb.set_path_effects([pe.withStroke(linewidth=CONTOUR_LABEL_STROKE,
                                                   foreground='black'), pe.Normal()])

        # Compact key for the three accented reference lines (self-documents
        # the color code without the reader needing to know the convention).
        # Built here, drawn in the band under the map after the header.
        _thk_key = []
        try:
            from matplotlib.lines import Line2D
            _thk_key = [
                Line2D([0], [0], color='#B84DFF', lw=3.0, ls='--',
                       label='528 — cold core (snow sticks at low elev.)'),
                Line2D([0], [0], color='#2E7DFF', lw=3.4, ls='--',
                       label='540 — rain/snow line'),
                Line2D([0], [0], color='#FF8C1A', lw=3.0, ls='--',
                       label='570 — warm-side airmass edge'),
            ]
        except Exception as _e:
            logging.warning(f"Thickness: reference-line key skipped ({_e}).")

        # Boxology's own row, appended below the reference lines rather than
        # merged into that row -- 3 line handles plus 4 hatch chips in one row
        # is unreadable, and _key_rows already reserved the second row for
        # exactly this. n=2 (slack/knotted only): the band is one row of
        # figure width, not three, so the middle sample from fb_boxology's
        # standalone key would just crowd it without adding information a
        # forecaster reading it needs.
        if DRAW_BOXOLOGY and _boxology_adv is not None:
            try:
                _thk_key += fb_boxology.key_handles(n=2)
            except Exception as _e:
                logging.warning(f"Thickness: boxology key skipped ({_e}).")

        # House white isobars over the top (draw_isobars smooths internally).
        draw_isobars(ax, grid_x, grid_y, mslp, np.arange(940, 1081, 4), fmt='%d mb')
        # NO mark_pressure_centers here: this pipeline has stamped its own H/L
        # since long before that helper existed (just below, with a window
        # sized in degrees rather than cells). Adding the shared one printed a
        # second marker on top of every centre -- "L 1016" over "1015".
        # forecast_maps carries a port of the block below for the same chart.

        # H/L pressure centers straight from the field: local extrema of the
        # SAME smoothed surface draw_isobars contours, so the symbols always sit
        # inside their own closed isobars. Field-derived (not WPC) so it works
        # in every basin; dedupe keeps plateau ties from stacking symbols.
        try:
            from scipy.ndimage import minimum_filter, maximum_filter
            ps = gaussian_filter(mslp, sigma=3.0)
            nb = int(max(25, min(75, min(ps.shape) // 3)) // 2 * 2 + 1)
            edge = 12
            placed = []
            for flag, color, filt in (('L', '#FF4536', minimum_filter(ps, size=nb)),
                                      ('H', '#2E7DFF', maximum_filter(ps, size=nb))):
                yy, xx = np.where(ps == filt)
                for y, x in zip(yy, xx):
                    if not (edge <= y < ps.shape[0] - edge and edge <= x < ps.shape[1] - edge):
                        continue
                    if any(abs(y - py) < nb // 2 and abs(x - px) < nb // 2 for py, px in placed):
                        continue
                    placed.append((y, x))
                    ax.text(grid_x[y, x], grid_y[y, x], flag, color=color, fontsize=26,
                            fontweight='bold', ha='center', va='center', zorder=6,
                            path_effects=TEXT_OUTLINE, transform=ccrs.PlateCarree(),
                            clip_on=True)
                    ax.text(grid_x[y, x], grid_y[y, x] - 0.8, f"{ps[y, x]:.0f}",
                            color='white', fontsize=10, fontweight='bold', ha='center',
                            va='top', zorder=6, path_effects=TEXT_OUTLINE,
                            transform=ccrs.PlateCarree(), clip_on=True)
        except Exception as _e:
            logging.warning(f"Thickness: H/L markers skipped ({_e}).")

        # 850 mb barbs; per-barb hemisphere flip so SH domains (and domains
        # straddling the equator, e.g. WPac) follow the local convention.
        if u850 is not None and v850 is not None:
            skip = sector_barb_skip(24)
            uk, vk = np.asarray(u850) * 1.94384, np.asarray(v850) * 1.94384
            barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                                uk[::skip, ::skip], vk[::skip, ::skip],
                                transform=ccrs.PlateCarree(), length=BARB_LEN,
                                color='black', linewidth=BARB_LW, zorder=4,
                                flip_barb=(grid_y[::skip, ::skip] < 0)), 'black')
            ax.text(0.988, 0.018, 'barbs: 850 mb wind (kt)', transform=ax.transAxes,
                    ha='right', va='bottom', color='white', fontsize=10,
                    fontweight='bold', path_effects=TEXT_OUTLINE, zorder=10)

        if pf is not None:
            # Twin under-map bars: thickness left, precip right (same rect
            # geometry as add_clean_colorbar, split ~60/36).
            try:
                ax.apply_aspect()
            except Exception:
                pass
            pos = ax.get_position()
            _x0, _w = pos.x0 + 0.004, pos.width - 0.008
            cb1 = fig.colorbar(cf, cax=fig.add_axes([_x0, 0.095, _w * 0.56, 0.025]),
                               orientation='horizontal', extend='both')
            cb1.set_label('1000–500 hPa Thickness (dam)', fontsize=13,
                          fontweight='bold', color=GLASS_ACCENT, labelpad=10,
                          path_effects=TEXT_OUTLINE)
            cb2 = fig.colorbar(pf, cax=fig.add_axes([_x0 + _w * 0.64, 0.095, _w * 0.36, 0.025]),
                               orientation='horizontal', extend='max')
            cb2.set_label('Precip Rate (mm/hr)', fontsize=13,
                          fontweight='bold', color=GLASS_ACCENT, labelpad=10,
                          path_effects=TEXT_OUTLINE)
            cb2.set_ticks(p_levels)
            cb2.ax.set_xticklabels(['0.2', '0.5', '1', '2', '4', '8', '16', '32'])
            for cb in (cb1, cb2):
                cb.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
                cb.ax.tick_params(axis='x', length=0, colors='white')
                for tl in cb.ax.get_xticklabels():
                    tl.set_fontsize(10); tl.set_fontweight('bold'); tl.set_color('white')
                    tl.set_path_effects(TEXT_OUTLINE)
                try:
                    glassify_colorbar(fig, cb)
                except Exception:
                    pass
        else:
            add_clean_colorbar(fig, ax, cf, '1000–500 hPa Thickness (dam)')

        draw_glass_map_header(fig, f"{title}", run_date.strftime('%d %B %Y %H:%MZ'),
                              x0=_map_rect[0], width=_map_rect[2], tray=_tray,
                              badge_text="FROSTBYTE", ax=ax)
        _key_title = ('Thickness Reference Lines + Boxology (Thermal Advection)'
                     if DRAW_BOXOLOGY and _boxology_adv is not None
                     else 'Thickness Reference Lines')
        draw_key_band(fig, ax, _thk_key, _key_title, fontsize=9, rows=_key_rows)

        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filename = sector_filename(f"{file_tag}_{run_date.strftime('%Y%m%d_%H%MZ')}.png")
        out_path = os.path.join(OUTPUT_DIR, filename)
        plt.savefig(out_path, dpi=FIG_DPI, facecolor=fig.get_facecolor())
        plt.close(fig)
        if callable(POST_SAVE_HOOK):
            try:
                POST_SAVE_HOOK(out_path)
            except Exception as _e:
                logging.warning(f"POST_SAVE_HOOK failed on {filename}: {_e}")
        logging.info(f"✅ Generated {filename}")
        print(f"✅ Saved: {out_path}", flush=True)
    except Exception as e:
        fb_softfail.note("thickness map", e)
        logging.error(f"Thickness map generation error: {e}", exc_info=True)


def run_thickness():
    run_thickness_pipeline()


def run_rh925():
    run_upper_air_pipeline(92500, 'relative_humidity', 'BuGn', 'RAP Analysis: 925-hPa Relative Humidity and Heights', 'Relative Humidity (%)', np.arange(10, 101, 5))

def run_rh850():
    run_upper_air_pipeline(85000, 'relative_humidity', 'BuGn', 'RAP Analysis: 850-hPa Relative Humidity and Heights', 'Relative Humidity (%)', np.arange(10, 101, 5))

def run_rh700():
    run_upper_air_pipeline(70000, 'relative_humidity', 'BuGn', 'RAP Analysis: 700-hPa Relative Humidity and Heights', 'Relative Humidity (%)', np.arange(10, 101, 5))

def run_rh500():
    run_upper_air_pipeline(50000, 'relative_humidity', 'BuGn', 'RAP Analysis: 500-hPa Relative Humidity and Heights', 'Relative Humidity (%)', np.arange(10, 101, 5))

def run_rh300():
    run_upper_air_pipeline(30000, 'relative_humidity', 'BuGn', 'RAP Analysis: 300-hPa Relative Humidity and Heights', 'Relative Humidity (%)', np.arange(10, 101, 5))

def run_fronto700():
    run_upper_air_pipeline(70000, 'frontogenesis', 'RdBu_r', 'RAP Analysis: 700-hPa Frontogenesis and Heights', 'Frontogenesis (K/100km/3hr)', np.linspace(-6, 6, 41))

def run_wind850():
    run_upper_air_pipeline(85000, 'wind_speed', 'YlOrBr', 'RAP Analysis: 850-hPa Wind Speeds and Heights', 'Wind Speed (knots)', np.arange(20, 141, 10))

def run_dew850():
    run_upper_air_pipeline(85000, 'dewpoint', 'BuGn', 'RAP Analysis: 850-hPa Dewpoint and Heights', 'Dewpoint (°C)', np.arange(-40, 31, 2))

def run_mAdv850():
    run_upper_air_pipeline(85000, 'moisture_advection', 'BrBG', 'RAP Analysis: 850-hPa Moisture Advection and Heights', 'Moisture Advection (g/kg/hr)', np.arange(-3, 3.01, 0.2))

def run_tAdv850():
    run_upper_air_pipeline(85000, 'temp_advection', 'RdBu_r', 'RAP Analysis: 850-hPa Temperature Advection and Heights', 'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))

# --- 925 hPa suite (same params as the forecast_maps.py versions) ---
def run_wind925():
    run_upper_air_pipeline(92500, 'wind_speed', 'YlOrBr', 'RAP Analysis: 925-hPa Wind Speeds and Heights', 'Wind Speed (knots)', np.arange(20, 121, 10))

def run_dew925():
    run_upper_air_pipeline(92500, 'dewpoint', 'BuGn', 'RAP Analysis: 925-hPa Dewpoint and Heights', 'Dewpoint (°C)', np.arange(-30, 33, 2))

def run_tAdv925():
    run_upper_air_pipeline(92500, 'temp_advection', 'RdBu_r', 'RAP Analysis: 925-hPa Temperature Advection and Heights', 'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))

def run_mAdv925():
    run_upper_air_pipeline(92500, 'moisture_advection', 'BrBG', 'RAP Analysis: 925-hPa Moisture Advection and Heights', 'Moisture Advection (g/kg/hr)', np.arange(-4, 4.01, 0.25))

def run_divcon300():
    run_upper_air_pipeline(30000, 'divergence', 'RdBu_r', 'RAP Analysis: 300-hPa Divergence and Heights', 'Divergence ($10^{-5}$ s$^{-1}$)', np.linspace(-15, 15, 31))

def run_mslp():
    generate_mslp_temp_map()

def run_pwat():
    generate_pwat_map()

def run_surfrh():
    generate_surface_rh_map()

def run_surfdew():
    generate_surface_dewpoint_map()

# --- CAPE suite (CONUS RAP analysis + --sector) ---------------------
def run_sbcape():
    generate_cape_map('sbcape', title='RAP Analysis: Surface-Based CAPE & CIN',
                      file_tag='sbcape')

def run_mlcape():
    generate_cape_map('mlcape', title='RAP Analysis: 100-mb Mixed-Layer CAPE & CIN',
                      file_tag='mlcape')

def run_mucape():
    generate_cape_map('mucape', title='RAP Analysis: Most-Unstable CAPE & CIN',
                      file_tag='mucape')

def run_ncape():
    generate_cape_map('ncape', title='RAP Analysis: Normalized CAPE (MU) & MUCIN',
                      file_tag='ncape')

def run_dcape():
    generate_cape_map('dcape', title='RAP Analysis: Downdraft CAPE',
                      file_tag='dcape')

def run_cape3():
    generate_cape_map('cape3', title='RAP Analysis: 0-3 km Mixed-Layer CAPE & CIN',
                      file_tag='cape3')

# --- Radio propagation (CONUS RAP analysis + --sector) ---------------
def run_tropo():
    generate_tropo_map(title='RAP Analysis: Tropospheric Ducting — '
                             'VHF/UHF Radio Propagation',
                       file_tag='tropo')

# --- Bulk shear suite (CONUS RAP analysis + --sector) ----------------
def run_eshear():
    generate_shear_map('eshear', title='RAP Analysis: Effective Bulk Shear',
                       file_tag='eshear')

def run_shear1():
    generate_shear_map('shear1', title='RAP Analysis: Sfc-1 km Bulk Shear',
                       file_tag='shear1')

def run_shear3():
    generate_shear_map('shear3', title='RAP Analysis: Sfc-3 km Bulk Shear',
                       file_tag='shear3')

def run_shear6():
    generate_shear_map('shear6', title='RAP Analysis: Sfc-6 km Bulk Shear',
                       file_tag='shear6')

def run_shear8():
    generate_shear_map('shear8', title='RAP Analysis: Sfc-8 km Bulk Shear',
                       file_tag='shear8')

def run_muli():
    generate_muli_map(title='RAP Analysis: Most-Unstable Lifted Index & 850/500 mb Winds',
                      file_tag='muli')

# --- Supercell / sig-tornado composites (CONUS RAP + --sector) -------
def run_scp():
    generate_composite_map('scp', title='RAP Analysis: Supercell Composite (Right-Moving)',
                           file_tag='scp')

def run_scplm():
    generate_composite_map('scplm', title='RAP Analysis: Supercell Composite (Left-Moving)',
                           file_tag='scplm')

def run_sigtor():
    generate_composite_map('sigtor', title='RAP Analysis: Significant Tornado Parameter (Effective Layer)',
                           file_tag='sigtor')

def run_sigtorf():
    generate_composite_map('sigtorf', title='RAP Analysis: Significant Tornado Parameter (Fixed Layer)',
                           file_tag='sigtorf')

def run_mueshear():
    generate_cape_shear_map('mueshear', title='RAP Analysis: MUCAPE & Effective Bulk Shear',
                            file_tag='mueshear')

def run_mleshear():
    generate_cape_shear_map('mleshear', title='RAP Analysis: ML CAPE & Effective Bulk Shear',
                            file_tag='mleshear')

def run_sbshear():
    generate_cape_shear_map('sbshear', title='RAP Analysis: SBCAPE & Sfc-6 km Bulk Shear',
                            file_tag='sbshear')

# --- Hazard list panel (BELOW the map, on the figure background) -----------
# The panel names the products the chart drew -- event, VTEC id, expiry, areas,
# hazard wording -- and deliberately does NOT overlay the map: a hazard chart's
# whole job is the geography under the polygons, so the list rides the dead
# background band beneath the map frame instead of covering ground. That band
# has to be RESERVED before the axes are placed, so the block is built in two
# steps: _wwa_panel_block (pure; sizes the band from the alert list) then
# _draw_list_panel (draws into it once the figure exists).
_PANEL_FS = 8.0                 # panel font size (pt) at full CONUS-bar width
_PANEL_LS = 1.42                # line spacing multiple
_PANEL_COLS = 2                 # side-by-side columns of entries
_PANEL_BOT_IN = 0.18            # plate's gap from the figure's bottom edge (in)
_PANEL_LABEL_IN = 0.42          # room for the lon tick labels under the map frame
_PANEL_REF_W_IN = 15.5          # map width the font size is tuned for (0.86*18)
_PANEL_PAD_FRAC = 0.008         # plate's inner x-pad, as a figure-width fraction
_PANEL_MAX_LINES = 20           # wrapped text lines the plate will carry in total
_PANEL_FOOT_MAX = 10            # full-width roll-up lines under the columns
_MAP_BOX_W_IN, _MAP_BOX_H_IN = 0.86 * 18, 9.46      # the shared map box


def _drawn_map_w_in(extent):
    """The map's DRAWN width in inches. Equal aspect means a domain taller than
    the box (se: 0.69 vs the box's 0.61) is height-limited and drawn NARROWER
    than the box -- which is the width the hazard plate matches and wraps its
    text to, so it has to be known before the figure exists."""
    try:
        lat_span = abs(extent[3] - extent[2]) or 1.0
        return min(_MAP_BOX_W_IN,
                   _MAP_BOX_H_IN * abs(extent[1] - extent[0]) / lat_span)
    except Exception:
        return _MAP_BOX_W_IN


# (The hazard charts' old _aspect_slack_in lived here: the dead background a
# width-limited domain already leaves under its map, which the panel band could
# move up into before growing the figure. key_plate owns that arithmetic now --
# it lays out the whole bottom stack, key band included, in one place.)


def _panel_metrics(map_w_in, cols=_PANEL_COLS):
    """(font size, x-pad in figure fractions, chars per line for the bold id row,
    the lighter detail row, and a FULL-WIDTH roll-up row) for a plate `map_w_in`
    inches wide. The char counts come from the line width in points over an
    average glyph width (~0.60 em bold, ~0.55 em regular for DejaVu Sans) --
    deliberately on the conservative side, since underestimating only wraps a
    line early."""
    scale = min(1.0, map_w_in / _PANEL_REF_W_IN)
    fs = _PANEL_FS * scale
    pad_x = _PANEL_PAD_FRAC * scale                       # fraction of fig width
    full_pt = (map_w_in - 2 * pad_x * 18.0) * 72.0
    col_pt = full_pt / max(1, cols) - 0.14 * 72.0
    return (fs, pad_x,
            max(20, int(col_pt / (fs * 0.60))),
            max(20, int(col_pt / ((fs - 0.4) * 0.55))),
            max(40, int(full_pt / ((fs - 0.6) * 0.55))))


def _plural(n, one, many):
    """'1 product' / '2 products' -- panel headers count live data, so the
    singular case turns up on a quiet chart."""
    return f"{n} {one if n == 1 else many}"


def _wrap(text, chars):
    """`text` wrapped to `chars`-wide lines ([] when empty). Newlines are kept as
    hard breaks, so a caller can hand over pre-split lines (the advisory index
    lists one product per line) and still have over-long ones wrap."""
    import textwrap
    out = []
    for para in (text or "").split("\n"):
        if para:
            out.extend(textwrap.wrap(para, chars) or [para])
    return out


def _split_columns(items, cols):
    """Split `items` into at most `cols` CONTIGUOUS columns, minimising the
    tallest one (binary-search the height, greedy feasibility check). Order is
    preserved within and across columns, so severity/alphabetical order still
    reads down column 1 then column 2."""
    heights = [len(a) + len(b) for a, b in items]
    if cols <= 1 or len(items) <= 1:
        return [items]

    def fits(limit):
        used, cur = 1, 0
        for n in heights:
            if cur and cur + n > limit:
                used, cur = used + 1, n
                if used > cols:
                    return False
            else:
                cur += n
        return True

    lo, hi = max(heights), sum(heights)
    while lo < hi:                                    # smallest feasible height
        mid = (lo + hi) // 2
        if fits(mid):
            hi = mid
        else:
            lo = mid + 1
    out, cur, cur_n = [], [], 0
    for it, n in zip(items, heights):
        if cur and cur_n + n > lo:
            out.append(cur); cur, cur_n = [], 0
        cur.append(it); cur_n += n
    out.append(cur)
    return [c for c in out if c]


def _panel_block(header_text, rows, *, map_w_in=_MAP_BOX_W_IN,
                 max_lines=_PANEL_MAX_LINES, footer_text="",
                 cols=_PANEL_COLS):
    """The shared list-plate engine: turn `rows` -- (id_text, detail_text) pairs,
    already ordered most-important-first -- into a sized, wrapped, two-column
    block for the band beneath a map. Used by the hazard charts and the
    mesoscale-discussion chart, so both read identically.

    Returns {'header', 'columns', 'rows', 'height_in', ...} or None when
    `rows` is empty. NOTHING is truncated: text wraps to the column width, and
    what bounds the plate is how many ENTRIES fit in `max_lines` of wrapped text
    -- the caller reports the remainder (see the '{n} listed' headers) and prints
    it in full to the terminal. `header_text` may contain '{n}', which is
    substituted with the number of entries that made it in.

    `footer_text` is a flowed roll-up (see wwa_overlay.rollup_text) wrapped
    across the FULL plate width beneath the columns -- how the products that
    didn't earn a detailed entry still get named."""
    if not rows:
        return None
    _fs, _pad, id_chars, det_chars, full_chars = _panel_metrics(map_w_in, cols)
    items = [(_wrap(i, id_chars), _wrap(d, det_chars)) for i, d in rows]

    # Take entries until the wrapped text fills the line budget (the first always
    # goes in, however long it wrapped).
    packed, used = [], 0
    for it in items:
        n = len(it[0]) + len(it[1])
        if packed and used + n > max_lines:
            break
        packed.append(it); used += n

    # Balance the columns by LINE count, not entry count -- one 9-line zone
    # product beside four 2-line warnings would leave a column half empty.
    columns = _split_columns(packed, cols)
    rows_n = max(sum(len(a) + len(b) for a, b in col) for col in columns)

    # Roll-up: full-width, its own cap (a 150-product CONUS advisory day is ~7
    # lines of ids), and it says so when even that overflows.
    footer, foot_cut = _wrap(footer_text, full_chars), False
    if len(footer) > _PANEL_FOOT_MAX:
        footer, foot_cut = footer[:_PANEL_FOOT_MAX], True
        footer[-1] += " …"

    # Header row + the tallest column + the roll-up, in inches, plus the plate's
    # own padding. The caller turns this into figure height via key_plate, which
    # stacks the lon labels, the key's band and this plate in one calculation.
    height_in = (1 + rows_n + len(footer)) * _PANEL_FS * _PANEL_LS / 72.0 + 0.16
    return {"header": header_text.replace("{n}", str(len(packed))),
            "columns": columns, "rows": rows_n, "n_shown": len(packed),
            "cols": cols, "footer": footer, "footer_truncated": foot_cut,
            "height_in": height_in}


def _wwa_panel_block(alerts, watches, *, kind='conv', limit=8,
                     map_w_in=_MAP_BOX_W_IN):
    """Size + content for the hazard list band, WITHOUT a figure -- the band is
    EXTRA figure height (the map keeps its full 18x11 box; an equal-aspect map
    squeezed into a shorter box would shrink in width too), so its size has to be
    known before the figure is created. `map_w_in` is the map's drawn width (see
    _drawn_map_w_in), which sets the column width the text wraps to.

    Each entry is the event + its VTEC id ('KMRX SV.W #0158') + expiry, then the
    NWS hazard wording ('60 mph wind gusts and quarter size hail') and the areas
    named -- full text, wrapped by _panel_block. SPC watch boxes follow the NWS
    alerts with their WW numbers, most-severe-first."""
    import wwa_overlay as _wwa
    if not alerts and not watches:
        return None
    ordered = _wwa.alert_summaries(alerts)             # ALL of them, severity order
    ordered_w = _wwa.watch_summaries(watches)

    def _akey(a):
        """Which PRODUCT an alert belongs to: its VTEC event, or its full id
        line for the VTEC-less ones. Two zone segments of one advisory are one
        product -- both for folding entries and for the 'in view' count."""
        return ((a["event"], a["office"], a["etn"]) if a.get("etn")
                else (a["event"], a.get("id"), a.get("onset"), a.get("areas")))

    # One VTEC event is often filed as SEVERAL alerts (an office splits its zones
    # across segments), so the detailed list would spend two rows saying
    # 'KLMK HT.Y #0005' twice. Fold them into one entry carrying every zone the
    # event covers; the VTEC-less products (SPS) can't collide, so they don't
    # fold. Copies -- the originals still feed the terminal listing.
    detail_src, by_key = [], {}
    for a in ordered:
        key = (a["event"], a["office"], a["etn"]) if a.get("etn") else None
        if key and key in by_key:
            merged = by_key[key]
            if a.get("areas") and a["areas"] not in merged["areas"]:
                merged["areas"] = f"{merged['areas']}; {a['areas']}".strip('; ')
            continue
        rec = dict(a)
        detail_src.append(rec)
        if key:
            by_key[key] = rec
        if len(detail_src) >= limit:
            break
    rows = [(_wwa.alert_id_line(a), _wwa.alert_hazard_line(a))
            for a in detail_src]
    for w in ordered_w:
        pds = ' PDS' if w.get('is_pds') else ''
        win = f"  ·  til {w['expires']}" if w.get('expires') else ''
        rows.append((f"{w['label']}{pds}  ·  WW #{w['number']}{win}",
                     w.get('hazard') or ''))
    head = {'conv': 'Active Convective Hazards',
            'nonconv': 'Active Watches & Warnings',
            'advisory': 'Active Advisories'}[kind]

    # Two passes: the first settles how many products the columns can DETAIL
    # (which depends on how far each one wrapped), the second adds the roll-up
    # naming everything that missed the cut. The entry packing is identical
    # either way -- the roll-up has its own budget -- so n_shown can't oscillate.
    block = _panel_block(head, rows, map_w_in=map_w_in)   # header set below
    if not block:
        return None
    n_a = min(block["n_shown"], len(detail_src))
    n_w = max(0, block["n_shown"] - len(detail_src))
    detailed = {_akey(a) for a in detail_src[:n_a]}
    rest = [a for a in ordered if _akey(a) not in detailed]
    rest_w = ordered_w[n_w:]
    if not rest and not rest_w:                        # everything got detailed
        block["header"] = (f"{head}  "
                           f"({_plural(block['n_shown'], 'product', 'products')}"
                           f" in view)")
        return block
    # Count what the plate actually NAMES, so the header and the roll-up can't
    # disagree: the roll-up folds an office's repeat ids, which a raw alert
    # count (one per zone segment) would not.
    n_rolled = (sum(len(ids) for _, ids in _wwa.group_alert_ids(rest))
                + len(rest_w))
    total = block["n_shown"] + n_rolled
    foot = _wwa.rollup_text(rest, rest_w)
    block = _panel_block(f"{head}  ({_plural(total, 'product', 'products')} "
                         f"in view; {{n}} detailed, rest by id below)", rows,
                         map_w_in=map_w_in, footer_text=foot)
    if block and block["footer_truncated"]:
        block["header"] = block["header"].replace("rest by id below)",
                                                  "rest in terminal)")
    return block


def _draw_list_panel(fig, block, ax=None, *, x0=0.08, width=0.86, ceiling=None):
    """Draw the hazard list `block` (from _wwa_panel_block) into the band at the
    bottom of the figure: a framed plate on the background, the header on top,
    then the entries down two columns.

    With `ax` the plate is anchored to the map's DRAWN box (after cartopy's
    equal-aspect shrink), the same way draw_glass_map_header anchors the title
    bar: same left/right edges, and its top tucked one lon-label strip under the
    map's bottom edge so no background band opens up between map and plate. Its
    text scales with that width so a squarer sector's narrower plate doesn't
    overrun. Figure coords throughout.

    `ceiling` (a figure fraction) caps how high the plate may ride: on the
    hazard charts the key's band takes the strip immediately under the map, so
    the list starts below THAT instead of under the labels."""
    if not block:
        return
    import matplotlib.patches as mpatches
    fig_w, fig_h = fig.get_size_inches()
    h = block["height_in"] / fig_h
    y0 = _PANEL_BOT_IN / fig_h
    if ax is not None:
        try:
            ax.apply_aspect()
            pos = ax.get_position()
            x0, width = pos.x0, pos.width
            # Ride up under the map's drawn bottom edge -- or under the key's
            # band when one is in the way; never off-figure.
            top = pos.y0 - (_PANEL_LABEL_IN / fig_h)
            if ceiling is not None:
                top = min(top, ceiling)
            y0 = max(y0, top - h)
        except Exception as e:
            logging.warning(f"Hazard panel ax-alignment failed: {e}")
    # Font tuned for the full-width CONUS bar; narrow (squarer) domains scale it
    # -- the same metrics the block wrapped its text to.
    ncol = block.get("cols", _PANEL_COLS)
    fs, pad_x, _idc, _dtc, _fc = _panel_metrics(width * fig_w, ncol)
    fig.add_artist(mpatches.FancyBboxPatch(
        (x0, y0), width, h, boxstyle='round,pad=0.006',
        transform=fig.transFigure, facecolor=LAND_COLOR, edgecolor=GLASS_ACCENT,
        linewidth=1.2, alpha=0.85, zorder=2))
    line_h = fs * _PANEL_LS / (fig_h * 72.0)
    pad_y = 0.10 / fig_h
    top = y0 + h - pad_y
    stroke = [pe.withStroke(linewidth=2.2, foreground='black')]
    fig.text(x0 + pad_x, top, block["header"], fontsize=fs + 0.6,
             color=GLASS_ACCENT, fontweight='bold', va='top', ha='left',
             zorder=3, path_effects=stroke)
    col_w = (width - 2 * pad_x) / ncol
    indent = 0.006 * (fs / _PANEL_FS)
    for c, column in enumerate(block["columns"]):
        x = x0 + pad_x + c * col_w
        y = top - line_h * 1.2                       # under the header row
        for id_lines, detail_lines in column:
            for n, line in enumerate(id_lines):
                fig.text(x, y, f"▶ {line}" if n == 0 else f"   {line}",
                         fontsize=fs, color='white', fontweight='bold',
                         va='top', ha='left', zorder=3, path_effects=stroke)
                y -= line_h
            for line in detail_lines:
                fig.text(x + indent, y, line, fontsize=fs - 0.4,
                         color='#CFE8FF', va='top', ha='left', zorder=3,
                         path_effects=stroke)
                y -= line_h
    # Roll-up: full width beneath the columns, dimmer than the detailed entries
    # so it reads as an index rather than as more of the same.
    y = top - line_h * (1.2 + block["rows"])
    for line in block.get("footer") or []:
        fig.text(x0 + pad_x, y, line, fontsize=fs - 0.6, color='#93AFC6',
                 va='top', ha='left', zorder=3, path_effects=stroke)
        y -= line_h


def _city_label_spots(ax, extent):
    """Occupancy rectangles for the city NAMES the reference overlay is about to
    stamp, as the (lon, lat, w, h) centred boxes wwa_overlay's tag placer wants.

    Mirrors sat.draw_city_labels' geometry -- same visible-city selection, same
    fractional dot->name offset, same edge flips, and sat's own label-width
    estimate -- so the hazard chips dodge where the name will ACTUALLY land
    rather than where its dot is. Returns [] if the overlay can't be imported;
    a missing dodge list only costs a little crowding, never a render."""
    try:
        import sat as _sat
    except Exception as e:
        logging.debug(f"City label footprints unavailable ({e})")
        return []
    lon_min, lon_max, lat_min, lat_max = extent
    span_x = max(lon_max - lon_min, 1e-6)
    span_y = max(lat_max - lat_min, 1e-6)
    off_x, off_y = span_x * 0.009, span_y * 0.011
    h = span_y * _sat.CITY_LABEL_SEP_Y_FRAC
    spots = []
    try:
        for c in _sat.select_visible_cities(_sat.cities, extent):
            w = (len(c['name']) * span_x * _sat.CITY_CHAR_W_FRAC
                 + span_x * _sat.CITY_LABEL_PAD_FRAC)
            # ha flips to 'right' near the right edge, va to 'bottom' near the
            # bottom -- the name grows away from the dot either way, so the box
            # centre moves half its own size in whichever direction it grew.
            right_edge = (lon_max - c['lon']) < 0.12 * span_x
            bottom_edge = (c['lat'] - lat_min) < 0.06 * span_y
            cx = c['lon'] + (-off_x - w / 2 if right_edge else off_x + w / 2)
            cy = c['lat'] + (off_y + h / 2 if bottom_edge else -off_y - h / 2)
            spots.append((cx, cy, w, h))
    except Exception as e:
        logging.debug(f"City label footprints skipped ({e})")
    return spots


def generate_wwa_map(radar=False, kind='conv'):
    """Render the CONUS (or --sector) hazard chart on the FrostByte base map:
    live NWS WWA polygons (storm-based + zone-resolved), drawn by the shared
    wwa_overlay module. Current-issuance only.

    The hazards ride THREE charts, because one combined map is unreadable (a
    typical afternoon posts ~180 non-convective hazards against ~35 convective
    ones, and the broad synoptic areas bury the storm boxes). Split first on
    CONVECTIVE vs not, then -- on the non-convective side only -- on tier:
      kind='conv' (`wwa`)      -> the thunderstorm hazards: tornado / severe
                                  tstorm warnings + watches, flash flood, snow
                                  squall, special marine, dust storm, and the
                                  storm-based Special/Marine Weather Statements
                                  (the sub-severe rung below a Severe Tstorm
                                  Warning), plus the SPC watch boxes. All tiers
                                  -- there is no convective ADVISORY product.
      kind='nonconv' (`wwanc`) -> synoptic watches + warnings: winter, heat and
                                  cold, wind, fire, marine, tropical, coastal.
      kind='advisory' (`wwaadv`) -> the advisory tier (all non-convective:
                                  heat, fog, wind, air quality, areal flood).
    Mesoscale discussions (SPC MCDs / WPC MPDs) live on the dedicated `md`
    chart. `radar=True` underlays live MRMS base reflectivity beneath the
    hazards. Honors --sector via the module EXTENT and saves through save_map_buf
    (side/row crop + the GUI '✅ Saved:' line)."""
    import matplotlib.patches as mpatches
    try:
        import wwa_overlay as _wwa
    except Exception as e:
        logging.error(f"WWA product unavailable (wwa_overlay import failed: {e})")
        return None

    run_date = datetime.now(timezone.utc)
    extent = tuple(EXTENT)                          # (lon_min, lon_max, lat_min, lat_max)

    advisory = (kind == 'advisory')
    conv = (kind == 'conv')
    # Convective chart takes every tier (no convective advisory exists); the
    # other two are the non-convective half, split warn/watch vs. advisory.
    tiers = None if conv else (_wwa.ADVISORY_TIERS if advisory
                               else _wwa.WATCH_WARN_TIERS)

    # --- FETCH FIRST. The hazard list rides a band beneath the map, and that
    #     band has to be reserved before the axes are placed -- so pull the
    #     alerts (and the SPC watch boxes, whose features are reused by the draw
    #     below rather than downloaded twice) and size the panel up front. ---
    try:
        alerts, valid = _wwa.fetch_alerts(extent, winter=True, tiers=tiers,
                                          convective=conv)
    except Exception as e:
        logging.warning(f"WWA alert fetch failed: {e}")
        alerts, valid = [], None
    if alerts:
        fb_banner.note_source('NWS WATCHES/WARNINGS')
    watch_feats, watch_info = None, []
    if conv:
        try:
            watch_feats = _wwa.fetch_spc_watches()
            watch_info = _wwa.watch_records_in_view(extent, watch_feats)
            if watch_info:
                fb_banner.note_source('SPC WATCH BOXES')
        except Exception as e:
            logging.warning(f"SPC watch fetch skipped: {e}")
    try:
        # The two SYNOPTIC charts carry an INDEX BY OFFICE instead of a digest --
        # broad zone products in bulk (~80 advisories from ~70 WFOs), where
        # 'who has what out' beats hazard wording for six of them. The
        # convective chart keeps the digest + roll-up: short-fused storm
        # warnings, and their gust/hail wording is the whole point.
        panel = (_wwa_panel_block(alerts, watch_info, kind=kind, limit=8,
                                  map_w_in=_drawn_map_w_in(extent))
                 if conv else
                 _wwa_index_block(alerts, kind=kind,
                                  map_w_in=_drawn_map_w_in(extent)))
    except Exception as e:
        logging.warning(f"Hazard list panel skipped: {e}")
        panel = None
    # Everything under the map, in one stack: the lon labels, the hazard KEY's
    # band, then the list plate. key_plate adds it to the figure height rather
    # than taking it out of the map box (the map is equal-aspect, so a shorter
    # box shrinks it in width too) and charges a width-limited domain (CONUS)
    # only for what its own dead background under the map doesn't already
    # cover. `floor_in` is the list plate: the key sits on top of it.
    _panel_top_in = (_PANEL_BOT_IN + panel["height_in"]) if panel else 0.0
    _fig_size, _map_rect = key_plate(
        EXTENT, rect=(0.08, 0.55 / 11.0, 0.86, 9.46 / 11.0),
        figsize=(18.0, 11.0), rows=WWA_KEY_ROWS,
        floor_frac=0.0, floor_in=_panel_top_in)
    fig_h = _fig_size[1]

    fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
    # Same map box as every other chart (1.44 / 0.55 / 15.48 / 9.46 inches),
    # just floated up so the key and the panel have the strip beneath it.
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

    # Shared accent geography so boundaries stay legible under the translucent
    # hazard fills.
    draw_geo_cyan(ax)

    # (Counties -- which is how the watches/warnings/advisories on this chart are
    # written -- come in through _draw_geo_features above, at z3.0: over the
    # optional radar underlay at z2, under the roads/cities/hazards.)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

    _tray = add_map_glass_tray(fig, ax)

    # Optional live MRMS reflectivity UNDER the hazards (zorder 2 << WWA 6). The
    # overlay never raises -- a radar hiccup can't blank the hazard chart.
    radar_valid = None
    if radar:
        try:
            import radar_mrms
            radar_valid = radar_mrms.overlay_reflectivity(ax, extent, zorder=2.0,
                                                          alpha=0.85)
            if radar_valid is not None:
                fb_banner.note_source(f"MRMS RADAR {radar_valid:%H:%M}Z")
        except Exception as e:
            logging.warning(f"WWA radar underlay skipped: {e}")

    # --- NWS Watches / Warnings / Advisories (storm-based polygons + winter
    #     zone-based areas), drawn WITHOUT their own legend so it can be merged
    #     with the SPC entries into one combined legend below. ---
    # City names are stamped AFTER the hazards (draw_major_cities, below) and
    # neither layer knew the other existed -- which is how a Special Weather
    # Statement's '55 mph  0.25" hail' chip ended up lying across "Atlanta".
    # Hand the hazard tags the city LABEL FOOTPRINTS up front, and let the WWA
    # chips and the SPC watch numbers share ONE occupancy list so they dodge
    # each other too.
    #
    # The footprint, not the dot: sat.draw_city_labels offsets the name off its
    # dot by a fraction of the view, so a chip that only dodged the dot was
    # still free to land squarely on the name -- which is exactly what the SE
    # sector did with Atlanta's "40 mph".
    tag_spots = _city_label_spots(ax, extent)
    try:
        _wwa.draw_alerts(ax, alerts, extent, legend=False, zorder=6.0,
                         spots=tag_spots)
    except Exception as e:
        logging.warning(f"WWA alert draw failed: {e}")
    # The non-convective charts are the long tail (fog + heat + wind + air
    # quality + the winter suite), so give them more legend room than the
    # convective chart needs.
    a_handles, a_extra = _wwa.alert_legend_handles(alerts, limit=8 if conv else 14)

    # --- SPC watches (the mesoscale discussions live on the dedicated `md`
    #     chart, not here, so this hazard map stays uncluttered). They're
    #     watches -- they belong on the convective chart only. Reuses the
    #     features fetched above for the panel. ---
    spc = {'watches': 0, 'handles': [], 'watches_info': watch_info}
    if conv:
        try:
            spc = _wwa.draw_spc_watches(ax, extent, feats=watch_feats,
                                        spots=tag_spots)
        except Exception as e:
            logging.warning(f"SPC watch overlay skipped: {e}")

    draw_interstates_from_shapefile(ax)
    draw_major_cities(ax)

    # --- Hazard LIST panel, in the band reserved beneath the map (aligned to
    #     the map's drawn width, like the header bar) -- under the key's band,
    #     which owns the strip directly below the longitude labels. ---
    try:
        _draw_list_panel(fig, panel, ax, ceiling=(
            key_band_box(fig, ax, rows=WWA_KEY_ROWS, floor_frac=0.0,
                         floor_in=_panel_top_in)[1] - KEY_GAP_IN / fig_h))
    except Exception as e:
        logging.warning(f"Hazard list panel skipped: {e}")

    # --- One combined 'Active Hazards' legend (NWS families, then SPC watches).
    #     'No active ...' banner when the whole domain is clear. ---
    handles = a_handles + spc['handles']
    if handles:
        title = "Active Hazards" + (f"  (+{a_extra} more)" if a_extra else "")
    else:
        handles = [mpatches.Patch(
            facecolor=mcolors.to_rgba('#006400', 0.4), edgecolor='#00B000',
            linewidth=1.6, label={'conv': 'No active convective hazards',
                                  'nonconv': 'No active non-convective warnings / watches',
                                  'advisory': 'No active advisories'}[kind])]
        title = "Active Hazards"
    _key_title = title

    # Source / valid-time stamp, bottom-left.
    stamps = []
    if valid: stamps.append(f"NWS alerts {valid}")
    if radar_valid is not None:
        stamps.append(f"MRMS {radar_valid:%H:%MZ}")
    if conv:
        stamps.append("SPC watches via IEM")
    ax.text(0.008, 0.012, "   ·   ".join(stamps), transform=ax.transAxes,
            fontsize=8.5, color='white', fontweight='bold', va='bottom', ha='left',
            zorder=10, path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                                     pe.Normal()],
            bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                      boxstyle='round,pad=0.35', alpha=0.85))

    # NOTE: draw_glass_map_header applies sector_title() itself -- pass raw
    # ('CONUS' -> the sector label on a --sector render).
    draw_glass_map_header(fig, {
                              'conv': "CONUS Convective Watches, Warnings & Statements",
                              'nonconv': "CONUS Non-Convective Watches & Warnings",
                              'advisory': "CONUS Advisories"}[kind],
                          run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
                          width=_map_rect[2],
                          tray=_tray, badge_text="FROSTBYTE", ax=ax)
    # Two rows: a busy afternoon puts a dozen warning names up, and 'Severe
    # Thunderstorm Warning' does not shrink into a twelfth of a CONUS frame.
    draw_key_band(fig, ax, handles, _key_title, fontsize=9, rows=WWA_KEY_ROWS,
                  floor_frac=0.0, floor_in=_panel_top_in)

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    tag = {'conv': 'wwa', 'nonconv': 'wwanc', 'advisory': 'wwaadv'}[kind]
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"{tag}_{run_date.strftime('%Y%m%d_%H%MZ')}.png"))
    # Collapse the vertical dead bands the shared 18x11 figure leaves around the
    # wide CONUS box (no colorbar on this product), same as the outlook charts.
    global POST_SAVE_HOOK
    _prev_hook = POST_SAVE_HOOK
    POST_SAVE_HOOK = _crop_sides_and_rows
    try:
        save_map_buf(buf, out_path)
    finally:
        POST_SAVE_HOOK = _prev_hook
    label = {'conv': 'Convective', 'nonconv': 'Non-convective',
             'advisory': 'Advisory'}[kind]
    logging.info(f"{label} chart: {len(alerts)} NWS alert(s), "
                 f"{spc['watches']} SPC watch(es).")

    # --- Full listing to the TERMINAL -- every product drawn, with the wording
    #     that won't fit in the map panel (the map keeps the top few). ---
    print(f"\n• Active hazards in view ({len(alerts)} NWS"
          + (f", {spc['watches']} SPC watch" if conv else "") + "):")
    try:
        _wwa.print_alert_summaries(alerts)
        if conv:
            _wwa.print_watch_summaries(spc.get('watches_info') or [])
    except Exception as e:
        logging.warning(f"Hazard summary print skipped: {e}")
    return out_path


def run_wwa(): generate_wwa_map(radar=_HAZARD_RADAR, kind='conv')


def run_wwanc(): generate_wwa_map(radar=_HAZARD_RADAR, kind='nonconv')


def run_wwaadv(): generate_wwa_map(radar=_HAZARD_RADAR, kind='advisory')


def _wwa_index_block(alerts, *, kind='advisory', map_w_in=_MAP_BOX_W_IN):
    """The plate for the two SYNOPTIC hazard charts (`wwaadv`, `wwanc`), which is
    an INDEX rather than a digest: one WFO ICAO per entry with that office's
    products and issue numbers listed beneath it --

        KLZK
          Flood Advisory #0134
          Heat Advisory #0013

    A busy afternoon posts ~80 advisories from ~70 offices; spelling out hazard
    wording for six of them and rolling up the rest answers 'what' but never
    'who has what out'. The index answers that for EVERY product, and the
    polygons on the map (plus the terminal listing) carry the rest. Offices run
    alphabetically -- this is a lookup table, not a severity ranking -- in as
    many columns as it takes to keep the plate to ~16 rows (max 6).

    (The CONVECTIVE chart keeps the digest: it lists a handful of short-fused
    storm warnings whose gust/hail wording IS the point, not a field of broad
    zone products.)"""
    import wwa_overlay as _wwa
    if not alerts:
        return None
    by = {}
    for a in _wwa.alert_summaries(alerts):
        # One VTEC event filed as several zone segments is ONE advisory here.
        by.setdefault(a["office"] or "(no office)", {})[
            (a["event"], a["etn"])] = True
    rows, n_products = [], 0
    for office in sorted(by):
        products = sorted(by[office], key=lambda k: (k[0], k[1]))
        n_products += len(products)
        rows.append((office, "\n".join(f"{ev} #{etn}" if etn else ev
                                       for ev, etn in products)))
    total_lines = sum(1 + len(v) for v in by.values())
    cols = min(6, max(_PANEL_COLS, -(-total_lines // 16)))
    label, noun = {'advisory': ("Active Advisories", "advisories"),
                   'nonconv': ("Active Watches & Warnings",
                               "watches / warnings")}.get(
        kind, ("Active Hazards", "products"))
    head = (f"{label} by WFO  ({n_products} {noun} · "
            f"{_plural(len(rows), 'office', 'offices')}")
    block = _panel_block(head + ")", rows, map_w_in=map_w_in, cols=cols,
                         max_lines=28 * cols)
    if block and block["n_shown"] < len(rows):
        block["header"] = f"{head}; {block['n_shown']} listed, rest in terminal)"
    return block


def _md_panel_block(items, *, map_w_in=_MAP_BOX_W_IN):
    """Size + content for the mesoscale-discussion list band -- the same plate
    the hazard charts carry (see _panel_block), so the two products read alike.

    Each entry is 'SPC MD #1779 · valid 04:14Z-05:45Z' over the discussion's
    'Concerning' phrase and its FULL SUMMARY paragraph -- the forecaster's own
    words, wrapped rather than clipped, which is the whole point of the product.
    The plate's line budget is raised: a discussion is 3-6 lines of narrative
    where a warning is 2, and there are rarely more than a handful active."""
    rows = []
    for d in items:
        tag = "MD" if d["kind"] == "SPC MCD" else "MPD"
        win = f"{d['issued']}-{d['expires']}".strip("-")
        rows.append((f"{d['center']} {tag} #{d['num']}"
                     + (f"  ·  valid {win}" if win else ""),
                     "  ·  ".join(x for x in (d.get("concerning"),
                                              d.get("summary")) if x)))
    total = len(items)
    block = _panel_block(f"Active Mesoscale Discussions  ({total} in view; "
                         f"{{n}} listed)", rows, map_w_in=map_w_in,
                         max_lines=_PANEL_MAX_LINES + 8)
    if block and block["n_shown"] >= total:
        block["header"] = f"Active Mesoscale Discussions  ({total} in view)"
    elif block:
        block["header"] = block["header"][:-1] + ", rest in terminal)"
    return block


def generate_md_map(radar=False):
    """Render the dedicated Mesoscale Discussions chart on the FrostByte base map:
    active SPC Mesoscale Discussions (violet, 'MD ###') and WPC Mesoscale
    Precipitation Discussions (teal, 'MPD ###'), each tagged with its number, plus
    an upper-left list of the active discussions. These mesoscale narratives are
    pulled OFF the busy WWA hazard maps and given their own uncluttered chart here.
    A summary of each in-view discussion (number, valid window, 'Concerning', and
    the SUMMARY paragraph) is also printed to the terminal -- the natural home for
    the multi-paragraph narrative. `radar=True` underlays live MRMS base
    reflectivity beneath the discussion boxes (same as the WWA chart). Honors
    --sector via the module EXTENT and saves through save_map_buf (side/row crop
    + the GUI '✅ Saved:' line)."""
    import matplotlib.patches as mpatches
    try:
        import wwa_overlay as _wwa
    except Exception as e:
        logging.error(f"MD product unavailable (wwa_overlay import failed: {e})")
        return None

    run_date = datetime.now(timezone.utc)
    extent = tuple(EXTENT)

    # --- FETCH FIRST (same as the hazard charts): the list plate rides a band
    #     beneath the map, and that band has to be reserved before the axes are
    #     placed. Pulled WITH the narrative text so the panel can carry the full
    #     SUMMARY paragraph; the terminal block reuses these same items rather
    #     than re-fetching every discussion's product text. ---
    try:
        items = _wwa.discussion_summaries(extent, fetch_text=True)
    except Exception as e:
        logging.warning(f"Discussion list skipped: {e}")
        items = []
    try:
        panel = _md_panel_block(items, map_w_in=_drawn_map_w_in(extent))
    except Exception as e:
        logging.warning(f"Discussion list panel skipped: {e}")
        panel = None
    # Same stack as the hazard charts: labels, the key's band, the list plate
    # (see generate_wwa_map).
    _panel_top_in = (_PANEL_BOT_IN + panel["height_in"]) if panel else 0.0
    _fig_size, _map_rect = key_plate(
        EXTENT, rect=(0.08, 0.55 / 11.0, 0.86, 9.46 / 11.0),
        figsize=(18.0, 11.0), floor_frac=0.0, floor_in=_panel_top_in)
    fig_h = _fig_size[1]

    fig = plt.figure(figsize=_fig_size, facecolor=FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())

    # Shared accent geography (matches the WWA chart).
    draw_geo_cyan(ax)

    # (Counties come in through _draw_geo_features, so a discussion box ties to
    # the ground it covers.)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = LABEL_STYLE; gl.ylabel_style = LABEL_STYLE

    _tray = add_map_glass_tray(fig, ax)

    # Optional live MRMS reflectivity UNDER the discussion boxes (zorder 2 <<
    # MCD/MPD 6.3-6.4), mirroring the WWA chart. Never raises -- a radar hiccup
    # can't blank the discussions chart.
    radar_valid = None
    if radar:
        try:
            import radar_mrms
            radar_valid = radar_mrms.overlay_reflectivity(ax, extent, zorder=2.0,
                                                          alpha=0.85)
            if radar_valid is not None:
                fb_banner.note_source(f"MRMS RADAR {radar_valid:%H:%M}Z")
        except Exception as e:
            logging.warning(f"MD radar underlay skipped: {e}")

    # --- SPC Mesoscale Discussions (violet) + WPC MPDs (teal) ---
    try:
        mcd = _wwa.draw_spc_mcds(ax, extent)
    except Exception as e:
        logging.warning(f"SPC MCD overlay skipped: {e}")
        mcd = {'mds': 0, 'handles': []}
    if mcd.get('mds'):
        fb_banner.note_source('SPC MCD')
    try:
        mpd = _wwa.draw_wpc_mpds(ax, extent)
    except Exception as e:
        logging.warning(f"WPC MPD overlay skipped: {e}")
        mpd = {'mpds': 0, 'handles': []}
    if mpd.get('mpds'):
        fb_banner.note_source('WPC MPD')

    draw_interstates_from_shapefile(ax)
    draw_major_cities(ax)

    # --- Active-discussion list plate, in the band reserved beneath the map,
    #     below the key's strip ---
    try:
        _draw_list_panel(fig, panel, ax, ceiling=(
            key_band_box(fig, ax, floor_frac=0.0,
                         floor_in=_panel_top_in)[1] - KEY_GAP_IN / fig_h))
    except Exception as e:
        logging.warning(f"Discussion list panel skipped: {e}")

    # --- Same listing to the TERMINAL, unwrapped and uncapped (the plate keeps
    #     what fits; a busy day's tail lands here). ---
    print("\n• Active SPC/WPC mesoscale discussions in view:")
    try:
        _wwa.print_discussion_summaries(extent, items=items)
    except Exception as e:
        logging.warning(f"Discussion summary print skipped: {e}")

    # --- Legend ---
    handles = mcd['handles'] + mpd['handles']
    if not handles:
        handles = [mpatches.Patch(facecolor=mcolors.to_rgba('#006400', 0.4),
                                  edgecolor='#00B000', linewidth=1.6,
                                  label='No active mesoscale discussions')]

    # Source / valid-time stamp, bottom-left.
    stamps = ["SPC MCDs · WPC MPDs via IEM"]
    if radar_valid is not None:
        stamps.append(f"MRMS {radar_valid:%H:%MZ}")
    stamps.append(f"{run_date:%H:%MZ}")
    ax.text(0.008, 0.012, "   ·   ".join(stamps),
            transform=ax.transAxes, fontsize=8.5, color='white', fontweight='bold',
            va='bottom', ha='left', zorder=10,
            path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
            bbox=dict(facecolor=LAND_COLOR, edgecolor='black',
                      boxstyle='round,pad=0.35', alpha=0.85))

    # NOTE: draw_glass_map_header applies sector_title() itself -- pass raw.
    draw_glass_map_header(fig, "Mesoscale Discussions  ·  SPC + WPC",
                          run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
                          width=_map_rect[2],
                          tray=_tray, badge_text="FROSTBYTE", ax=ax)
    draw_key_band(fig, ax, handles, "Mesoscale Discussions", fontsize=9,
                  floor_frac=0.0, floor_in=_panel_top_in)

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    out_path = os.path.join(OUTPUT_DIR, sector_filename(
        f"md_{run_date.strftime('%Y%m%d_%H%MZ')}.png"))
    global POST_SAVE_HOOK
    _prev_hook = POST_SAVE_HOOK
    POST_SAVE_HOOK = _crop_sides_and_rows
    try:
        save_map_buf(buf, out_path)
    finally:
        POST_SAVE_HOOK = _prev_hook
    logging.info(f"MD chart: {mcd['mds']} SPC MCD(s), {mpd['mpds']} WPC MPD(s).")
    return out_path


def run_md(): generate_md_map(radar=_HAZARD_RADAR)


# --- NWS outlook products (CONUS + --sector) ------------------------
def run_spc1(): generate_outlook_map('spc', 1)
def run_spc2(): generate_outlook_map('spc', 2)
def run_spc3(): generate_outlook_map('spc', 3)
def run_ero1(): generate_outlook_map('ero', 1)
def run_ero2(): generate_outlook_map('ero', 2)
def run_ero3(): generate_outlook_map('ero', 3)
def run_fire1(): generate_outlook_map('fire', 1)
def run_prob3(): generate_outlook_map('prob', 3)
def run_torn1(): generate_outlook_map('torn', 1)
def run_torn2(): generate_outlook_map('torn', 2)
def run_hail1(): generate_outlook_map('hail', 1)
def run_hail2(): generate_outlook_map('hail', 2)
def run_wind1(): generate_outlook_map('wind', 1)
def run_wind2(): generate_outlook_map('wind', 2)
def run_cpc610t(): generate_outlook_map('cpc', lead='610', var='temp')
def run_cpc610p(): generate_outlook_map('cpc', lead='610', var='prcp')
def run_cpc814t(): generate_outlook_map('cpc', lead='814', var='temp')
def run_cpc814p(): generate_outlook_map('cpc', lead='814', var='prcp')

# ====================================================================
# SCRIPT ENTRY POINT
# ====================================================================

# ---- past-hour animation plumbing (COD-mesoanalysis-style scrolling) ----
_PAST_MAX = 72   # UCAR keeps ~2-3 days of RAP/HRRR/RTMA; beyond this the Best
                 # series would silently snap to its oldest hour


def _parse_past_spec(spec):
    """--past hours-ago spec -> list of ints, OLDEST FIRST (so animations
    play forward in time). '6' -> [6]; '24-0/3' (either bound order; step
    defaults to 1) -> [24, 21, ..., 0]. Clamped to 0.._PAST_MAX."""
    spec = str(spec).strip()
    m = re.match(r'^(\d+)\s*-\s*(\d+)(?:\s*/\s*(\d+))?$', spec)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        step = int(m.group(3) or 1) or 1
        lo, hi = min(a, b), max(a, b)
        hours = list(range(hi, lo - 1, -step))
    elif spec.isdigit():
        hours = [int(spec)]
    else:
        raise ValueError(f"--past wants 'H' or 'A-B/S' hours ago (got '{spec}')")
    clamped = sorted({min(max(h, 0), _PAST_MAX) for h in hours}, reverse=True)
    if clamped != hours:
        logging.warning(f"--past clamped to 0-{_PAST_MAX} h ago (UCAR archive depth).")
    return clamped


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
    """Encode the MP4 (when ffmpeg is available) and print the ANIM_* manifest
    sat.py / forecast_maps.py emit, so the GUI hands the frames to its
    in-window flip-player (Play/Pause, scrub, Loop, Speed, Open MP4)."""
    mp4_path = ""
    exe = _find_ffmpeg()
    if not exe:
        print("ANIM_MP4_NOTE ffmpeg not found. Install ffmpeg, or: "
              "pip install imageio-ffmpeg", flush=True)
    else:
        mp4_path = os.path.join(frames_dir, "anim.mp4")
        try:
            h0, w0 = plt.imread(frames[0]).shape[:2]
            w0 -= w0 % 2
            h0 -= h0 % 2
            vf = (f"scale={w0}:{h0}:force_original_aspect_ratio=decrease,"
                  f"pad={w0}:{h0}:(ow-iw)/2:(oh-ih)/2:color=#1A1A1A")
        except Exception:
            vf = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
        cmd = [exe, "-y", "-framerate", str(fps),
               "-i", os.path.join(frames_dir, "frame_%03d.png"),
               "-vf", vf, "-c:v", "libx264", "-crf", "18",
               "-pix_fmt", "yuv420p", mp4_path]
        try:
            import subprocess as _sp
            _sp.run(cmd, check=True, capture_output=True, text=True)
        except Exception as e:
            err = (getattr(e, 'stderr', '') or str(e)).strip()[-300:]
            print(f"ANIM_MP4_NOTE ffmpeg failed: {err}", flush=True)
            mp4_path = ""
    print(f"ANIM_FRAMES_DIR {os.path.abspath(frames_dir)}")
    print(f"ANIM_FRAME_COUNT {len(frames)}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {mp4_path or 'NONE'}", flush=True)


# Products that only exist as a CURRENT issuance — there is no archived-hour
# form to scroll through, so --past refuses them instead of re-rendering the
# same current chart under misleading past-hour labels.
_CURRENT_ONLY = {'spc1', 'spc2', 'spc3', 'ero1', 'ero2', 'ero3', 'fire1',
                 'torn1', 'torn2', 'hail1', 'hail2', 'wind1', 'wind2',
                 'prob3', 'cpc610t', 'cpc610p', 'cpc814t', 'cpc814p', 'wwa',
                 'wwanc', 'wwaadv', 'md'}


# ---------------------------------------------------------------------------
# Engine reset -- putting this module back the way it shipped
# ---------------------------------------------------------------------------
# Every regional adapter (atl_/epac_/cpac_/eu_/mideast_/wpac/au_/arctic_/
# antarctica_/us_weather_maps.py) works by REACHING IN and replacing this
# module's fetchers and overlay hooks: RAP becomes GFS, the interstate layer
# becomes a no-op, the city list becomes theirs, the coastlines go cyan. That
# is the whole adapter pattern and it is fine -- as long as one process only
# ever draws one region.
#
# It no longer does. The map window renders every tab IN-PROCESS, so a session
# routinely goes Atlantic -> CONUS -> Hawaii -> CONUS through this one module.
# Without a reset, the second CONUS chart came out fetching GFS instead of RAP,
# labeled with Atlantic cities, drawn in cyan, with no interstates -- and
# titled CONUS. Nothing raised; it was just wrong.
#
# Captured HERE, at the bottom of the module, because every name below has to
# already exist -- and before main(), which is the one entry point that means
# "this is a plain CONUS run".
_ENGINE_HOOKS = (
    'fetch_upper_air_model', 'fetch_precip_rate', 'fetch_goes_ch9',
    'fetch_composite_wv', 'fetch_goes_wv_single', 'fetch_cape_layers',
    'fetch_profile_stack', 'compute_vorticity', 'draw_shortwave_axes',
    'draw_major_cities', 'draw_interstates_from_shapefile',
    'COAST_COLOR', 'BORDER_COLOR', 'STATE_COLOR', 'GEO_HALO',
    'DRAW_INTL_ROADS', 'DRAW_US_ROADS', 'SHOW_ROADS', 'DRAW_BOXOLOGY',
    'DRAW_TEMP_STAMPS',
    'POST_SAVE_HOOK', 'FORECAST_HOUR', '_ICON_BLEND', '_ICON_VALID_DT',
    '_UA_BASE_TAG', '_EUMETSAT_IN_FRAME', '_METAR_PLOTS',
    'UA_EXTRA_TIERS',
)
_ENGINE_DEFAULTS = {k: globals()[k] for k in _ENGINE_HOOKS if k in globals()}
# Names in _ENGINE_HOOKS that this module does NOT define -- an adapter or the
# forecast suite CREATES them on us. _UA_BASE_TAG is the live example: nothing
# here defines it, and the one reader falls back to 'GFS' when it is absent
# (see base_tag, above), so leaving forecast_maps' 'HRRR' behind would label
# the next region's GFS chart HRRR. Restoring these means deleting them.
_ENGINE_ABSENT = tuple(k for k in _ENGINE_HOOKS if k not in _ENGINE_DEFAULTS)


def reset_engine():
    """Restore every hook an adapter may have swapped, and the CONUS extent.

    Idempotent, and cheap enough to run unconditionally at the top of main()."""
    globals().update(_ENGINE_DEFAULTS)
    for k in _ENGINE_ABSENT:
        globals().pop(k, None)
    reset_extent()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Frostbyte CONUS Map Generator")
    subparsers = parser.add_subparsers(dest='command', required=True, help='Map type target')

    # Shared --sector option: SPC mesoanalysis-style regional zooms.
    sector_parent = argparse.ArgumentParser(add_help=False)
    sector_parent.add_argument('--sector', choices=sorted(SPC_SECTORS), default=None, metavar='KEY',
                               help='SPC mesoscale sector: ' +
                                    ', '.join(f"{k}={v[0]}" for k, v in SPC_SECTORS.items()))
    sector_parent.add_argument('--past', default=None, metavar='SPEC',
                               help="render ARCHIVED analysis hours (COD-style "
                                    "time scroll off UCAR's Best time series, "
                                    f"~last {_PAST_MAX} h): '6' = one chart 6 h "
                                    "ago; '24-0/3' = every 3rd hour from 24 h "
                                    "ago to now (use with --animate)")
    sector_parent.add_argument('--animate', action='store_true',
                               help="render the --past range as animation "
                                    "frames, emit the ANIM_* manifest for the "
                                    "GUI flip-player, and encode an MP4 when "
                                    "ffmpeg is available")
    sector_parent.add_argument('--fps', default='8', metavar='N',
                               help='animation playback rate (with --animate)')
    sector_parent.add_argument('--no-nam', action='store_true',
                               help='upper-air maps: skip the NAM 3 km nest '
                                    'high-res tier and render pure RAP')
    sector_parent.add_argument('--no-topo', action='store_true',
                               help='skip the ETOPO terrain hillshading '
                                    'drawn under every map fill')
    sector_parent.add_argument('--roads', action='store_true',
                               help='draw the road overlay (OFF by default on '
                                    'every map and region)')
    sector_parent.add_argument('--no-roads', action='store_true',
                               help='skip the road overlay (US Interstates and '
                                    'the international major-highway net). '
                                    'State maps are unaffected -- they carry '
                                    'their own roads.')
    sector_parent.add_argument('--boxology', action='store_true',
                               help='thickness chart only: shade the boxes the '
                                    'isobars and thickness lines cut the map '
                                    'into -- red warm, blue cold, deeper as a '
                                    'box tightens (OFF by default; ignored by '
                                    'every other product)')
    sector_parent.add_argument('--temp-stamps', action='store_true',
                               help='temperature products only (surface '
                                    'analysis, 850/700/500 hPa temperature): '
                                    'print the value on a lat/lon lattice over '
                                    'the fill (OFF by default; ignored by '
                                    'every other product)')

    # Surface analysis: NDBC buoy (water) and METAR (land) obs are both
    # assimilated into the grids by default (live-obs only, so --past skips
    # them regardless). --no-buoys / --no-metars turn each ingestion off
    # entirely; --buoy-plots additionally draws the classic buoy station
    # plots on top (METARs are always masked — no plot path).
    for _name, _help in (('mslp', 'MSLP with clean 2mb surface temperature configuration'),
                         ('tempgrad', 'MSLP with surface temperature gradient')):
        _p = subparsers.add_parser(_name, parents=[sector_parent], help=_help)
        _p.add_argument('--no-buoys', action='store_true',
                        help='ignore NDBC buoy / C-MAN obs entirely (pure model blend)')
        _p.add_argument('--no-metars', action='store_true',
                        help='ignore METAR land obs entirely (pure model blend)')
        _p.add_argument('--buoy-plots', action='store_true',
                        help='also draw the individual buoy station plots '
                             '(obs are assimilated into the contours either way)')
        _p.add_argument('--metar-plots', action='store_true',
                        help='surface analysis: also draw AWC-style station '
                             'plots (flight-category sky cover, T/Td, vis, '
                             'ceiling, altimeter, barb) for the METARs already being assimilated. '
                             'Density follows the zoom, like the city labels.')
    subparsers.add_parser('wind300', parents=[sector_parent], help='300 hPa Wind Speed')
    subparsers.add_parser('wind200', parents=[sector_parent], help='200 hPa Wind Speed / Jet')
    subparsers.add_parser('wind500', parents=[sector_parent], help='500 hPa Wind Speed')
    subparsers.add_parser('500wv', parents=[sector_parent], help='500mb Water Vapor + Heights + Vort Max')
    subparsers.add_parser('vort500', parents=[sector_parent], help='500 hPa Relative Vorticity')
    subparsers.add_parser('temp500', parents=[sector_parent], help='500 hPa Temperature')
    subparsers.add_parser('temp700', parents=[sector_parent], help='700 hPa Temperature')
    subparsers.add_parser('temp850', parents=[sector_parent], help='850 hPa Temperature')
    subparsers.add_parser('thetae850', parents=[sector_parent], help='850 hPa Theta-E (equivalent potential temperature)')
    subparsers.add_parser('thetae700', parents=[sector_parent], help='700 hPa Theta-E (equivalent potential temperature)')
    subparsers.add_parser('rh925', parents=[sector_parent], help='925 hPa Relative Humidity')
    subparsers.add_parser('rh850', parents=[sector_parent], help='850 hPa Relative Humidity')
    subparsers.add_parser('rh700', parents=[sector_parent], help='700 hPa Relative Humidity')
    subparsers.add_parser('rh500', parents=[sector_parent], help='500 hPa Relative Humidity')
    subparsers.add_parser('rh300', parents=[sector_parent], help='300 hPa Relative Humidity')
    subparsers.add_parser('fronto700', parents=[sector_parent], help='700 hPa Frontogenesis')
    subparsers.add_parser('wind850', parents=[sector_parent], help='850 hPa Wind Speed')
    subparsers.add_parser('dew850', parents=[sector_parent], help='850 hPa Dewpoint')
    subparsers.add_parser('mAdv850', parents=[sector_parent], help='850 hPa Moisture Advection')
    subparsers.add_parser('tAdv850', parents=[sector_parent], help='850 hPa Temperature Advection')
    subparsers.add_parser('wind925', parents=[sector_parent], help='925 hPa Wind Speed')
    subparsers.add_parser('dew925', parents=[sector_parent], help='925 hPa Dewpoint')
    subparsers.add_parser('tAdv925', parents=[sector_parent], help='925 hPa Temperature Advection')
    subparsers.add_parser('mAdv925', parents=[sector_parent], help='925 hPa Moisture Advection')
    subparsers.add_parser('divcon300', parents=[sector_parent], help='300 hPa Divergence/Convergence')
    subparsers.add_parser('thickness', parents=[sector_parent], help='MSLP & 1000-500 hPa Thickness')
    subparsers.add_parser('pwat', parents=[sector_parent], help='Precipitable Water (HRRR>RAP>GFS blend + GOES-19 TPW correction)')
    # surfrh/surfdew ride the same buoy+METAR-corrected blend as mslp;
    # --no-buoys / --no-metars opt out the same way (buoy station plots stay
    # an mslp/tempgrad-only extra).
    for _name, _help in (('surfrh', 'Surface 2 m Relative Humidity (RAP/HRRR/RTMA blend)'),
                         ('surfdew', 'Surface 2 m Dewpoint (RAP/HRRR/RTMA blend)')):
        _p = subparsers.add_parser(_name, parents=[sector_parent], help=_help)
        _p.add_argument('--no-buoys', action='store_true',
                        help='ignore NDBC buoy / C-MAN obs entirely (pure model blend)')
        _p.add_argument('--no-metars', action='store_true',
                        help='ignore METAR land obs entirely (pure model blend)')
    # Visibility rides the same METAR assimilation as the surface charts, and
    # additionally offers the AWC station models (--metar-plots) because the
    # reported category is the natural check on the analyzed one.
    _vis_p = subparsers.add_parser('vis', parents=[sector_parent],
                                   help='Surface visibility & flight category / fog (RTMA>HRRR>RAP + METAR vis obs)')
    _vis_p.add_argument('--no-metars', action='store_true',
                        help='ignore METAR visibility obs entirely (pure model blend)')
    _vis_p.add_argument('--metar-plots', action='store_true',
                        help='also draw the AWC-style METAR station plots over '
                             'the fill (their category is vis AND ceiling)')
    # The other half of the flight category. Same switches as vis; RTMA's
    # analyzed ceiling leads (off NOMADS, not the relay -- see the ceiling
    # section's notes), with the model tiers behind it.
    _ceil_p = subparsers.add_parser('ceil', parents=[sector_parent],
                                    help='Cloud ceiling & flight category (RTMA analysis > HRRR > GFS, AGL, + METAR ceilings)')
    _ceil_p.add_argument('--no-metars', action='store_true',
                         help='ignore METAR ceiling obs entirely (pure model blend)')
    _ceil_p.add_argument('--metar-plots', action='store_true',
                         help='also draw the AWC-style METAR station plots over '
                              'the fill (their category is vis AND ceiling)')
    subparsers.add_parser('dust', parents=[sector_parent], help='Dust / blowing-dust potential (RAP gust + dryness gates)')
    subparsers.add_parser('haboob', parents=[sector_parent], help='Haboob potential (dust gate near >=35 dBZ storm outflow)')
    subparsers.add_parser('smoke', parents=[sector_parent], help='HRRR-Smoke near-surface smoke (MASSDEN 8 m, F00)')
    subparsers.add_parser('smokecol', parents=[sector_parent], help='HRRR-Smoke vertically integrated smoke (COLMD, F00)')
    # Outlook products additionally take --no-hatch (GUI "Hatch overlays"
    # switch): skips SIGN / tornado-CIG / dry-thunder hatched overlays.
    outlook_parent = argparse.ArgumentParser(add_help=False, parents=[sector_parent])
    outlook_parent.add_argument('--no-hatch', action='store_true',
                                help='skip the hatched overlays (sig-severe, '
                                     'tornado CIG, fire dry-thunderstorm)')
    outlook_parent.add_argument('--no-cities', action='store_true',
                                help='skip the SPC-style impacted-cities '
                                     'table under the SPC outlook charts')
    subparsers.add_parser('spc1', parents=[outlook_parent], help='SPC Day 1 Convective Outlook')
    subparsers.add_parser('spc2', parents=[outlook_parent], help='SPC Day 2 Convective Outlook')
    subparsers.add_parser('spc3', parents=[outlook_parent], help='SPC Day 3 Convective Outlook')
    subparsers.add_parser('ero1', parents=[outlook_parent], help='WPC Day 1 Excessive Rainfall Outlook')
    subparsers.add_parser('ero2', parents=[outlook_parent], help='WPC Day 2 Excessive Rainfall Outlook')
    subparsers.add_parser('ero3', parents=[outlook_parent], help='WPC Day 3 Excessive Rainfall Outlook')
    subparsers.add_parser('fire1', parents=[outlook_parent], help='SPC Day 1 Fire Weather Outlook')
    subparsers.add_parser('torn1', parents=[outlook_parent], help='SPC Day 1 Tornado Probability Outlook')
    subparsers.add_parser('torn2', parents=[outlook_parent], help='SPC Day 2 Tornado Probability Outlook')
    subparsers.add_parser('hail1', parents=[outlook_parent], help='SPC Day 1 Hail Probability Outlook')
    subparsers.add_parser('hail2', parents=[outlook_parent], help='SPC Day 2 Hail Probability Outlook')
    subparsers.add_parser('wind1', parents=[outlook_parent], help='SPC Day 1 Severe Wind Probability Outlook')
    subparsers.add_parser('wind2', parents=[outlook_parent], help='SPC Day 2 Severe Wind Probability Outlook')
    subparsers.add_parser('prob3', parents=[outlook_parent], help='SPC Day 3 Severe Weather Probability Outlook')
    subparsers.add_parser('cpc610t', parents=[outlook_parent], help='CPC 6-10 Day Temperature Outlook')
    subparsers.add_parser('cpc610p', parents=[outlook_parent], help='CPC 6-10 Day Precipitation Outlook')
    subparsers.add_parser('cpc814t', parents=[outlook_parent], help='CPC 8-14 Day Temperature Outlook')
    subparsers.add_parser('cpc814p', parents=[outlook_parent], help='CPC 8-14 Day Precipitation Outlook')
    _wwa_p = subparsers.add_parser('wwa', parents=[sector_parent],
                                   help='CONVECTIVE hazards: tornado/severe watches + warnings, flash flood, Special Wx Statements, SPC watches (CONUS + --sector)')
    _wwa_p.add_argument('--radar', action='store_true',
                        help='underlay live MRMS base reflectivity beneath the hazards')
    _wwanc_p = subparsers.add_parser('wwanc', parents=[sector_parent],
                                     help='NON-CONVECTIVE watches + warnings: winter, heat/cold, wind, fire, marine, tropical (CONUS + --sector)')
    _wwanc_p.add_argument('--radar', action='store_true',
                          help='underlay live MRMS base reflectivity beneath the hazards')
    _wwaadv_p = subparsers.add_parser('wwaadv', parents=[sector_parent],
                                      help='Advisories only -- heat/fog/wind/air quality (all non-convective) (CONUS + --sector)')
    _wwaadv_p.add_argument('--radar', action='store_true',
                           help='underlay live MRMS base reflectivity beneath the advisories')
    _md_p = subparsers.add_parser('md', parents=[sector_parent],
                                  help='Mesoscale Discussions: SPC MCDs + WPC MPDs, with terminal summary (CONUS + --sector)')
    _md_p.add_argument('--radar', action='store_true',
                       help='underlay live MRMS base reflectivity beneath the discussion boxes')
    subparsers.add_parser('sbcape', parents=[sector_parent], help='Surface-Based CAPE & CIN (RAP)')
    subparsers.add_parser('mlcape', parents=[sector_parent], help='100-mb Mixed-Layer CAPE & CIN (computed from RAP profiles)')
    subparsers.add_parser('mucape', parents=[sector_parent], help='Most-Unstable CAPE & CIN (RAP 255-0 mb layer)')
    subparsers.add_parser('ncape', parents=[sector_parent], help='Normalized CAPE (MU CAPE / LFC-EL depth)')
    subparsers.add_parser('dcape', parents=[sector_parent], help='Downdraft CAPE (700-500 hPa min theta-e source)')
    subparsers.add_parser('cape3', parents=[sector_parent], help='0-3 km AGL Mixed-Layer CAPE / "3CAPE" (computed from RAP profiles)')
    subparsers.add_parser('tropo', parents=[sector_parent], help='Tropospheric ducting index — VHF/UHF radio propagation (refractivity lapse from RAP profiles)')
    subparsers.add_parser('eshear', parents=[sector_parent], help='Effective bulk shear (inflow base to half the MU-parcel EL depth)')
    subparsers.add_parser('shear1', parents=[sector_parent], help='Sfc-1 km bulk wind shear')
    subparsers.add_parser('shear3', parents=[sector_parent], help='Sfc-3 km bulk wind shear')
    subparsers.add_parser('shear6', parents=[sector_parent], help='Sfc-6 km bulk wind shear')
    subparsers.add_parser('shear8', parents=[sector_parent], help='Sfc-8 km bulk wind shear')
    subparsers.add_parser('muli', parents=[sector_parent], help='Most-unstable Lifted Index with 850/500 hPa wind barbs')
    subparsers.add_parser('scp', parents=[sector_parent], help='Supercell Composite, Bunkers right-mover (effective layer)')
    subparsers.add_parser('scplm', parents=[sector_parent], help='Supercell Composite, Bunkers left-mover (effective layer)')
    subparsers.add_parser('sigtor', parents=[sector_parent], help='Significant Tornado Parameter, effective layer (Thompson 2012)')
    subparsers.add_parser('sigtorf', parents=[sector_parent], help='Significant Tornado Parameter, fixed layer (Thompson 2003)')
    subparsers.add_parser('mueshear', parents=[sector_parent], help='MUCAPE fill with effective bulk shear barbs')
    subparsers.add_parser('mleshear', parents=[sector_parent], help='ML CAPE fill with effective bulk shear barbs')
    subparsers.add_parser('sbshear', parents=[sector_parent], help='SBCAPE fill with sfc-6 km bulk shear barbs')

    # argv is None on the command line and a list from the GUI's
    # interactive hook, so both paths dispatch through this one parser.
    raw = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(raw or ['mslp'])

    # Undo whatever a regional adapter did to this module in an earlier
    # in-process run. reset_engine covers the extent too, so a --sector below
    # re-narrows from full CONUS rather than from someone else's box.
    reset_engine()

    if getattr(args, 'sector', None):
        apply_sector(args.sector)

    if getattr(args, 'no_hatch', False):
        global _OUTLOOK_HATCH
        _OUTLOOK_HATCH = False

    if getattr(args, 'no_cities', False):
        global _OUTLOOK_CITIES
        _OUTLOOK_CITIES = False

    if getattr(args, 'no_nam', False):
        global _NAM_BLEND
        _NAM_BLEND = False

    if getattr(args, 'no_topo', False):
        global DRAW_TERRAIN
        DRAW_TERRAIN = False

    # --roads turns them on; --no-roads is the explicit form of the default and
    # wins if both are somehow given.
    global SHOW_ROADS
    SHOW_ROADS = bool(getattr(args, 'roads', False)) and not getattr(
        args, 'no_roads', False)

    global DRAW_BOXOLOGY
    DRAW_BOXOLOGY = bool(getattr(args, 'boxology', False))

    global DRAW_TEMP_STAMPS
    DRAW_TEMP_STAMPS = bool(getattr(args, 'temp_stamps', False))

    if getattr(args, 'no_buoys', False):
        global _BUOY_OBS
        _BUOY_OBS = False

    if getattr(args, 'no_metars', False):
        global _METAR_OBS
        _METAR_OBS = False

    if getattr(args, 'buoy_plots', False):
        global _BUOY_PLOTS
        _BUOY_PLOTS = True

    if getattr(args, 'metar_plots', False):
        global _METAR_PLOTS
        _METAR_PLOTS = True

    if getattr(args, 'radar', False):
        global _HAZARD_RADAR
        _HAZARD_RADAR = True

    command_functions = {
        'wind300': run_wind300,
        'wind200': run_wind200,
        'wind500': run_wind500,
        'vort500': run_vort500,
        'temp500': run_temp500,
        'temp700': run_temp700,
        'temp850': run_temp850,
        'thetae850': run_thetae850,
        'thetae700': run_thetae700,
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
        'wind925': run_wind925,
        'dew925': run_dew925,
        'tAdv925': run_tAdv925,
        'mAdv925': run_mAdv925,
        'mslp': run_mslp,
        'tempgrad': run_mslp,
        'divcon300': run_divcon300,
        'thickness': run_thickness,
        'pwat': run_pwat,
        'surfrh': run_surfrh,
        'surfdew': run_surfdew,
        'vis': run_vis,
        'ceil': run_ceil,
        'dust': run_dust,
        'haboob': run_haboob,
        'smoke': run_smoke,
        'smokecol': run_smokecol,
        'sbcape': run_sbcape, 'mlcape': run_mlcape, 'mucape': run_mucape,
        'ncape': run_ncape, 'dcape': run_dcape, 'cape3': run_cape3,
        'tropo': run_tropo,
        'eshear': run_eshear, 'shear1': run_shear1, 'shear3': run_shear3,
        'shear6': run_shear6, 'shear8': run_shear8,
        'muli': run_muli,
        'scp': run_scp, 'scplm': run_scplm,
        'sigtor': run_sigtor, 'sigtorf': run_sigtorf,
        'mueshear': run_mueshear, 'mleshear': run_mleshear,
        'sbshear': run_sbshear,
        'spc1': run_spc1, 'spc2': run_spc2, 'spc3': run_spc3,
        'ero1': run_ero1, 'ero2': run_ero2, 'ero3': run_ero3,
        'fire1': run_fire1,
        'torn1': run_torn1, 'torn2': run_torn2,
        'hail1': run_hail1, 'hail2': run_hail2,
        'wind1': run_wind1, 'wind2': run_wind2,
        'prob3': run_prob3,
        'cpc610t': run_cpc610t, 'cpc610p': run_cpc610p,
        'cpc814t': run_cpc814t, 'cpc814p': run_cpc814p,
        'wwa': run_wwa, 'wwanc': run_wwanc, 'wwaadv': run_wwaadv,
        'md': run_md,
    }

    if args.command not in command_functions:
        logging.error(f"Command '{args.command}' is invalid.")
        return
    task = command_functions[args.command]

    # ---- past-hour (archive) handling -------------------------------
    past_spec = getattr(args, 'past', None)
    if past_spec is None:
        task()
        return
    if args.command in _CURRENT_ONLY:
        logging.error(f"'{args.command}' is a current-issuance product (SPC/WPC "
                      f"outlook) — there are no archived hours to render.")
        sys.exit(2)
    try:
        hours_ago = _parse_past_spec(past_spec)
    except ValueError as e:
        logging.error(str(e))
        sys.exit(2)

    global ANALYSIS_DT, OUTPUT_DIR
    top_now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    animate = bool(getattr(args, 'animate', False))
    try:
        fps = max(1, int(getattr(args, 'fps', 8) or 8))
    except (TypeError, ValueError):
        fps = 8

    if not animate:
        if len(hours_ago) > 1:
            logging.error("A --past RANGE needs --animate (a single chart can "
                          "only show one hour).")
            sys.exit(2)
        ANALYSIS_DT = top_now - timedelta(hours=hours_ago[0])
        logging.info(f"Archive hour: {ANALYSIS_DT:%Y-%m-%d %HZ} "
                     f"({hours_ago[0]} h ago).")
        task()
        return

    if len(hours_ago) < 2:
        logging.error("--animate needs a RANGE of past hours, e.g. --past 24-0/1.")
        sys.exit(2)
    frames_dir = os.path.join(
        OUTPUT_DIR, f"anim_past_{args.command}_"
        f"{datetime.now(timezone.utc):%Y%m%d%H%M%S}")
    os.makedirs(frames_dir, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    # Concurrent-loop guard: render every frame into a PRIVATE staging dir.
    # The old scheme diffed the SHARED output dir by name+mtime, so two
    # animations running at once stole each other's freshly written PNGs --
    # whichever loop collected first swallowed the other's frame.
    real_out = OUTPUT_DIR
    stage_dir = os.path.join(frames_dir, ".stage")
    os.makedirs(stage_dir, exist_ok=True)
    OUTPUT_DIR = stage_dir
    frames = []
    for i, h in enumerate(hours_ago):
        ANALYSIS_DT = top_now - timedelta(hours=h)
        print(f"PROGRESS {0.02 + 0.90 * i / max(len(hours_ago) - 1, 1):.3f} "
              f"Rendering {ANALYSIS_DT:%d %b %HZ} ({h} h ago)...", flush=True)
        print(f"\n===== archive {ANALYSIS_DT:%Y-%m-%d %HZ}  ({h} h ago) =====",
              flush=True)
        try:
            task()
        except Exception as e:
            logging.error(f"{h} h-ago frame failed: {e}")
            continue

        # Everything in staging is OURS -- no shared-dir diff needed. MOVE,
        # not copy: past-hour frames live only in the anim folder, not
        # duplicated as stills across output/.
        for fn in sorted(fn for fn in os.listdir(stage_dir)
                         if fn.lower().endswith('.png')):
            dst = os.path.join(frames_dir, f"frame_{len(frames):03d}.png")
            shutil.move(os.path.join(stage_dir, fn), dst)
            frames.append(dst)
        # Sidecars (e.g. .geo.json click-inspect georefs) go where they
        # always landed: the real output dir.
        for fn in os.listdir(stage_dir):
            src = os.path.join(stage_dir, fn)
            if os.path.isfile(src):
                os.replace(src, os.path.join(real_out, fn))

    OUTPUT_DIR = real_out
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