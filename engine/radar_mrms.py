#!/usr/bin/env python3
"""FrostByte MRMS radar — themed base-reflectivity frame from NOAA MRMS.

FIRST-FRAME PROTOTYPE. Pulls the latest MergedReflectivityQCComposite GRIB2 from
NCEP (public, no API key -> distribution-safe), decodes it with cfgrib (already a
FrostByte dependency), masks the no-coverage / below-threshold sentinels, applies
the standard NWS dBZ colortable, and renders it into the FrostByte glass frame
cropped to a region.

This is the render-it-yourself replacement for the canned tempest.aos.wisc.edu
GIF. Once the single frame looks right, the animation loop is a near-copy of
sat.sat_animate (grab the k-th most recent MRMS file instead of the k-th most
recent ABI scan).

Data source (verified live):
    https://mrms.ncep.noaa.gov/data/2D/MergedReflectivityQCComposite/
    -> MRMS_MergedReflectivityQCComposite_<level>_<YYYYMMDD>-<HHMMSS>.grib2.gz
    New file ~every 2 minutes. Archive (past events, FB_ALLOW_STALE testing):
    https://mtarchive.geol.iastate.edu/YYYY/MM/DD/mrms/ncep/<product>/

Usage:
    .venv-1/bin/python radar_mrms.py conus
    .venv-1/bin/python radar_mrms.py se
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
import math
import gzip
import time
import shutil
import hashlib
import tempfile
import logging
import argparse
import subprocess
import contextlib
import threading
import multiprocessing
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from datetime import datetime, timezone

import numpy as np
import requests
import xarray as xr

import matplotlib
matplotlib.use('Agg')  # headless render; matches sat.py
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
from matplotlib.cm import ScalarMappable
try:
    from fb_watermark import draw_dynamic_background, draw_map_watermark
except Exception:                                          # pragma: no cover
    draw_dynamic_background = None
    draw_map_watermark = None
from matplotlib.colors import (ListedColormap, BoundaryNorm,
                               LinearSegmentedColormap, Normalize)
import cartopy.crs as ccrs
from fb_legend import attach_legend   # single-draw legend attach

logging.basicConfig(level=logging.INFO, format='%(message)s')
log = logging.getLogger('radar_mrms')

# --- FrostByte theme: reuse sat.py's helpers so radar is pixel-identical to the
#     satellite frame. Falls back to a minimal local styling if sat can't import
#     (keeps this module runnable stand-alone during development). ---
try:
    from sat import (_add_frost_map_features, _frost_title_header,
                     _style_map_frame, GLASS_ACCENT, GLASS_FILL, COAST_HALO,
                     _find_ffmpeg, draw_us_overlays)
    _HAVE_THEME = True
except Exception as _e:                                    # pragma: no cover
    log.warning("Could not import FrostByte theme from sat.py (%s); "
                "using local fallback styling.", _e)
    _HAVE_THEME = False
    GLASS_ACCENT, GLASS_FILL, COAST_HALO = '#00BFFF', '#222A35', '#0A141D'

    def _find_ffmpeg():
        return shutil.which("ffmpeg")

    def draw_us_overlays(*_a, **_k):   # no sat.py -> no cities/roads overlay
        pass

# How far the shared point-reference layer (sat.draw_us_overlays' city dots,
# Interstate shields and city names, natively 10 / 11.5 / 12) is lifted on a
# radar frame. The WWA polygons paint at 12.0 with their hatch at 12.02, so
# without a lift the names tie the hazard fill and lose it on insertion order --
# a warning box would swallow "Birmingham". +3 puts them at 13 / 14.5 / 15,
# clear of the whole hazard band and still far below the legends (50).
_REF_Z_LIFT = 3.0

# The hazard key's band under the map, as a fraction of the figure height, and
# the clear air between it and the map's bottom edge. Sized for the legend's
# title row plus ONE row of entries at 7 pt -- the key is laid out horizontally
# across the map's full width, so it never needs a second row no matter how many
# hazard types are up (matplotlib squeezes the columns instead).
WWA_BAND_FRAC = 0.075
WWA_BAND_GAP = 0.008
MAP_FRAC_W, MAP_FRAC_H, MAP_BOTTOM = 0.94, 0.78, 0.10


def wwa_map_layout(reserve_band):
    """Figure geometry for a frame with (or without) the hazard key's band:
    (map_rect, legend_box). `legend_box` is None when nothing is reserved.

    The band comes out of the map's HEIGHT FRACTION, not its inches: fig_h is
    computed from that fraction, so a smaller one makes the figure taller and
    leaves the map at the same 1:1 degree aspect and the same top edge. Every
    other margin -- header above, colorbar below -- stays exactly where it was,
    which is what keeps a --no-wwa frame byte-identical to how it always
    rendered."""
    band = WWA_BAND_FRAC if reserve_band else 0.0
    x0 = (1 - MAP_FRAC_W) / 2
    bottom = MAP_BOTTOM + band
    rect = [x0, bottom, MAP_FRAC_W, MAP_FRAC_H - band]
    box = ((x0, bottom - band, MAP_FRAC_W, band - WWA_BAND_GAP)
           if band else None)
    return rect, box

# NWS Watch/Warning/Advisory polygon overlay (shared module; keyless NWS API).
try:
    import wwa_overlay
    _HAVE_WWA = True
except Exception as _we:                                   # pragma: no cover
    log.warning("WWA overlay unavailable (%s); radar renders without warnings.", _we)
    _HAVE_WWA = False

# Which hazard tiers the radar overlay carries. Radar is a nowcast view, so it
# ships the actionable WATCH/WARNING tier -- which includes the Special/Marine
# Weather Statements, the sub-severe rung below a Severe Tstorm Warning. The
# ADVISORY tier (heat, fog, wind, air quality) is broad and numerous enough to
# bury the storm boxes and has its own chart (weather_maps.py wwaadv);
# --wwa-advisories adds it back here. None = all tiers.
WWA_TIERS = wwa_overlay.WATCH_WARN_TIERS if _HAVE_WWA else None

# Dark map bed the radar echoes glow over (masked cells show this, not white).
MAP_BG = '#0b1016'

# --- ETOPO terrain under the echoes (fb_topo, same DEM/cache as the map
#     engine). Placement differs from weather_maps on purpose: there the
#     hillshade rides ABOVE the contourf fill (1.75) so terrain texture shows
#     through the data; here it sits BELOW the echo mesh (1.5) so dBZ colors
#     stay exactly what the colorbar says — terrain is context, echoes are the
#     product. The bed is near-black, which would swallow the shadow half of
#     the signed-alpha shade, so land gets a faint tint lift first (also a
#     subtle land/sea split the flat bed never had) and the shade runs a bit
#     stronger than the suite's 0.65. Gated per-call on FB_NO_TOPO so --no-topo
#     set in main() propagates to the spawn-pool workers via the env. ---
LAND_TINT = '#141b23'


def _topo_off():
    return os.environ.get('FB_NO_TOPO', '') in ('1', 'true', 'yes')


def draw_radar_terrain(ax):
    """Faint land tint + ETOPO hillshade under the radar echoes. Shared by
    radar_mrms and radar_world (which imports this module as `rm`). Any
    failure logs and skips — never breaks a frame."""
    if _topo_off():
        return
    try:
        import cartopy.feature as cfeature
        ax.add_feature(cfeature.LAND.with_scale('50m'), facecolor=LAND_TINT,
                       edgecolor='none', zorder=0.5)
        import fb_topo
        # zorder 1.35: above the land tint (0.5) and radar_world's coverage
        # fog (1.2), below the echo mesh / winterized paint (1.5).
        fb_topo.draw_terrain_shading(ax, strength=0.8, zorder=1.35)
    except Exception as _te:                                 # noqa: BLE001
        log.warning("terrain shading skipped: %s", _te)


def warm_terrain_cache(extent):
    """Parent-side DEM prefetch before an animation pool spawns, so N workers
    hit the forever-cached .npz instead of racing NCEI for the same extent
    (concurrent writers could tear the cache file)."""
    if _topo_off():
        return
    try:
        import fb_topo
        fb_topo.get_dem(extent)
    except Exception:                                        # noqa: BLE001
        pass                     # workers will log their own skip

NCEP_BASE = "https://mrms.ncep.noaa.gov/data/2D"
DEFAULT_PRODUCT = "MergedReflectivityQCComposite"

# Human-readable header label per product.
PRODUCT_TITLE = {
    "MergedReflectivityQCComposite": "Base Reflectivity",
    "MultiSensor_QPE_01H_Pass2": "1-hr Precip (QPE)",
    "MultiSensor_QPE_24H_Pass2": "24-hr Precip (QPE)",
    "MultiSensor_QPE_72H_Pass2": "72-hr Precip (QPE)",
}

# --- The severe-weather products, beyond reflectivity and QPE. -------------
# name -> (header title, colortable family, domains it is published for).
#
# `name` is the NCEP directory name, which is also the product token in the
# filenames (MRMS_<name>_<level>_<YYYYMMDD>-<HHMMSS>.grib2.gz) and the
# directory name on the IEM mtarchive mirror. Checked against the live
# listing 2026-09-24 (through NOAA's noaa-mrms-pds bucket, which mirrors
# NCEP's 2D tree one directory per <name>_<level>). Two catches in it:
#   - the lightning probability is "...Next30minGrid", not "...Next30min",
#     and its level token is "scale_1" rather than a height like "00.50";
#   - "low-level" rotation is plain RotationTrack (the 0-2 km AGL layer),
#     "mid-level" is RotationTrackML (3-6 km AGL).
# Domains are the mosaics that actually publish the product ("" = CONUS).
# Lightning is CONUS-only (NLDN is a CONUS network), and Alaska carries no
# rotation tracks; picking one of those outside its domain fails up front
# with a clear message instead of a 404 from the listing.
_ALL_DOMAINS = ("", "ALASKA", "HAWAII", "CARIB", "GUAM")
_NO_ALASKA = ("", "HAWAII", "CARIB", "GUAM")
_CONUS_ONLY = ("",)
SEVERE_PRODUCTS = {
    "RotationTrack30min":     ("Low-Level Rotation Track 30-min", "rotation", _NO_ALASKA),
    "RotationTrack60min":     ("Low-Level Rotation Track 60-min", "rotation", _NO_ALASKA),
    "RotationTrack1440min":   ("Low-Level Rotation Track 24-hr", "rotation", _NO_ALASKA),
    "RotationTrackML30min":   ("Mid-Level Rotation Track 30-min", "rotation", _NO_ALASKA),
    "RotationTrackML60min":   ("Mid-Level Rotation Track 60-min", "rotation", _NO_ALASKA),
    "RotationTrackML1440min": ("Mid-Level Rotation Track 24-hr", "rotation", _NO_ALASKA),
    "MESH":                   ("MESH (Max Est. Hail Size)", "mesh", _ALL_DOMAINS),
    "MESH_Max_60min":         ("MESH 60-min Max", "mesh", _ALL_DOMAINS),
    "MESH_Max_1440min":       ("MESH 24-hr Max", "mesh", _ALL_DOMAINS),
    "EchoTop_18":             ("18 dBZ Echo Tops", "echotop", _ALL_DOMAINS),
    "EchoTop_30":             ("30 dBZ Echo Tops", "echotop", _ALL_DOMAINS),
    "EchoTop_50":             ("50 dBZ Echo Tops", "echotop", _ALL_DOMAINS),
    "EchoTop_60":             ("60 dBZ Echo Tops", "echotop", _ALL_DOMAINS),
    "Reflectivity_-10C":      ("Reflectivity at -10 °C", "dbz", _ALL_DOMAINS),
    "VIL_Density":            ("VIL Density", "vild", _ALL_DOMAINS),
    "LightningProbabilityNext30minGrid":
                              ("Lightning Probability Next 30-min", "ltgprob", _CONUS_ONLY),
    "NLDN_CG_001min_AvgDensity": ("CG Lightning Density 1-min (NLDN)", "nldn", _CONUS_ONLY),
    "NLDN_CG_005min_AvgDensity": ("CG Lightning Density 5-min (NLDN)", "nldn", _CONUS_ONLY),
    "NLDN_CG_015min_AvgDensity": ("CG Lightning Density 15-min (NLDN)", "nldn", _CONUS_ONLY),
    "NLDN_CG_030min_AvgDensity": ("CG Lightning Density 30-min (NLDN)", "nldn", _CONUS_ONLY),
}
PRODUCT_TITLE.update({k: v[0] for k, v in SEVERE_PRODUCTS.items()})


def product_family(product):
    """Which colortable a product paints with: 'dbz', 'qpe', or one of the
    severe families in SEVERE_PRODUCTS. Anything unlisted is treated the way
    it always was -- QPE if its name says so, reflectivity otherwise."""
    product = _resolve_product(product)
    if product in SEVERE_PRODUCTS:
        return SEVERE_PRODUCTS[product][1]
    return 'qpe' if _is_qpe(product) else 'dbz'


def product_domains(product):
    """The mosaics `product` is published for ("" = CONUS), or None when
    the product is not one this module keeps a record of (no check made)."""
    product = _resolve_product(product)
    got = SEVERE_PRODUCTS.get(product)
    return got[2] if got else None


def _winterizable(product):
    """Only a surface-precip picture can be recolored by precip type: the
    composite reflectivity and the QPE totals. A hail size, an echo top or a
    -10 °C reflectivity painted snow-blue would be a lie about the field."""
    return _resolve_product(product) not in SEVERE_PRODUCTS

# Region crops: (lon_min, lon_max, lat_min, lat_max, domain).
# `domain` selects the MRMS mosaic tile: "" = CONUS (.../2D/<product>/), otherwise
# an OCONUS domain (.../2D/<DOMAIN>/<product>/). All keyless, same file format;
# read_mrms_field pulls each grid's coords from the file, so the crop just works.
REGIONS = {
    # CONUS mosaic
    "conus": (-125.0, -66.5, 23.5, 50.0, ""),
    "chase": (-104.0, -90.0, 32.0, 44.0, ""),   # central plains / "chase alley"
    # SPC mesoanalysis sectors, matching weather_maps.py --sector keys/extents
    # (nw/sw/ne/se replaced the old ad-hoc boxes of the same names 2026-07).
    # All fit inside the MRMS CONUS grid (-130..-60, 20..55).
    "nw":      (-129.00, -100.75, 36.75, 52.00, ""),
    "sw":      (-126.75, -100.50, 27.75, 43.75, ""),
    "gb":      (-121.75,  -99.50, 33.75, 47.50, ""),
    "nplains": (-110.50,  -83.50, 38.00, 51.00, ""),
    "cplains": (-108.50,  -86.00, 31.75, 44.00, ""),
    "splains": (-110.00,  -85.00, 25.25, 39.50, ""),
    "mw":      (-102.50,  -79.50, 32.75, 46.00, ""),
    "gl":      ( -96.75,  -74.00, 38.25, 50.50, ""),
    "ne":      ( -89.75,  -64.00, 36.50, 51.75, ""),
    "ec":      ( -92.75,  -71.00, 30.00, 44.00, ""),
    "se":      ( -97.25,  -76.50, 24.25, 38.50, ""),
    # Northern half of Georgia + northern half of Alabama (I-20 north to the TN
    # border); same box as sat.py's 'north_ga_al' crop so the two line up.
    "north_ga_al": (-89.00, -81.50, 32.20, 35.60, ""),
    # OCONUS mosaics (separate MRMS domains, still no API key)
    "alaska": (-172.0, -129.0, 51.0, 72.0, "ALASKA"),
    # Alaska sub-sectors. The full-state box spans 43 deg of longitude, which
    # shrinks a real echo cluster to a few pixels -- these cut it into the five
    # areas the state's WSR-88Ds actually cover, so a storm near one of them
    # fills the frame the way an SPC sector does on CONUS:
    #   southcentral  Kenai/Anchorage (PAHG) + Middleton Is (PAIH)
    #   interior      Fairbanks / Pedro Dome (PAPD)
    #   southeast     the panhandle, Sitka / Biorka Is (PACG)
    #   southwest     Bethel (PABC) + King Salmon (PAKC)
    #   west          Nome / Seward Peninsula (PAEC)
    # All sit inside the parent ALASKA mosaic, so they share its domain.
    "ak_southcentral": (-155.0, -143.0, 58.5, 63.5, "ALASKA"),
    "ak_interior":     (-153.0, -141.0, 62.5, 68.0, "ALASKA"),
    "ak_southeast":    (-140.0, -129.5, 54.5, 60.5, "ALASKA"),
    "ak_southwest":    (-166.0, -153.0, 55.5, 62.5, "ALASKA"),
    "ak_west":         (-170.0, -158.0, 62.0, 67.5, "ALASKA"),
    "hawaii": (-161.0, -154.0, 18.4, 22.6, "HAWAII"),
    "pr":     (-68.0, -64.5, 17.3, 19.0, "CARIB"),    # Puerto Rico + USVI
    # Guam + the Marianas. The old 2.4 x 2.8 deg box was both mis-shaped (taller
    # than wide -- the only portrait product in the suite) and too tight: it cut
    # off most of the PGUA umbrella. PGUA sits at 13.45N 144.81E with ~230 km
    # range (~2.1 deg), so the useful area is ~142.7-146.9 / 11.4-15.6, and the
    # GUAM mosaic itself carries 140-150 / 9-18. This box covers the whole
    # umbrella plus the full island chain (Guam, Rota, Tinian, Saipan) and
    # lands at a normal 1.36 landscape aspect.
    "guam":   (141.6, 148.4, 10.9, 15.9, "GUAM"),
}


# Header names for regions whose key doesn't read well upper-cased. Anything
# missing falls back to region.upper() (CONUS, SE, GL... already read fine).
REGION_TITLES = {
    "north_ga_al": "North Georgia & North Alabama",
    "ak_southcentral": "Alaska - Southcentral",
    "ak_interior":     "Alaska - Interior",
    "ak_southeast":    "Alaska - Southeast",
    "ak_southwest":    "Alaska - Southwest",
    "ak_west":         "Alaska - West",
}


def _region_spec(region):
    """Return (extent4, domain) for a region name."""
    if region not in REGIONS:
        raise ValueError(f"Unknown region '{region}'. Choose: {', '.join(REGIONS)}")
    *extent, domain = REGIONS[region]
    return tuple(extent), domain

# --- Standard NWS/NEXRAD base-reflectivity colortable (5 dBZ bins, 5..75). The
#     ramp any wx person recognizes: cyan->blue->green->yellow->orange->red->
#     magenta->purple. Below 5 dBZ (incl. the -999/-99 sentinels) is masked. ---
_DBZ_BOUNDS = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75]
_DBZ_COLORS = [
    '#04e9e7', '#019ff4', '#0300f4',   #  5-20  cyan / blues
    '#02fd02', '#01c501', '#008e00',   # 20-35  greens
    '#fdf802', '#e5bc00', '#fd9500',   # 35-50  yellow / orange
    '#fd0000', '#d40000', '#bc0000',   # 50-65  reds
    '#f800fd', '#9854c6',              # 65-75  magenta / purple
]
# Past the top of the scale: black, not more purple (Evan, 2026-09-21: "make
# the pointy end of the dbz bar black, so anything thats over 75 is black").
# The colorbar's pointed end wears it, and so does every pixel it stands for.
_DBZ_OVER = '#000000'


def _make_dbz_cmap():
    cmap = ListedColormap(_DBZ_COLORS)
    cmap.set_under((0, 0, 0, 0))   # < 5 dBZ -> transparent
    cmap.set_over(_DBZ_OVER)       # >= 75 dBZ -> black
    cmap.set_bad((0, 0, 0, 0))     # NaN / sentinels -> transparent
    norm = BoundaryNorm(_DBZ_BOUNDS, cmap.N)
    return cmap, norm


# --- QPE (precipitation accumulation) colortable, in INCHES. Nonlinear bins
#     (fine near zero, coarse at flood totals), AHPS-style green->purple->white. ---
_QPE_BOUNDS = [0.01, 0.10, 0.25, 0.50, 0.75, 1.0, 1.5, 2.0,
               3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 15.0, 20.0]
_QPE_COLORS = [
    '#b3f0b3', '#66e066', '#33cc33', '#009900',   # greens
    '#ffff66', '#ffcc33', '#ff9900', '#ff6600',   # yellow -> orange
    '#ff0000', '#cc0000', '#990000',              # reds
    '#cc66ff', '#9933ff', '#6600cc',              # purples
    '#ffffff',                                     # white (extreme)
]


def _make_qpe_cmap():
    cmap = ListedColormap(_QPE_COLORS)
    cmap.set_under((0, 0, 0, 0))   # < 0.01 in / no-coverage -> transparent
    cmap.set_bad((0, 0, 0, 0))
    norm = BoundaryNorm(_QPE_BOUNDS, cmap.N)
    return cmap, norm


def _is_qpe(product):
    return 'QPE' in product.upper()


# --- Severe-product colortables. Each family is one table of bins shared by
#     the rendered frame (_product_style) and the live panel (_panel_palette),
#     so the PNG and the preview can never disagree. `scale` converts the
#     file's unit to the display unit; values under the first bound (after
#     scaling), the -1 "no echo" / -3 "no coverage" / -99900 sentinels and NaN
#     all come out transparent. Units per the NSSL MRMS GRIB2 table:
#       rotation  AzShear, 0.001 s^-1 (the files carry whole numbers 0..255)
#       mesh      mm        -> shown in inches, the size NWS hail reports use
#       echotop   km MSL    -> shown in kft, the aviation / NWS EET unit
#       vild      g m^-3
#       ltgprob   percent
#       nldn      CG flashes km^-2 min^-1, averaged over the window
_KM_TO_KFT = 3.28084
_MM_TO_IN = 0.0393701
_SEVERE_TABLES = {
    # Rotation: grey noise floor -> yellow/orange shear -> red/magenta
    # mesocyclone-strength -> white for the strongest couplets. 4 is the
    # floor: the tracks are littered with 3s of clutter-level shear.
    'rotation': dict(
        bounds=[4, 6, 8, 10, 12, 15, 18, 22, 26, 30],
        colors=['#6e6e6e', '#a6a6a6', '#ffff66', '#ffcc00', '#ff8800',
                '#ff3300', '#cc0000', '#ff33cc', '#9933ff'],
        over='#ffffff', scale=1.0, ticks=[4, 8, 12, 18, 26],
        label='Rotation (azimuthal shear, 10⁻³ s⁻¹)'),
    # MESH in inches, binned at the sizes storm reports use: pea, quarter
    # (1.00 = severe), golf ball (1.75), tennis ball (2.5), softball (4+).
    'mesh': dict(
        bounds=[0.25, 0.50, 0.75, 1.00, 1.25, 1.50, 1.75, 2.00, 2.50, 3.00, 4.00],
        colors=['#00c8ff', '#00e06a', '#9be000', '#ffff00', '#ffc800',
                '#ff8c00', '#ff3c00', '#d20000', '#ff00ff', '#9000ff'],
        over='#ffffff', scale=_MM_TO_IN,
        ticks=[0.25, 0.75, 1.00, 1.75, 2.50, 4.00],
        label='Max estimated hail size (in)'),
    # Echo tops in kft: the NWS enhanced-echo-top ramp, blue low tops through
    # green/yellow to red and magenta for the 50 kft+ overshooting cores.
    'echotop': dict(
        bounds=[5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70],
        colors=['#6e8cc8', '#1e3cff', '#00a0ff', '#00e0e0', '#00c800',
                '#78e600', '#ffff00', '#ffc800', '#ff8200', '#ff0000',
                '#c80000', '#ff00ff', '#a000ff'],
        over='#ffffff', scale=_KM_TO_KFT, ticks=[5, 15, 25, 35, 45, 55, 65],
        label='Echo top height (kft MSL)'),
    # VIL density: 3.5 g/m^3 is the classic large-hail flag, so red starts
    # there and everything under 2 stays in the cool colors.
    'vild': dict(
        bounds=[0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0],
        colors=['#6e6e9b', '#1e64ff', '#00b4ff', '#00c864', '#9be000',
                '#ffff00', '#ff9600', '#ff0000', '#c80000', '#ff00ff'],
        over='#ffffff', scale=1.0, ticks=[0.5, 1.5, 2.5, 3.5, 4.5, 6.0],
        label='VIL density (g m⁻³)'),
    # Lightning probability in 10% bins (the files step 5..95).
    'ltgprob': dict(
        bounds=[10, 20, 30, 40, 50, 60, 70, 80, 90, 100],
        colors=['#4a6fa5', '#2f9bd6', '#2fd6c4', '#63d63c', '#d6d63c',
                '#ffb000', '#ff6a00', '#ff1a1a', '#e600e6'],
        over='#e600e6', scale=1.0, ticks=[10, 30, 50, 70, 90],
        label='Probability of lightning, next 30 min (%)'),
    # NLDN CG density: roughly logarithmic, since a single flash smeared over
    # its neighborhood and a stationary cell's barrage differ by 30x.
    'nldn': dict(
        bounds=[0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0],
        colors=['#5f5f9b', '#3c78ff', '#00c8ff', '#00e678', '#c8f000',
                '#ffff00', '#ffa000', '#ff3c00', '#ff00c8'],
        over='#ffffff', scale=1.0, ticks=[0.1, 0.5, 1.0, 2.0, 4.0],
        label='CG lightning density (flashes km⁻² min⁻¹)'),
}


def _family_table(family):
    """(bounds, colors, over_or_None, scale) for a colortable family -- the
    one definition both painters read."""
    if family == 'qpe':
        return _QPE_BOUNDS, _QPE_COLORS, None, _MM_TO_IN
    if family in _SEVERE_TABLES:
        t = _SEVERE_TABLES[family]
        return t['bounds'], t['colors'], t['over'], t['scale']
    return _DBZ_BOUNDS, _DBZ_COLORS, _DBZ_OVER, 1.0


def _product_style(product):
    """Per-product display spec: unit transform, colormap, colorbar. MRMS QPE is
    stored in mm (kg/m^2) -> convert to inches for a US product; reflectivity is
    already in dBZ. The severe products read their spec off _SEVERE_TABLES."""
    family = product_family(product)
    if family in _SEVERE_TABLES:
        t = _SEVERE_TABLES[family]
        cmap = ListedColormap(t['colors'])
        cmap.set_under((0, 0, 0, 0))
        cmap.set_over(t['over'])
        cmap.set_bad((0, 0, 0, 0))
        scale = float(t['scale'])
        return dict(
            transform=(lambda a: a) if scale == 1.0 else (lambda a: a * scale),
            cmap=cmap, norm=BoundaryNorm(t['bounds'], cmap.N),
            bounds=t['bounds'], ticks=t['ticks'], cbar_label=t['label'],
            mask_below=float(t['bounds'][0]), extend='max',
        )
    if family == 'qpe':
        cmap, norm = _make_qpe_cmap()
        return dict(
            transform=lambda a: a * _MM_TO_IN,        # mm -> inches
            cmap=cmap, norm=norm, bounds=_QPE_BOUNDS,
            ticks=[0.1, 0.5, 1.0, 2.0, 4.0, 6.0, 10.0, 20.0],
            cbar_label='Precip accumulation (in)', mask_below=0.01, extend='max',
        )
    cmap, norm = _make_dbz_cmap()
    label = ('Reflectivity at -10 °C (dBZ)'
             if _resolve_product(product) == 'Reflectivity_-10C'
             else 'Base Reflectivity (dBZ)')
    return dict(
        transform=lambda a: a, cmap=cmap, norm=norm, bounds=_DBZ_BOUNDS,
        ticks=_DBZ_BOUNDS[::2], cbar_label=label,
        mask_below=5.0, extend='max',
    )


# ==========================================================================
# Winterization -- recolor the field by HRRR categorical precip type so a winter
# storm reads blue/purple/pink instead of green. Mirrors the state maps
# (state_maps/*_wx*.py::add_winterized_mrms_radar): reflectivity splits into
# rain/snow/ice/frz-rain, each painted with its own ramp. QPE is TINTED the same
# way over a coarse accumulation scale -- instantaneous ptype across an
# accumulation window is a first-order "what fell as what" cue, not true snowfall
# (a proper snow:liquid accumulation product is a later addition).
# ==========================================================================
# Winter ramps kept in sync with the state maps (low-dBZ end saturated, not white).
_WINTER_FZRA = ['#FF69B4', '#FF1493', '#C71585', '#A80038', '#8B0000']
_WINTER_ICE  = ['#C77BD6', '#BA55D3', '#9400D3', '#6A0DAD', '#4B0082']
_WINTER_SNOW = ['#8ECBFF', '#4DA6FF', '#1E90FF', '#1560E0', '#0000CD', '#00008B']
# Legend key (label, representative mid-ramp color) per wintry type.
_PTYPE_KEY = {'snow': ('Snow', '#1E90FF'), 'ice': ('Sleet', '#9400D3'),
              'fzra': ('Frz Rain', '#FF1493')}


def _winter_cmaps():
    return (LinearSegmentedColormap.from_list("snow_map", _WINTER_SNOW),
            LinearSegmentedColormap.from_list("ice", _WINTER_ICE),
            LinearSegmentedColormap.from_list("fzra", _WINTER_FZRA))


def _want_winter(winterize):
    """True unless winterization is explicitly disabled ('off' / False / None).
    Default 'auto' and forced 'on' both return True (auto simply falls back to a
    flat render when no wintry pixels are present in view)."""
    return winterize not in (None, False, 'off')


def fetch_hrrr_ptype(extent, timeout=20):
    """HRRR categorical precip-type masks over `extent` (lon_min, lon_max, lat_min,
    lat_max) from UCAR THREDDS (keyless). Returns (lats, lons, snow, ice, fzra) on
    the HRRR grid, or (None,)*5 on any failure OR if THREDDS doesn't answer within
    `timeout` seconds. CONUS only.

    siphon exposes no per-request timeout, so a slow/hung THREDDS would otherwise
    stall every render. The fetch runs in a DAEMON thread and we give up (flat
    radar) once `timeout` elapses -- the orphaned thread can't block the render or
    process exit, and its socket dies on its own. Never raises."""
    result = {'val': (None,) * 5}

    def _do():
        try:
            from siphon.catalog import TDSCatalog
        except Exception as e:
            log.warning("siphon unavailable (%s); radar not winterized.", e)
            return
        try:
            buf = 0.5
            cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/grib/'
                             'NCEP/HRRR/CONUS_2p5km/latest.xml')
            ncss = cat.datasets[0].subset()
            q = ncss.query()
            q.lonlat_box(west=extent[0] - buf, east=extent[1] + buf,
                         south=extent[2] - buf, north=extent[3] + buf)
            q.accept('netcdf4'); q.add_lonlat(True)
            want = ["Categorical_snow_surface", "Categorical_ice_pellets_surface",
                    "Categorical_freezing_rain_surface"]
            use = [v for v in want if v in set(ncss.variables)]
            if not use:
                log.warning("HRRR p-type variables not on server; radar not winterized.")
                return
            q.variables(*use)
            d = ncss.get_data(q)
            # By NAME first, never a bare substring scan: 'lat' is a
            # substring of "Re-LAT-ive_humidity" and 'lon' of any longwave
            # field, and NCSS returns the data variables BEFORE the
            # coordinates it appends (see weather_maps._latlon_arrays, which
            # this deliberately mirrors rather than imports -- weather_maps
            # imports THIS module).
            def coord(exact, token):
                for n in exact:
                    if n in d.variables:
                        return n
                return next(v for v in d.variables
                            if token in v.lower() and v not in set(use))
            lats = d.variables[coord(('lat', 'latitude'), 'lat')][:]
            lons = d.variables[coord(('lon', 'longitude'), 'lon')][:]

            def grid(name):
                return (d.variables[name][:].squeeze() if name in d.variables
                        else np.zeros_like(lats))
            log.info("HRRR p-type fetched for winterization.")
            result['val'] = (lats, lons, grid("Categorical_snow_surface"),
                             grid("Categorical_ice_pellets_surface"),
                             grid("Categorical_freezing_rain_surface"))
        except Exception as e:
            log.warning("HRRR p-type fetch failed (%s); radar not winterized.", e)

    t = threading.Thread(target=_do, name="hrrr-ptype", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        log.warning("HRRR p-type fetch exceeded %ss; radar not winterized.", timeout)
        return (None,) * 5
    return result['val']


def _paint_winterized(ax, sub_lon, sub_lat, sub, product, style, ptype,
                      zorder=1.5, alpha=0.92):
    """Paint `sub` (already unit-transformed + masked) split by HRRR precip type:
    rain keeps the product ramp, snow/ice/frz-rain get the cold palettes. Returns
    the list of layers actually painted (incl. 'rain'); [] means nothing to draw
    (no ptype, no echoes, or interp failure) so the caller paints a flat mesh."""
    if not ptype or ptype[0] is None:
        return []
    data2d = np.ma.getdata(sub).astype('float32')
    valid = (~np.ma.getmaskarray(sub)) & np.isfinite(data2d)
    if not np.any(valid):
        return []
    RLON, RLAT = np.meshgrid(sub_lon, sub_lat)
    try:
        from scipy.interpolate import NearestNDInterpolator
        _, hlon, cat_snow, cat_ice, cat_fzra = ptype
        HLAT = np.asarray(ptype[0], dtype='float32')
        HLON = np.asarray(hlon, dtype='float32')
        HLON = np.where(HLON > 180, HLON - 360, HLON)
        if HLAT.ndim == 1 and np.asarray(cat_snow).ndim == 2:
            HLON, HLAT = np.meshgrid(HLON, HLAT)
        pts = np.column_stack([HLON.ravel(), HLAT.ravel()])

        def _interp(cat):
            v = np.nan_to_num(np.asarray(cat, dtype='float32').ravel(), nan=0.0)
            return NearestNDInterpolator(pts, v)(RLON, RLAT)
        is_snow = _interp(cat_snow) >= 0.5
        is_ice  = _interp(cat_ice)  >= 0.5
        is_fzra = _interp(cat_fzra) >= 0.5
    except Exception as e:
        log.warning("P-type interpolation failed (%s); flat radar.", e)
        return []

    snow_cm, ice_cm, fzra_cm = _winter_cmaps()
    if _is_qpe(product):
        wn = Normalize(0.01, 3.0)                 # coarse accumulation tint (inches)
        wint = {'snow': (snow_cm, wn), 'ice': (ice_cm, wn), 'fzra': (fzra_cm, wn)}
    else:
        wint = {'snow': (snow_cm, Normalize(5, 50)),
                'ice':  (ice_cm,  Normalize(10, 60)),
                'fzra': (fzra_cm, Normalize(10, 60))}

    # Priority on rare overlaps: freezing rain > ice pellets > snow > rain.
    fz = valid & is_fzra
    ic = valid & is_ice  & ~fz
    sn = valid & is_snow & ~fz & ~ic
    rn = valid & ~fz & ~ic & ~sn
    layers = [('rain', rn, (style['cmap'], style['norm'])),
              ('snow', sn, wint['snow']), ('ice', ic, wint['ice']),
              ('fzra', fz, wint['fzra'])]
    painted = []
    for name, mask, (cm, nm) in layers:
        if not np.any(mask):
            continue
        arr = np.ma.masked_where(~mask, data2d)
        ax.pcolormesh(RLON, RLAT, arr, cmap=cm, norm=nm, transform=ccrs.PlateCarree(),
                      shading='nearest', zorder=zorder, alpha=alpha)
        painted.append(name)
    return painted


def add_reflectivity_colorbar(fig, cax, product=DEFAULT_PRODUCT, accent='#00BFFF',
                              text_outline=None, label_color='white', fontsize=11):
    """Draw the MRMS reflectivity/QPE colorbar onto `cax` using the product's own
    cmap/norm/bounds -- so a satellite (or any host) figure that overlays radar via
    overlay_reflectivity() can show the SAME dBZ scale radar_mrms' standalone maps
    carry. Returns the Colorbar. Kept here so the scale is defined in exactly one
    place (_product_style) and never drifts between the overlay and its legend."""
    from matplotlib.cm import ScalarMappable
    style = _product_style(_resolve_product(product))
    sm = ScalarMappable(cmap=style['cmap'], norm=style['norm']); sm.set_array([])
    cb = fig.colorbar(sm, cax=cax, orientation='horizontal',
                      boundaries=style['bounds'], ticks=style['ticks'],
                      extend=style['extend'])
    cb.set_label(style['cbar_label'], color=label_color, fontsize=fontsize,
                 weight='bold', path_effects=text_outline)
    cb.ax.tick_params(labelcolor=label_color, labelsize=max(8, fontsize - 2))
    cb.outline.set_edgecolor(accent); cb.outline.set_linewidth(1.6)
    if text_outline:
        for t in cb.ax.get_xticklabels():
            t.set_path_effects(text_outline); t.set_fontweight('bold')
    return cb


# Friendly aliases so the CLI/GUI can pass short names instead of full MRMS strings.
PRODUCT_ALIASES = {
    'reflectivity': 'MergedReflectivityQCComposite',
    'refl': 'MergedReflectivityQCComposite',
    'qpe1h': 'MultiSensor_QPE_01H_Pass2',
    'qpe24h': 'MultiSensor_QPE_24H_Pass2',
    'qpe72h': 'MultiSensor_QPE_72H_Pass2',
    'rot30': 'RotationTrack30min',
    'rot60': 'RotationTrack60min',
    'rot24h': 'RotationTrack1440min',
    'rotml30': 'RotationTrackML30min',
    'rotml60': 'RotationTrackML60min',
    'rotml24h': 'RotationTrackML1440min',
    'mesh': 'MESH',
    'mesh60': 'MESH_Max_60min',
    'mesh24h': 'MESH_Max_1440min',
    'et18': 'EchoTop_18',
    'et30': 'EchoTop_30',
    'et50': 'EchoTop_50',
    'et60': 'EchoTop_60',
    'refl-10c': 'Reflectivity_-10C',
    'vild': 'VIL_Density',
    'ltgprob30': 'LightningProbabilityNext30minGrid',
    # The name the backlog (and a reader) would guess; the directory is
    # "...Grid" (see SEVERE_PRODUCTS).
    'lightningprobabilitynext30min': 'LightningProbabilityNext30minGrid',
    'nldn1': 'NLDN_CG_001min_AvgDensity',
    'nldn5': 'NLDN_CG_005min_AvgDensity',
    'nldn15': 'NLDN_CG_015min_AvgDensity',
    'nldn30': 'NLDN_CG_030min_AvgDensity',
}


def _resolve_product(p):
    return PRODUCT_ALIASES.get(p.lower(), p)


# Filename pattern for one product's files in a listing. The level token is
# a height ("00.50", "00.00") for everything but the lightning probability,
# which is "scale_1" -- a numeric-only pattern would find no files at all.
def _file_re(product):
    return (rf'MRMS_{re.escape(product)}_(?:[\d.]+|[A-Za-z]+_\d+)'
            rf'_\d{{8}}-\d{{6}}\.grib2\.gz')


# --------------------------------------------------------------------------
# Fetch
# --------------------------------------------------------------------------
def check_product_domain(product, domain=""):
    """Raise ValueError when `product` is not published for `domain` -- the
    lightning products off CONUS, rotation tracks over Alaska. Unlisted
    products pass (nothing is known about them to refuse on)."""
    doms = product_domains(product)
    if doms is not None and (domain or "") not in doms:
        title = PRODUCT_TITLE.get(_resolve_product(product), product)
        where = ", ".join(d or "CONUS" for d in doms)
        raise ValueError(f"MRMS {title} is not published for "
                         f"{domain or 'CONUS'} (only: {where}).")


def _product_base(product, domain=""):
    """URL of the directory holding `product` files for a domain ("" = CONUS)."""
    check_product_domain(product, domain)
    return f"{NCEP_BASE}/{domain + '/' if domain else ''}{product}/"


def latest_mrms_url(product=DEFAULT_PRODUCT, domain=""):
    """Scrape the NCEP directory listing for the newest .grib2.gz of `product`.
    Returns (url, filename)."""
    base = _product_base(product, domain)
    r = requests.get(base, timeout=25)
    r.raise_for_status()
    names = re.findall(_file_re(product), r.text)
    if not names:
        raise RuntimeError(f"No MRMS files found at {base}")
    # Filenames sort chronologically (YYYYMMDD-HHMMSS), so the last is newest.
    newest = sorted(set(names))[-1]
    return base + newest, newest


def recent_mrms_files(product, n, domain=""):
    """Return the `n` most recent MRMS files as (url, filename), oldest -> newest.

    Unlike sat's per-offset S3 relisting, MRMS publishes every timestamp in one
    directory, so a single listing gives the whole loop already in time order."""
    base = _product_base(product, domain)
    r = requests.get(base, timeout=25)
    r.raise_for_status()
    names = re.findall(_file_re(product), r.text)
    if not names:
        raise RuntimeError(f"No MRMS files found at {base}")
    names = sorted(set(names))[-n:]          # newest n, chronological
    return [(base + nm, nm) for nm in names]


def mrms_files_near(product, times, domain="", limit=None):
    """The listed scans closest to each of `times`, as (url, filename),
    oldest -> newest and deduplicated.

    `times` are aware UTC datetimes -- typically a satellite loop's frame
    times. This is the other way of asking for a loop's worth of echoes, and
    for anything deeper than the last half hour it is the right one: the
    mosaics publish every two minutes, so `recent_mrms_files(n)` reaches back
    2n minutes and no further. A 48-frame ABI loop spans four HOURS, and
    decorating it with the dozen newest sweeps hands every frame but the last
    few an echo field from long after the cloud tops under it -- which reads,
    frame to frame, as radar that is not moving.

    `limit` caps how many distinct scans come back (each one is a download and
    a ~98 MB decode, see panel_frames). The requested times are thinned EVENLY
    across their own span rather than trimmed from the old end, so a capped
    loop still carries echoes from end to end, just at a coarser step.
    """
    want = sorted(t for t in (times or ()) if t is not None)
    if not want:
        return []
    if limit and len(want) > int(limit):
        n = max(1, int(limit))
        step = (len(want) - 1) / float(max(1, n - 1)) if n > 1 else 0.0
        want = [want[int(round(i * step))] for i in range(n)] if n > 1 else [want[-1]]
    base = _product_base(product, domain)
    r = requests.get(base, timeout=25)
    r.raise_for_status()
    names = sorted(set(re.findall(_file_re(product), r.text)))
    if not names:
        raise RuntimeError(f"No MRMS files found at {base}")
    stamped = [(nm, _parse_valid_time(nm)) for nm in names]
    stamped = [(nm, ts) for nm, ts in stamped if ts is not None]
    if not stamped:
        return [(base + nm, nm) for nm in names[-(limit or len(names)):]]
    picked = []
    for when in want:
        nm = min(stamped, key=lambda p: abs((p[1] - when).total_seconds()))[0]
        if nm not in picked:
            picked.append(nm)
    picked.sort()
    return [(base + nm, nm) for nm in picked]


def nearest_mrms_url(product, when, domain=""):
    """Return (url, filename) of the MRMS file whose valid time is closest to
    `when` (tz-aware UTC). Used to time-match a radar overlay to each satellite
    animation frame's scan time. Falls back to newest if times can't be parsed."""
    base = _product_base(product, domain)
    r = requests.get(base, timeout=25)
    r.raise_for_status()
    names = sorted(set(re.findall(_file_re(product), r.text)))
    if not names:
        raise RuntimeError(f"No MRMS files found at {base}")
    best = min(names, key=lambda nm: abs(
        (_parse_valid_time(nm) - when).total_seconds()))
    return base + best, best


def overlay_reflectivity(ax, extent, when=None, alpha=0.9, zorder=2.0,
                         product=DEFAULT_PRODUCT, domain="", min_dbz=None,
                         intensity_alpha=True):
    """Composite MRMS base reflectivity onto an EXISTING cartopy GeoAxes (e.g. a
    satellite frame). `extent` = (lon_min, lon_max, lat_min, lat_max) in -180..180
    (typically ax.get_extent(crs=PlateCarree)). cartopy reprojects the PlateCarree
    radar mesh onto ax's own projection, and the axes boundary clips it.

    Draws at `zorder` (default 2.0: above the satellite raster, below the cyan
    coastlines at 2.4/2.5). Time-matches to `when` if given, else uses the latest
    scan. NEVER raises -- returns the radar valid time on success, None otherwise,
    so a radar hiccup can't break the satellite render.

    Look (College of DuPage style): `alpha` is the PEAK opacity of the strongest
    cores. With `intensity_alpha` (default), opacity ramps with dBZ -- light echoes
    stay semi-transparent and heavy cores go nearly opaque -- so precip pops over a
    busy IR cloud-top colormap instead of washing it into a flat haze. Set
    `intensity_alpha=False` for a flat `alpha` everywhere. `min_dbz` overrides the
    echo floor (default: the product's own mask_below, 5 dBZ for reflectivity).

    `product` can be any product this module lists -- a MESH swath, a rotation
    track, NLDN density -- and paints in its own colortable over its own floor
    (`min_dbz` is then in that product's display unit). The dBZ opacity ramp
    applies to reflectivity only. This is the hook a NEXRAD site frame would
    use to lay an MRMS field over its PPI: the axes' own projection is
    honored, azimuthal-equidistant included."""
    try:
        product = _resolve_product(product)
        if when is not None:
            url, fname = nearest_mrms_url(product, when, domain)
        else:
            url, fname = latest_mrms_url(product, domain)
        valid = _parse_valid_time(fname)
        grib_path = download_and_unzip(url)
        lon180, lat, data, _var = read_mrms_field(grib_path)
        # Crop to the view (+1 deg pad) before meshing the 3500x7000 grid.
        pad = 1.0
        sub_lon, sub_lat, sub = crop_region(
            lon180, lat, data,
            (extent[0] - pad, extent[1] + pad, extent[2] - pad, extent[3] + pad))
        style = _product_style(product)
        floor = style['mask_below'] if min_dbz is None else float(min_dbz)
        sub = style['transform'](sub)
        valid_cell = np.isfinite(sub) & (sub >= floor)
        sub_ma = np.ma.masked_where(~valid_cell, sub)
        mesh = ax.pcolormesh(sub_lon, sub_lat, sub_ma, cmap=style['cmap'],
                             norm=style['norm'], transform=ccrs.PlateCarree(),
                             shading='nearest', alpha=alpha, zorder=zorder)
        # Per-cell opacity ramp (reflectivity only; QPE stays flat). Maps floor->
        # ALPHA_LO*alpha and >=RAMP_TOP dBZ -> alpha, so a 45+ dBZ core is solid and
        # a 10 dBZ return is a faint tint. Falls back to flat alpha on older
        # matplotlib that rejects an array in QuadMesh.set_alpha.
        if intensity_alpha and product_family(product) == 'dbz':
            ALPHA_LO, RAMP_TOP = 0.35, 45.0
            frac = np.clip((np.asarray(sub, dtype='float32') - floor)
                           / max(RAMP_TOP - floor, 1e-6), 0.0, 1.0)
            a = (ALPHA_LO + (1.0 - ALPHA_LO) * frac) * alpha
            a = np.where(valid_cell, a, 0.0).astype('float32')
            try:
                mesh.set_alpha(a)
            except (TypeError, ValueError):
                mesh.set_alpha(alpha)   # array alpha unsupported -> flat
        return valid
    except Exception as e:
        log.warning("Radar overlay skipped: %s", e)
        return None


def _parse_valid_time(filename):
    """Extract the UTC valid time from ...-YYYYMMDD-HHMMSS.grib2.gz -> datetime."""
    m = re.search(r'_(\d{8})-(\d{6})\.grib2', filename)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(
        tzinfo=timezone.utc)


MRMS_CACHE_TTL_S = 6 * 3600   # match sat.py's fb_seviri_* slot-cache lifetime

def download_and_unzip(url, workdir=None):
    """Download one MRMS .grib2.gz into the slot cache and return its path.

    The file stays GZIPPED on disk, as published -- the function's name is
    history. read_mrms_field gunzips it in memory at decode time, a few
    milliseconds a scan, and the .gz is the smaller file for every MRMS
    product (the GRIB inside is already PNG-packed; gzip still trims 5-35%).
    Every caller only ever hands this path back to read_mrms_field (directly
    or through panel_frame_grid / render_from_grib), which reads a .grib2.gz
    or a plain .grib2 alike. Unzipped entries an older build cached are
    never returned again and age out with the sweep below.

    Slot-cached in the system temp dir (fb_mrms_<urlhash>_<name>) -- the same
    idea as sat.py's fb_seviri_* cache: MRMS filenames are immutable
    (product+level+timestamp), so re-renders, animation reruns, and satellite
    loops whose frames time-match an already-fetched scan skip the network
    entirely. The URL hash keeps same-named CONUS vs OCONUS-domain (and
    iastate-archive) files apart. Entries older than 6 h are swept on each
    call. `workdir` is accepted for back-compat but not used. Writes are staged
    to a pid-suffixed temp name, checked to be a whole gzip stream (a cut-off
    download would otherwise sit in the cache failing every read for six
    hours), and os.replace()'d, so parallel workers (anim ThreadPool, sat.py's
    per-frame processes) can race on one scan and readers still only ever see
    a complete file."""
    cache_dir = tempfile.gettempdir()
    try:                                    # hygiene sweep (mirrors fetch_seviri's)
        now = time.time()
        for fn in os.listdir(cache_dir):
            if fn.startswith("fb_mrms_"):
                p = os.path.join(cache_dir, fn)
                if now - os.path.getmtime(p) > MRMS_CACHE_TTL_S:
                    os.remove(p)
    except OSError:
        pass

    base = os.path.basename(url)
    key = hashlib.sha1(url.encode()).hexdigest()[:8]
    gz_path = os.path.join(cache_dir, f"fb_mrms_{key}_{base}")
    try:
        if os.path.getsize(gz_path) > 0:
            log.info("MRMS cache hit: %s", base)
            return gz_path
    except OSError:
        pass

    part = f"{gz_path}.part{os.getpid()}"
    try:
        with requests.get(url, timeout=60, stream=True) as r:
            r.raise_for_status()
            with open(part, 'wb') as f:
                shutil.copyfileobj(r.raw, f)
        if base.endswith('.gz'):
            with gzip.open(part, 'rb') as fin:      # whole stream, or raise
                while fin.read(1 << 20):
                    pass
        os.replace(part, gz_path)
    finally:
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass
    return gz_path


# --------------------------------------------------------------------------
# Decode
# --------------------------------------------------------------------------
@contextlib.contextmanager
def _silence_stderr():
    """Redirect the C-level stderr (fd 2) to /dev/null for the duration of the
    block. eccodes prints a benign 'Key dataTime ... Truncating time: non-zero
    seconds' ERROR on every MRMS read (MRMS timestamps carry seconds); this keeps
    it out of the GUI job log without hiding Python-level exceptions."""
    try:
        fd = sys.stderr.fileno()
    except Exception:
        yield
        return
    saved = os.dup(fd)
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, fd)
        yield
    finally:
        os.dup2(saved, fd)
        os.close(devnull)
        os.close(saved)


def _grib_bytes(grib_path):
    """(message bytes, was_gzipped) for a cached scan -- gunzipped in memory
    when the file is the .grib2.gz as published (see download_and_unzip)."""
    with open(grib_path, 'rb') as f:
        raw = f.read()
    if raw[:2] == b'\x1f\x8b':                 # gzip magic, whatever the name
        return gzip.decompress(raw), True
    return raw, False


def read_mrms_field(grib_path):
    """Open the single-field MRMS GRIB2 and return (lon180, lat, data, varname).

    `grib_path` is the .grib2.gz download_and_unzip caches, or a plain .grib2;
    a gzipped file is gunzipped in memory, never onto the disk.

    lon180 is 1-D longitude normalized to -180..180 (MRMS stores 0..360 -> the
    same 'lon 0-360' trap that zonal-ized the GFS surface maps). lat is 1-D
    (descending, north first). data is 2-D (lat, lon), float32.

    Two roads to the same numbers. eccodes first, xarray/cfgrib as the fallback:
    on the CONUS composite (7000x3500) cfgrib takes 5.8 s and eccodes 0.24 s,
    and essentially all of the difference is index-building and coordinate
    machinery we throw away one line later. The values come back BYTE-IDENTICAL
    (np.array_equal) and the coordinates agree to 1e-6 deg -- a tenth of a
    metre -- because both are reading the same regular_ll header. That 24x is
    what makes a live MRMS loop possible in the GUI panel at all (see
    panel_frames), and every caller of this function got it for free.
    """
    msg, gzipped = _grib_bytes(grib_path)
    got = _read_mrms_eccodes(msg)
    if got is not None:
        return got
    # cfgrib needs a real file: a gzipped scan is spilled to a temp .grib2
    # for the length of the read only.
    tmp = None
    path = grib_path
    if gzipped:
        fd, tmp = tempfile.mkstemp(prefix="fb_mrms_read_", suffix=".grib2")
        with os.fdopen(fd, 'wb') as f:
            f.write(msg)
        path = tmp
    try:
        with _silence_stderr():
            ds = xr.open_dataset(
                path, engine='cfgrib',
                backend_kwargs={'indexpath': ''},   # don't litter .idx next to a temp file
            )
        # MRMS composite is one field; cfgrib often names it 'unknown'. Take
        # the first (only) data variable rather than hard-coding the name.
        varname = list(ds.data_vars)[0]
        da = ds[varname]
        lat = ds['latitude'].values
        lon = ds['longitude'].values
        data = np.asarray(da.values, dtype='float32')
        ds.close()
    finally:
        if tmp:
            with contextlib.suppress(OSError):
                os.remove(tmp)
    lon180 = np.where(lon > 180.0, lon - 360.0, lon)
    return lon180, lat, data, varname


def _grib2_section(msg, number):
    """The payload of GRIB2 section `number` (bytes after its 5-byte header),
    or None. Walks the section lengths from the end of section 0."""
    i = 16
    n = len(msg)
    while i + 5 <= n:
        if msg[i:i + 4] == b'7777':
            return None
        length = int.from_bytes(msg[i:i + 4], 'big')
        if length < 5:
            return None
        if msg[i + 4] == number:
            return msg[i + 5:i + length]
        i += length
    return None


def _png_values(msg, nvals, ref, bin_scale, dec_scale, bits):
    """Decode a PNG-packed (template 5.41) GRIB2 field straight to float32.

    Every MRMS 2D product is packed this way, and eccodes cannot unpack it as
    float (only as double): a 0.005-degree rotation track is 98 million cells,
    which as float64 is ~780 MB of transient array to make a 390 MB float32
    one. Here the PNG comes out as its own 8/16-bit integers and each code maps
    through a lookup table built in double precision -- exactly the
    (R + X * 2^E) * 10^-D eccodes computes, cast once -- so the result is
    bit-identical to eccodes' and the largest allocation is the float32 field
    itself. 24/32-bit codes (lightning probability) are converted in row
    chunks instead of through a table. None on anything unexpected.
    """
    png = _grib2_section(msg, 7)
    if not png or png[:8] != b'\x89PNG\r\n\x1a\n':
        return None
    import io
    import warnings
    from PIL import Image
    with warnings.catch_warnings():
        # A 14000x7000 field trips Pillow's decompression-bomb WARNING
        # (not its error, which is at twice that); it is not a bomb.
        warnings.simplefilter('ignore', Image.DecompressionBombWarning)
        img = Image.open(io.BytesIO(png))
        img.load()
    if img.width * img.height != nvals:
        return None
    if img.mode in ('L', 'I;16', 'I;16B', 'I;16L', 'I'):
        codes = np.asarray(img)
    elif img.mode in ('RGB', 'RGBA') and bits in (24, 32):
        px = np.asarray(img)
        codes = None
    else:
        return None
    del img
    two_e = 2.0 ** int(bin_scale)
    ten_d = 10.0 ** (-int(dec_scale))
    if codes is not None:
        if codes.dtype.kind not in 'ui' or codes.size == 0:
            return None
        top = int(codes.max())
        if top >= (1 << 17) or codes.min() < 0:
            return None
        lut = ((ref + np.arange(top + 1, dtype='float64') * two_e)
               * ten_d).astype('float32')
        return lut[codes].reshape(-1)
    out = np.empty(px.shape[0] * px.shape[1], dtype='float32')
    rows = max(1, (1 << 22) // max(1, px.shape[1]))
    k = 0
    for r0 in range(0, px.shape[0], rows):
        blk = px[r0:r0 + rows].astype('uint32')
        x = (blk[..., 0] << 16) | (blk[..., 1] << 8) | blk[..., 2]
        if bits == 32:
            x = (x << 8) | blk[..., 3]
        v = ((ref + x.astype('float64') * two_e) * ten_d).astype('float32')
        out[k:k + v.size] = v.reshape(-1)
        k += v.size
    return out


def _read_mrms_eccodes(grib):
    """read_mrms_field's fast path, or None to fall back to cfgrib.

    `grib` is the message bytes (read_mrms_field has already gunzipped them)
    or, for older callers, a path to a plain .grib2.

    Deliberately narrow: it handles the plain regular lat/lon grid every MRMS
    2D mosaic is published on, and bails on anything else rather than growing a
    second half-implementation of cfgrib. Coordinates are rebuilt from the
    header (linspace between the first and last grid point, so the endpoints
    are exact rather than accumulated) instead of asked for as
    distinctLatitudes/-Longitudes -- eccodes materializes the full per-cell
    arrays to answer those, which costs more than decoding the field. The
    values come off _png_values (float32 all the way) when the field is
    PNG-packed with no bitmap, which is every MRMS product; eccodes' own
    double-precision unpack is the fallback.
    """
    try:
        import eccodes as ec           # cfgrib's own dependency; already present
    except Exception:
        return None
    try:
        if isinstance(grib, (bytes, bytearray)):
            msg = bytes(grib)
        else:
            with open(grib, 'rb') as f:
                msg = f.read()
        if msg[:4] != b'GRIB':
            return None
        gid = ec.codes_new_from_message(msg)
        if gid is None:
            return None
        try:
            if ec.codes_get(gid, 'gridType') != 'regular_ll':
                return None
            ni = int(ec.codes_get(gid, 'Ni'))
            nj = int(ec.codes_get(gid, 'Nj'))
            la1 = float(ec.codes_get(gid, 'latitudeOfFirstGridPointInDegrees'))
            la2 = float(ec.codes_get(gid, 'latitudeOfLastGridPointInDegrees'))
            lo1 = float(ec.codes_get(gid, 'longitudeOfFirstGridPointInDegrees'))
            lo2 = float(ec.codes_get(gid, 'longitudeOfLastGridPointInDegrees'))
            j_pos = int(ec.codes_get(gid, 'jScansPositively'))
            i_neg = int(ec.codes_get(gid, 'iScansNegatively'))
            try:
                varname = ec.codes_get(gid, 'shortName')
            except Exception:
                varname = 'unknown'
            # A bitmap means eccodes hands back missingValue where cfgrib
            # hands back NaN. Nobody downstream distinguishes 'missing'
            # from 'below threshold', but they DO all treat non-finite as
            # no-data, so match cfgrib rather than leak a 9999 into a
            # colortable lookup.
            has_bitmap = bool(ec.codes_get(gid, 'bitmapPresent'))
            miss = float(ec.codes_get(gid, 'missingValue')) if has_bitmap else None
            vals = None
            if (not has_bitmap
                    and int(ec.codes_get(gid, 'dataRepresentationTemplateNumber')) == 41):
                try:
                    vals = _png_values(
                        msg, ni * nj,
                        float(ec.codes_get(gid, 'referenceValue')),
                        int(ec.codes_get(gid, 'binaryScaleFactor')),
                        int(ec.codes_get(gid, 'decimalScaleFactor')),
                        int(ec.codes_get(gid, 'bitsPerValue')))
                except Exception as e:             # noqa: BLE001
                    log.debug("PNG fast decode failed (%s); eccodes unpack.", e)
                    vals = None
            if vals is None:
                vals = ec.codes_get_array(gid, 'values')
        finally:
            ec.codes_release(gid)
        if vals is None or vals.size != ni * nj:
            return None
        data = np.asarray(vals, dtype='float32').reshape(nj, ni)
        del vals
        lat = np.linspace(la1, la2, nj)
        lon = np.linspace(lo1, lo2, ni)
        if j_pos:                      # south-to-north file -> north-first array
            lat = lat[::-1]
            data = data[::-1]
        if i_neg:                      # east-to-west file -> west-first array
            lon = lon[::-1]
            data = data[:, ::-1]
        if miss is not None:
            data[data == np.float32(miss)] = np.nan
        lon180 = np.where(lon > 180.0, lon - 360.0, lon)
        return lon180, lat, np.ascontiguousarray(data), varname
    except Exception as e:             # pragma: no cover - fallback is the point
        log.debug("eccodes fast read failed (%s); falling back to cfgrib.", e)
        return None


def crop_region(lon180, lat, data, extent):
    """Slice the full CONUS grid down to `extent` before plotting (24.5M-point
    full grid is wasteful to pcolormesh when we only draw one region)."""
    lon_min, lon_max, lat_min, lat_max = extent
    jx = np.where((lon180 >= lon_min) & (lon180 <= lon_max))[0]
    iy = np.where((lat >= lat_min) & (lat <= lat_max))[0]
    if jx.size == 0 or iy.size == 0:
        raise RuntimeError("Region extent falls outside the MRMS grid.")
    sub = data[iy.min():iy.max() + 1, jx.min():jx.max() + 1]
    return lon180[jx.min():jx.max() + 1], lat[iy.min():iy.max() + 1], sub


# ==========================================================================
# Live-panel path -- MRMS as a small RGBA grid, with no matplotlib in it
#
# The GUI's Satellite & Radar map used to loop RainViewer tiles even over the
# US, on the grounds that the MRMS path is "a multi-second download + decode
# per region, far too heavy to run on open". The download was never the
# problem (a CONUS composite is 0.9 MB) and neither was the decode: it was
# cfgrib, at 5.8 s a scan against eccodes' 0.24 s for the same numbers. With
# read_mrms_field on the fast road, a 12-frame loop decodes in about three
# seconds, and the panel can show the mosaic the products are actually
# rendered from instead of a recolored approximation of someone else's tiles.
#
# Nothing below draws: it crops, pools and paints straight into a uint8 RGBA
# array on the caller's own grid. The GUI resamples that onto its map panel
# exactly as it already does for RainViewer, so the two sources stay
# interchangeable and the panel keeps one drape path.
# ==========================================================================

# Grid coverage per MRMS mosaic, as EDGES -- the headers report cell CENTRES,
# so these are those centres pushed out by half a cell. Verified live against
# the published grids 2026-08-25:
#   CONUS  7000x3500 @0.01     ALASKA 5000x2200 @0.01    HAWAII 2600x2200 @0.005
#   CARIB  3000x1500 @0.01     GUAM   2000x1800 @0.005
# Order matters. A box over south Florida or the Keys sits inside BOTH the
# CONUS and the CARIB grid, and CONUS is the one carrying its radars.
MRMS_DOMAIN_BOUNDS = (
    ("",       (-130.0,  -60.0, 20.0, 55.0)),
    ("ALASKA", (-176.0, -126.0, 50.0, 72.0)),
    ("HAWAII", (-164.0, -151.0, 15.0, 26.0)),
    ("CARIB",  ( -90.0,  -60.0, 10.0, 25.0)),
    ("GUAM",   ( 140.0,  150.0,  9.0, 18.0)),
)

# Cells kept per panel frame after pooling. The panel that asks for these is
# ~1450 px across at its widest, so ~3 Mpx is a little over 2x its own grid in
# each axis -- enough that the nearest-neighbour resample on the other side
# never has to invent detail, and small enough that a 12-frame loop is ~140 MB
# of RGBA rather than 1.2 GB of full-resolution mosaic.
PANEL_MAX_PX = 3_000_000
# Cells a rendered (matplotlib) frame keeps. Above every 0.01-degree crop --
# the full CONUS composite is 7000x3500 = 24.5 M before the region crop and
# ~15.5 M after it -- so only the 0.005-degree rotation tracks ever pool.
RENDER_MAX_PX = 16_000_000
# Decoded panel frames kept across refreshes, in bytes. The auto-reload tick is
# 5 minutes and MRMS publishes every ~2, so a refresh finds most of its loop
# already here and pays for the two or three scans that are actually new.
_PANEL_CACHE_BYTES = 192 << 20
_panel_cache = OrderedDict()          # key -> (lon, lat, rgba, ts, nbytes)
_panel_cache_lock = threading.Lock()


def domain_for_extent(extent):
    """The MRMS mosaic that fully covers `extent`, or None if none does.

    Whole-box containment, not overlap: a half-covered frame draws echoes over
    part of the map and nothing over the rest, and 'nothing' on a radar display
    reads as clear air rather than as no data. Callers treat None as 'use the
    worldwide composite instead'.
    """
    try:
        lon0, lon1, lat0, lat1 = (float(v) for v in extent[:4])
    except (TypeError, ValueError):
        return None
    if lon0 > lon1 or lat0 > lat1:
        return None
    for domain, (dlon0, dlon1, dlat0, dlat1) in MRMS_DOMAIN_BOUNDS:
        if dlon0 <= lon0 and lon1 <= dlon1 and dlat0 <= lat0 and lat1 <= dlat1:
            return domain
    return None


def _panel_palette(product):
    """(bounds, rgba_table, unit_scale) -- the product's own colortable as
    arrays, for a searchsorted lookup instead of a matplotlib norm+cmap.

    Row 0 of the table is the transparent 'below the first bound' row, so the
    bin index searchsorted returns IS the row index. The tables themselves are
    _DBZ_* / _QPE_*, i.e. the same ones the rendered products use -- the panel
    and the PNG it previews must not be two different colortables. A family
    with an over color gets it as one more row past the last bin, the same
    point its colorbar's extend='max' end wears.
    """
    bounds, colors, over, scale = _family_table(product_family(product))
    colors = list(colors) + ([over] if over else [])
    table = np.zeros((len(colors) + 1, 4), dtype=np.uint8)
    for i, hexc in enumerate(colors):
        h = hexc.lstrip('#')
        table[i + 1] = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
    return np.asarray(bounds, dtype='float32'), table, scale


def colorize_field(sub, product=DEFAULT_PRODUCT):
    """A cropped MRMS field -> (H, W, 4) uint8 RGBA in the product's colortable.

    Anything under the first bound -- including the -999 / -99 no-coverage
    sentinels, the severe products' -1 / -3 / -99900 ones, and any NaN --
    comes out fully transparent, which is what lets the panel drape this
    straight over its basemap. Values above the last bound take the over
    color: black for reflectivity (_DBZ_OVER, a row of its own at the end of
    the table), the family's own over color for the severe products, the top
    color for QPE -- each matching its colorbar's extend='max' point.
    """
    bounds, table, scale = _panel_palette(product)
    v = np.asarray(sub, dtype='float32')
    if scale != 1.0:
        v = v * scale
    idx = np.searchsorted(bounds, v, side='right')
    np.clip(idx, 0, len(table) - 1, out=idx)
    idx[~np.isfinite(v)] = 0           # after the clip: NaN searchsorts to the top
    return table[idx]


def _pool_to_budget(lon_c, lat_c, sub, max_px=PANEL_MAX_PX):
    """Shrink a cropped field to `max_px` cells by block MAXIMUM.

    Max, not stride or mean. Decimating a 1 km reflectivity grid by picking
    every n-th cell throws away the core it lands next to, and averaging smears
    a 60 dBZ core into the 35 dBZ rain around it -- both of which move echoes
    down the colortable, which is the one thing a radar picture must not do.
    Taking the block max keeps the strongest return in each output cell, the
    same way a coarser mosaic product would.
    """
    h, w = sub.shape
    if h * w <= max_px:
        return lon_c, lat_c, sub
    # One factor for both axes: the panel resample is nearest-neighbour and an
    # anisotropic pool would show up as smeared echoes in the finer direction.
    f = int(math.ceil(math.sqrt((h * w) / float(max_px))))
    f = max(2, f)
    nh, nw = h // f, w // f
    if nh < 1 or nw < 1:
        return lon_c, lat_c, sub
    # Sentinels are large negative and NaN would poison a max, so both go to a
    # floor that is below every colortable's first bound and finite.
    blk = np.asarray(sub[:nh * f, :nw * f], dtype='float32')
    blk = np.where(np.isfinite(blk), blk, -9999.0)
    pooled = blk.reshape(nh, f, nw, f).max(axis=(1, 3))
    # Coordinates follow the same blocks -- the CENTRE of each, not its corner,
    # or the whole field shifts half a block north-west.
    lon_p = lon_c[:nw * f].reshape(nw, f).mean(axis=1)
    lat_p = lat_c[:nh * f].reshape(nh, f).mean(axis=1)
    return lon_p, lat_p, pooled


def panel_frame_grid(grib_path, extent, max_px=PANEL_MAX_PX,
                     product=DEFAULT_PRODUCT):
    """One MRMS scan -> (lon_centres, lat_centres, rgba) over `extent`.

    lat runs north-first, exactly as the file stores it. Raises if the extent
    misses the grid -- callers route on domain_for_extent first.
    """
    lon180, lat, data, _var = read_mrms_field(grib_path)
    lon_c, lat_c, sub = crop_region(lon180, lat, data, extent)
    lon_c, lat_c, sub = _pool_to_budget(lon_c, lat_c, sub, max_px=max_px)
    return lon_c, lat_c, colorize_field(sub, product)


def _panel_cache_get(key):
    with _panel_cache_lock:
        hit = _panel_cache.get(key)
        if hit is not None:
            _panel_cache.move_to_end(key)
            return hit[:4]
    return None


def _panel_cache_put(key, lon_c, lat_c, rgba, ts):
    nbytes = int(getattr(rgba, 'nbytes', 0))
    with _panel_cache_lock:
        _panel_cache[key] = (lon_c, lat_c, rgba, ts, nbytes)
        _panel_cache.move_to_end(key)
        total = sum(e[4] for e in _panel_cache.values())
        while total > _PANEL_CACHE_BYTES and len(_panel_cache) > 1:
            _k, ev = _panel_cache.popitem(last=False)
            total -= ev[4]


def panel_frames(extent, n_frames=12, max_px=PANEL_MAX_PX,
                 product=DEFAULT_PRODUCT, domain=None, workers=4,
                 on_frame=None, keep_going=None, times=None):
    """Recent MRMS scans over `extent`, oldest -> newest, as a list of
    (lon_centres, lat_centres, rgba, ts_str).

    Same tuple shape the GUI's RainViewer path returns, so the panel drapes
    both through one resample and neither source needs its own draw code.

    Downloads run in parallel and decodes run STRICTLY SERIALLY. Each CONUS
    scan is a 98 MB float array while it is being cropped, so four decodes at
    once is 400 MB of transient churn inside the GUI process to save about two
    seconds -- the network is the part worth overlapping, and it is.

    `times` (aware UTC datetimes) asks for the scans nearest those moments
    instead of the newest `n_frames`, capped at `n_frames` distinct scans --
    how a caller time-matches a loop of its own that reaches further back than
    2 * n_frames minutes (see mrms_files_near).

    `on_frame(lon, lat, rgba, ts)` is called with the NEWEST scan as soon as it
    is decoded, before the rest of the loop is built, so a caller can paint a
    current still immediately and let the animation fill in behind it.
    `keep_going()` is polled between frames; return False from it to abandon a
    fetch whose answer nobody is waiting for any more.
    """
    product = _resolve_product(product)
    if domain is None:
        domain = domain_for_extent(extent)
        if domain is None:
            raise RuntimeError("Extent is not covered by an MRMS mosaic.")
    n_frames = max(1, int(n_frames))
    ext = tuple(round(float(v), 3) for v in extent[:4])

    # `times` asks for the scans that MATCH a caller's own frames (a satellite
    # loop reaching hours back); without it, the n most recent. See
    # mrms_files_near for why the difference matters past half an hour.
    files = (mrms_files_near(product, times, domain, limit=n_frames) if times
             else recent_mrms_files(product, n_frames, domain))   # oldest -> newest
    if not files:
        raise RuntimeError(f"No MRMS {product} files listed for '{domain or 'CONUS'}'.")

    def _alive():
        try:
            return keep_going is None or bool(keep_going())
        except Exception:
            return True

    # Newest first: it is the one the caller paints straight away, and the one
    # a cancelled fetch should still have managed to produce.
    order = list(reversed(files))
    cache_key = lambda url: (url, ext, int(max_px), product)

    out = {}

    def _one(url, name):
        """Decode (or recall) one scan into the panel grid. None if it failed."""
        ts = _parse_valid_time(name)
        ts_str = ts.strftime("%Y-%m-%d %H:%M UTC") if ts else ""
        key = cache_key(url)
        got = _panel_cache_get(key)
        if got is not None:
            return got
        try:
            lon_c, lat_c, rgba = panel_frame_grid(download_and_unzip(url), extent,
                                                  max_px=max_px, product=product)
        except Exception as e:
            log.warning("MRMS panel frame %s skipped (%s)", name, e)
            return None
        _panel_cache_put(key, lon_c, lat_c, rgba, ts_str)
        return lon_c, lat_c, rgba, ts_str

    # The newest scan goes first and ALONE -- fetched, decoded and handed back
    # before anything else starts. It is the frame the caller paints as a
    # current still, and putting it behind a parallel warm of the other eleven
    # downloads is what made the first picture arrive in six seconds instead of
    # one and a half. The loop is allowed to take its time; the still is not.
    head_url, head_name = order[0]
    head = _one(head_url, head_name) if _alive() else None
    if head is not None:
        out[head_url] = head
        if on_frame is not None:
            try:
                on_frame(*head)
            except Exception:
                pass                   # a caller's paint is never worth the loop

    # Now warm the disk cache for the rest in parallel. download_and_unzip is
    # atomic and already slot-cached, so anything a previous refresh (or a
    # rendered loop, or a satellite frame that time-matched this scan) fetched
    # costs nothing here.
    rest = order[1:]
    todo = [u for u, _n in rest if _panel_cache_get(cache_key(u)) is None]
    if todo and _alive():
        with ThreadPoolExecutor(max_workers=max(1, min(int(workers), len(todo)))) as ex:
            futs = {ex.submit(download_and_unzip, u): u for u in todo}
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception as e:
                    log.warning("MRMS panel fetch failed for %s (%s)",
                                os.path.basename(futs[fut]), e)

    for url, name in rest:
        if not _alive():
            break
        got = _one(url, name)
        if got is not None:
            out[url] = got
    return [out[u] for u, _n in files if u in out]


# County boundaries: metpy's US county shapefile, cached per scale so a loop of
# frames pays the load once. The finest layer under the state/coast lines -- a
# thin, faint mesh that lets a viewer place an echo down to the county without
# competing with the (bolder, dotted) state borders above it.
#
# Steel blue, NOT the cyan accent, and the same value the weather_maps and
# sat.py county layers use so the three engines match: cyan is the state/coast
# tier, and on a radar frame it also sits in the reflectivity ramp's own blues,
# where a reference line has no business being.
COUNTY_COLOR = '#8FA9BC'
_COUNTY_FEATURES = {}


def _county_feature(scale):
    """metpy USCOUNTIES feature at `scale` ('20m'/'5m'/'500k'), memoized. Returns
    None if metpy (or the shapefile download) is unavailable, so the caller just
    skips counties rather than failing the whole frame."""
    if scale in _COUNTY_FEATURES:
        return _COUNTY_FEATURES[scale]
    feat = None
    try:
        from metpy.plots import USCOUNTIES
        feat = USCOUNTIES.with_scale(scale)
    except Exception as _e:                                   # pragma: no cover
        log.warning("County boundaries unavailable (%s); skipping.", _e)
    _COUNTY_FEATURES[scale] = feat
    return feat


def _add_counties(ax, extent, color=COUNTY_COLOR):
    """Draw US county lines over `ax`, resolution scaled to the view width so a
    CONUS frame stays light (coarse 20m) while a tight sector gets crisp detail
    (500k). Drawn above the radar mesh but below the state/coast lines (and the
    WWA polygons), styled as a faint steel mesh (see COUNTY_COLOR). Best-effort:
    any failure is swallowed so the frame still renders."""
    lon_span = abs(extent[1] - extent[0])
    scale = '20m' if lon_span > 26 else ('5m' if lon_span > 11 else '500k')
    feat = _county_feature(scale)
    if feat is None:
        return
    try:
        ax.add_feature(feat, edgecolor=color, facecolor='none',
                       linewidth=0.35, alpha=0.32, zorder=2.2)
    except Exception as _e:                                   # pragma: no cover
        log.warning("County draw failed (%s); skipping.", _e)


# --------------------------------------------------------------------------
# Render
# --------------------------------------------------------------------------
def render_from_grib(grib_path, region, out_path, valid, product=DEFAULT_PRODUCT,
                     wwa=False, wwa_alerts=None, winterize='off', ptype=None,
                     counties=True):
    """Render one already-downloaded MRMS GRIB2 into a themed frame. Shared by the
    single-frame path and the animator (one file -> one PNG).

    `wwa` overlays active NWS Watch/Warning/Advisory polygons. `wwa_alerts` is an
    optional pre-fetched list (from wwa_overlay.fetch_active_alerts) so an
    animation fetches once and reuses it across every frame instead of hammering
    the API per frame -- when None (single frame), the overlay fetches itself."""
    extent, _domain = _region_spec(region)
    product = _resolve_product(product)
    style = _product_style(product)

    lon180, lat, data, varname = read_mrms_field(grib_path)
    sub_lon, sub_lat, sub = crop_region(lon180, lat, data, extent)
    del data
    # The rotation tracks are on a 0.005-degree grid: a CONUS crop is ~60 M
    # cells, four times the composite's, and a figure that size is a gigabyte
    # of pcolormesh for a 12-inch plate. Block-max pooling (the panel's own,
    # see _pool_to_budget) keeps every swath at its peak value; the 0.01-degree
    # products are all under the budget and render exactly as before.
    sub_lon, sub_lat, sub = _pool_to_budget(sub_lon, sub_lat, sub,
                                            max_px=RENDER_MAX_PX)

    # Unit transform (mm->in for QPE), then mask no-coverage / sub-threshold /
    # non-finite so only real echoes/accumulation paint over the dark bed.
    sub = style['transform'](sub)
    sub = np.ma.masked_where(~np.isfinite(sub) | (sub < style['mask_below']), sub)

    cmap, norm = style['cmap'], style['norm']

    # Figure sized to the region's PlateCarree (1:1 degree) pixel aspect, with a
    # top margin for the FrostByte header and a bottom margin for the colorbar.
    lon_span = extent[1] - extent[0]
    lat_span = extent[3] - extent[2]
    fig_w = 12.0
    # A band under the map for the hazard key, reserved only when warnings are
    # on (see wwa_map_layout).
    map_rect, wwa_legend_box = wwa_map_layout(wwa and _HAVE_WWA)
    map_frac_w, map_frac_h = map_rect[2], map_rect[3]
    fig_h = (fig_w * map_frac_w * (lat_span / lon_span)) / map_frac_h

    fig = plt.figure(figsize=(fig_w, fig_h), facecolor='black')
    ax = fig.add_axes(map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ax.set_facecolor(MAP_BG)
    draw_radar_terrain(ax)

    # Winterize (precip-type recolor) when requested and HRRR ptype covers this
    # CONUS view. OCONUS domains (Alaska/Hawaii/PR/Guam) have no HRRR, so they
    # always render flat. If nothing wintry is in view, _paint_winterized returns
    # [] and we fall back to the flat product mesh.
    winter_types = []
    painted = []
    if _want_winter(winterize) and not _domain and _winterizable(product):
        pt = ptype if (ptype and ptype[0] is not None) else fetch_hrrr_ptype(extent)
        painted = _paint_winterized(ax, sub_lon, sub_lat, sub, product, style, pt)
        winter_types = [n for n in painted if n != 'rain']
    if not painted:
        ax.pcolormesh(sub_lon, sub_lat, sub, cmap=cmap, norm=norm,
                      transform=ccrs.PlateCarree(), shading='nearest', zorder=1.5)

    # FrostByte geography (cyan coastlines/borders/states over dark halo) + frame.
    # County lines go on first so the bolder state/coast strokes overdraw them.
    if counties:
        _add_counties(ax, extent)
    if _HAVE_THEME:
        _add_frost_map_features(ax, res='50m', states=True, borders=True)
        _style_map_frame(ax, color=GLASS_ACCENT, lw=2.0)
        # Primary roads + population-decluttered city dots/labels + Interstate
        # shields -- the identical reference overlay the satellite frames carry, so
        # a radar frame reads like a sat frame. Cities thin themselves by zoom.
        # z_lift raises the POINT reference (dots 13 / shields 14.5 / names 15)
        # clear of the WWA band below, so a warning's hatch can never bury the
        # place name that tells you where it is. Applied unconditionally so a
        # frame looks identical with and without --wwa; the roads stay at 10/11,
        # under the hazard fills, where they still read through.
        draw_us_overlays(ax, extent, z_lift=_REF_Z_LIFT)
    else:                                                  # pragma: no cover
        import cartopy.feature as cfeature
        ax.add_feature(cfeature.COASTLINE.with_scale('50m'), edgecolor=GLASS_ACCENT, lw=1.0)
        ax.add_feature(cfeature.BORDERS.with_scale('50m'), edgecolor=GLASS_ACCENT,
                       linestyle=':', lw=0.9, alpha=0.85)
        # 10m admin_1: the 50m set has no Mexico/Cuba/Caribbean/etc. provinces.
        ax.add_feature(cfeature.STATES.with_scale('10m'), edgecolor=GLASS_ACCENT,
                       linestyle=':', lw=0.5, alpha=0.5)

    # --- Active NWS Watch/Warning/Advisory polygons (zorder 12/12.02: above the
    #     radar + the roads so the warning boxes stay prominent; fills stay
    #     translucent so echoes read through. City dots/shields/names ride ABOVE
    #     at 13/14.5/15 via _REF_Z_LIFT -- geography you navigate by outranks the
    #     hazard hatch). Single frames fetch here; animations pass a pre-fetched
    #     list so the API is hit once. ---
    n_wwa = 0
    if wwa and _HAVE_WWA:
        alerts = wwa_alerts
        if alerts is None:
            try:
                alerts, _ = wwa_overlay.fetch_alerts(extent, winter=True,
                                                     tiers=WWA_TIERS)
            except Exception as e:
                log.warning("WWA fetch failed (%s); rendering without warnings.", e)
                alerts = []
        try:
            # The key goes in the reserved band, spanning the map's own width --
            # under the image, above the colorbar.
            n_wwa = wwa_overlay.draw_alerts(
                ax, alerts, extent, legend=True, zorder=12.0,
                accent=GLASS_ACCENT, legend_box=wwa_legend_box)
        except Exception as e:
            log.warning("WWA draw failed: %s", e)

    # Slim horizontal colorbar centered under the map (product-specific scale).
    # Built from a ScalarMappable rather than a mesh so it works whether the frame
    # was painted as one flat mesh or as several winterized precip-type slices.
    # In winterized mode this shows the RAIN intensity scale; the precip-type key
    # (upper right) maps the cold hues to snow/sleet/frz-rain.
    cax = fig.add_axes([0.5 - 0.30, 0.045, 0.60, 0.020])
    _sm = ScalarMappable(cmap=style['cmap'], norm=style['norm']); _sm.set_array([])
    cb = fig.colorbar(_sm, cax=cax, orientation='horizontal',
                      boundaries=style['bounds'], ticks=style['ticks'],
                      extend=style['extend'])
    cb.set_label(style['cbar_label'], color=GLASS_ACCENT, fontsize=10,
                 path_effects=[pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()])
    cb.ax.xaxis.set_tick_params(color=GLASS_ACCENT, labelcolor='white', labelsize=8)
    cb.outline.set_edgecolor(GLASS_ACCENT)

    # Precip-type key when winterized (kept alongside the WWA legend, not on top
    # of it -- re-add the existing legend after ax.legend() steals the slot).
    if winter_types:
        handles = [mpatches.Patch(facecolor=c, edgecolor='white', linewidth=0.6,
                                  label=lbl)
                   for t, (lbl, c) in _PTYPE_KEY.items() if t in winter_types]
        prev_leg = ax.get_legend()
        ptleg = ax.legend(handles=handles, loc='upper right', fontsize=8,
                          title='Precip type', framealpha=0.82, facecolor='#0b1016',
                          edgecolor=GLASS_ACCENT, labelcolor='white')
        if prev_leg is not None:
            attach_legend(ax, prev_leg)
        if ptleg:
            ptleg.set_zorder(51)
            ptleg.get_title().set_color('white')
            ptleg.get_title().set_fontsize(8)
            ptleg.get_title().set_fontweight('bold')

    # Header.
    vstr = valid.strftime('%Y-%m-%d %H:%M UTC') if valid else 'valid time n/a'
    label = PRODUCT_TITLE.get(product, "Base Reflectivity")
    title_top = f"MRMS {label} — {REGION_TITLES.get(region, region.upper())}"
    title_bot = f"{vstr}  ·  {product}  ·  NOAA/MRMS"
    if winter_types:
        title_bot += "  ·  winterized (HRRR p-type)"
    if n_wwa:
        title_bot += f"  ·  {n_wwa} active NWS hazard{'s' if n_wwa != 1 else ''}"
    if _HAVE_THEME:
        _frost_title_header(ax, title_top, title_bot)
    else:                                                  # pragma: no cover
        fig.suptitle(title_top + "\n" + title_bot, color='white')

    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    if draw_map_watermark:
        draw_map_watermark(ax)
    # Save with the figure's OWN facecolor (draw_dynamic_background retones it to
    # the texture's dark vignette edge, '#171b26') so nothing outside the texture
    # is bare black. pad_inches=0 is the key: any pad is drawn OUTSIDE the
    # [0,0,1,1] texture axes as a FLAT fill, which reads as a ring/frame no matter
    # its color. With no pad, bbox_inches='tight' crops to the full-figure texture
    # axes and the grained gradient runs edge-to-edge -- no flat band.
    fig.savefig(out_path, dpi=140, facecolor=fig.get_facecolor(),
                bbox_inches='tight', pad_inches=0)
    plt.close(fig)
    log.info("Saved %s", out_path)
    return out_path


def render_frame(region, out_path, product=DEFAULT_PRODUCT, wwa=False, winterize='off',
                 counties=True):
    """Fetch the latest MRMS file and render a single frame."""
    product = _resolve_product(product)
    _extent, domain = _region_spec(region)
    url, fname = latest_mrms_url(product, domain)
    valid = _parse_valid_time(fname)
    log.info("Latest %s: %s", product, fname)
    grib_path = download_and_unzip(url)
    return render_from_grib(grib_path, region, out_path, valid, product, wwa=wwa,
                            winterize=winterize, counties=counties)


# --------------------------------------------------------------------------
# Animate  (loop = N most-recent MRMS files rendered chronologically -> MP4)
# --------------------------------------------------------------------------
def _emit(frac, msg):
    """Same PROGRESS contract sat.py uses so the GUI progress bar tracks us."""
    frac = max(0.0, min(1.0, float(frac)))
    print(f"PROGRESS {frac:.3f} {msg}", flush=True)
    log.info(msg)


# Parallel frame pool, same contract as sat.py's animation pool: spawn (not
# fork -- forking with live requests/matplotlib state is how event loops
# deadlock), workers marked as preferred OOM victims, BLAS pinned to 1 thread
# per worker so N workers really use ~N cores, and any pool-level failure drops
# to the original sequential loop rather than sinking the run.
_WORKER_THREAD_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                      "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")


def _pin_worker_blas_threads(n=1):
    """Cap each spawn worker's BLAS/OpenMP pool to `n` threads (workers inherit
    the env at spawn). The frame render is pcolormesh/cartopy-bound, not BLAS
    bound, so per-frame speed is unchanged; what changes is that `workers`
    processes use ~`workers` cores instead of workers*ncore. Explicit user
    overrides are respected. Returns priors for _restore_worker_thread_env."""
    prior = {v: os.environ.get(v) for v in _WORKER_THREAD_ENV}
    for v in _WORKER_THREAD_ENV:
        if prior[v] is None:
            os.environ[v] = str(n)
    return prior


def _restore_worker_thread_env(prior):
    """Undo _pin_worker_blas_threads in the parent once the pool is torn down."""
    for v, val in prior.items():
        if val is None:
            os.environ.pop(v, None)
        else:
            os.environ[v] = val


# Winterization ptype for the animation pool: fetched ONCE in the parent and
# handed to each spawn worker via the pool initializer (not per-payload, which
# would pickle the HRRR grids N times). None outside winterized animations.
_WORKER_PTYPE = None


def _anim_pool_init(ptype=None):
    """Runs in each spawn worker: stash the shared HRRR p-type grids, mark self a
    preferred OOM victim (a dead worker just drops the run to the sequential
    fallback), and add a little niceness so the desktop stays responsive."""
    global _WORKER_PTYPE
    _WORKER_PTYPE = ptype
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("500")
    except OSError:
        pass
    try:
        os.nice(5)
    except (AttributeError, OSError):
        pass


def _radar_worker_count(n_frames):
    """Frames render from ALREADY-DOWNLOADED gribs, so this pool is pure CPU --
    cap it at ~75% of the box (the fb_limits CPUQuota ceiling; more workers
    would just queue against the quota) and RAM-guard at ~1.2 GB/frame (MRMS
    conus mosaic slice + Agg canvas + cartopy features; sector crops are
    smaller). FROSTBYTE_ANIM_WORKERS overrides everything (1 = sequential)."""
    n_frames = max(1, int(n_frames))
    env = os.environ.get("FROSTBYTE_ANIM_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_frames))
        except ValueError:
            pass
    cores = os.cpu_count() or 2
    core_cap = max(1, round(cores * 0.75))
    try:
        import psutil
        usable_gb = (psutil.virtual_memory().available / (1024 ** 3)) * 0.80
        ram_cap = int(usable_gb // 1.2)
        return max(1, min(ram_cap, core_cap, n_frames))
    except Exception:
        return max(1, min(4, core_cap, n_frames))


def _render_frame_task(payload):
    """Worker entry point: render ONE radar frame in a spawn process.
    Returns (index, out_path_or_None, error_or_None)."""
    # A runtime --extent region (GUI map picker) only exists in the parent's
    # REGIONS dict; re-register it in this fresh interpreter before rendering.
    REGIONS.setdefault(payload['region'], tuple(payload['region_spec']))
    try:
        render_from_grib(payload['gpath'], payload['region'], payload['out'],
                         payload['valid'], payload['product'],
                         wwa=payload['wwa'], wwa_alerts=payload['wwa_alerts'],
                         winterize=payload.get('winterize', 'off'),
                         ptype=_WORKER_PTYPE,
                         counties=payload.get('counties', True))
        return payload['i'], payload['out'], None
    except Exception as e:
        return payload['i'], None, str(e)


def animate(region, out_dir, n_frames=12, fps=10, make_mp4=True, product=DEFAULT_PRODUCT,
            wwa=False, winterize='off', counties=True):
    """Render an N-frame reflectivity loop and (optionally) encode an MP4.

    Emits the SAME manifest sat_animate does, so the GUI flip-player picks radar
    up with zero new wiring:
        ANIM_FRAMES_DIR <abs dir> / ANIM_FRAME_COUNT <int>
        ANIM_FPS <int> / ANIM_MP4 <abs path | NONE>

    `wwa` overlays active NWS warnings, fetched ONCE and reused across all frames
    (the alerts feed is current-only, and one fetch keeps the loop fast).
    """
    _extent, domain = _region_spec(region)   # validates region
    product = _resolve_product(product)
    n_frames = max(2, int(n_frames))
    fps = max(1, int(fps))

    # DEM into the shared cache BEFORE the pool spawns (see warm_terrain_cache).
    warm_terrain_cache(_extent)

    # One WWA fetch for the whole loop (not per frame).
    wwa_alerts = None
    if wwa and _HAVE_WWA:
        try:
            wwa_alerts, _ = wwa_overlay.fetch_alerts(_extent, winter=True,
                                                     tiers=WWA_TIERS)
            log.info("WWA: %d active hazard polygon(s) for the loop.", len(wwa_alerts))
        except Exception as e:
            log.warning("WWA fetch failed (%s); loop renders without warnings.", e)
            wwa_alerts = []

    # One HRRR p-type fetch for the whole loop too (CONUS only; shared with every
    # worker via the pool initializer, and with the sequential fallback directly).
    global _WORKER_PTYPE
    ptype = None
    if _want_winter(winterize) and not domain and _winterizable(product):
        ptype = fetch_hrrr_ptype(_extent)
    _WORKER_PTYPE = ptype

    run_stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base_tag = f"{region}_{run_stamp}"
    run_dir = f"{out_dir.rstrip('/').rstrip(os.sep)}_{run_stamp}"
    os.makedirs(run_dir, exist_ok=True)

    _emit(0.01, f"Listing {n_frames} most-recent MRMS scans for {region.upper()}...")
    files = recent_mrms_files(product, n_frames, domain)   # oldest -> newest
    if len(files) < 2:
        raise RuntimeError(f"Animation needs >=2 scans; MRMS listed only {len(files)}.")

    # Download all scans in parallel (network I/O), then render sequentially
    # (matplotlib/Agg is single-threaded). Gribs land in the fb_mrms_* slot
    # cache (see download_and_unzip) -- an immediate rerun, or a satellite loop
    # time-matching the same scans, re-renders without touching the network.
    def _dl(i_url):
        i, (url, fname) = i_url
        return i, download_and_unzip(url), _parse_valid_time(fname)

    _emit(0.03, f"Downloading {len(files)} scans...")
    gribs = {}
    with ThreadPoolExecutor(max_workers=min(8, len(files))) as ex:
        for i, gpath, valid in ex.map(_dl, list(enumerate(files))):
            gribs[i] = (gpath, valid)

    # Fan the frames across a spawn pool (gribs are local by now, so this is
    # pure CPU; see _radar_worker_count for the ~75%-of-box sizing). Any pool
    # failure falls back to the original sequential loop.
    n = len(files)
    payloads = [dict(i=i, gpath=gribs[i][0], valid=gribs[i][1], region=region,
                     region_spec=REGIONS[region],
                     out=os.path.join(run_dir, f"_off_{i:03d}.png"),
                     product=product, wwa=wwa, wwa_alerts=wwa_alerts,
                     winterize=winterize, counties=counties)
                for i in range(n)]
    rendered = {}                       # index -> temp path
    workers = _radar_worker_count(n)
    used_parallel = False
    if workers > 1:
        ctx = multiprocessing.get_context("spawn")
        _blas_prior = _pin_worker_blas_threads(1)
        ex = ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                                 initializer=_anim_pool_init, initargs=(ptype,))
        try:
            _emit(0.05, f"Rendering {n} frames on {workers} workers...")
            futs = [ex.submit(_render_frame_task, p) for p in payloads]
            done = 0
            for fut in as_completed(futs, timeout=max(600, 60 * n)):
                i, out, err = fut.result()
                done += 1
                if out:
                    rendered[i] = out
                else:
                    log.warning("Frame %d failed (%s); skipping.", i, err)
                _emit(0.05 + 0.85 * (done / n), f"Rendered {done}/{n} frames...")
            used_parallel = True
        except Exception as e:
            log.warning("Parallel radar render unavailable (%s); using sequential.", e)
            rendered = {}
        finally:
            ex.shutdown(wait=used_parallel, cancel_futures=not used_parallel)
            _restore_worker_thread_env(_blas_prior)

    if not used_parallel:
        for p in payloads:
            i = p['i']
            try:
                render_from_grib(p['gpath'], region, p['out'], p['valid'], product,
                                 wwa=wwa, wwa_alerts=wwa_alerts,
                                 winterize=winterize, ptype=ptype, counties=counties)
                rendered[i] = p['out']
            except Exception as e:
                log.warning("Frame %d failed (%s); skipping.", i, e)
            _emit(0.05 + 0.85 * ((i + 1) / n), f"Rendered {i + 1}/{n} frames...")

    # Renumber survivors consecutively in chronological (index) order --
    # ffmpeg's image2 %03d pattern stops at the first gap, so a failed frame
    # must not leave a hole in the sequence.
    frames = []
    for j, i in enumerate(sorted(rendered)):
        final = os.path.join(run_dir, f"{base_tag}_{j:03d}.png")
        try:
            os.replace(rendered[i], final)
        except OSError:
            shutil.copyfile(rendered[i], final)
        frames.append(final)

    if len(frames) < 2:
        raise RuntimeError(f"Only {len(frames)} frames rendered; need >=2.")
    count = len(frames)

    mp4_path, mp4_note = "", ""
    if make_mp4:
        ffmpeg_exe = _find_ffmpeg()
        if not ffmpeg_exe:
            mp4_note = "ffmpeg not found. Install ffmpeg, or: pip install imageio-ffmpeg"
            log.warning(mp4_note)
            print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
        else:
            mp4_path = os.path.join(run_dir, f"anim_{base_tag}.mp4")
            _emit(0.95, "Encoding MP4 (ffmpeg, crf 18)...")
            # Lock every frame onto frame 0's even canvas (image2 demuxer aborts on
            # odd dims or 1px drift) -- same guard sat_animate uses.
            import matplotlib.image as mpimg
            try:
                h0, w0 = mpimg.imread(frames[0]).shape[:2]
            except Exception:
                h0, w0 = 0, 0
            if w0 >= 2 and h0 >= 2:
                w0 -= w0 % 2; h0 -= h0 % 2
                vf = (f"scale={w0}:{h0}:force_original_aspect_ratio=decrease,"
                      f"pad={w0}:{h0}:(ow-iw)/2:(oh-ih)/2:color=#1A1A1A")
            else:
                vf = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            cmd = [ffmpeg_exe, "-y", "-framerate", str(fps),
                   "-i", os.path.join(run_dir, f"{base_tag}_%03d.png"),
                   "-vf", vf, "-c:v", "libx264", "-crf", "18",
                   "-pix_fmt", "yuv420p", mp4_path]
            try:
                subprocess.run(cmd, check=True, capture_output=True, text=True)
                log.info("Encoded MP4: %s", mp4_path)
            except subprocess.CalledProcessError as e:
                mp4_note = f"ffmpeg failed: {((e.stderr or '').strip()[-300:]) or 'unknown'}"
                log.warning(mp4_note)
                print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
                mp4_path = ""

    _emit(1.0, "Done")
    print(f"ANIM_FRAMES_DIR {os.path.abspath(run_dir)}")
    print(f"ANIM_FRAME_COUNT {count}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {os.path.abspath(mp4_path) if mp4_path else 'NONE'}")
    print(f"Success: radar animation with {count} frames for {region.upper()} -> {run_dir}"
          + (f" (MP4: {mp4_path})" if mp4_path else f" (MP4: none - {mp4_note})"))
    return run_dir


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte MRMS reflectivity frame (prototype)")
    p.add_argument('region', nargs='?', default='conus',
                   choices=list(REGIONS), help="Region crop (default: conus)")
    p.add_argument('--product', default=DEFAULT_PRODUCT,
                   help="MRMS 2D product (default: %(default)s)")
    p.add_argument('--out', default=None, help="Output PNG path (single frame)")
    p.add_argument('--animate', action='store_true', help="Render an N-frame loop + MP4")
    p.add_argument('--frames', type=int, default=12, help="Frames in the loop (default: 12)")
    p.add_argument('--fps', type=int, default=10, help="Playback fps (default: 10)")
    p.add_argument('--no-mp4', action='store_true', help="Skip MP4 encode (frames only)")
    p.add_argument('--extent', nargs=4, type=float,
                   metavar=('LON_W', 'LON_E', 'LAT_S', 'LAT_N'),
                   help="Custom crop box (degrees, lon -180..180). Overrides the "
                        "region positional; must lie in the MRMS CONUS mosaic "
                        "(-130..-60, 20..55). Used by the GUI's map picker "
                        "(SPC sub-sector grid / drawn boxes).")
    p.add_argument('--label', default='custom',
                   help="Region name for titles/filenames with --extent "
                        "(default: %(default)s)")
    wwa_grp = p.add_mutually_exclusive_group()
    wwa_grp.add_argument('--wwa', dest='wwa', action='store_true', default=True,
                         help="Overlay active NWS Watch/Warning/Advisory polygons "
                              "(default: on)")
    wwa_grp.add_argument('--no-wwa', dest='wwa', action='store_false',
                         help="Disable the NWS warning overlay")
    p.add_argument('--wwa-advisories', action='store_true',
                   help="Also overlay the ADVISORY tier (heat/fog/wind/air "
                        "quality). Off by default: the overlay carries watches, "
                        "warnings and Special Weather Statements only, so the "
                        "broad advisory areas can't bury the storm boxes.")
    win_grp = p.add_mutually_exclusive_group()
    win_grp.add_argument('--winterize', dest='winterize', action='store_const',
                         const='on', default='auto',
                         help="Recolor by HRRR precip type: rain keeps its ramp, "
                              "snow/sleet/frz-rain get cold palettes; QPE is tinted "
                              "(default: auto -- winterize only where wintry, CONUS)")
    win_grp.add_argument('--no-winterize', dest='winterize', action='store_const',
                         const='off',
                         help="Always render the raw product ramp (no precip-type "
                              "recolor), skipping the HRRR p-type fetch")
    cty_grp = p.add_mutually_exclusive_group()
    cty_grp.add_argument('--counties', dest='counties', action='store_true', default=True,
                         help="Overlay US county boundaries, detail scaled to zoom "
                              "(default: on)")
    cty_grp.add_argument('--no-counties', dest='counties', action='store_false',
                         help="Disable the county boundary overlay")
    p.add_argument('--no-topo', action='store_true',
                   help="Disable the ETOPO terrain shading under the echoes "
                        "(default: on; FB_NO_TOPO=1 works too)")
    args = p.parse_args(argv)

    if args.no_topo:
        # Env, not a module flag: spawn-pool workers re-import this module and
        # inherit the environment, so the gate reaches every frame.
        os.environ['FB_NO_TOPO'] = '1'

    if args.wwa_advisories and _HAVE_WWA:
        global WWA_TIERS
        WWA_TIERS = None                       # every tier, advisories included

    if args.extent is not None:
        # Register the box as a runtime region: everything downstream
        # (render/animate/titles) already routes purely on the REGIONS key.
        lon0, lon1 = sorted(args.extent[:2])
        lat0, lat1 = sorted(args.extent[2:])
        lon0, lon1 = max(lon0, -129.9), min(lon1, -60.1)   # CONUS mosaic bounds
        lat0, lat1 = max(lat0, 20.1), min(lat1, 54.9)
        if lon1 - lon0 < 0.5 or lat1 - lat0 < 0.5:
            p.error("--extent box is outside (or <0.5° inside) the MRMS CONUS mosaic")
        key = re.sub(r'[^A-Za-z0-9_.¼½-]+', '_', args.label.strip()).strip('_').lower() or 'custom'
        REGIONS[key] = (lon0, lon1, lat0, lat1, "")
        args.region = key

    try:
        if args.animate:
            import fb_paths
            out_dir = args.out or os.path.join(fb_paths.output_dir("radar_mrms"),
                                               f"anim_radar_{args.region}")
            animate(args.region, out_dir, n_frames=args.frames, fps=args.fps,
                    make_mp4=not args.no_mp4, product=args.product, wwa=args.wwa,
                    winterize=args.winterize, counties=args.counties)
            return 0
        import fb_paths
        out = args.out or os.path.join(fb_paths.output_dir("radar_mrms"),
                                       f"radar_mrms_{args.region}.png")
        render_frame(args.region, out, product=args.product, wwa=args.wwa,
                     winterize=args.winterize, counties=args.counties)
    except Exception as e:
        log.error("Failed to render MRMS frame: %s", e)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
