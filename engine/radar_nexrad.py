#!/usr/bin/env python3
"""FrostByte NEXRAD Level III browser — the COD NEXLAB dual-pol radar page,
self-rendered.

One WSR-88D at a time, every product on NEXLAB's menu: base reflectivity and
velocity by tilt, SRM, the dual-pol trio (ZDR / CC / KDP) by tilt, one-hour and
storm-total precip, VIL, echo tops, the VAD wind profile and the hydrometeor
classification. Raw NIDS files come from the Unidata THREDDS Level III feed
(keyless, the same wire COD's own images are built from), are decoded with
MetPy's Level3File, and render on an azimuthal equidistant map centered on
the radar. The default look is the SIMPLE view — the maximized picture with
the COD-style data bar along its foot as the only caption and a slim scale
inside the right edge (Evan: no banner, no output theme, "just keep the
bottom bar"); --style tv renders the broadcast glass plate instead.

Data source (verified live):
    https://thredds.ucar.edu/thredds/catalog/nexrad/level3/<PROD>/<SITE3>/<YYYYMMDD>/
    -> Level3_<SITE3>_<PROD>_<YYYYMMDD>_<HHMM>.nids   (~every 5-10 minutes)

Usage:
    .venv-1/bin/python radar_nexrad.py KLOT N0B
    .venv-1/bin/python radar_nexrad.py KFFC N0C --animate --frames 24
    .venv-1/bin/python radar_nexrad.py KLOT NVW --frames 12   (VAD time-height)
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
import json
import math
import time
import shutil
import logging
import argparse
import contextlib
import subprocess
import textwrap
import threading
import multiprocessing
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import numpy as np
import requests

import matplotlib
matplotlib.use('Agg')                      # headless render; matches sat.py
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
from matplotlib.cm import ScalarMappable
from matplotlib.colors import ListedColormap, Normalize, BoundaryNorm
import cartopy.crs as ccrs

from metpy.io import Level3File

from nexrad_sites import (SITES, site3, resolve as resolve_site,
                          is_tdwr, site_product, TDWR_CODES)
import nexrad_l2

# The MRMS module is this frame's older sibling: theme, terrain, counties,
# the WWA overlay plumbing and the animation pool sizing all come from there
# so a site frame and a mosaic frame are the same picture at two zooms.
import radar_mrms as rm
from radar_mrms import (GLASS_ACCENT, MAP_BG, draw_radar_terrain,
                        warm_terrain_cache, _add_counties, _find_ffmpeg,
                        _emit, _radar_worker_count, _pin_worker_blas_threads,
                        _restore_worker_thread_env, _anim_pool_init,
                        _HAVE_THEME, _HAVE_WWA, WWA_TIERS)
if _HAVE_THEME:
    from sat import (_add_frost_map_features, _frost_title_header,
                     _style_map_frame, draw_us_overlays)
if _HAVE_WWA:
    import wwa_overlay
try:
    from fb_watermark import draw_dynamic_background, draw_map_watermark
except Exception:                                          # pragma: no cover
    draw_dynamic_background = None
    draw_map_watermark = None
try:
    import fb_databar
except Exception:                                          # pragma: no cover
    fb_databar = None

logging.basicConfig(level=logging.INFO, format='%(message)s')
log = logging.getLogger('radar_nexrad')

THREDDS = "https://thredds.ucar.edu/thredds"

# --------------------------------------------------------------------------
# The product menu, exactly as NEXLAB's rail offers it (weather.cod.edu/
# satrad/nexrad, read off table#prodSelect): section -> ((code, button), ...).
# The codes are the NIDS product ids the THREDDS directories are named by.
# The GUI hardcodes its copy of this table (the rail never imports the render
# stack); test_radar_nexrad pins the two together.
# --------------------------------------------------------------------------
PRODUCT_MENU = (
    ("Base Reflectivity", (("N0B", "1"), ("N1B", "2"), ("N2B", "3"), ("N3B", "4"))),
    ("Base Velocity", (("N0G", "1"), ("N1G", "2"), ("N2U", "3"), ("N3U", "4"))),
    ("Storm Relative Mean Velocity", (("N0S", "1"),)),
    ("Differential Reflectivity", (("N0X", "1"), ("N1X", "2"), ("N2X", "3"), ("N3X", "4"))),
    ("Correlation Coefficient", (("N0C", "1"), ("N1C", "2"), ("N2C", "3"), ("N3C", "4"))),
    ("Specific Differential Phase", (("N0K", "1"), ("N1K", "2"), ("N2K", "3"), ("N3K", "4"))),
    ("Precipitation", (("OHA", "1 hour"), ("DTA", "Storm Total"))),
    ("Other Products", (("DVL", "VIL"), ("EET", "Echo Tops"), ("NVW", "VWP"), ("HHC", "HHC"),
                        ("NOWC", "Nowcast"))),
)

IMAGE_COUNTS = (6, 12, 24, 48, 96, 200)     # NEXLAB's "Select Number of Images"

# code -> (header label, colorbar unit, style key). Tilt numbers stay out of
# the label — the rendered elevation angle comes from the file itself, which
# is the truth (tilt 4's angle changes with the VCP).
PRODUCTS = {
    "N0B": ("Base Reflectivity", "dBZ", "refl"),
    "N1B": ("Base Reflectivity", "dBZ", "refl"),
    "N2B": ("Base Reflectivity", "dBZ", "refl"),
    "N3B": ("Base Reflectivity", "dBZ", "refl"),
    "N0G": ("Base Velocity", "kt", "vel"),
    "N1G": ("Base Velocity", "kt", "vel"),
    "N2U": ("Base Velocity", "kt", "vel"),
    "N3U": ("Base Velocity", "kt", "vel"),
    "N0S": ("Storm Relative Mean Velocity", "kt", "vel"),
    "N0X": ("Differential Reflectivity", "dB", "zdr"),
    "N1X": ("Differential Reflectivity", "dB", "zdr"),
    "N2X": ("Differential Reflectivity", "dB", "zdr"),
    "N3X": ("Differential Reflectivity", "dB", "zdr"),
    "N0C": ("Correlation Coefficient", "ρhv", "cc"),
    "N1C": ("Correlation Coefficient", "ρhv", "cc"),
    "N2C": ("Correlation Coefficient", "ρhv", "cc"),
    "N3C": ("Correlation Coefficient", "ρhv", "cc"),
    "N0K": ("Specific Differential Phase", "°/km", "kdp"),
    "N1K": ("Specific Differential Phase", "°/km", "kdp"),
    "N2K": ("Specific Differential Phase", "°/km", "kdp"),
    "N3K": ("Specific Differential Phase", "°/km", "kdp"),
    "OHA": ("One-Hour Precipitation", "in", "precip"),
    "DTA": ("Storm Total Precipitation", "in", "precip"),
    "DVL": ("Vertically Integrated Liquid", "kg/m²", "vil"),
    "EET": ("Enhanced Echo Tops", "kft", "eet"),
    "NVW": ("VAD Wind Profile", "kt", "vad"),
    "HHC": ("Hybrid Hydrometeor Classification", "", "hhc"),
    # FrostByte's own: the newest reflectivity carried forward an hour on
    # the motion of the last scans (nexrad_nowcast), drawn on the
    # reflectivity table, one frame a lead.
    "NOWC": ("FrostByte Nowcast", "dBZ", "refl"),
    # The TDWRs' own (nexrad_sites.TDWR_SITES): 8-bit reflectivity and
    # velocity, drawn on the WSR-88D tables. The rail reaches them through
    # its tilt buttons (nexrad_sites.site_product).
    "TZ0": ("TDWR Base Reflectivity", "dBZ", "refl"),
    "TZ1": ("TDWR Base Reflectivity", "dBZ", "refl"),
    "TZ2": ("TDWR Base Reflectivity", "dBZ", "refl"),
    "TZL": ("TDWR Long-Range Reflectivity", "dBZ", "refl"),
    "TV0": ("TDWR Base Velocity", "kt", "vel"),
    "TV1": ("TDWR Base Velocity", "kt", "vel"),
    "TV2": ("TDWR Base Velocity", "kt", "vel"),
}

# Level II (nexrad_l2): one row per moment, whatever the tilt -- the code
# carries it (L2VEL@0.5). Velocity and width are drawn in knots like the
# Level III velocities; KDP is derived from PHI (nexrad_l2.kdp_from_phi).
L2_PRODUCTS = {
    "REF": ("Level II Reflectivity", "dBZ", "refl"),
    "VEL": ("Level II Radial Velocity", "kt", "vel"),
    "SW": ("Level II Spectrum Width", "kt", "sw"),
    "ZDR": ("Level II Differential Reflectivity", "dB", "zdr"),
    "RHO": ("Level II Correlation Coefficient", "ρhv", "cc"),
    "KDP": ("Level II Specific Differential Phase", "°/km", "kdp"),
    "PHI": ("Level II Differential Phase", "°", "phi"),
    # The analysis products (nexrad_l2_analysis): DV and SRV at a tilt, the
    # column products off the whole volume (no tilt in the code).
    "DV": ("Level II Dealiased Velocity", "kt", "vel"),
    "SRV": ("Level II Storm-Relative Velocity", "kt", "vel"),
    "ET": ("Level II Echo Tops (18 dBZ)", "kft", "eet"),
    "VIL": ("Level II Vertically Integrated Liquid", "kg/m²", "vil"),
    "VILD": ("Level II VIL Density", "g/m³", "vild"),
    "MESH": ("Level II Max Expected Hail Size", "in", "mesh"),
    "POSH": ("Level II Probability of Severe Hail", "%", "posh"),
}


def product_row(code):
    """(label, unit, style key) for a Level III code or a Level II one."""
    row = PRODUCTS.get(str(code or "").upper())
    if row is not None:
        return row
    got = nexrad_l2.parse_code(code)
    if got is None:
        raise KeyError(code)
    return L2_PRODUCTS[got[0]]


def known_code(code):
    return str(code or "").upper() in PRODUCTS or nexrad_l2.is_l2(code)


# --------------------------------------------------------------------------
# Colortables. Reflectivity extends the house dBZ ramp downward with faint
# blue-grays so clear-air returns read (a site view goes to -30 dBZ where the
# mosaic starts at 5); precip reuses the MRMS QPE ramp unchanged. The rest
# follow the standard AWIPS/NWS looks so a reader trained on any D2D or COD
# image needs no relearning.
# --------------------------------------------------------------------------
_CLEAR_AIR_BOUNDS = [-30., -25., -20., -15., -10., -5., 0.]
_CLEAR_AIR_COLORS = ['#1d2430', '#22303f', '#27404d', '#2b4f5c',
                     '#2f5666', '#33606e', '#3a6c72']
_REFL_BOUNDS = _CLEAR_AIR_BOUNDS + list(rm._DBZ_BOUNDS)
_REFL_COLORS = _CLEAR_AIR_COLORS + list(rm._DBZ_COLORS)

# Velocity: the RadarOmega BV table from wxtools.org (Evan, 2026-09-21: the
# outbound side should brighten as it speeds up -- dark red through red to
# yellow -- and he took the whole bar). GR-style "Color:" stops in knots,
# each a gradient to the next; drawn here as 1 kt bins so it reads smooth.
# Inbound runs dark green -> green -> pale lavender -> blue -> black, outbound
# dark red -> red -> yellow -> black, gray at the turn.
_VEL_STOPS = ((-120., (0, 0, 0)), (-70., (126, 125, 251)),
              (-45., (220, 214, 253)), (-30., (36, 176, 106)),
              (-10., (14, 63, 38)), (0., (128, 128, 128)),
              (10., (87, 8, 6)), (30., (228, 33, 15)),
              (60., (255, 255, 0)), (120., (0, 0, 0)))


def _gradient_table(stops, step):
    """Stops -> (bounds, colors): `step`-wide bins, each colored at its
    center by linear interpolation between the stops around it."""
    lo, hi = stops[0][0], stops[-1][0]
    n = int(round((hi - lo) / step))
    bounds = [lo + k * step for k in range(n + 1)]
    colors = []
    for k in range(n):
        v = lo + (k + 0.5) * step
        for (v0, c0), (v1, c1) in zip(stops, stops[1:]):
            if v0 <= v <= v1:
                f = (v - v0) / (v1 - v0)
                rgb = [round(a + (b - a) * f) for a, b in zip(c0, c1)]
                colors.append('#%02x%02x%02x' % tuple(rgb))
                break
    return bounds, colors


_VEL_BOUNDS, _VEL_COLORS = _gradient_table(_VEL_STOPS, 1.0)
_VEL_TICKS = [-120., -90., -60., -30., 0., 30., 60., 90., 120.]

_ZDR_BOUNDS = [-4., -2., -1., -.5, 0., .25, .5, 1., 1.5, 2., 2.5, 3., 4., 5., 6., 8.]
_ZDR_COLORS = ['#404040', '#606060', '#8c8c8c', '#b5b5b5', '#312878',
               '#2a5cbc', '#25a4e0', '#28d0a0', '#3ee23e', '#c8e63c',
               '#eec832', '#f08c22', '#e6501e', '#d21eb4', '#f08cf0']

_CC_BOUNDS = [.45, .60, .70, .80, .85, .90, .93, .95, .965, .975, .985, .995, 1.005, 1.05]
_CC_COLORS = ['#1d1d4d', '#28288c', '#2853c8', '#28a0c8', '#28c88c',
              '#50d228', '#b4dc28', '#f0dc28', '#f0a028', '#f05a28',
              '#e62828', '#c828b4', '#f0b4f0']

_KDP_BOUNDS = [-2., -1., -.5, -.25, 0., .25, .5, 1., 1.5, 2., 2.5, 3., 4., 5., 7.]
_KDP_COLORS = ['#404040', '#6c6c6c', '#9a9a9a', '#c4c4c4', '#312878',
               '#2a5cbc', '#25a4e0', '#28d0a0', '#3ee23e', '#c8e63c',
               '#eec832', '#f08c22', '#e6501e', '#d21eb4']

_VIL_BOUNDS = [.1, 5., 10., 15., 20., 25., 30., 35., 40., 45., 50., 55., 60., 65., 70., 80.]
_VIL_COLORS = ['#209a9a', '#28b48c', '#30c85a', '#64d228', '#b4dc28',
               '#f0dc28', '#f0b428', '#f08c28', '#f05a28', '#e62828',
               '#c81e50', '#b41e96', '#d228d2', '#f064f0', '#ffffff']

# Spectrum width (kt): quiet grays under 6 kt, then the house dual-pol ramp
# -- wide spectra (shear, turbulence, a couplet's core) run hot.
_SW_BOUNDS = [0., 2., 4., 6., 8., 10., 12., 14., 16., 18., 20., 24., 28., 32.]
_SW_COLORS = ['#303030', '#4c4c4c', '#6c6c6c', '#2a5cbc', '#25a4e0',
              '#28d0a0', '#3ee23e', '#c8e63c', '#eec832', '#f08c22',
              '#e6501e', '#d21eb4', '#f08cf0']

# Differential phase (deg): the system phase sits near 60, and rain adds to
# it with range, so the ramp walks the whole circle in 10-degree bins.
_PHI_STOPS = ((0., (49, 40, 120)), (60., (42, 92, 188)), (120., (40, 208, 160)),
              (180., (62, 226, 62)), (240., (238, 200, 50)),
              (300., (230, 80, 30)), (360., (210, 30, 180)))
_PHI_BOUNDS, _PHI_COLORS = _gradient_table(_PHI_STOPS, 10.0)

_EET_BOUNDS = [1., 5., 10., 15., 20., 25., 30., 35., 40., 45., 50., 55., 60., 70.]
_EET_COLORS = ['#28285a', '#283c96', '#2864c8', '#28a0dc', '#28c8b4',
               '#28c85a', '#78d228', '#c8dc28', '#f0c828', '#f08c28',
               '#e65028', '#d21e78', '#f078f0']

# VIL density (g/m³): Amburn & Wolf's 3.5 is where severe hail gets likely,
# so the ramp turns hot there.
_VILD_BOUNDS = [.5, 1., 1.5, 2., 2.5, 3., 3.5, 4., 4.5, 5., 6., 7.]
_VILD_COLORS = ['#28285a', '#283c96', '#2864c8', '#28a0dc', '#28c85a',
                '#c8dc28', '#f0b428', '#f07828', '#e63c28', '#c81e78',
                '#f078f0']

# MESH (in): the sizes spotters report, pea to softball.
_MESH_BOUNDS = [.25, .5, .75, 1., 1.25, 1.5, 1.75, 2., 2.5, 3., 4., 5.]
_MESH_COLORS = ['#3c8cdc', '#28c8b4', '#50d228', '#c8dc28', '#f0c828',
                '#f09628', '#f05a28', '#e62828', '#c81e78', '#d228d2',
                '#f0b4f0']

# POSH (%), in the RPG's own 10 % steps.
_POSH_BOUNDS = [5., 15., 25., 35., 45., 55., 65., 75., 85., 95., 105.]
_POSH_COLORS = ['#2864c8', '#28a0dc', '#28c85a', '#b4dc28', '#f0dc28',
                '#f0a028', '#f05a28', '#e62828', '#c81e78', '#f078f0']

# Range-folded gates, on every product that flags them. MetPy decodes a
# folded gate to NaN, the same as "no return", so left alone the folded
# sectors of a velocity scan (and the HHC's class 15) came out transparent and
# read as clear air -- while the velocity note and the HHC key both promised
# purple. read_level3 recovers them from the raw levels and render_ppi paints
# them this one color: AWIPS's range-folded purple, and the HHC key's swatch.
RANGE_FOLD_COLOR = '#64009e'    # the BV table's RF: 100 0 158

# HHC classes: the file's mapped value is class/10 (scale in the threshold
# block), so 1 = biological ... 15 = range folded.
HHC_CLASSES = {
    1: ("Biological", '#9a9a9a'),
    2: ("Ground clutter", '#5a5a5a'),
    3: ("Ice crystals", '#f0b4d2'),
    4: ("Dry snow", '#8cb4f0'),
    5: ("Wet snow", '#2853c8'),
    6: ("Light/mod rain", '#3ee23e'),
    7: ("Heavy rain", '#188c18'),
    8: ("Big drops", '#e6dc28'),
    9: ("Graupel", '#d228b4'),
    10: ("Hail + rain", '#e62828'),
    11: ("Large hail", '#a01414'),
    12: ("Giant hail", '#780a28'),
    13: ("—", '#404040'),
    14: ("Unknown", '#b478f0'),
    15: ("Range folded", RANGE_FOLD_COLOR),
}


def _listed(bounds, colors, over=None):
    cmap = ListedColormap(colors)
    cmap.set_under((0, 0, 0, 0))
    cmap.set_over(over or colors[-1])
    cmap.set_bad((0, 0, 0, 0))
    return cmap, BoundaryNorm(bounds, cmap.N)


def product_style(code):
    """cmap/norm/bounds/ticks for one product code — same dict shape as
    radar_mrms._product_style so a colorbar builds the same way."""
    label, unit, key = product_row(code)
    tables = {
        "refl": (_REFL_BOUNDS, _REFL_COLORS),
        "vel": (_VEL_BOUNDS, _VEL_COLORS),
        "zdr": (_ZDR_BOUNDS, _ZDR_COLORS),
        "cc": (_CC_BOUNDS, _CC_COLORS),
        "kdp": (_KDP_BOUNDS, _KDP_COLORS),
        "precip": (list(rm._QPE_BOUNDS), list(rm._QPE_COLORS)),
        "vil": (_VIL_BOUNDS, _VIL_COLORS),
        "eet": (_EET_BOUNDS, _EET_COLORS),
        "sw": (_SW_BOUNDS, _SW_COLORS),
        "phi": (_PHI_BOUNDS, _PHI_COLORS),
        "vild": (_VILD_BOUNDS, _VILD_COLORS),
        "mesh": (_MESH_BOUNDS, _MESH_COLORS),
        "posh": (_POSH_BOUNDS, _POSH_COLORS),
    }
    if key in ("vad", "hhc"):
        return dict(label=label, unit=unit, key=key, cmap=None, norm=None,
                    bounds=None, ticks=None)
    bounds, colors = tables[key]
    # Past 75 dBZ reflectivity goes black, the mosaic's own over color
    # (radar_mrms._DBZ_OVER): the clear-air steps below 0 are the site's,
    # everything above them is the one house ramp, top end included.
    cmap, norm = _listed(bounds, colors,
                         over=rm._DBZ_OVER if key == "refl" else None)
    step = max(1, len(bounds) // 9)
    ticks = _VEL_TICKS if key == "vel" else bounds[::step]
    return dict(label=label, unit=unit, key=key, cmap=cmap, norm=norm,
                bounds=bounds, ticks=ticks, extend='both')


# --------------------------------------------------------------------------
# Fetch: THREDDS catalogs by (product, site, day), files into the shared
# cache so a rerun (or the next product of the same volume) never re-downloads.
# --------------------------------------------------------------------------
_CAT_RE = re.compile(r'name="(Level3_[^"]+\.nids)"')


def _cache_dir(icao, code):
    import fb_paths
    d = os.path.join(fb_paths.CACHE_DIR, "nexrad_l3", icao.upper(), code.upper())
    os.makedirs(d, exist_ok=True)
    return d


class FeedUnreachable(RuntimeError):
    """THREDDS answered a listing with an error, or did not answer at all.

    A different answer from an empty day. Both used to come back as [], so
    a 503 or a hung server walked back four days (a 30 s timeout each) and
    then told the reader the product might be idle."""

    def __init__(self, why):
        super().__init__(f"the Unidata THREDDS radar feed is not answering "
                         f"({why})")
        self.why = why


def _day_files(code, icao, day, timeout=30):
    """[(filename, url)] for one UTC day, oldest -> newest. A missing day
    (THREDDS answers 404) is just an empty list — OHA goes quiet with the
    rain and DTA resets between events; neither is an error. Any other
    failure raises FeedUnreachable."""
    s3 = site3(icao)
    base = f"{THREDDS}/catalog/nexrad/level3/{code}/{s3}/{day}"
    try:
        r = requests.get(f"{base}/catalog.xml", timeout=timeout)
    except requests.Timeout as e:
        log.warning("THREDDS catalog %s/%s/%s: %s", code, s3, day, e)
        raise FeedUnreachable(f"no answer in {timeout} s") from e
    except requests.RequestException as e:
        log.warning("THREDDS catalog %s/%s/%s: %s", code, s3, day, e)
        raise FeedUnreachable("could not connect") from e
    if r.status_code == 404:
        return []
    if r.status_code != 200:
        log.warning("THREDDS catalog %s/%s/%s: HTTP %s", code, s3, day,
                    r.status_code)
        raise FeedUnreachable(f"HTTP {r.status_code}")
    names = sorted(set(_CAT_RE.findall(r.text)))
    return [(n, f"{THREDDS}/fileServer/nexrad/level3/{code}/{s3}/{day}/{n}")
            for n in names]


# The same Level III feed, as Unidata also writes it to AWS (keyless): what a
# day THREDDS lists nothing for is looked up in. THREDDS keeps a directory
# for what it was set up to keep, and the bucket keeps everything the LDM
# feed brings -- the TDWR products and the storm-attribute ones among it.
AWS_L3 = "https://unidata-nexrad-level3.s3.amazonaws.com"
_AWS_KEY_RE = re.compile(r"<Key>([A-Z0-9]{3})_([A-Z0-9]{3})_(\d{4})_(\d\d)_"
                         r"(\d\d)_(\d\d)_(\d\d)_(\d\d)</Key>")


def _aws_day_files(code, icao, day, timeout=30, max_pages=4):
    """[(filename, url)] for one UTC day from the AWS copy, oldest -> newest,
    named the way THREDDS names them so the cache and _parse_valid treat the
    two alike. Scans in the same minute (a TDWR scans every minute or so)
    keep the last. [] on any failure: this is only ever a second opinion."""
    s3 = site3(icao)
    prefix = f"{s3}_{code}_{day[:4]}_{day[4:6]}_{day[6:8]}"
    got = {}
    token = None
    for _ in range(max_pages):
        params = {"list-type": "2", "prefix": prefix}
        if token:
            params["continuation-token"] = token
        r = requests.get(AWS_L3, params=params, timeout=timeout)
        if r.status_code != 200:
            break
        for m in _AWS_KEY_RE.finditer(r.text):
            site, prod, y, mo, d, hh, mm, _ss = m.groups()
            fname = f"Level3_{site}_{prod}_{y}{mo}{d}_{hh}{mm}.nids"
            got[fname] = f"{AWS_L3}/{m.group(0)[5:-6]}"
        t = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>",
                      r.text)
        if not t:
            break
        token = t.group(1)
    return sorted(got.items())


def _second_opinion(code, icao, day):
    try:
        return _aws_day_files(code, icao, day)
    except Exception as e:                               # noqa: BLE001
        log.info("AWS Level III listing %s/%s/%s: %s", code, site3(icao),
                 day, e)
        return []


def recent_nexrad_files(icao, code, n, max_days=4):
    """The N most recent NIDS files for one site+product, oldest -> newest,
    walking back day by day until the count is met (a 200-image loop spans
    two calendar days; a quiet product may not have produced for several).

    The walk stops at the first listing THREDDS fails: a feed that is down
    for today is down for yesterday too, and every step of the walk is
    another timeout. With nothing listed yet that raises FeedUnreachable;
    with some days already listed, the loop is what they hold.

    A day THREDDS answers with nothing (no directory) is asked of the AWS
    copy of the same feed (_aws_day_files): that is where a TDWR's products
    and the storm attributes are when THREDDS does not keep them."""
    now = datetime.now(timezone.utc)
    files = []
    for back in range(max_days):
        day = (now - timedelta(days=back)).strftime('%Y%m%d')
        try:
            got = _day_files(code, icao, day)
        except FeedUnreachable:
            if not files:
                raise
            break
        if not got:
            got = _second_opinion(code, icao, day)
        files = got + files
        if len(files) >= n:
            break
    return files[-n:]


# Products that can simply stop producing while nothing is happening. Any
# other product with no files in four days means the radar (or its feed) is
# down, and the status message says which.
_IDLE_PRODUCTS = ("OHA", "DTA")


def _no_files_note(icao, code):
    """What to tell the reader when THREDDS lists no recent files."""
    if code in _IDLE_PRODUCTS:
        return (f"no recent {code} files for {icao} — the product may be "
                "idle at this site")
    return (f"no {code} files for {icao} in four days — the radar may be "
            "down; its status message (!) says why")


def _no_product_note(icao, code):
    """Why radar `icao` has no product `code` (site_product said None)."""
    if is_tdwr(icao):
        return (f"{icao} is a TDWR -- single-polarization, and it makes no "
                f"{code}. It has reflectivity tilts 1-3 (tilt 4 is its "
                "long-range scan), velocity tilts 1-3 and the VWP")
    return f"{code} is a TDWR product; {icao} is a WSR-88D"


def download_nids(url, fname, icao, code, timeout=60):
    """One NIDS file into the cache; an already-cached file is not refetched.
    Returns the local path."""
    d = _cache_dir(icao, code)
    path = os.path.join(d, fname)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    tmp = path + ".part"
    with open(tmp, 'wb') as f:
        f.write(r.content)
    os.replace(tmp, path)
    _prune_cache(d)
    return path


# A write killed partway (a lane stopped mid-render, a dropped download)
# leaves its temp file behind, and nothing renames it later. Older than this,
# nobody is still writing it.
_STALE_TEMP_S = 10 * 60
_TEMP_SUFFIXES = ('.part', '.tmp.png')


# nexrad_tools.layer_paths, then nexrad_overlay.paths
_LAYER_SUFFIXES = (".clear.png", ".idx.png", ".ov.json", ".key.png")


def _prune_cache(d, keep=260, suffix='.nids', protect=()):
    """A 200-frame loop plus headroom; beyond that the oldest files go.

    `suffix` is what the directory holds: the NIDS dirs keep .nids, the
    panel dirs keep .png. It used to be .nids everywhere, and the panel
    dirs hold nothing else, so every panel prune was a no-op and a site
    left on screen grew its frame cache by a megabyte a scan for good.
    `protect` names files the caller has just handed out (a replayed loop
    whose oldest frames were rendered yesterday) and are never removed.
    Temp files a killed write left behind go once they are stale."""
    try:
        names = os.listdir(d)
    except OSError:
        return
    keepers = {os.path.abspath(p) for p in protect}
    now = time.time()
    entries = []
    for f in names:
        path = os.path.join(d, f)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue                      # gone already (another lane)
        if f.endswith(_TEMP_SUFFIXES):
            if now - mtime > _STALE_TEMP_S:
                with contextlib.suppress(OSError):
                    os.remove(path)
            continue
        if f.endswith(_LAYER_SUFFIXES):
            # A frame's threshold layers are not frames: they go with it.
            frame = f[:-len(next(x for x in _LAYER_SUFFIXES
                                 if f.endswith(x)))] + ".png"
            if frame not in names and now - mtime > _STALE_TEMP_S:
                with contextlib.suppress(OSError):
                    os.remove(path)
            continue
        if f.endswith(suffix):
            entries.append((mtime, f))
    entries.sort()
    for _, f in entries[:-keep]:
        path = os.path.join(d, f)
        if os.path.abspath(path) in keepers:
            continue
        with contextlib.suppress(OSError):
            os.remove(path)
        if f.endswith(".png"):
            for x in _LAYER_SUFFIXES:
                with contextlib.suppress(OSError):
                    os.remove(path[:-4] + x)


def _parse_valid(fname):
    m = re.search(r'_(\d{8})_(\d{4})\.nids$', fname)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M').replace(
        tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Decode: one NIDS file -> the mesh a PPI needs (or the VAD table, or an
# honest "empty").
# --------------------------------------------------------------------------
MS_TO_KT = 1.0 / 0.514444     # exact: 1 kt = 1852 m / 3600 s


def _range_fold_level(mapper, thresholds):
    """The raw data level a product uses for range-folded gates, or None
    for a product that has none.

    MetPy knows which level it is -- each of these mappers sends it to its
    RANGE_FOLD, which is NaN, indistinguishable from "no return" once
    decoded -- so this reads the same facts off the same classes. By class
    NAME, so a MetPy that moves its mappers between modules costs the purple
    and never the decode."""
    name = type(mapper).__name__
    if name == 'DigitalVelMapper':
        # N0G/N1G (154), N2U/N3U (99): 0 is below threshold, 1 is folded.
        return 1
    if name == 'DigitalHMCMapper':
        # HHC (177): level 150 is class 15, "range folded".
        return 150
    if name == 'GenericDigitalMapper':
        # The dual-pol tilts (159/161/163): level 1 is folded whenever the
        # product declares two leading flag levels; DTA declares one.
        try:
            return 1 if int(thresholds[6]) > 1 else None
        except (TypeError, ValueError, IndexError):
            return None
    if name == 'LegacyMapper':
        # SRM (56): the threshold table names its RF level.
        labels = list(getattr(mapper, 'labels', None) or [])
        return labels.index('RF') if 'RF' in labels else None
    return None


def read_level3(path):
    """Decode one Level III file.

    Returns a dict: kind='radial' carries az edges (deg), range edges (km),
    a masked 2-D field, elevation angle and valid time; kind='empty' means
    the product genuinely has nothing to draw (OHA with no rain in the last
    hour ships only a text packet); kind='vad' carries the parsed VAD table.
    """
    f = Level3File(path)
    valid = f.metadata.get('vol_time') or f.metadata.get('prod_time')
    if valid is not None and valid.tzinfo is None:
        valid = valid.replace(tzinfo=timezone.utc)
    el = f.metadata.get('el_angle')
    pd = getattr(f, 'prod_desc', None)
    out = dict(valid=valid, el=el, lat=getattr(f, 'lat', None),
               lon=getattr(f, 'lon', None),
               vcp=getattr(pd, 'vcp', None), op_mode=getattr(pd, 'op_mode', None))

    if f.prod_desc.prod_code == 48:                      # NVW
        out.update(kind='vad', levels=parse_vad_pages(f.tab_pages))
        return out

    pkt = None
    for page in (f.sym_block or []):
        for pk in page:
            if isinstance(pk, dict) and 'data' in pk and 'start_az' in pk:
                pkt = pk
    if pkt is None:
        out.update(kind='empty')
        return out

    raw = np.asarray(pkt['data'])
    data = np.asarray(f.map_data(raw), dtype=float)
    rf = None
    level = _range_fold_level(f.map_data, getattr(f, 'thresholds', None))
    if level is not None and raw.shape == data.shape:
        rf = raw == level
    if getattr(f.map_data, 'units', None) == 'm/s':
        # Digital velocity (N0G/N1G = product 154, N2U/N3U = 99): MetPy's
        # DigitalVelMapper decodes meters per second, and this page draws
        # velocity on a knots scale like NEXLAB. Unconverted, a 70 kt gate
        # painted in the 30-40 kt bin -- every couplet read at half strength,
        # and flipping to SRM (legacy product 56, already knots) on the same
        # scan seemed to double the speeds. The product header's own max/min
        # are in knots, which is how this was caught and how it is tested.
        data = data * MS_TO_KT
    if f.prod_desc.prod_code == 172:
        # DTA (digital storm total): MetPy's generic digital mapper hands back
        # the raw count, which is hundredths of an inch -- the header's own
        # 'max' reads 5.0 over a field whose largest value is 500.
        data = data * 0.01
    if data.ndim == 3:
        # EET ships two planes per radial (tops + the "topped" flag);
        # the first plane is the picture.
        data = data[0]
    az = np.array(list(pkt['start_az']) + [pkt['end_az'][-1]], dtype=float)
    rng = np.linspace(0, float(f.max_range), data.shape[-1] + 1)
    data = np.ma.masked_invalid(data)
    # `rf`: which gates were range folded (a bool array shaped like `data`),
    # or None for a product that never folds.
    out.update(kind='radial', az=az, rng=rng, data=data,
               rf=rf if rf is not None and rf.any() else None)
    return out


# The product description block's operational mode (ICD 2620001, table V).
_OP_MODES = {0: "maintenance", 1: "clear air", 2: "precip"}


def vcp_text(vcp, op_mode=None):
    """'VCP 212 (precip)' for the data bar, or '' when the header does not
    say. The VCP is what the radar is doing -- how many tilts, how fast it
    comes round -- and it is the first thing a reader checks when a loop's
    cadence or a tilt's angle looks wrong."""
    try:
        n = int(vcp)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    mode = _OP_MODES.get(op_mode) if op_mode is not None else None
    return f"VCP {n} ({mode})" if mode else f"VCP {n}"


# --------------------------------------------------------------------------
# Level II: a sweep read off a volume's cache file (nexrad_l2) into the same
# dict read_level3 gives, so render_ppi draws either without knowing which.
# --------------------------------------------------------------------------
class L2Job:
    """One Level II sweep to draw: the volume and what to read from it.
    render_ppi takes one wherever it takes a NIDS path. The decode happens
    when the frame is drawn -- in the lane's fork workers too -- from records
    already on disk (panel() fetched them first), one moment of one cut."""

    def __init__(self, volume, moment, tilt, motion=None, el=None):
        self.volume = volume
        self.moment = moment
        # None for a column product (ET, VIL, ...), made off the whole volume.
        self.tilt = None if tilt is None else float(tilt)
        # SRV's storm motion (nexrad_l2_analysis.Motion), resolved once per
        # lane so every frame of a loop takes out the same one.
        self.motion = motion
        # The cut itself, when the tilt comes round more than once in the
        # volume (SAILS): None reads the first (choose_cut's).
        self.el = el

    def __repr__(self):
        t = "vol" if self.tilt is None else f"{self.tilt:g}"
        if self.el is not None:
            t += f" cut {self.el}"
        return f"L2Job({os.path.basename(self.volume.path)}, {self.moment}, {t})"

    def decoded(self):
        why = ""
        if self.moment in L2_ANALYSIS:
            import nexrad_l2_analysis
            sw, why = nexrad_l2_analysis.product_sweep(
                self.volume, self.moment, self.tilt, motion=self.motion,
                when=self.volume.ref.valid if self.volume.ref else None,
                el=self.el)
        elif self.el is not None:
            sw = self.volume.read_cut(self.el, self.moment)
        else:
            sw = self.volume.read_sweep(self.moment, self.tilt)
        if sw is None:
            return dict(kind='empty', valid=None, el=None, lat=None,
                        lon=None, vcp=None, op_mode=None, why=why)
        return l2_decoded(sw)


# The Level II codes made here from the base data rather than read off it.
L2_ANALYSIS = nexrad_l2.SWEEP_PRODUCTS + nexrad_l2.VOLUME_PRODUCTS


def l2_base(moment):
    """The moment a Level II code's cut is chosen by: DV and SRV are made
    from the velocity cut."""
    return "VEL" if moment in nexrad_l2.SWEEP_PRODUCTS else moment


# Clear-air VCPs; everything else the radar runs is a precipitation mode.
_CLEAR_AIR_VCPS = (31, 32, 35)


def l2_decoded(sw):
    """read_level3's dict for a nexrad_l2.Sweep. Velocity and width go to
    knots (the page's velocity scale); the gates are the radar's own, never
    recombined, so a super-res cut draws at 0.5 deg x 250 m."""
    data = sw.values()
    if sw.moment in ("VEL", "SW", "DV", "SRV"):
        data = data * np.float32(MS_TO_KT)
    rf = sw.fold()
    bar = sw.resolution
    if sw.moment in ("VEL", "DV", "SRV") and np.isfinite(sw.nyquist_ms):
        bar += f"  ·  Vn {sw.nyquist_ms * MS_TO_KT:.0f} kt"
    if sw.derived:
        bar += f"  ·  {sw.derived}"
    op = None
    if sw.vcp:
        op = 1 if sw.vcp in _CLEAR_AIR_VCPS else 2
    return dict(kind='radial', az=sw.az_edges().astype(float),
                rng=sw.range_edges_km().astype(float),
                data=np.ma.masked_invalid(data),
                rf=rf if rf.any() else None,
                el=None if sw.moment in nexrad_l2.VOLUME_PRODUCTS
                else sw.elevation, valid=sw.t0,
                lat=sw.lat if np.isfinite(sw.lat) else None,
                lon=sw.lon if np.isfinite(sw.lon) else None,
                vcp=sw.vcp or None, op_mode=op, bar=bar)


class NowcastJob(L2Job):
    """A nowcast lead to draw (nexrad_nowcast): its radial dict is made
    before the loop is rendered and rides into the fork workers."""

    def __init__(self, radial):
        super().__init__(None, "NOWC", None)
        self.radial = radial

    def __repr__(self):
        v = self.radial.get("valid")
        return f"NowcastJob({v.isoformat() if v else '?'})"

    def decoded(self):
        return self.radial


def decode_source(src):
    """A NIDS path (Level III) or an L2Job (Level II), decoded."""
    if isinstance(src, L2Job):
        return src.decoded()
    return read_level3(src)


_VAD_ROW = re.compile(
    r'^\s*(\d{3})\s+(-?[\d.]+|NA)\s+(-?[\d.]+|NA)\s+(-?[\d.]+|NA)\s+'
    r'(\d{3})\s+(\d{3})')


def parse_vad_pages(tab_pages):
    """The NVW tabular block -> [(alt_kft, dir_deg, spd_kt), ...], one entry
    per reported altitude (duplicates keep the last report)."""
    levels = {}
    for page in (tab_pages or []):
        text = page if isinstance(page, str) else ''.join(page)
        for line in text.splitlines():
            m = _VAD_ROW.match(line)
            if not m:
                continue
            alt_kft = int(m.group(1)) / 10.0             # hundreds of ft
            levels[alt_kft] = (float(m.group(5)), float(m.group(6)))
    return sorted((alt, d, s) for alt, (d, s) in levels.items())


# --------------------------------------------------------------------------
# Render: the PPI frame. Azimuthal equidistant centered on the radar, so a
# range gate paints at its true ground distance; counties/states/roads and
# the WWA polygons all arrive through PlateCarree transforms and cartopy
# reprojects them onto the site view.
# --------------------------------------------------------------------------
NM_M = 1852.0                                # meters per nautical mile
MAP_RECT = (0.03, 0.115, 0.94, 0.775)
WWA_BAND_FRAC = 0.075
WWA_BAND_GAP = 0.008


def nexrad_map_layout(reserve_band):
    """Same contract as radar_mrms.wwa_map_layout: (map_rect, legend_box or
    None), the hazard key's band carved out of the map's height fraction."""
    x0, y0, w, h = MAP_RECT
    if not reserve_band:
        return [x0, y0, w, h], None
    rect = [x0, y0 + WWA_BAND_FRAC, w, h - WWA_BAND_FRAC]
    box = [x0, y0, w, WWA_BAND_FRAC - WWA_BAND_GAP]
    return rect, box


def _degree_extent(lat, lon, radius_km):
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * max(0.2, math.cos(math.radians(lat))))
    return [lon - dlon, lon + dlon, lat - dlat, lat + dlat]


def _draw_range_rings(ax, max_km):
    """COD's 50/100 NMI rings plus the product's own range limit, and the
    site cross at center."""
    th = np.linspace(0, 2 * np.pi, 361)
    for nmi in (50, 100):
        r = nmi * NM_M
        if r >= max_km * 1000:
            continue
        ax.plot(r * np.sin(th), r * np.cos(th), color=GLASS_ACCENT, lw=0.7,
                alpha=0.55, zorder=11.5)
        ax.text(0, r, f"{nmi} NMI", color=GLASS_ACCENT, fontsize=7,
                ha='center', va='bottom', alpha=0.85, zorder=11.5,
                path_effects=[pe.withStroke(linewidth=2, foreground='black')])
    r = max_km * 1000
    ax.plot(r * np.sin(th), r * np.cos(th), color=GLASS_ACCENT, lw=1.0,
            alpha=0.35, zorder=11.5)
    ax.plot([0], [0], marker='+', color=GLASS_ACCENT, ms=10, mew=1.6, zorder=12.5)


STYLES = ("simple", "tv")


# --------------------------------------------------------------------------
# Smoothing (the rail's Smooth switch): GR2Analyst's "smoothed" look. The
# gates are resampled onto the frame's own pixels, each pixel the bilinear
# blend of the four gate CENTERS around it, and colored after -- values are
# blended, never colors, so every pixel is a color off the product's table.
# --------------------------------------------------------------------------
_SMOOTH_ROWS = 160          # pixel rows per pass: bounds the temporaries


def smooth_gates(az_edges, rng_edges_km, data, xlim, ylim, nx, ny, rf=None):
    """(image, rf_image): the radial field resampled onto an ny x nx grid of
    pixel centers over `xlim` x `ylim` (meters on the site's azimuthal-
    equidistant plane, where render_ppi puts gate (r, az) at r sin az,
    r cos az), row 0 at the BOTTOM (imshow origin='lower').

    A pixel is echo where at least half of its bilinear footprint is: the
    blend is over the valid neighbors only, and a pixel whose valid weight is
    under 0.5 stays empty. An echo's edge therefore runs where the flat draw
    put it -- halfway between a gate and its empty neighbor -- with the
    stair-steps rounded off, and no value leaks past it. Radials more than
    1.6 spacings apart (missing ones, a sector) are not blended across. `rf`
    (range folded, bool like `data`) is resampled by the same rule and comes
    back as a masked array of ones, or None."""
    az_edges = np.asarray(az_edges, dtype=np.float64)
    rng = np.asarray(rng_edges_km, dtype=np.float64) * 1000.0
    vals = np.ma.getdata(data).astype(np.float32)
    bad = np.ma.getmaskarray(data) | ~np.isfinite(vals)
    n_az, n_rg = vals.shape
    # radial centers, wrap-safe (Level III radials start anywhere on the
    # circle), sorted, with one ghost at each end for the wrap
    a0, a1 = az_edges[:-1], az_edges[1:]
    width = (a1 - a0) % 360.0
    cen = (a0 + 0.5 * width) % 360.0
    order = np.argsort(cen, kind="stable")
    cs = cen[order]
    cs = np.concatenate(([cs[-1] - 360.0], cs, [cs[0] + 360.0]))
    rows = np.concatenate(([order[-1]], order, [order[0]]))
    gap = np.diff(cs)
    med = float(np.median(gap[gap > 0])) if (gap > 0).any() else 360.0
    step_ok = gap <= 1.6 * med
    dr = float(rng[1] - rng[0])
    r_c0 = float(rng[0]) + 0.5 * dr
    r_max = float(rng[-1])

    xs = (np.arange(nx, dtype=np.float64) + 0.5) / nx * (xlim[1] - xlim[0]) \
        + xlim[0]
    ys = (np.arange(ny, dtype=np.float64) + 0.5) / ny * (ylim[1] - ylim[0]) \
        + ylim[0]
    out = np.zeros((ny, nx), dtype=np.float32)
    keep = np.zeros((ny, nx), dtype=bool)
    rf_keep = np.zeros((ny, nx), dtype=bool) if rf is not None else None
    rf = None if rf is None else np.asarray(rf, dtype=bool)
    for y0 in range(0, ny, _SMOOTH_ROWS):
        yy = ys[y0:y0 + _SMOOTH_ROWS, None]
        xx = xs[None, :]
        r = np.hypot(xx, yy)
        near = r <= r_max
        if not near.any():
            continue
        r = r[near]
        az = np.degrees(np.arctan2(np.broadcast_to(xx, near.shape)[near],
                                   np.broadcast_to(yy, near.shape)[near])) % 360.0
        # range: the gate centers either side
        fr = (r - r_c0) / dr
        j0 = np.floor(fr).astype(np.int64)
        tr = (fr - j0).astype(np.float32)
        # azimuth: the radial centers either side (ghosts wrap the circle)
        i = np.clip(np.searchsorted(cs, az, side="right") - 1, 0, len(cs) - 2)
        span = cs[i + 1] - cs[i]
        ta = np.where(span > 0, (az - cs[i]) / np.where(span > 0, span, 1.0),
                      0.0).astype(np.float32)
        joined = step_ok[i]
        # across a gap each side keeps only its own half-width
        wl = np.where(joined, 1.0 - ta,
                      (az - cs[i] <= 0.5 * med).astype(np.float32))
        wu = np.where(joined, ta,
                      (cs[i + 1] - az <= 0.5 * med).astype(np.float32))
        rl, ru = rows[i], rows[i + 1]
        num = np.zeros(r.shape, dtype=np.float32)
        den = np.zeros(r.shape, dtype=np.float32)
        rf_den = np.zeros(r.shape, dtype=np.float32) if rf is not None else None
        for jj, wr in ((j0, 1.0 - tr), (j0 + 1, tr)):
            inside = (jj >= 0) & (jj < n_rg)
            jc = np.clip(jj, 0, n_rg - 1)
            for rr, wa in ((rl, wl), (ru, wu)):
                w = (wr * wa).astype(np.float32)
                ok = inside & ~bad[rr, jc]
                wk = np.where(ok, w, 0.0)
                num += wk * np.where(ok, vals[rr, jc], 0.0)
                den += wk
                if rf is not None:
                    rf_den += np.where(inside & rf[rr, jc], w, 0.0)
        got = den >= 0.5
        blk = np.zeros(near.shape, dtype=np.float32)
        blk[near] = np.where(got, num / np.maximum(den, 1e-6), 0.0)
        out[y0:y0 + _SMOOTH_ROWS] = blk
        kb = np.zeros(near.shape, dtype=bool)
        kb[near] = got
        keep[y0:y0 + _SMOOTH_ROWS] = kb
        if rf is not None:
            kr = np.zeros(near.shape, dtype=bool)
            kr[near] = (rf_den >= 0.5) & ~got
            rf_keep[y0:y0 + _SMOOTH_ROWS] = kr
    image = np.ma.masked_array(out, mask=~keep)
    rf_image = None
    if rf_keep is not None and rf_keep.any():
        rf_image = np.ma.masked_array(np.ones((ny, nx), dtype=np.float32),
                                      mask=~rf_keep)
    return image, rf_image


def _axes_pixels(fig, ax, dpi):
    """(nx, ny): how many pixels the axes box is at `dpi`."""
    pos = ax.get_position()
    w_in, h_in = fig.get_size_inches()
    return (max(1, int(round(pos.width * w_in * dpi))),
            max(1, int(round(pos.height * h_in * dpi))))


def render_ppi(nids_path, icao, code, out_path, wwa=True, wwa_alerts=None,
               counties=True, style="simple", dpi=140, view_km=None,
               threshold=None, aspect=1.0, pane_h=None, layers_to=None,
               overlay_to=None, vector_map=False, smooth=False):
    """One NIDS file -> one PPI frame.

    style 'simple' (the default — Evan: "just keep the bottom bar, all the
    info is there"): the picture IS the product. The map runs full-bleed to
    the canvas, the COD-style data bar along its foot carries everything the
    broadcast banner would have said, a slim scale rides inside the right
    edge, and none of the plate chrome comes along — no banner, no textured
    margin background, no emblem, no hazard-key band (the live hazard count
    stays in the bar's text).

    `threshold` is the reader's floor, in the product's own unit: gates
    below it come off the picture (clear-air returns and bugs under a dBZ
    floor, the near-zero wash under a velocity one, non-met targets under a
    CC one). Velocity is thresholded on its magnitude, so both colors of a
    couplet survive. The HHC classes and the VWP are not a scale and ignore
    it (THRESHOLD_KEYS).

    `aspect` (simple style) draws the frame wider than tall, width over
    height: the SAME north-south span as the square frame, and aspect times
    the east-west span. The echoes stay exactly the size they were on
    screen; the map simply carries on sideways where the pane used to be
    black (Evan: "make the view of the map wider", as Supercell Wx does).
    The canvas keeps the square's pixel count (sqrt(aspect) wider, taller
    by 1/sqrt), so a wide frame costs what a square one did.

    `pane_h` (simple style) draws the frame FOR a pane that tall, in screen
    pixels -- the Charts page's pane look (fb_pane), for the same reason: a
    1150 px frame shrunk 3x into a quad pane took every city name, shield
    and line down with it, and more ground or more pixels does not fix
    that. The figure gets the pane's inches at 96 px/in, so a point of type
    is a point on screen, and twice its pixels, so a 2x zoom stays sharp.

    `layers_to` (simple style, a frame path) also writes the two layers the
    GUI thresholds with (nexrad_tools.layer_paths): the SAME figure saved
    again with the echoes hidden, and once more with nothing but the echoes,
    each gate painted its color bin's index. A floor is then a pixel swap in
    the viewer -- every pixel whose bin is under it takes the echo-free
    frame's pixel -- and changing it re-renders nothing. The extra saves
    reuse the drawn figure (~10% of a render).

    `overlay_to` (simple style, a frame path) keeps out of the PNG
    everything that should hold its size on screen -- the warning polygons
    and their chips, city names and dots, route shields, the range rings,
    the color scale and the data bar -- and writes it beside the frame as
    data (nexrad_overlay) for the viewer to draw at any zoom. The map then
    runs under the strip the bar takes, since the viewer pins the bar to
    the foot of the pane rather than the foot of the picture.

    `vector_map` (with overlay_to) takes the map's line work out of the
    PNG too -- county and state lines, coasts, roads -- and writes it, with
    the gazetteer's towns on the frame, as a map layer every frame of the
    same window shares (nexrad_overlay.write_basemap): the pane draws the
    lines at their own width at any zoom and names more towns as it
    closes in. Terrain, water fills and the echoes stay in the picture.

    `smooth` (the rail's Smooth switch) draws the gates resampled onto the
    frame's own pixels (smooth_gates) instead of as one flat block each:
    GR2Analyst's smoothed look. The values are blended, then colored, and
    the threshold layers are saved off the same resampled field, so the
    viewer's floor and hover read what the picture shows. HHC is classes
    and stays blocky.

    style 'tv': the broadcast plate the rest of the suite ships — glass
    header, margin colorbar, the hazard key band, the dynamic background."""
    simple = style != "tv"
    icao = icao.upper()
    name, st, slat, slon = SITES[icao]
    decoded = decode_source(nids_path)
    lat = decoded.get('lat') or slat
    lon = decoded.get('lon') or slon
    pstyle = product_style(code)

    # Display window: the product's own range, capped at 300 km — NEXLAB's
    # local view. Super-res reflectivity carries data to 460 km, but framed
    # at that radius the weather is a patch in the middle of the plate; the
    # far gates are clipped by the axes, exactly as COD crops them.
    # `view_km` may be dictated by the caller so that every frame of a loop
    # draws the same window. It has to be: a file with no radial packet has no
    # range to read and falls back to the 230 km below, and a loop that mixes
    # that with its neighbours' 300 km is the same 1150 px showing different
    # ground. Nobody could see it while each frame was shown whole; a shared
    # zoom lands the odd frame somewhere else entirely.
    #
    # The range-limit ring is the PRODUCT'S reach either way, never the
    # window. Drawn at a dictated window it was a circle inscribed in the
    # frame, touching all four edges, on every panel frame and on no CLI
    # frame of the same scan -- a ring that looked like a range mark and was
    # neither COD's 50/100 NMI nor the product's limit.
    max_km = 230.0
    if decoded['kind'] == 'radial':
        max_km = float(decoded['rng'][-1])
    if view_km is None:
        view_km = min(max_km, 300.0)
    aspect = max(1.0, float(aspect or 1.0)) if simple else 1.0
    half_w = view_km * aspect
    half_h = view_km
    extent_deg = _degree_extent(lat, lon, half_w)

    proj = ccrs.AzimuthalEquidistant(central_longitude=lon, central_latitude=lat)
    fig_w = 10.0
    overlay = simple and bool(overlay_to)
    pieces = {}                    # what each drawing step added (overlay)
    if simple:
        # Full bleed: the axes ARE the canvas. The figure gets the data
        # bar's height back on top of the square, so when draw_on_axes
        # grows the y-range downward for its band the picture itself still
        # fills a 10x10 square instead of letterboxing.
        wwa_legend_box = None
        fig = plt.figure(figsize=(fig_w, fig_w), facecolor='black')
        # The bar's height is the SQUARE frame's: default_h_in grows with
        # width, and a wide frame would otherwise wear a fatter strip.
        bar_in = fb_databar.default_h_in(fig) if fb_databar else 0.0
        pic_w = fig_w * math.sqrt(aspect)
        pic_h = fig_w / math.sqrt(aspect)
        if pane_h:
            pic_h = max(3.0, min(pic_h, float(pane_h) / PANE_SCREEN_DPI))
            pic_w = pic_h * aspect
            bar_in = min(bar_in, 0.20)
            dpi = 2 * PANE_SCREEN_DPI
        fig.set_size_inches(pic_w, pic_h + bar_in)
        if overlay:
            # Display coordinates ARE the frame's pixels: the overlay is read
            # back off the laid-out figure (nexrad_overlay.Collector).
            fig.set_dpi(dpi)
        ax = fig.add_axes([0.0, 0.0, 1.0, 1.0], projection=proj)
    else:
        map_rect, wwa_legend_box = nexrad_map_layout(wwa and _HAVE_WWA)
        # The PPI is square (equal x/y range), so size the figure so the
        # axes box is square too: fig_w * frac_w == fig_h * frac_h. GeoAxes
        # would letterbox a wrong box rather than distort, but the frame
        # should be tight.
        fig_h = fig_w * map_rect[2] / map_rect[3]
        fig = plt.figure(figsize=(fig_w, fig_h), facecolor='black')
        ax = fig.add_axes(map_rect, projection=proj)
    ax.set_xlim(-half_w * 1000.0, half_w * 1000.0)
    ax.set_ylim(-half_h * 1000.0, half_h * 1000.0)
    if overlay and bar_in > 0:
        # The viewer pins the data bar to the foot of the PANE, so the frame
        # carries map rather than an empty band where the strip goes: the
        # window reaches the bar's height further south, and everything that
        # showed above the strip still does.
        band_m = 2.0 * half_h * 1000.0 * bar_in / pic_h
        ax.set_ylim(-half_h * 1000.0 - band_m, half_h * 1000.0)
        if half_h + band_m / 1000.0 > half_w:
            extent_deg = _degree_extent(lat, lon, half_h + band_m / 1000.0)
    ax.set_facecolor(MAP_BG)
    draw_radar_terrain(ax)

    data_mesh = None               # the thresholdable echoes (see layers_to)
    if decoded['kind'] == 'radial':
        az = np.deg2rad(decoded['az'])
        rng_m = decoded['rng'] * 1000.0
        x = rng_m[None, :] * np.sin(az)[:, None]
        y = rng_m[None, :] * np.cos(az)[:, None]
        data = decoded['data']
        if threshold is not None and pstyle['key'] in THRESHOLD_KEYS:
            if pstyle['key'] == 'vel':
                data = np.ma.masked_where(np.abs(data) < float(threshold),
                                          data)
            else:
                data = np.ma.masked_less(data, float(threshold))
        rf = decoded.get('rf')
        smoothed = bool(smooth) and pstyle['key'] != 'hhc'
        if smoothed:
            xlim, ylim = ax.get_xlim(), ax.get_ylim()
            nx, ny = _axes_pixels(fig, ax, dpi)
            img, rf_img = smooth_gates(decoded['az'], decoded['rng'], data,
                                       xlim, ylim, nx, ny, rf=rf)
            extent = (xlim[0], xlim[1], ylim[0], ylim[1])
            data_mesh = ax.imshow(img, cmap=pstyle['cmap'],
                                  norm=pstyle['norm'], extent=extent,
                                  origin='lower', interpolation='nearest',
                                  transform=proj, zorder=1.5)
            if rf_img is not None:
                ax.imshow(rf_img, cmap=ListedColormap([RANGE_FOLD_COLOR]),
                          vmin=0.0, vmax=2.0, extent=extent, origin='lower',
                          interpolation='nearest', transform=proj,
                          zorder=1.5)
            # (the GeoAxes keeps its window; imshow would fit it to the image)
            ax.set_xlim(*xlim)
            ax.set_ylim(*ylim)
            rf = None
        elif pstyle['key'] == 'hhc':
            colors = ['#00000000'] + [c for _, c in HHC_CLASSES.values()]
            cmap = ListedColormap(colors)
            norm = BoundaryNorm(np.arange(len(colors) + 1) - 0.5, cmap.N)
            ax.pcolormesh(x, y, np.ma.round(data), cmap=cmap, norm=norm,
                          shading='flat', zorder=1.5)
        else:
            data_mesh = ax.pcolormesh(x, y, data, cmap=pstyle['cmap'],
                                      norm=pstyle['norm'], shading='flat',
                                      zorder=1.5)
        if rf is not None:
            # Painted, not left blank: a folded sector is a place the radar
            # could not measure, and transparent it reads as a place with
            # nothing in it. Its gates are masked in `data`, so the two
            # meshes never overlap.
            ax.pcolormesh(x, y, np.ma.masked_where(~rf, np.ones(rf.shape)),
                          cmap=ListedColormap([RANGE_FOLD_COLOR]),
                          vmin=0.0, vmax=2.0, shading='flat', zorder=1.5)
    else:
        box = dict(boxstyle='round,pad=0.6', facecolor='#0b1016',
                   edgecolor=GLASS_ACCENT, alpha=0.92)
        why = decoded.get('why') or ("the product is idle "
                                     "(no precipitation in its window)")
        ax.text(0.5, 0.62, "No data to draw\n" + textwrap.fill(why, 48),
                transform=ax.transAxes, ha='center', color='white',
                fontsize=12, fontweight='bold', bbox=box, zorder=40,
                linespacing=1.6)

    if counties:
        _add_counties(ax, extent_deg)
    if _HAVE_THEME:
        _add_frost_map_features(ax, res='50m', states=True, borders=True)
        if simple:
            # No frame: the map edge IS the image edge, and a cyan border
            # would be the theme sneaking back in.
            for sp in ax.spines.values():
                sp.set_visible(False)
        else:
            _style_map_frame(ax, color=GLASS_ACCENT, lw=2.0)
        snap = _artists(ax)
        draw_us_overlays(ax, extent_deg, z_lift=rm._REF_Z_LIFT)
        pieces["us"] = _added(ax, snap)
    snap = _artists(ax)
    _draw_range_rings(ax, max_km)
    pieces["rings"] = _added(ax, snap)

    n_wwa = 0
    if wwa and _HAVE_WWA:
        alerts = wwa_alerts
        if alerts is None:
            try:
                alerts, _ = wwa_overlay.fetch_alerts(extent_deg, winter=True,
                                                     tiers=WWA_TIERS)
            except Exception as e:                       # noqa: BLE001
                log.warning("WWA fetch failed (%s); rendering without.", e)
                alerts = []
        snap = _artists(ax)
        try:
            # Simple keeps the polygons and drops the key band — the live
            # hazard count still rides the data bar's text.
            # Rims only (Evan, 2026-09-29): a fill or hatch over the
            # echoes shifts the colors they are read by.
            n_wwa = wwa_overlay.draw_alerts(
                ax, alerts, extent_deg, legend=not simple, zorder=12.0,
                accent=GLASS_ACCENT, legend_box=wwa_legend_box, fill=False)
        except Exception as e:                           # noqa: BLE001
            log.warning("WWA draw failed: %s", e)
        pieces["wwa"] = _added(ax, snap)
        pieces["alerts"] = alerts

    valid = decoded.get('valid')
    if valid is None and not isinstance(nids_path, L2Job):
        valid = _parse_valid(os.path.basename(nids_path))
    vstr = valid.strftime('%Y-%m-%d %H:%M UTC') if valid else 'valid time n/a'
    el = decoded.get('el')
    el_str = f" {el:.1f}°" if isinstance(el, (int, float)) and el else ""
    place = f"{name}, {st}" if st else name
    title_top = f"NEXRAD {icao} {place} — {pstyle['label']}{el_str}"
    vcp = vcp_text(decoded.get('vcp'), decoded.get('op_mode'))
    title_bot = f"{vstr}  ·  {code}"
    if vcp:
        title_bot += f"  ·  {vcp}"
    if decoded.get('bar'):
        # Level II: the gate size (super-res or not), velocity's Nyquist,
        # how a derived moment was made.
        title_bot += f"  ·  {decoded['bar']}"
    if n_wwa:
        title_bot += f"  ·  {n_wwa} active NWS hazard{'s' if n_wwa != 1 else ''}"

    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    if simple:
        # The bottom bar is the caption — banner's two lines, one strip.
        bar_h = 0.0
        if overlay:
            # Not drawn here: the viewer pins it to the pane (see
            # _collect_overlay). The scale still sits clear of where it goes.
            if fb_databar is not None and fb_databar.enabled():
                bar_h = bar_in / float(fig.get_size_inches()[1])
        elif fb_databar is not None:
            try:
                bar_h = fb_databar.draw_on_axes(ax, title_top, title_bot,
                                                h_in=bar_in)
            except Exception as e:                       # noqa: BLE001
                log.warning("data bar skipped: %s", e)
        key = None
        if pstyle['key'] == 'hhc':
            key = _hhc_legend(ax, anchor=(0.005, bar_h + 0.012))
        elif pstyle['cmap'] is not None:
            if pane_h and pstyle['ticks'] is not None \
                    and len(pstyle['ticks']) > 7:
                # A pane-sized scale is a couple of inches tall: CC's and
                # ZDR's dozen labels ran into each other.
                pstyle = dict(pstyle, ticks=list(pstyle['ticks'])[::2])
            key = _inset_scale(ax, pstyle, floor=bar_h).ax
        spec = None
        if overlay:
            try:
                spec, hide = _collect_overlay(fig, ax, pieces, key,
                                              overlay_to, title_top,
                                              title_bot, bar_in,
                                              vector_map=vector_map)
                for a in hide:
                    a.set_visible(False)
            except Exception as e:                       # noqa: BLE001
                # Never a lost frame: without its overlay the frame is
                # drawn whole, bar and all, as it always was -- and an
                # overlay left from an earlier render of this slot goes, or
                # the viewer would draw its labels over the baked ones.
                log.warning("overlay skipped (%s); the frame keeps its "
                            "labels.", e)
                spec = None
                import nexrad_overlay
                with contextlib.suppress(OSError):
                    os.remove(nexrad_overlay.paths(overlay_to)[0])
                if fb_databar is not None:
                    with contextlib.suppress(Exception):
                        fb_databar.draw_on_axes(ax, title_top, title_bot,
                                                h_in=bar_in)
        # A panel frame (layers_to) is a local cache slot, not a product:
        # zlib's fastest level, ~0.45 s a frame over its three PNGs for a
        # quarter more disk (2026-09-24), and no slower to decode.
        png = PANEL_PNG if layers_to else None
        fig.savefig(out_path, dpi=dpi, facecolor='black', pil_kwargs=png)
        if spec is not None:
            import nexrad_overlay
            nexrad_overlay.write(spec, overlay_to)
        if layers_to and pstyle['key'] in THRESHOLD_KEYS:
            _save_layers(fig, ax, data_mesh, pstyle, layers_to, dpi,
                         pil_kwargs=png)
    else:
        if pstyle['key'] == 'hhc':
            _hhc_legend(ax)
        elif pstyle['cmap'] is not None:
            cax = fig.add_axes([0.5 - 0.30, 0.045, 0.60, 0.020])
            sm = ScalarMappable(cmap=pstyle['cmap'], norm=pstyle['norm'])
            sm.set_array([])
            cb = fig.colorbar(sm, cax=cax, orientation='horizontal',
                              boundaries=pstyle['bounds'], ticks=pstyle['ticks'],
                              extend=pstyle['extend'])
            cb.set_label(pstyle['unit'] or pstyle['label'], color=GLASS_ACCENT,
                         fontsize=10, path_effects=[
                             pe.withStroke(linewidth=2.5, foreground='black'),
                             pe.Normal()])
            cb.ax.xaxis.set_tick_params(color=GLASS_ACCENT, labelcolor='white',
                                        labelsize=8)
            cb.outline.set_edgecolor(GLASS_ACCENT)
        if _HAVE_THEME:
            _frost_title_header(ax, title_top, title_bot)
        else:                                            # pragma: no cover
            fig.suptitle(title_top + "\n" + title_bot, color='white')
        if draw_dynamic_background:
            draw_dynamic_background(fig, panels=None)
        if draw_map_watermark:
            draw_map_watermark(ax)
        fig.savefig(out_path, dpi=dpi, facecolor=fig.get_facecolor(),
                    bbox_inches='tight', pad_inches=0)
    plt.close(fig)
    log.info("Saved %s", out_path)
    return out_path


def _artists(ax):
    """Everything on the axes, by identity: what a drawing step added is
    the difference (_added)."""
    return {id(a) for a in (*ax.texts, *ax.patches, *ax.lines,
                            *ax.collections, *ax.artists)}


def _added(ax, before):
    """(texts, patches, lines, collections, artists) added since `before`,
    each in the order it was drawn."""
    return tuple([a for a in group if id(a) not in before]
                 for group in (ax.texts, ax.patches, ax.lines,
                               ax.collections, ax.artists))


def _collect_overlay(fig, ax, pieces, key, frame, title_top, title_bot,
                     bar_in, vector_map=False):
    """The frame's overlay (nexrad_overlay): read back where every label,
    polygon, ring, dot and shield landed, save the scale as its own PNG,
    and hand back the spec and the artists the picture must now leave out.

    Each label is tied to the ground it names -- a city name to its dot, a
    shield's number to its shield, a warning's stamp to the edge of its box
    and a statement's chip to the middle of its (wwa_overlay's `_fb_tie`) --
    so at any zoom it keeps the distance from that place it was given."""
    import nexrad_overlay as no
    from matplotlib.collections import PathCollection
    from matplotlib.offsetbox import AnnotationBbox
    ov = no.Collector(fig, ax)
    # The scale first: its lone draw is what lays the figure out, and every
    # transform read below is the laid-out one.
    if key is not None:
        ov.key(key, no.paths(frame)[1])
    else:
        ax.apply_aspect()
    to_disp = ccrs.PlateCarree()._as_mpl_transform(ax)

    texts, _p, _l, colls, arts = pieces.get("us") or ((),) * 5
    shields = []
    for ab in arts:
        if isinstance(ab, AnnotationBbox):
            d = ov.icon(ab, no.icon_dir(frame))
            if d is not None:
                shields.append((ab.xy, d))
    for c in colls:
        if isinstance(c, PathCollection):
            ov.dots(c)
    for t in texts:
        dot = getattr(t, "_fb_city_dot", None)
        if dot is not None:
            ov.text(t, "city", tie=to_disp.transform(dot))
            continue
        # A route number: drawn at its shield's own longitude. One whose
        # shield is off the frame goes with it.
        x, y = t.get_position()
        near = [(abs(y - xy[1]), d) for xy, d in shields if xy[0] == x]
        if near:
            ov.text(t, "shield", tie=min(near, key=lambda m: m[0])[1])
        else:
            ov.drop(t)

    texts, _p, lines, _c, _a = pieces.get("rings") or ((),) * 5
    for ln in lines:
        ov.line(ln)
    for t in texts:
        ov.text(t, "ring")

    texts, patches, _l, _c, _a = pieces.get("wwa") or ((),) * 5
    owners = no.pair_alert_patches(pieces.get("alerts"), patches)
    for p, a in zip(patches, owners):
        ov.poly(p, no.alert_info(a) if a is not None else None)
    for t in texts:
        tie = getattr(t, "_fb_tie", None)
        ov.text(t, "wwa", tie=to_disp.transform(tie) if tie else None)

    done = {id(a) for a in ov.hidden}
    for t in list(ax.texts):
        if id(t) not in done and t.get_transform() is ax.transAxes:
            ov.pin(t)
    if vector_map:
        _collect_map(ov, ax, frame)
    if fb_databar is not None and fb_databar.enabled() and bar_in > 0:
        ov.bar(fb_databar.bar_text(title_top, title_bot), bar_in,
               fb_databar.BANNER_ACCENT, text_h=fb_databar._TEXT_H,
               pad_in=fb_databar._PAD_X_IN, rule_lw=fb_databar._RULE_LW,
               family=fb_databar.FONT_FAMILY)
    ov.spec["geo"] = _frame_geo(ov, ax)
    return ov.spec, ov.hidden


def _frame_geo(ov, ax):
    """Where the ground is on the frame, for what the pane lays on it live
    (GLM flashes, fb_nexrad_glm): the projection, and the affine from its
    meters to frame pixels (x = a0 + a1*X, y = a2 + a3*Y, y down) -- read
    off the laid-out axes, so the data bar's band is already in it -- and
    the frame's reach in degrees, to crop a fetch to. None if unreadable."""
    try:
        import cartopy.crs as ccrs
        d0 = ax.transData.transform((0.0, 0.0))
        d1 = ax.transData.transform((1.0e5, 1.0e5))
        x0, y0 = float(d0[0]), float(ov.H - d0[1])
        x1, y1 = float(d1[0]), float(ov.H - d1[1])
        lo0, lo1, la0, la1 = ax.get_extent(ccrs.PlateCarree())
        pr = ax.projection
        return {"proj4": pr.proj4_init,
                "site": [float(pr.proj4_params.get("lat_0", 0.0)),
                         float(pr.proj4_params.get("lon_0", 0.0))],
                "a": [x0, (x1 - x0) / 1.0e5, y0, (y1 - y0) / 1.0e5],
                "ll": [float(lo0), float(lo1), float(la0), float(la1)]}
    except Exception:                                        # noqa: BLE001
        return None


def _collect_map(ov, ax, frame):
    """--vector-map: the frame's line work and the towns on it, as the map
    layer its window shares (see render_ppi's vector_map)."""
    import nexrad_overlay as no
    from cartopy.mpl.feature_artist import FeatureArtist
    fas = [c for c in list(ax.collections)
           if isinstance(c, FeatureArtist) and no.Collector.carries(c)]
    layers = _map_layers(ov, ax, frame, fas)
    towns = []
    gaz = no.gazetteer()
    if gaz is not None:
        named = [(lb["text"], lb["tie"][0], lb["tie"][1])
                 for lb in ov.spec["labels"] if lb["kind"] == "city"]
        towns = ov.towns(*gaz, labeled=named)
    x0, x1 = ax.get_xlim()
    body = {"v": no.VERSION, "size": ov.spec["size"], "dpi": ov.dpi,
            "km_per_px": abs(x1 - x0) / 1000.0 / max(ov.W, 1.0),
            "layers": layers, "towns": towns,
            "credit": "Towns: GeoNames (geonames.org), CC BY 4.0"}
    ov.spec["basemap"] = no.write_basemap(body, frame)


# The map's line work, projected, per window (_map_layers). Bump the epoch
# when nexrad_overlay.Collector.feature changes what a layer holds: a memo
# the old code wrote would otherwise answer for the new.
_MAP_MEMO_EPOCH = 1
_MAP_MEMO_KEEP = 24
_MAP_MEMO = {}


def _map_layers_key(ov, ax, fas):
    """What a window's projected line work depends on: the projection, the
    window, where it lands in the frame's pixels, and each layer's source
    and style. Anything else changed misses the memo."""
    import hashlib
    import shapely
    h = hashlib.sha1()

    def put(*parts):
        h.update(repr(parts).encode())
    put(_MAP_MEMO_EPOCH, ax.projection.proj4_init,
        tuple(round(v, 3) for v in (*ax.get_xlim(), *ax.get_ylim())),
        ov.W, ov.H, np.round(ax.transData.get_matrix(), 6).tolist())
    for fa in fas:
        feat = fa._feature
        scaler = getattr(feat, "scaler", None)
        put(type(feat).__name__, getattr(feat, "category", None),
            getattr(feat, "name", None), getattr(scaler, "scale", None),
            getattr(feat, "crs", None) and feat.crs.proj4_init,
            np.asarray(fa.get_edgecolor()).round(4).tolist(),
            np.asarray(fa.get_linewidth()).ravel().round(4).tolist(),
            repr(fa.get_linestyle()), fa.get_zorder())
        geoms = getattr(feat, "_geoms", None)
        if geoms is not None:
            # A ShapelyFeature (the roads) has no name: its geometry is it.
            h.update(b"".join(shapely.to_wkb(np.asarray(geoms, dtype=object))
                              if len(geoms) else [b""]))
    return h.hexdigest()[:20]


def _map_layers(ov, ax, frame, fas):
    """Collector.feature over `fas`, memoized. The line work is the same
    geography scan after scan, and projecting it -- every county, state
    line, coast and road through cartopy, then back into frame pixels --
    was 10 of a frame's 13 seconds (profiled 2026-09-24, KHTX at pane-h
    850), paid again for all 24 frames of a loop that share one map. Kept
    in memory for the rest of this process and on disk beside the site's
    product folders, so a catch-up's one new scan and the other panes of a
    dual or quad view find it too. The artists are hidden either way,
    exactly as feature() hides them."""
    key = _map_layers_key(ov, ax, fas)
    # pop + re-insert below keeps the dict in least-recently-used order.
    layers = _MAP_MEMO.pop(key, None)
    memo = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(frame))), f"_maplayers_{key}.json")
    if layers is None:
        with contextlib.suppress(OSError, ValueError):
            with open(memo, encoding="utf-8") as f:
                got = json.load(f)
            if isinstance(got, list):
                layers = got
                with contextlib.suppress(OSError):
                    os.utime(memo)
    if layers is not None:
        ov.hidden.extend(fas)
    else:
        layers = [lay for lay in map(ov.feature, fas) if lay is not None]
        with contextlib.suppress(OSError):
            tmp = memo + f".{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(layers, f, separators=(",", ":"))
            os.replace(tmp, memo)
            _prune_map_memos(os.path.dirname(memo))
    _MAP_MEMO[key] = layers
    # The disk memos were pruned to _MAP_MEMO_KEEP; the in-memory copy was
    # not, so a long session browsing sites, panes and zooms held every
    # window's projected line work it had ever drawn. Same ceiling here,
    # least recently used out first.
    while len(_MAP_MEMO) > _MAP_MEMO_KEEP:
        _MAP_MEMO.pop(next(iter(_MAP_MEMO)))
    return layers


def _prune_map_memos(d):
    """The newest few window memos stay (a site's aspects and pane heights
    each have their own); the rest, and temp files a killed write left,
    go."""
    now = time.time()
    memos = []
    for f in os.listdir(d):
        if not f.startswith("_maplayers_"):
            continue
        p = os.path.join(d, f)
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if f.endswith(".tmp"):
            if now - mt > _STALE_TEMP_S:
                with contextlib.suppress(OSError):
                    os.remove(p)
        else:
            memos.append((mt, p))
    memos.sort()
    for _mt, p in memos[:-_MAP_MEMO_KEEP]:
        with contextlib.suppress(OSError):
            os.remove(p)


def _save_layers(fig, ax, mesh, pstyle, frame, dpi, pil_kwargs=None):
    """The frame's two threshold layers (render_ppi's `layers_to`), saved
    from the very figure the frame was, so they register pixel for pixel.
    A scan with no echoes to draw gets an echo-free layer identical to the
    frame and an empty index."""
    import nexrad_tools
    clear_p, idx_p = nexrad_tools.layer_paths(frame)
    if mesh is not None:
        mesh.set_visible(False)
    fig.savefig(clear_p + ".tmp.png", dpi=dpi, facecolor='black',
                pil_kwargs=pil_kwargs)
    # The gray is the gate's VALUE, not its color bin (the reflectivity bins
    # are 5 dBZ wide and the reader's floor moves by 1): 254 levels across
    # the table's span (index_scale), 255 past the top, 0 no echo.
    # Everything but the echoes is hidden and the mesh is not antialiased,
    # so a pixel's gray is exactly the level of the gate painted there.
    for a in ax.get_children():
        a.set_visible(a is mesh)
    for a in fig.get_children():
        if a is not ax and a is not fig.patch:
            a.set_visible(False)
    if mesh is not None:
        lo, step = index_scale(pstyle)
        grays = ListedColormap([(k / 255.0,) * 3 for k in range(1, 255)])
        # Transparent exactly where the frame's colors are (under the scale,
        # no data): a pixel several tiny gates share shows the same gate in
        # both passes. Opaque black here blanked ~10% of clear-air echo.
        grays.set_under((0, 0, 0, 0))
        grays.set_over((1, 1, 1, 1))
        grays.set_bad((0, 0, 0, 0))
        mesh.set_cmap(grays)
        mesh.set_norm(Normalize(lo, lo + 254 * step))
        if hasattr(mesh, "set_antialiased"):  # a smoothed frame's is an image
            mesh.set_antialiased(False)
        mesh.set_visible(True)
    fig.savefig(idx_p + ".tmp.png", dpi=dpi, facecolor='black',
                pil_kwargs=pil_kwargs)
    os.replace(clear_p + ".tmp.png", clear_p)
    os.replace(idx_p + ".tmp.png", idx_p)


def index_scale(pstyle):
    """(lo, step): index gray g (1..254) holds values from lo + (g - 1) *
    step up to one step more; lo is the color scale's own bottom edge."""
    b = pstyle['bounds']
    return float(b[0]), (float(b[-1]) - float(b[0])) / 253.0


def write_table(icao, code):
    """The panel dir's table.json: the color bins' values, which is what the
    GUI's floor reads an index layer against (nexrad_tools.apply_floor)."""
    pstyle = product_style(code)
    if pstyle['key'] not in THRESHOLD_KEYS:
        return None
    lo, step = index_scale(pstyle)
    path = os.path.join(panel_dir(icao, code), "table.json")
    body = {"key": pstyle['key'], "lo": lo, "step": step,
            "symmetric": pstyle['key'] == "vel"}
    # the scale the frames' keys draw, for the pane's hover marker on a
    # frame whose overlay predates the scale riding in it
    body.update(_scale_note(pstyle))
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(body, f)
    os.replace(tmp, path)
    return path


def _hhc_legend(ax, anchor=None):
    """The HHC class key. `anchor` lifts it clear of the simple view's data
    bar; None keeps the plate's lower-left placement."""
    handles = [mpatches.Patch(facecolor=c, edgecolor='white', linewidth=0.5,
                              label=lbl)
               for cls, (lbl, c) in HHC_CLASSES.items() if cls != 13]
    kw = {}
    if anchor is not None:
        kw = dict(bbox_to_anchor=anchor, borderaxespad=0.0)
    leg = ax.legend(handles=handles, loc='lower left', fontsize=6.5, ncol=2,
                    framealpha=0.82, facecolor='#0b1016',
                    edgecolor=GLASS_ACCENT, labelcolor='white', **kw)
    leg.set_zorder(51)
    return leg


def _inset_scale(ax, pstyle, floor=0.0):
    """The simple view's scale: the plate's colorbar moved INSIDE the right
    edge and made slim (sat.py's _bare_scale geometry), so the picture keeps
    every margin. Costs ~1% of the width; the unit sits atop the strip."""
    fig = ax.figure
    cax = ax.inset_axes([0.958, max(floor + 0.04, 0.10), 0.012, 0.40],
                        zorder=30)
    sm = ScalarMappable(cmap=pstyle['cmap'], norm=pstyle['norm'])
    sm.set_array([])
    cb = fig.colorbar(sm, cax=cax, orientation='vertical',
                      boundaries=pstyle['bounds'], ticks=pstyle['ticks'],
                      extend=pstyle['extend'])
    cax.yaxis.set_ticks_position('left')
    cax.tick_params(labelsize=5.5, length=1.8, width=0.5, pad=1.4,
                    colors='white')
    for t in cax.get_yticklabels():
        t.set_path_effects([pe.withStroke(linewidth=1.2, foreground='black',
                                          alpha=0.85)])
    cb.outline.set_edgecolor(GLASS_ACCENT)
    if pstyle['unit']:
        cax.set_title(pstyle['unit'], color='white', fontsize=6.0, pad=2.5,
                      path_effects=[pe.withStroke(linewidth=1.2,
                                                  foreground='black')])
    # What the ladder spans, for the overlay's key (nexrad_overlay.
    # Collector.key): the pane's hover marker stands on it.
    cax._fb_scale = _scale_note(pstyle)
    return cb


def _scale_note(pstyle):
    """The numbers a drawn scale stands for: its bin edges (the bar gives
    every bin the same height), which ends point, and the unit."""
    return {"bounds": [float(b) for b in pstyle['bounds']],
            "extend": pstyle.get('extend') or "neither",
            "unit": pstyle.get('unit') or ""}


# --------------------------------------------------------------------------
# The VAD Wind Profile: not a PPI at all. COD serves the radar's own VWP
# graphic; ours rebuilds the same time-height barb wall from the last N NVW
# tables, which reads better and stays in the house frame.
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Vertical cross-section (nexrad_l2_analysis.cross_section): a slice through
# one Level II volume along a line the reader drew on the pane.
# --------------------------------------------------------------------------
FT_PER_M = 1.0 / 0.3048
# Qt-free and render-free, so the GUI asks the same function.
from nexrad_l2_analysis import XSECT_MOMENTS, xsect_moment  # noqa: E402


def _xsect_code(moment):
    """The Level II code whose color table the slice wears."""
    return nexrad_l2.make_code(moment, 0.5)


def render_xsect(xs, icao, out_path, dpi=110, size=(11.0, 5.2),
                 top_kft=None, env=None):
    """One cross-section picture: the slice in its product's colors against
    height (kft above sea level) and distance along the line, the tilts'
    beam centers faint, the 0 °C and -20 °C heights when the environment
    gives them, A and B at the ends, one line of caption."""
    moment = xs["moment"]
    code = _xsect_code(moment)
    pstyle = product_style(code)
    data = xs["data"]
    if moment in ("VEL", "DV", "SRV", "SW"):
        data = data * np.float32(MS_TO_KT)
    z_kft = xs["z_m"] * FT_PER_M / 1000.0
    dist = xs["dist_km"]
    fig = plt.figure(figsize=size, facecolor=MAP_BG)
    ax = fig.add_axes([0.065, 0.13, 0.84, 0.74])
    ax.set_facecolor('#05080c')
    d = np.ma.masked_invalid(data)
    ax.pcolormesh(dist, z_kft, d, cmap=pstyle['cmap'], norm=pstyle['norm'],
                  shading='nearest')
    for _e, h in xs["beams"]:
        ax.plot(dist, h * FT_PER_M / 1000.0, color='white', lw=0.4,
                alpha=0.22)
    env = env or {}
    for key, lab in (("h0_m", "0 °C"), ("hm20_m", "−20 °C")):
        h = env.get(key)
        if h is not None:
            y = h * FT_PER_M / 1000.0
            ax.axhline(y, color='#9ad0ff', lw=0.9, ls='--', alpha=0.8)
            ax.text(dist[0], y, f" {lab}", color='#9ad0ff', fontsize=8,
                    va='bottom', ha='left')
    finite = np.isfinite(xs["data"]).any(axis=1)
    top = top_kft or (min(60.0, max(20.0, float(z_kft[finite].max()) + 3.0))
                      if finite.any() else 50.0)
    ax.set_ylim(0.0, top)
    ax.set_xlim(float(dist[0]), float(dist[-1]))
    for t in (ax.xaxis, ax.yaxis):
        t.set_tick_params(colors='#c8d2dc', labelsize=8)
    for sp in ax.spines.values():
        sp.set_color('#2a3440')
    ax.set_xlabel("km along the line", color='#c8d2dc', fontsize=9)
    ax.set_ylabel("kft above sea level", color='#c8d2dc', fontsize=9)
    ax.grid(color='#2a3440', lw=0.5, alpha=0.6)
    for x, lab, ha in ((dist[0], "A", 'left'), (dist[-1], "B", 'right')):
        ax.text(x, top * 0.97, f" {lab} ", color='black', fontsize=10,
                fontweight='bold', ha=ha, va='top',
                bbox=dict(boxstyle='round,pad=0.2', fc=GLASS_ACCENT,
                          ec='none'))
    cax = fig.add_axes([0.92, 0.13, 0.018, 0.74])
    sm = ScalarMappable(norm=pstyle['norm'], cmap=pstyle['cmap'])
    cb = fig.colorbar(sm, cax=cax, ticks=pstyle['ticks'],
                      extend=pstyle.get('extend', 'neither'))
    cb.ax.tick_params(colors='#c8d2dc', labelsize=7)
    cb.outline.set_edgecolor('#2a3440')
    cb.set_label(pstyle['unit'], color='#c8d2dc', fontsize=8)
    name, st, _lat, _lon = SITES[icao]
    t0 = xs.get("t0")
    when = t0.strftime('%Y-%m-%d %H:%M UTC') if t0 else ""
    import nexrad_l2_analysis as A
    what = pstyle['label'].replace("Level II ", "")
    cap = (f"NEXRAD {icao} {name}{', ' + st if st else ''} — {what} "
           f"cross-section  ·  {when}  ·  {float(dist[-1]):.0f} km, "
           f"{A.xsect_endpoints_text(xs['a'], xs['b'])}  ·  "
           f"{len(xs['tilts'])} tilts")
    m = xs.get("motion")
    if moment == "SRV" and m is not None:
        cap += f"  ·  storm motion {m.text()} ({m.source})"
    fig.text(0.065, 0.93, cap, color='white', fontsize=9, ha='left',
             va='center')
    fig.text(0.065, 0.035, "Beams are the tilts' centers; between two tilts "
             "the slice is interpolated in angle, and a gap wider than "
             f"{A.XSECT_MAX_GAP:g}° is left open.", color='#7f8c99',
             fontsize=7, ha='left')
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    fig.savefig(out_path, dpi=dpi, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out_path


def _l2_volume_at(icao, at=None):
    """The Level II volume a frame valid at `at` belongs to: the newest one
    that began by then (a minute's grace for clock and cut offsets), or
    simply the newest when `at` is None. None when none is listed."""
    if at is None:
        vols = nexrad_l2.recent_volumes(icao, 2)
        # The volume the radar is still scanning has only its first cuts:
        # a slice wants the newest whole one.
        for ref in reversed(vols):
            if not ref.live:
                return ref
        return vols[-1] if vols else None
    vols = []
    for back in (0, 1):
        with contextlib.suppress(nexrad_l2.L2Unreachable):
            vols = nexrad_l2.archive_volumes(icao, at - timedelta(days=back)) + vols
    if at > datetime.now(timezone.utc) - timedelta(minutes=20):
        with contextlib.suppress(Exception):
            vols += nexrad_l2.live_volumes(icao, vols[-1].valid if vols else None)
    ok = [v for v in vols if v.valid <= at + timedelta(seconds=60)]
    return ok[-1] if ok else None


def xsect(icao, product, a, b, at=None, out_path=None, motion=None,
          dpi=110, size=(11.0, 5.2)):
    """Fetch (whole) the volume behind the frame valid at `at`, slice it
    from a to b, draw it. Speaks XSECT_NOTE / XSECT_FRAME <path> /
    XSECT_ERROR <why> for the GUI; returns the path or None."""
    import nexrad_l2_analysis as A
    moment = xsect_moment(product)
    try:
        ref = _l2_volume_at(icao, at)
    except nexrad_l2.L2Unreachable as e:
        _say("XSECT_ERROR", str(e))
        return None
    if ref is None:
        _say("XSECT_ERROR", f"no Level II volume for {icao} at that time")
        return None
    vol = nexrad_l2.Volume(ref)
    _say("XSECT_NOTE", f"fetching the {ref.valid:%H:%M} UTC volume whole…")
    idx = vol.fetch()
    if moment == "SRV":
        motion = _l2_motion(icao, motion, ref.valid)
        if motion is None:
            _say("XSECT_ERROR", "no storm motion for SRV: set one by hand "
                 "(Storm motion on the rail)")
            return None
    _say("XSECT_NOTE", f"slicing {len(A.moment_cuts(idx, moment))} tilts…")
    xs = A.cross_section(vol, moment, a, b, motion=motion)
    if xs is None:
        _say("XSECT_ERROR", f"the {ref.valid:%H:%M} UTC volume has no "
             f"{moment} to slice")
        return None
    env = None
    if moment in ("REF", "ZDR", "RHO", "KDP"):
        _n, _s, lat, lon = SITES[icao]
        with contextlib.suppress(Exception):
            env = A.environment(icao, lat, lon, ref.valid)
    if out_path is None:
        import fb_paths
        d = os.path.join(fb_paths.CACHE_DIR, "nexrad_l3", "xsect",
                         icao.upper())
        os.makedirs(d, exist_ok=True)
        key = "_".join(f"{v:.3f}" for v in (*a, *b))
        mtag = (f"_m{int(motion.dir_from)}_{int(motion.kt)}"
                if motion is not None else "")
        out_path = os.path.join(
            d, f"{ref.key.lower()}_{moment.lower()}_{key}{mtag}.png")
        _prune_cache(d, suffix='.png', keep=40)
    render_xsect(xs, icao, out_path, dpi=dpi, size=size, env=env)
    _say("XSECT_FRAME", xs["t0"].isoformat() if xs.get("t0") else "?",
         os.path.abspath(out_path))
    return out_path


def render_vwp(nids_paths, icao, out_path, max_kft=None, dpi=140):
    icao = icao.upper()
    name, st, _lat, _lon = SITES[icao]
    columns = []
    for p in nids_paths:
        d = read_level3(p)
        if d['kind'] == 'vad' and d['levels']:
            columns.append((d['valid'] or _parse_valid(os.path.basename(p)),
                            d['levels']))
    if not columns:
        raise RuntimeError("No VAD wind data in any fetched NVW file.")
    columns.sort(key=lambda c: c[0] or datetime.min.replace(tzinfo=timezone.utc))

    top = max_kft or max(alt for _, lv in columns for alt, _d, _s in lv)
    top = min(max(top * 1.1, 5.0), 70.0)

    fig = plt.figure(figsize=(12.0, 7.5), facecolor='black')
    ax = fig.add_axes([0.07, 0.12, 0.90, 0.72])
    ax.set_facecolor(MAP_BG)
    xs = np.arange(len(columns))
    for i, (valid, levels) in enumerate(columns):
        for alt, wdir, spd in levels:
            if alt > top:
                continue
            u = -spd * math.sin(math.radians(wdir))
            v = -spd * math.cos(math.radians(wdir))
            frac = min(spd, 70.0) / 70.0
            ax.barbs([i], [alt], [u], [v], length=6,
                     color=plt.cm.turbo(0.15 + 0.8 * frac), zorder=3,
                     linewidth=1.1)
    ax.set_xticks(xs)
    ax.set_xticklabels([(v.strftime('%H:%M') if v else '?')
                        for v, _ in columns], rotation=45, fontsize=8,
                       color='white')
    ax.set_ylim(0, top)
    ax.set_ylabel("Altitude (kft AGL)", color=GLASS_ACCENT)
    ax.set_xlabel("Volume scan (UTC)", color=GLASS_ACCENT)
    ax.tick_params(colors='white')
    ax.grid(color='#26313d', lw=0.6, zorder=0)
    for spine in ax.spines.values():
        spine.set_edgecolor(GLASS_ACCENT)
    newest = columns[-1][0]
    vstr = newest.strftime('%Y-%m-%d %H:%M UTC') if newest else 'valid time n/a'
    fig.text(0.07, 0.92, f"NEXRAD {icao} {name}, {st} — VAD Wind Profile",
             color='white', fontsize=15, fontweight='bold')
    fig.text(0.07, 0.885, f"latest volume {vstr}  ·  NVW  ·  "
             "NWS WSR-88D Level III via Unidata  ·  barbs in kt, "
             "colored by speed", color='#9ab', fontsize=9)
    # The house credit, in the accent at the top right on the second row --
    # where every minimal-look product carries it (Evan, 2026-09-22: "Chart
    # by Evan J. Lane" and FROSTBYTE "in the second row in the cyan text top
    # right"). This panel keeps its own two rows rather than the house
    # header: it is read inside the radar page, and the width-scaled minimal
    # row would cut its 15-pt title nearly in half.
    try:
        from fb_banner import LITE_BRAND as _credit
    except Exception:                                    # noqa: BLE001
        _credit = "Chart by Evan J. Lane  \u00b7  FROSTBYTE"
    # 0.96, not the axes' 0.97: the save is a tight crop, and the frame's
    # right spine IS the image edge -- flush with it, the last letter's ink
    # would be shaved.
    fig.text(0.96, 0.885, _credit, color=GLASS_ACCENT, fontsize=9,
             ha='right')
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    fig.savefig(out_path, dpi=dpi, facecolor=fig.get_facecolor(),
                bbox_inches='tight', pad_inches=0)
    plt.close(fig)
    log.info("Saved %s", out_path)
    return out_path


# --------------------------------------------------------------------------
# Panel mode: the COD page's own behavior, spoken over stdout.
#
# Picking a product on NEXLAB does not produce a file — the site renders the
# scans on request and the page shows them as they arrive. This is that:
# frames land in the shared CACHE (never the output tree), each is announced
# the moment it is ready, and the GUI's NEXRAD pane draws them live. Newest
# first, so the pane has a picture in seconds; the older scans backfill and
# the loop deepens behind it. A product already rendered replays instantly.
# --------------------------------------------------------------------------
PANEL_DPI = 115          # ~1150 px — pane-sized, and ~2/3 the render cost
PANEL_PNG = {"compress_level": 1}   # render_ppi: a panel frame's PNGs
PANE_SCREEN_DPI = 96     # what an inch of a pane-drawn frame is on screen


def panel_dir(icao, code):
    import fb_paths
    name = (nexrad_l2.slug(code) if nexrad_l2.is_l2(code)
            else code.upper())
    d = os.path.join(fb_paths.CACHE_DIR, "nexrad_l3", "panel",
                     icao.upper(), name)
    os.makedirs(d, exist_ok=True)
    return d


# The style keys a threshold applies to: every product drawn on a scale.
# HHC is classes, not a scale, and the VWP is a wind profile.
THRESHOLD_KEYS = ("refl", "vel", "zdr", "cc", "kdp", "precip", "vil", "eet",
                  "sw", "phi", "vild", "mesh", "posh")

# The style keys whose products carry a range-fold level (_range_fold_level).
_FOLDING_KEYS = ("vel", "zdr", "cc", "kdp", "hhc", "sw")


def panel_frame_path(icao, code, valid, wwa, view_km=None, threshold=None,
                     aspect=1.0, pane_h=None, overlay=False,
                     vector_map=False, stamp=None, motion=None, smooth=False):
    """Cache slot for one panel frame. The wwa tag is part of the name:
    a frame with warning polygons baked on is a different picture from the
    same scan without them, and flipping the switch must not replay the
    wrong one. So, for the same reason, are a dictated window (the linked
    panes all draw one) and a reflectivity threshold."""
    if stamp is None:
        stamp = valid.strftime('%Y%m%d_%H%M') if valid else 'unknown'
    # wt: its warnings are the ones in effect at its own scan, drawn as rims
    # (2026-09-29). A 'w' frame wore the alerts of the minute its loop was
    # drawn, filled and hatched; replayed, it would put a warning on a
    # storm an hour before anyone issued it.
    tag = 'wt' if wwa else 'nw'
    try:
        key = product_row(code)[2]
    except KeyError:
        key = ""
    # Velocity frames cached before read_level3 converted m/s to knots were
    # painted at half speed; a new name means they are never replayed.
    # (_bv: the RadarOmega BV table replaced the AWIPS one, 2026-09-21.)
    if key == "vel":
        tag += "_kt_bv"
    # Nor are frames of a product that folds, drawn before folded gates were
    # painted: a loop mixing them would blink its purple sectors on and off.
    # (_rf2: the fold purple became the BV table's, 2026-09-21.)
    if key in _FOLDING_KEYS:
        tag += "_rf2"
    if view_km is not None:
        tag += f"_r{int(round(float(view_km)))}"
    if threshold is not None and key in THRESHOLD_KEYS:
        tag += f"_t{float(threshold):g}".replace("-", "m").replace(".", "p")
    if aspect and float(aspect) > 1.0 and code.upper() != "NVW":
        tag += f"_a{float(aspect):g}".replace(".", "p")
    if pane_h and code.upper() != "NVW":
        tag += f"_p{int(pane_h)}"
    # The data bar has carried the VCP since 2026-09-21; a frame drawn
    # before that would play without it in the middle of a loop. _L: the
    # frame carries its threshold layers (render_ppi's layers_to).
    tag += "_vcp_L"
    # _ov: its labels, polygons, scale and bar ride beside it as an overlay
    # (render_ppi's overlay_to). Never one slot for both: a baked frame
    # under the viewer's own overlay would wear every label twice, and a
    # bare one shown by a GUI that draws none would wear nothing.
    if overlay and code.upper() != "NVW":
        # _ovm: the map's lines and towns ride beside it too (vector_map).
        # g: its overlay says where the ground is (_frame_geo), which the
        # pane's live GLM flashes are placed by; an _ovm frame from before
        # has none, and a replayed loop of them would never wear lightning.
        tag += "_ovmg" if vector_map else "_ov"
    # SRV: the storm motion taken out is part of the picture (_m240_35).
    if motion is not None:
        tag += f"_m{int(round(motion.dir_from))}_{int(round(motion.kt))}"
    # _sm: drawn smoothed (render_ppi's smooth); flipping the rail's switch
    # must not replay the other look. HHC and the VWP draw one way only.
    if smooth and key != "hhc" and code.upper() != "NVW":
        tag += "_sm"
    name = (nexrad_l2.slug(code) if nexrad_l2.is_l2(code) else code).lower()
    return os.path.join(panel_dir(icao, code),
                        f"{icao.lower()}_{name}_{stamp}_{tag}.png")


def _say(tag, *parts):
    print(" ".join([tag, *map(str, parts)]), flush=True)


def panel(icao, code, n, wwa=True, counties=True, view_km=None,
          threshold=None, aspect=1.0, pane_h=None, overlay=False,
          vector_map=False, jobs=1, motion=None, smooth=False):
    """Render the last N scans for the GUI's NEXRAD pane.

    Speaks one line per frame the moment it is ready (cached ones first,
    then the missing renders, newest scan first):
        PANEL_FRAME <valid-iso> <abs path>
        PANEL_DONE <count>
    PANEL_NOTE <text> for progress the pane should tell the reader, and
    PANEL_ERROR <text> for why a load brought nothing (or nothing new): the
    feed not answering, or no files to show. The pane puts that one in the
    picture when it has no picture.

    `view_km` dictates the window instead of reading it off the first scan:
    the GUI's linked panes pass one so that a zoom means the same county on
    every product. `threshold` is render_ppi's floor. `overlay` asks for
    frames whose labels, polygons, scale and bar ride beside them as data
    (render_ppi's overlay_to) -- for a GUI that draws them itself, and
    `vector_map` the map's lines and towns as well (render_ppi's). `jobs`
    renders the loop behind its newest frame in that many forked workers
    (_panel_render). `smooth` draws the gates smoothed (render_ppi's).

    At a TDWR the rail's WSR-88D code is translated (nexrad_sites.
    site_product): tilt 1 reflectivity is TZ0, and so on."""
    icao = icao.upper()
    asked = code.upper()
    code = site_product(icao, asked)
    if code is None:
        _say("PANEL_ERROR", _no_product_note(icao, asked))
        _say("PANEL_DONE", 0)
        return 0
    if code == "NVW":
        return _panel_vwp(icao, n)
    if code == "NOWC":
        return _panel_nowcast(icao, n, wwa=wwa, counties=counties,
                              view_km=view_km, threshold=threshold,
                              aspect=aspect, pane_h=pane_h, overlay=overlay,
                              vector_map=vector_map, jobs=jobs, smooth=smooth)
    if nexrad_l2.is_l2(code):
        return _panel_l2(icao, code, n, wwa=wwa, counties=counties,
                         view_km=view_km, threshold=threshold, aspect=aspect,
                         pane_h=pane_h, overlay=overlay,
                         vector_map=vector_map, jobs=jobs, motion=motion,
                         smooth=smooth)
    try:
        files = recent_nexrad_files(icao, code, n)
    except FeedUnreachable as e:
        _say("PANEL_ERROR", str(e))
        _say("PANEL_DONE", 0)
        return 0
    if not files:
        _say("PANEL_ERROR", _no_files_note(icao, code))
        _say("PANEL_DONE", 0)
        return 0

    # Cached frames speak first — a product browsed an hour ago replays
    # before a single new pixel is drawn. First means ahead of the scan
    # downloads and the warning fetch too: a cached picture needs neither,
    # and the warning fetch alone has held a fully cached loop back by ten
    # seconds. The listing above is the one wait they share, because it is
    # what says which scans the loop holds.
    todo = []
    served = []
    for fname, url in files:
        valid = _parse_valid(fname)
        out = panel_frame_path(icao, code, valid, bool(wwa),
                               view_km=view_km, threshold=threshold,
                               aspect=aspect, pane_h=pane_h, overlay=overlay,
                               vector_map=vector_map, smooth=smooth)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            _say("PANEL_FRAME", valid.isoformat() if valid else "?",
                 os.path.abspath(out))
            served.append(out)
        else:
            todo.append((valid, fname, url, out))

    # Then the missing renders, newest scan first, so the pane's picture is
    # current in seconds and the loop deepens backward behind it. Only their
    # scans are fetched.
    ready = []
    # The warnings are asked for alongside the scans rather than after them
    # -- the feed is a second or two of its own -- but only once a scan has
    # come in: a lane whose every download failed has nothing to draw them
    # on, and must not pull the national feed to find that out.
    wwa_job = None
    since = min((v for v, *_ in todo if v is not None), default=None)
    if todo:
        _say("PANEL_NOTE", f"fetching {len(todo)} scans…")
        paths = {}
        failed = None
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as ex:
            futs = {ex.submit(download_nids, url, fname, icao, code): k
                    for k, (_v, fname, url, _o) in enumerate(todo)}
            for fut in as_completed(futs):
                try:
                    paths[futs[fut]] = fut.result()
                except Exception as e:                   # noqa: BLE001
                    log.warning("fetch failed: %s", e)
                    failed = failed or e
                    continue
                if wwa_job is None and wwa and _HAVE_WWA:
                    wwa_job = _start_wwa_fetch(icao, since)
        ready = [(valid, paths[k], out)
                 for k, (valid, _f, _u, out) in enumerate(todo) if k in paths]
        if not ready:
            _say("PANEL_ERROR", "the Unidata THREDDS radar feed listed "
                 f"{len(todo)} new scans but would not serve them "
                 f"({_fetch_why(failed)})")

    # Warnings only for frames that will actually be drawn: a replay-only
    # lane never asks. An empty list rather than None tells render_ppi not
    # to go and fetch them itself.
    wwa_alerts = None
    if wwa_job is not None:
        wwa_alerts = wwa_job() if ready else []

    panel_view_km = view_km
    if ready:
        with contextlib.suppress(OSError):
            write_table(icao, code)
    with _loop_caches():
        served += _panel_render(icao, code, ready, panel_view_km, wwa,
                                wwa_alerts, counties, threshold, aspect,
                                pane_h, overlay, vector_map, jobs=jobs,
                                smooth=smooth,
                                live_from=_parse_valid(files[-1][0]))
    # The pane holds every frame just spoken, and decodes them lazily.
    _prune_cache(panel_dir(icao, code), suffix='.png', protect=served)
    _say("PANEL_DONE", len(served))
    return len(served)


def _start_wwa_fetch(icao, since=None):
    """The site's warnings, fetched on a thread from now: returns a call
    that waits for them -- a wwa_overlay.AlertTimeline reaching back to
    `since`, the oldest frame to be drawn, so each frame can wear the
    warnings of its own scan (_frame_alerts). [] on failure, or where the
    NWS issues none: the feeds are national, so a site abroad would pay
    for them and keep nothing."""
    _lat, _lon = SITES[icao][2], SITES[icao][3]
    extent = _degree_extent(_lat, _lon, 230.0)
    if not wwa_overlay.nws_alerts_can_reach(extent):
        return lambda: []
    box = {}

    def work():
        try:
            box["alerts"] = wwa_overlay.fetch_alert_timeline(
                extent, since, winter=True, tiers=WWA_TIERS)
        except Exception as e:                           # noqa: BLE001
            log.warning("WWA fetch failed (%s); frames render without.", e)
    t = threading.Thread(target=work, name="panel-wwa", daemon=True)
    t.start()

    def wait():
        t.join()
        return box.get("alerts") or []
    return wait


# How fresh a loop's newest scan must be to wear the warnings in effect as
# it is drawn rather than at its scan (_frame_alerts).
LIVE_EDGE_S = 15 * 60


def _frame_alerts(alerts, valid, live_from=None):
    """The alerts one frame wears. From a timeline (_start_wwa_fetch):
    those in effect at the frame's scan, so a loop's polygons appear as
    they were issued, change shape with each update and go when they were
    cancelled or ran out (Evan, 2026-09-29: "the warnings should trail
    with the loop"). The newest frame -- its scan at or after `live_from`
    and under LIVE_EDGE_S old -- takes the moment it is drawn instead: a
    tornado warning issued since that scan is on the picture now, not a
    volume later, as on COD, whose newest image is drawn as its scan lands.
    A plain list (or None) is every frame's, as before."""
    at = getattr(alerts, "at", None)
    if at is None:
        return alerts
    now = datetime.now(timezone.utc)
    if valid is None:
        return at(now)
    if (live_from is not None and valid >= live_from
            and (now - valid).total_seconds() <= LIVE_EDGE_S):
        return at(now)
    return at(valid)


@contextlib.contextmanager
def _loop_caches():
    """Keep what the frames of one loop share -- the terrain overlay and its
    warp into the site's projection (fb_topo.KEEP_SHADE) -- while the loop
    renders, and let it go after (weather_maps._keep_frame_caches' rule: a
    long-lived process must not carry them on)."""
    try:
        import fb_topo
    except ImportError:                                  # pragma: no cover
        yield
        return
    was = fb_topo.KEEP_SHADE
    fb_topo.KEEP_SHADE = True
    try:
        yield
    finally:
        fb_topo.KEEP_SHADE = was
        if not was:
            fb_topo._SHADE_MEMO.clear()


def _panel_render(icao, code, ready, panel_view_km, wwa, wwa_alerts,
                  counties, threshold, aspect, pane_h, overlay, vector_map,
                  jobs=1, smooth=False, live_from=None):
    """panel()'s renders, newest scan first: each frame spoken as it lands.
    Returns the paths drawn.

    The newest frame is always drawn here, first: it is the picture the
    pane is waiting on, and drawing it fills everything the rest of the
    loop shares -- the road shields, the terrain warp, the map memo. With
    `jobs` > 1 the rest are then drawn by that many workers forked off this
    process, which inherit all of that warm (a 24-scan loop was ~50 s one
    at a time after its first frame). Only this process speaks: a worker
    hands its frame back and the lines stay whole.

    Each frame wears its own moment's warnings (_frame_alerts, `live_from`
    its newest scan), picked here before any worker is forked, so the
    zone unions behind them are made once."""
    tasks = list(reversed(ready))
    n = len(tasks)
    served = []
    picked = {}

    def alerts_for(valid):
        if valid not in picked:
            picked[valid] = _frame_alerts(wwa_alerts, valid, live_from)
        return picked[valid]

    def one(valid, nids, out):
        tmp = out + ".tmp.png"
        try:
            render_ppi(nids, icao, code, tmp, wwa=wwa,
                       wwa_alerts=alerts_for(valid),
                       counties=counties, style="simple", dpi=PANEL_DPI,
                       view_km=panel_view_km, threshold=threshold,
                       aspect=aspect, pane_h=pane_h, layers_to=out,
                       overlay_to=out if overlay else None,
                       vector_map=overlay and vector_map, smooth=smooth)
            os.replace(tmp, out)
        except Exception as e:                           # noqa: BLE001
            log.warning("panel frame failed (%s); skipping.", e)
            with contextlib.suppress(OSError):
                os.remove(tmp)
            return None
        return out

    def spoken(valid, out):
        _say("PANEL_FRAME", valid.isoformat() if valid else "?",
             os.path.abspath(out))
        served.append(out)

    k = 0
    while k < n:
        valid, nids, out = tasks[k]
        _say("PANEL_NOTE", f"rendering {k + 1}/{n}…")
        # The window is settled by the first scan that can name one and then
        # imposed on the rest, so the frames of one loop are registered pixel
        # for pixel and a zoom means the same place on all of them.
        if panel_view_km is None:
            panel_view_km = _panel_window_km(nids)
        k += 1
        if one(valid, nids, out) is not None:
            spoken(valid, out)
            if served and jobs > 1 and n - k > 1 and _can_fork_workers():
                break
    rest = tasks[k:] if k < n else []
    if not rest:
        return served
    for valid, _nids, _out in rest:
        alerts_for(valid)
    global _POOL_ONE
    _POOL_ONE = lambda i: one(*rest[i])                  # noqa: E731
    try:
        ctx = multiprocessing.get_context("fork")
        with ctx.Pool(min(int(jobs), len(rest)),
                      initializer=_die_with_parent) as pool:
            done = k
            for i, out in pool.imap_unordered(_pool_one, range(len(rest))):
                done += 1
                if out is not None:
                    spoken(rest[i][0], out)
                if done < n:
                    _say("PANEL_NOTE", f"rendering {done + 1}/{n}…")
    finally:
        _POOL_ONE = None
    return served


_POOL_ONE = None                  # _panel_render's frame, for its workers


def _pool_one(i):
    return i, _POOL_ONE(i)


def _can_fork_workers():
    """Forked workers only where they die with their parent: the GUI stops a
    load it no longer wants with SIGKILL, which no handler sees, and a
    worker left behind would draw the rest of a loop nobody is looking at."""
    return (hasattr(os, "fork") and sys.platform.startswith("linux")
            and "fork" in multiprocessing.get_all_start_methods())


def _die_with_parent():
    """Pool initializer: PR_SET_PDEATHSIG, so the worker goes when the lane
    does, however the lane went."""
    import ctypes
    import signal
    with contextlib.suppress(Exception):
        ctypes.CDLL(None).prctl(1, int(signal.SIGKILL), 0, 0, 0)  # PDEATHSIG
    if os.getppid() == 1:
        os._exit(1)                      # orphaned before the call took


def _fetch_why(e):
    """A download failure in a few words: the HTTP status when there was
    one, else the kind of failure."""
    status = getattr(getattr(e, "response", None), "status_code", None)
    if status:
        return f"HTTP {status}"
    if isinstance(e, requests.Timeout):
        return "no answer"
    return type(e).__name__ if e is not None else "unknown"


def _panel_window_km(nids_path):
    """The display radius a loop should share, read off one scan, or None to
    let render_ppi decide per file. None on anything unreadable: a window is
    a nicety and a render is not, so this never costs a frame."""
    try:
        decoded = decode_source(nids_path)
        if decoded.get('kind') == 'radial':
            return min(float(decoded['rng'][-1]), 300.0)
    except Exception as e:                               # noqa: BLE001
        log.warning("panel window undecided (%s); per-frame ranges.", e)
    return None


def _l2_cut_time(vol, moment, tilt):
    """When the cut a Level II frame shows began, off the volume's index
    (no decode), or None. A column product is the whole volume's: None, and
    the frame takes the volume's own start."""
    if tilt is None:
        return None
    try:
        idx = vol.index()
        el = nexrad_l2.choose_cut(idx, l2_base(moment), tilt)
        c = idx["cuts"].get(str(el)) if el is not None else None
        if c:
            return datetime.fromtimestamp(c["t0"] / 1000.0, tz=timezone.utc)
    except Exception:                                    # noqa: BLE001
        pass
    return None


def _l2_motion(icao, spec, when):
    """SRV's storm motion for a loop: `spec` as the rail gives it ('240/35',
    or 'bunkers'/None for the Bunkers right mover off the model column at
    the radar for the hour of `when`), or None when neither answers."""
    import nexrad_l2_analysis
    _name, _st, lat, lon = SITES[icao]
    try:
        return nexrad_l2_analysis.resolve_motion(spec or "bunkers", icao,
                                                 lat, lon, when)
    except Exception as e:                               # noqa: BLE001
        log.warning("storm motion unresolved (%s)", e)
        return None


NOWCAST_SCANS = 5


def _panel_nowcast(icao, n, wwa=True, counties=True, view_km=None,
                   threshold=None, aspect=1.0, pane_h=None, overlay=False,
                   vector_map=False, jobs=1, smooth=False):
    """panel() for NOWC: the newest NOWCAST_SCANS reflectivity scans
    fetched (the ones the N0B loop has, mostly), nexrad_nowcast run over
    them, and one frame a lead (5 to 60 min) drawn by the same render_ppi,
    cache slots, overlay and threshold layers as a scan -- each wearing
    the warnings in effect at ITS time. Frames are keyed by the scan they
    start from, so a loop asked again before a new scan replays."""
    import nexrad_nowcast
    try:
        files = recent_nexrad_files(icao, "N0B", NOWCAST_SCANS)
    except FeedUnreachable as e:
        _say("PANEL_ERROR", str(e))
        _say("PANEL_DONE", 0)
        return 0
    if not files:
        _say("PANEL_ERROR", _no_files_note(icao, "N0B"))
        _say("PANEL_DONE", 0)
        return 0
    files = [(f, u) for f, u in files if _parse_valid(f) is not None]
    files.sort(key=lambda fu: _parse_valid(fu[0]))
    base = _parse_valid(files[-1][0])
    leads = list(nexrad_nowcast.LEADS_MIN)
    if n and 0 < int(n) < len(leads):
        leads = leads[:int(n)]

    def slot(lead):
        return panel_frame_path(
            icao, "NOWC", base + timedelta(minutes=lead), bool(wwa),
            view_km=view_km, threshold=threshold, aspect=aspect,
            pane_h=pane_h, overlay=overlay, vector_map=vector_map,
            stamp=base.strftime('%Y%m%d_%H%M') + f"_f{lead:02d}",
            smooth=smooth)
    served = []
    todo = []
    for lead in leads:
        out = slot(lead)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            _say("PANEL_FRAME", (base + timedelta(minutes=lead)).isoformat(),
                 os.path.abspath(out))
            served.append(out)
        else:
            todo.append((lead, out))
    if not todo:
        _say("PANEL_DONE", len(served))
        return len(served)
    _say("PANEL_NOTE", f"fetching {len(files)} scans for the nowcast…")
    scans = []
    failed = None
    with ThreadPoolExecutor(max_workers=min(8, len(files))) as ex:
        futs = {ex.submit(download_nids, url, fname, icao, "N0B"): fname
                for fname, url in files}
        for fut in as_completed(futs):
            fname = futs[fut]
            try:
                path = fut.result()
                radial = read_level3(path)
            except Exception as e:                       # noqa: BLE001
                log.warning("nowcast scan %s: %s", fname, e)
                failed = failed or e
                continue
            if radial.get("kind") != "radial":
                continue
            scans.append((_parse_valid(fname), radial))
    if not scans:
        _say("PANEL_ERROR", "no reflectivity scan could be read for the "
             f"nowcast ({_fetch_why(failed)})")
        _say("PANEL_DONE", len(served))
        return len(served)
    _say("PANEL_NOTE", f"reading the motion of {len(scans)} scans…")
    frames, info = nexrad_nowcast.nowcast(scans, leads=[l for l, _o in todo])
    if info.get("still"):
        _say("PANEL_NOTE", "no motion to read: the newest scan is carried "
             "unmoved")
    elif info.get("motion"):
        d, kt = info["motion"]
        _say("PANEL_NOTE", f"storms from {d:03.0f}° at {kt:.0f} kt")
    wwa_alerts = None
    if wwa and _HAVE_WWA:
        with contextlib.suppress(Exception):
            wwa_alerts = _start_wwa_fetch(icao, base)()
    outs = dict(todo)
    ready = [(valid, NowcastJob(radial),
              outs[int(round((valid - base).total_seconds() / 60.0))])
             for valid, radial in frames]
    with _loop_caches():
        served += _panel_render(icao, "NOWC", ready, view_km, wwa,
                                wwa_alerts, counties, threshold, aspect,
                                pane_h, overlay, vector_map, jobs=jobs,
                                smooth=smooth, live_from=base)
    _say("PANEL_DONE", len(served))
    return len(served)


def _panel_l2(icao, code, n, wwa=True, counties=True, view_km=None,
              threshold=None, aspect=1.0, pane_h=None, overlay=False,
              vector_map=False, jobs=1, motion=None, smooth=False):
    """panel() for a Level II code (L2VEL@0.5): the last N passes of the
    tilt off the AWS buckets, each volume fetched from its front only as
    far as its last cut that holds the moment at that tilt, and drawn by
    the same render_ppi, cache slots, overlay and threshold layers as a
    Level III loop.

    A volume gives a frame for EVERY pass of the tilt (nexrad_l2.tilt_cuts):
    with SAILS the radar comes back down to 0.5 mid-volume, Level III sends
    each pass as its own N0B, and a loop that drew only the first ran at
    half their pace (Evan, 2026-09-30: velocity "only updates every 2
    reflectivity updates"). N frames is N passes, so SAILS halves the
    volumes fetched; the first pass keeps the volume's old cache slot.

    A frame's time is its cut's own start, not the volume's: a 19.5 deg
    cut comes four minutes after the volume's 0.5, and the linked panes
    pair frames by time. The volume the radar is still scanning (the chunks
    bucket) gives a frame as soon as its cut is complete; one not there
    yet is left for the next catch-up, not drawn half.

    The analysis products (nexrad_l2_analysis) ride the same loop: DV and
    SRV off the velocity cut, the column products (no tilt) off the whole
    volume -- fetched whole, so a live volume gives its frame once it ends.
    SRV's storm motion is settled once for the loop (`motion`: '240/35', or
    'bunkers' off the model column at the radar), so every frame takes out
    the same one and the bar says which."""
    moment, tilt = nexrad_l2.parse_code(code)
    column = tilt is None
    try:
        vols = nexrad_l2.recent_volumes(icao, n)
    except nexrad_l2.L2Unreachable as e:
        _say("PANEL_ERROR", str(e))
        _say("PANEL_DONE", 0)
        return 0
    if not vols:
        _say("PANEL_ERROR", f"no Level II volumes for {icao} in three days "
             "— the radar may be down; its status message (!) says why")
        _say("PANEL_DONE", 0)
        return 0
    if moment == "SRV":
        motion = _l2_motion(icao, motion, vols[-1].valid)
        if motion is None:
            _say("PANEL_ERROR", "no storm motion for SRV: the model column "
                 "at the radar did not answer, so there is no Bunkers motion "
                 "— set one by hand (Storm motion on the rail)")
            _say("PANEL_DONE", 0)
            return 0
        _say("PANEL_NOTE", f"storm motion {motion.text()} ({motion.source})")
    else:
        motion = None

    base = l2_base(moment)
    stamp0 = '%Y%m%d_%H%M%S'

    def cuts_of(idx):
        """The cuts a volume gives frames for: every pass of the tilt
        (nexrad_l2.tilt_cuts -- SAILS goes back to 0.5 mid-volume), or the
        whole volume (None) for a column product."""
        return [None] if column else nexrad_l2.tilt_cuts(idx, base, tilt)

    def frame_out(ref, el, first):
        # The first pass keeps the slot a volume's one frame always had,
        # so a loop drawn before SAILS passes were is still replayed.
        stamp = ref.valid.strftime(stamp0)
        if not first:
            stamp += f"_c{el}"
        return panel_frame_path(icao, code, ref.valid, bool(wwa),
                                view_km=view_km, threshold=threshold,
                                aspect=aspect, pane_h=pane_h, overlay=overlay,
                                vector_map=vector_map, stamp=stamp,
                                motion=motion, smooth=smooth)

    def cut_time(idx, el, ref):
        c = idx.get("cuts", {}).get(str(el)) if el is not None else None
        if c and c.get("t0"):
            return datetime.fromtimestamp(c["t0"] / 1000.0, tz=timezone.utc)
        return ref.valid

    # A loop of n frames is n passes of the tilt, as a Level III loop is n
    # products: with SAILS that is half as many volumes. How many passes a
    # volume makes is read off the newest one already on disk.
    def per_volume(refs):
        for ref in reversed(refs):
            idx = nexrad_l2.Volume(ref).index()
            if idx.get("plan"):
                return max(1, len(cuts_of(idx)))
        return 1

    def trim(refs, k):
        """The newest volumes that hold n passes at k a volume, and one
        more: the one the radar is scanning may have made only its first."""
        if k <= 1:
            return refs
        need = -(-n // k) + 1
        return refs[-need:]

    vols = trim(vols, per_volume(vols))

    todo, served, known = [], [], []
    for ref in vols:
        vol = nexrad_l2.Volume(ref)
        idx = vol.index()
        if not (idx.get("plan") or idx.get("complete")):
            todo.append((ref, vol))
            continue
        els = cuts_of(idx)
        if not els:
            todo.append((ref, vol))
            continue
        missing = False
        for k, el in enumerate(els):
            out = frame_out(ref, el, k == 0)
            if os.path.exists(out) and os.path.getsize(out) > 0:
                valid = cut_time(idx, el, ref)
                _say("PANEL_FRAME", valid.isoformat(), os.path.abspath(out))
                served.append(out)
                known.append(valid)
            else:
                missing = True
        if missing:
            todo.append((ref, vol))

    wwa_job = None
    no_cut = []
    failed = []
    n_ready = 0

    def get(item):
        """A volume fetched through its last pass of the tilt (as far as
        the radar has got, for the one it is scanning): [(valid, el, drawn
        already)] of the passes complete, and its index."""
        ref, vol = item
        if column:
            # Every tilt of the volume: whole, or nothing yet.
            idx = vol.fetch()
            if not idx.get("complete"):
                return [], None
            return [(ref.valid, None, False)], idx
        el, idx = vol.ensure_cut(base, tilt)
        if el is None:
            return None, idx
        els = cuts_of(idx)
        last = els[-1]
        if not nexrad_l2.cut_done(idx, last):
            idx = vol.fetch(stop=lambda i: nexrad_l2.cut_done(i, last))
        got = []
        for k, e in enumerate(els):
            c = idx["cuts"].get(str(e))
            if not c or not (c["end"] or idx.get("complete")):
                continue                   # live: the radar is not there yet
            out = frame_out(ref, e, k == 0)
            got.append((cut_time(idx, e, ref), e,
                        os.path.exists(out) and os.path.getsize(out) > 0))
        return got, idx

    def collect(pairs):
        """(item, future-or-result) -> ready tuples, newest last."""
        nonlocal wwa_job
        got = []
        for (ref, vol), res in pairs:
            try:
                cuts, idx = res.result() if hasattr(res, "result") else res
            except Exception as e:                       # noqa: BLE001
                log.warning("Level II fetch %s failed: %s", ref.key, e)
                failed.append(e)
                continue
            if cuts is None:
                if idx is not None:
                    no_cut.append(idx)
                continue
            for valid, el, drawn in cuts:
                first = el is None or el == (cuts_of(idx) or [el])[0]
                out = frame_out(ref, el, first)
                if drawn:
                    if out not in served:
                        # Its index was gone (pruned), its frame was not.
                        _say("PANEL_FRAME", valid.isoformat(),
                             os.path.abspath(out))
                        served.append(out)
                        known.append(valid)
                    continue
                got.append((valid, L2Job(vol, moment, tilt, motion, el=el),
                            out))
            if got and wwa_job is None and wwa and _HAVE_WWA:
                wwa_job = _start_wwa_fetch(
                    icao, min(r.valid for r, _v in todo))
        return sorted(got, key=lambda r: r[0])

    def draw(ready, wwa_alerts, jobs):
        # The live edge is the newest frame the loop will hold, drawn now
        # or replayed.
        live = max(known + [v for v, _j, _o in ready], default=None)
        with _loop_caches():
            return _panel_render(icao, code, ready, view_km, wwa, wwa_alerts,
                                 counties, threshold, aspect, pane_h, overlay,
                                 vector_map, jobs=jobs, smooth=smooth,
                                 live_from=live)

    if todo:
        _say("PANEL_NOTE", f"fetching {len(todo)} Level II volumes"
             + (" whole (every tilt)" if column else "") + "…")
        # The newest volume first, and drawn while the rest come in: it is
        # the picture the pane is waiting on (a 24-volume fetch is ~10 s).
        # A live volume not yet at the tilt gives nothing; the next newest
        # is then the first picture.
        first, rest = [], list(todo)
        while rest and not first:
            item = rest.pop()
            try:
                res = get(item)
            except Exception as e:                       # noqa: BLE001
                res = e
            first = collect([(item, _Done(res))])
            if not isinstance(res, Exception) and res[1] is not None \
                    and res[1].get("plan"):
                # Now the plan is known: only as many volumes as n passes.
                k = max(1, len(cuts_of(res[1])))
                keep = {r.key for r in trim(vols, k)}
                rest = [it for it in rest if it[0].key in keep]
        ex = ThreadPoolExecutor(max_workers=min(6, max(1, len(rest))))
        futs = [(item, ex.submit(get, item)) for item in rest]
        wwa_alerts = None
        try:
            if first:
                with contextlib.suppress(OSError):
                    write_table(icao, code)
                wwa_alerts = wwa_job() if wwa_job is not None else None
                got = draw(first, wwa_alerts, 1)
                served += got
                n_ready += len(first)
                known.extend(v for v, _j, _o in first)
            ready = collect(futs)
        finally:
            ex.shutdown(wait=True)
        n_ready += len(ready)
        if ready:
            if wwa_alerts is None and wwa_job is not None:
                wwa_alerts = wwa_job()
            if not first:
                with contextlib.suppress(OSError):
                    write_table(icao, code)
            served += draw(ready, wwa_alerts if wwa_alerts is not None
                           else ([] if wwa else None), jobs)
        if not n_ready and not served:
            if no_cut:
                _say("PANEL_ERROR", _l2_no_tilt_note(icao, tilt, no_cut))
            elif failed:
                _say("PANEL_ERROR", "the AWS Level II bucket listed "
                     f"{len(todo)} volumes but would not serve them "
                     f"({_fetch_why(failed[0])})")
    _prune_cache(panel_dir(icao, code), suffix='.png', protect=served)
    with contextlib.suppress(Exception):
        nexrad_l2.prune(icao, protect={r.key for r in vols})
    _say("PANEL_DONE", len(served))
    return len(served)


class _Done:
    """A result (or an exception) dressed as a finished future."""

    def __init__(self, res):
        self.res = res

    def result(self):
        if isinstance(self.res, BaseException):
            raise self.res
        return self.res


def _l2_no_tilt_note(icao, tilt, idxs):
    """Why a Level II loop came back empty: the tilt is above what the
    radar is scanning (clear-air VCP 35 stops at 6.4 deg)."""
    tops = sorted({(i.get("vcp"), max(a for a, _k in i["plan"]))
                   for i in idxs if i.get("plan")})
    if tops:
        vcp, top = tops[-1]
        return (f"no {tilt:g}° cut in {icao}'s recent volumes — VCP {vcp} "
                f"tops out at {top:.1f}°")
    return f"no {tilt:g}° cut in {icao}'s recent volumes"


def _panel_vwp(icao, n):
    """The VWP is one time-height wall, not a loop — the pane gets a single
    frame whose cache slot is keyed by the newest volume AND the width asked
    for (a 48-column wall is not a 12-column wall rendered lazily)."""
    try:
        files = recent_nexrad_files(icao, "NVW", max(2, n))
    except FeedUnreachable as e:
        _say("PANEL_ERROR", str(e))
        _say("PANEL_DONE", 0)
        return 0
    if not files:
        _say("PANEL_ERROR", _no_files_note(icao, "NVW"))
        _say("PANEL_DONE", 0)
        return 0
    try:
        paths = [download_nids(url, fn, icao, "NVW") for fn, url in files]
    except Exception as e:                               # noqa: BLE001
        log.warning("NVW fetch failed: %s", e)
        _say("PANEL_ERROR", "the Unidata THREDDS radar feed listed the VAD "
             f"tables but would not serve them ({_fetch_why(e)})")
        _say("PANEL_DONE", 0)
        return 0
    newest = _parse_valid(files[-1][0])
    stamp = newest.strftime('%Y%m%d_%H%M') if newest else 'unknown'
    out = os.path.join(panel_dir(icao, "NVW"),
                       f"{icao.lower()}_nvw_{stamp}_x{len(files)}.png")
    if not (os.path.exists(out) and os.path.getsize(out) > 0):
        _say("PANEL_NOTE", "building the VAD wind wall…")
        tmp = out + ".tmp.png"
        render_vwp(paths, icao, tmp, dpi=PANEL_DPI)
        os.replace(tmp, out)
    _say("PANEL_FRAME", newest.isoformat() if newest else "?",
         os.path.abspath(out))
    _prune_cache(panel_dir(icao, "NVW"), suffix='.png', protect=(out,))
    _say("PANEL_DONE", 1)
    return 1


# --------------------------------------------------------------------------
# Single frame + the loop. Same manifest contract as radar_mrms.animate, so
# the GUI flip-player picks these up with zero new wiring.
# --------------------------------------------------------------------------
def render_frame(icao, code, out_path, wwa=True, counties=True,
                 style="simple", threshold=None, motion=None, smooth=False):
    if nexrad_l2.is_l2(code):
        moment, tilt = nexrad_l2.parse_code(code)
        refs = nexrad_l2.recent_volumes(icao, 3)
        if moment == "SRV" and refs:
            motion = _l2_motion(icao, motion, refs[-1].valid)
            if motion is None:
                raise RuntimeError("no storm motion for SRV: give one "
                                   "(--motion 240/35)")
        for ref in reversed(refs):
            vol = nexrad_l2.Volume(ref)
            if tilt is None:
                if not vol.fetch().get("complete"):
                    continue              # the volume still being scanned
            elif vol.ensure_cut(l2_base(moment), tilt)[0] is None:
                continue
            job = L2Job(vol, moment, tilt, motion)
            if job.decoded().get('kind') == 'empty':
                continue
            return render_ppi(job, icao, code, out_path, wwa=wwa,
                              counties=counties, style=style,
                              threshold=threshold, smooth=smooth)
        where = "complete volume" if tilt is None else f"{tilt:g}° cut"
        raise RuntimeError(f"no {moment} from a {where} in {icao}'s newest "
                           "Level II volumes")
    files = recent_nexrad_files(icao, code, 1)
    if not files:
        raise RuntimeError(_no_files_note(icao, code))
    fname, url = files[-1]
    path = download_nids(url, fname, icao, code)
    return render_ppi(path, icao, code, out_path, wwa=wwa, counties=counties,
                      style=style, threshold=threshold, smooth=smooth)


def _render_frame_task(payload):
    """Worker entry: one PPI in a spawn process."""
    try:
        render_ppi(payload['path'], payload['icao'], payload['code'],
                   payload['out'], wwa=payload['wwa'],
                   wwa_alerts=payload['wwa_alerts'],
                   counties=payload['counties'],
                   style=payload.get('style', 'simple'),
                   threshold=payload.get('threshold'),
                   smooth=bool(payload.get('smooth')))
        return payload['i'], payload['out'], None
    except Exception as e:                               # noqa: BLE001
        return payload['i'], None, str(e)


def animate(icao, code, out_dir, n_frames=24, fps=10, make_mp4=True, wwa=True,
            counties=True, style="simple", threshold=None, smooth=False):
    icao = icao.upper()
    n_frames = max(2, min(max(IMAGE_COUNTS), int(n_frames)))
    fps = max(1, int(fps))
    _lat, _lon = SITES[icao][2], SITES[icao][3]
    extent_deg = _degree_extent(_lat, _lon, 230.0)
    warm_terrain_cache(extent_deg)

    run_stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base_tag = f"{icao.lower()}_{code.lower()}_{run_stamp}"
    run_dir = f"{out_dir.rstrip('/').rstrip(os.sep)}_{run_stamp}"
    os.makedirs(run_dir, exist_ok=True)

    _emit(0.01, f"Listing {n_frames} most-recent {code} scans for {icao}...")
    files = recent_nexrad_files(icao, code, n_frames)
    if len(files) < 2:
        raise RuntimeError(
            f"Animation needs >=2 scans; THREDDS listed only {len(files)} "
            f"{code} files for {icao}.")

    # Each frame wears the warnings of its own scan (_frame_alerts).
    valids = [_parse_valid(fn) for fn, _u in files]
    wwa_alerts = None
    if wwa and _HAVE_WWA:
        try:
            wwa_alerts = wwa_overlay.fetch_alert_timeline(
                extent_deg, min((v for v in valids if v), default=None),
                winter=True, tiers=WWA_TIERS)
        except Exception as e:                           # noqa: BLE001
            log.warning("WWA fetch failed (%s); loop renders without.", e)
            wwa_alerts = []

    _emit(0.03, f"Downloading {len(files)} scans...")
    paths = {}
    with ThreadPoolExecutor(max_workers=min(8, len(files))) as ex:
        futs = {ex.submit(download_nids, url, fn, icao, code): i
                for i, (fn, url) in enumerate(files)}
        for fut in as_completed(futs):
            paths[futs[fut]] = fut.result()

    n = len(files)
    payloads = [dict(i=i, path=paths[i], icao=icao, code=code,
                     out=os.path.join(run_dir, f"_off_{i:03d}.png"),
                     wwa=wwa, wwa_alerts=_frame_alerts(wwa_alerts, valids[i],
                                                       valids[-1]),
                     counties=counties, style=style, threshold=threshold,
                     smooth=smooth)
                for i in range(n)]
    rendered = {}
    workers = _radar_worker_count(n)
    used_parallel = False
    if workers > 1:
        ctx = multiprocessing.get_context("spawn")
        _blas_prior = _pin_worker_blas_threads(1)
        ex = ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                                 initializer=_anim_pool_init)
        try:
            _emit(0.05, f"Rendering {n} frames on {workers} workers...")
            futs = [ex.submit(_render_frame_task, p) for p in payloads]
            done = 0
            for fut in as_completed(futs, timeout=max(600, 30 * n)):
                i, out, err = fut.result()
                done += 1
                if out:
                    rendered[i] = out
                else:
                    log.warning("Frame %d failed (%s); skipping.", i, err)
                _emit(0.05 + 0.85 * (done / n), f"Rendered {done}/{n} frames...")
            used_parallel = True
        except Exception as e:                           # noqa: BLE001
            log.warning("Parallel render unavailable (%s); sequential.", e)
            rendered = {}
        finally:
            ex.shutdown(wait=used_parallel, cancel_futures=not used_parallel)
            _restore_worker_thread_env(_blas_prior)

    if not used_parallel:
        for p in payloads:
            i = p['i']
            try:
                render_ppi(p['path'], icao, code, p['out'], wwa=wwa,
                           wwa_alerts=p['wwa_alerts'], counties=counties,
                           style=style, threshold=threshold, smooth=smooth)
                rendered[i] = p['out']
            except Exception as e:                       # noqa: BLE001
                log.warning("Frame %d failed (%s); skipping.", i, e)
            _emit(0.05 + 0.85 * ((i + 1) / n), f"Rendered {i + 1}/{n} frames...")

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
            mp4_note = ("ffmpeg not found. Install ffmpeg, or: "
                        "pip install imageio-ffmpeg")
            log.warning(mp4_note)
            print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
        else:
            mp4_path = os.path.join(run_dir, f"anim_{base_tag}.mp4")
            _emit(0.95, "Encoding MP4 (ffmpeg, crf 18)...")
            import matplotlib.image as mpimg
            try:
                h0, w0 = mpimg.imread(frames[0]).shape[:2]
            except Exception:                            # noqa: BLE001
                h0, w0 = 0, 0
            if w0 >= 2 and h0 >= 2:
                w0 -= w0 % 2
                h0 -= h0 % 2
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
            except subprocess.CalledProcessError as e:
                mp4_note = ("ffmpeg failed: "
                            f"{((e.stderr or '').strip()[-300:]) or 'unknown'}")
                log.warning(mp4_note)
                print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
                mp4_path = ""

    _emit(1.0, "Done")
    print(f"ANIM_FRAMES_DIR {os.path.abspath(run_dir)}")
    print(f"ANIM_FRAME_COUNT {count}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {os.path.abspath(mp4_path) if mp4_path else 'NONE'}")
    print(f"Success: {icao} {code} loop with {count} frames -> {run_dir}"
          + (f" (MP4: {mp4_path})" if mp4_path else f" (MP4: none - {mp4_note})"))
    return run_dir


def main(argv=None):
    p = argparse.ArgumentParser(
        description="FrostByte NEXRAD Level III dual-pol frame/loop")
    p.add_argument('site', help="WSR-88D site (KLOT, LOT, 'KLOT — Chicago, IL')")
    p.add_argument('product', help="NIDS product code (N0B, N0C, DVL, NVW, "
                   "...) or a Level II one: L2REF@0.5, or L2VEL with --tilt")
    p.add_argument('--out', default=None, help="Output PNG path (single frame) "
                   "or directory stem (--animate)")
    p.add_argument('--animate', action='store_true',
                   help="Render an N-frame loop + MP4")
    p.add_argument('--frames', type=int, default=24,
                   help="Frames in the loop / VAD columns in the VWP "
                        "(default: %(default)s)")
    p.add_argument('--fps', type=int, default=10,
                   help="Playback fps (default: %(default)s)")
    p.add_argument('--no-mp4', action='store_true',
                   help="Skip MP4 encode (frames only)")
    wwa_grp = p.add_mutually_exclusive_group()
    wwa_grp.add_argument('--wwa', dest='wwa', action='store_true', default=True,
                         help="Overlay active NWS hazards (default: on)")
    wwa_grp.add_argument('--no-wwa', dest='wwa', action='store_false',
                         help="Disable the NWS warning overlay")
    cty_grp = p.add_mutually_exclusive_group()
    cty_grp.add_argument('--counties', dest='counties', action='store_true',
                         default=True, help="County boundaries (default: on)")
    cty_grp.add_argument('--no-counties', dest='counties',
                         action='store_false')
    p.add_argument('--style', default='simple', choices=STYLES,
                   help="simple (default): the maximized picture with the "
                        "COD-style data bar as its only caption. tv: the "
                        "broadcast plate — glass header, margin colorbar, "
                        "hazard key band.")
    p.add_argument('--panel', action='store_true',
                   help="GUI pane mode: render the last --frames scans into "
                        "the shared cache (never the output tree) and speak "
                        "PANEL_FRAME lines as each is ready — the COD page's "
                        "click-to-load, not a file product. Implies the "
                        "simple style; ignores --animate/--out.")
    p.add_argument('--threshold', type=float, default=None,
                   help="Hide gates below this value, in the product's own "
                        "unit (velocity by magnitude; HHC and VWP ignore it)")
    p.add_argument('--smooth', action='store_true',
                   help="Draw the gates smoothed -- resampled onto the "
                        "frame's pixels, bilinear between gate centers -- "
                        "instead of one flat block each (HHC stays blocky)")
    p.add_argument('--aspect', type=float, default=1.0,
                   help="--panel: frame width over height (the GUI pane's "
                        "shape); the same ground area, drawn wider")
    p.add_argument('--pane-h', type=int, default=None,
                   help="--panel: draw for a GUI pane this many screen "
                        "pixels tall (type at true size on screen)")
    p.add_argument('--view-km', type=float, default=None,
                   help="--panel: draw every frame over this radius instead "
                        "of the product's own (the GUI's linked panes)")
    p.add_argument('--overlay', action='store_true',
                   help="--panel: keep labels, warning polygons, rings, the "
                        "scale and the data bar out of the frames and write "
                        "them beside each as data for the GUI to draw at any "
                        "zoom (nexrad_overlay)")
    p.add_argument('--vector-map', action='store_true',
                   help="--panel --overlay: the map's lines and the towns on "
                        "it ride beside the frames too, for the GUI to draw "
                        "at any zoom")
    p.add_argument('--no-topo', action='store_true',
                   help="Disable ETOPO terrain shading (FB_NO_TOPO=1 works too)")
    p.add_argument('--tilt', type=float, default=None,
                   help="Level II: the elevation angle (deg) for a code given "
                        "without one (L2VEL --tilt 1.3); the volume's nearest "
                        "cut is drawn")
    p.add_argument('--jobs', type=int, default=1,
                   help="--panel: render the loop behind its newest frame in "
                        "this many forked workers (1: one at a time)")
    p.add_argument('--motion', default=None,
                   help="Level II SRV: the storm motion to take out, "
                        "DIR/KT it comes from (240/35), or 'bunkers' (the "
                        "default: the Bunkers right mover off the RAP/GFS "
                        "column at the radar)")
    p.add_argument('--xsect', default=None, metavar="LAT,LON,LAT,LON",
                   help="A vertical cross-section from A to B through one "
                        "Level II volume, of the product's moment (REF, DV, "
                        "SRV, VEL, SW, ZDR, RHO, KDP; a Level III code picks "
                        "its family). Speaks XSECT_FRAME <path>.")
    p.add_argument('--at', default=None,
                   help="--xsect: the valid time (ISO) of the frame the "
                        "line was drawn on; its volume is sliced (default: "
                        "the newest whole volume)")
    args = p.parse_args(argv)

    if args.no_topo:
        os.environ['FB_NO_TOPO'] = '1'

    icao = resolve_site(args.site)
    if icao is None:
        p.error(f"Unknown NEXRAD site {args.site!r}")
    code = args.product.strip().upper()
    if args.xsect:
        try:
            v = [float(x) for x in args.xsect.replace(" ", "").split(",")]
            if len(v) != 4:
                raise ValueError
        except ValueError:
            p.error("--xsect wants LAT,LON,LAT,LON")
        at = None
        if args.at:
            at = datetime.fromisoformat(args.at.replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
        try:
            got = xsect(icao, code, (v[0], v[1]), (v[2], v[3]), at=at,
                        out_path=args.out, motion=args.motion)
        except Exception as e:                           # noqa: BLE001
            log.error("cross-section failed: %s", e)
            _say("XSECT_ERROR", f"the cross-section failed ({e})")
            return 1
        return 0 if got else 1
    if (code.startswith("L2") and "@" not in code
            and code[2:] in nexrad_l2.MOMENTS + nexrad_l2.SWEEP_PRODUCTS):
        code = nexrad_l2.make_code(code[2:], args.tilt
                                   if args.tilt is not None else 0.5)
    elif args.tilt is not None and nexrad_l2.is_l2(code):
        code = nexrad_l2.with_tilt(code, args.tilt)
    if not known_code(code):
        p.error(f"Unknown product {args.product!r} (Level III: "
                f"{' '.join(sorted(PRODUCTS))}; Level II: L2<moment>@<tilt>, "
                f"moment one of "
                f"{' '.join(nexrad_l2.MOMENTS + nexrad_l2.SWEEP_PRODUCTS)}; "
                f"or a column product, "
                f"{' '.join('L2' + m for m in nexrad_l2.VOLUME_PRODUCTS)})")
    if args.animate and nexrad_l2.is_l2(code):
        p.error("--animate is Level III only; a Level II loop is the pane's "
                "(--panel), and its Save writes the GIF/MP4")

    try:
        import fb_paths
        if args.panel:
            n = max(1, min(max(IMAGE_COUNTS), args.frames))
            panel(icao, code, n, wwa=args.wwa, counties=args.counties,
                  view_km=args.view_km, threshold=args.threshold,
                  aspect=args.aspect, pane_h=args.pane_h,
                  overlay=args.overlay, vector_map=args.vector_map,
                  jobs=args.jobs, motion=args.motion, smooth=args.smooth)
            return 0
        if site_product(icao, code) is None:
            raise RuntimeError(_no_product_note(icao, code))
        code = site_product(icao, code)
        if code == "NVW":
            # The VWP is one time-height wall built FROM the last N tables —
            # looping it frame by frame would just wiggle the newest column.
            n = max(2, min(max(IMAGE_COUNTS), args.frames))
            files = recent_nexrad_files(icao, code, n)
            if not files:
                raise RuntimeError(f"THREDDS lists no NVW files for {icao}.")
            paths = [download_nids(url, fn, icao, code) for fn, url in files]
            out = args.out or os.path.join(
                fb_paths.output_dir("radar_nexrad"),
                f"radar_nexrad_{icao.lower()}_nvw.png")
            render_vwp(paths, icao, out)
            return 0
        if args.animate:
            out_dir = args.out or os.path.join(
                fb_paths.output_dir("radar_nexrad"),
                f"anim_nexrad_{icao.lower()}_{code.lower()}")
            animate(icao, code, out_dir, n_frames=args.frames, fps=args.fps,
                    make_mp4=not args.no_mp4, wwa=args.wwa,
                    counties=args.counties, style=args.style,
                    threshold=args.threshold, smooth=args.smooth)
            return 0
        out = args.out or os.path.join(
            fb_paths.output_dir("radar_nexrad"),
            f"radar_nexrad_{icao.lower()}_"
            f"{(nexrad_l2.slug(code) if nexrad_l2.is_l2(code) else code).lower()}"
            ".png")
        render_frame(icao, code, out, wwa=args.wwa, counties=args.counties,
                     style=args.style, threshold=args.threshold,
                     motion=args.motion, smooth=args.smooth)
    except Exception as e:                               # noqa: BLE001
        log.error("Failed to render NEXRAD frame: %s", e)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
