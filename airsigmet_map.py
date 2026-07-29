#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone FrostByte AIR/SIGMET Map Tool.

Plots active AIRMETs, SIGMETs and international SIGMETs as hazard-colored
polygons on a FrostByte-themed cartopy map. Data comes from the free NWS
Aviation Weather Center (ADDS/AWC) API — no key required:

    https://aviationweather.gov/api/data/airsigmet   (domestic AIRMET/SIGMET)
    https://aviationweather.gov/api/data/isigmet      (international SIGMET)

These are *area* products (polygons), which is why this lives in the Aviation
specialty tab as a map rather than a per-station text lookup. For the
station-centric text view (`frostbyte.py mets ICAO`), a point-in-polygon test
against these same feeds is done in frostbyte.py.

Styling matches obs_meteogram.py: blue-glass title plate (left) + FrostByte
emblem badge with byline (right), cyan GLASS_ACCENT frame.

Usage:
    python airsigmet_map.py --region conus
    python airsigmet_map.py --region global --hazard convective
    python airsigmet_map.py --region atlantic --hazard turb
"""

import argparse
import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
import fb_banner        # broadcast banner (shared house header)
# --- end FrostByte paths ---
import tempfile
import traceback
from datetime import datetime, timezone
from io import BytesIO

import requests
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
from matplotlib.patches import Patch, FancyBboxPatch, Polygon as MplPolygon
from PIL import Image as PILImage

import cartopy.crs as ccrs
import cartopy.feature as cfeature

# --- THEME SETTINGS (shared FrostByte tropical_wpac look) ---
plt.rcParams['font.family'] = 'DejaVu Sans'
FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
LAND_COLOR = '#2B2B2B'
OCEAN_COLOR = '#1A2A3A'
BORDER_COLOR = '#5A5A5A'
STATE_COLOR = '#454545'
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL = '#222A35'     # Cool dark slate for the frosted body
GRIDLINE_COLOR = '#3932A0'   # muted indigo lat/lon graticule (matches sat.py)
COAST_HALO = '#0A141D'       # near-black under-stroke that crisps up the cyan coastline
CITY_DOT_COLOR = '#FFD966'   # gold city dots (matches sat.py / tropical_wpac gazetteer)

plt.rcParams.update({
    'text.color': 'white',
    'axes.labelcolor': 'white',
    'xtick.color': 'white',
    'ytick.color': 'white',
    'axes.edgecolor': GLASS_ACCENT,
    'axes.linewidth': 2.0,
    'figure.facecolor': FIG_BG_COLOR,
    'axes.facecolor': AXES_BG_COLOR,
})
pe_stroke = [pe.withStroke(linewidth=2, foreground='black')]

EMBLEM_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
FROSTBYTE_ICON = os.path.join(EMBLEM_DIR, 'frostbyte_metoc_icon.svg')
_ICON_FALLBACKS = [os.path.join('./icons', 'frostbyte_metoc_icon.svg')]
_ICON_CACHE = {}

AWC_BASE = "https://aviationweather.gov/api/data"

# --- CONUS roads / cities overlay (ported from sat.py) ------------------------
_PROJ_DIR = os.path.dirname(os.path.abspath(__file__))
INTERSTATES_SHP = os.path.join(_PROJ_DIR, 'shapefiles', 'tl_2023_us_primaryroads.shp')
try:
    import cartopy.io.shapereader as shpreader
    GLOBAL_ROAD_GEOMS = list(shpreader.Reader(INTERSTATES_SHP).geometries())
except Exception as e:
    print(f"[DEBUG] interstate shapefile unavailable ({e}); skipping roads.")
    GLOBAL_ROAD_GEOMS = []

cities = [
    {'name': 'New York',    'lat': 40.7128,  'lon': -74.0060},
    {'name': 'Chicago',     'lat': 41.8781,  'lon': -87.6298},
    {'name': 'Los Angeles', 'lat': 34.0522,  'lon': -118.2437},
    {'name': 'Houston',     'lat': 29.7604,  'lon': -95.3698},
    {'name': 'Phoenix',     'lat': 33.4484,  'lon': -112.0740},
    {'name': 'Atlanta',     'lat': 33.7490,  'lon': -84.3880},
    {'name': 'Denver',      'lat': 39.7392,  'lon': -104.9903},
    {'name': 'Seattle',     'lat': 47.6062,  'lon': -122.3321},
    {'name': 'Miami',       'lat': 25.7617,  'lon': -80.1918},
    {'name': 'Dallas',      'lat': 32.7767,  'lon': -96.7970},
    {'name': 'Boston',      'lat': 42.3601,  'lon': -71.0589},
    {'name': 'Philadelphia','lat': 39.9526,  'lon': -75.1652},
    {'name': 'San Diego',   'lat': 32.7157,  'lon': -117.1611},
    {'name': 'San Jose',    'lat': 37.3382,  'lon': -121.8863},
    {'name': 'San Antonio', 'lat': 29.4241,  'lon': -98.4936},
    {'name': 'Jacksonville','lat': 30.3322,  'lon': -81.6556},
    {'name': 'Indianapolis','lat': 39.7684,  'lon': -86.1580},
    {'name': 'Nashville',   'lat': 36.1627,  'lon': -86.7816},
    {'name': 'Charlotte',   'lat': 35.2271,  'lon': -80.8431},
    {'name': 'Detroit',     'lat': 42.3314,  'lon': -83.0458},
    {'name': 'Milwaukee',   'lat': 43.0389,  'lon': -87.9065},
    {'name': 'St. Louis',   'lat': 38.6270,  'lon': -90.1994},
    {'name': 'Salt Lake',   'lat': 40.7608,  'lon': -111.8910},
    {'name': 'Portland',    'lat': 45.5051,  'lon': -122.6750},
    {'name': 'DC',          'lat': 38.9072,  'lon': -77.0369},
]

# ====================================================================
# Hazard styling. AWC 'hazard' values seen across the two feeds:
#   airsigmet: CONVECTIVE, TURB, ICE, IFR, MTN OBSCN, ASH
#   isigmet:   TS, TURB, ICE, MTW, TC, VA, ...
# Each maps to a normalized category so the -hazard filter and the legend
# stay tidy, and every category gets a distinct, readable color.
# ====================================================================
HAZARD_CATEGORIES = {
    'convective': {'label': 'Convective / TS', 'color': '#FF4D4D',
                   'keys': ('CONVECTIVE', 'TS', 'TSGR', 'TC')},
    'turb':       {'label': 'Turbulence',       'color': '#FFB020',
                   'keys': ('TURB', 'MTW')},
    'ice':        {'label': 'Icing',            'color': '#4DD2FF',
                   'keys': ('ICE', 'ICING')},
    'ifr':        {'label': 'IFR / Mtn Obscn',  'color': '#5CE05C',
                   'keys': ('IFR', 'MTN OBSCN', 'MT OBSC')},
    'ash':        {'label': 'Volcanic Ash',     'color': '#C77DFF',
                   'keys': ('ASH', 'VA')},
}
OTHER_CATEGORY = {'label': 'Other', 'color': '#B0B0B0'}

# Map extents [lon_min, lon_max, lat_min, lat_max] and which feeds to pull.
REGIONS = {
    'conus':    {'extent': [-125, -66, 22, 50],   'feeds': ('airsigmet', 'isigmet'),
                 'title': 'CONUS'},
    'us':       {'extent': [-125, -66, 22, 50],   'feeds': ('airsigmet', 'isigmet'),
                 'title': 'CONUS'},
    'global':   {'extent': [-180, 180, -65, 78],  'feeds': ('airsigmet', 'isigmet'),
                 'title': 'Global'},
    'atlantic': {'extent': [-100, -10, 0, 55],    'feeds': ('airsigmet', 'isigmet'),
                 'title': 'Atlantic'},
    'pacific':  {'extent': [100, 180, -20, 55],   'feeds': ('isigmet',),
                 'title': 'W Pacific'},
    'epac':     {'extent': [-160, -90, 0, 40],    'feeds': ('airsigmet', 'isigmet'),
                 'title': 'E Pacific'},
}


# ====================================================================
# FROSTBYTE EMBLEM BADGE + HEADER  (ported verbatim from obs_meteogram.py)
# ====================================================================
def _icon_looks_valid(arr):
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
            print(f"[DEBUG] badge: {why} failed ({e}).")
            return
        if cand is None:
            return
        if _icon_looks_valid(cand):
            arr = cand

    png_path = os.path.splitext(path)[0] + '.png'

    def _from_png():
        return np.asarray(PILImage.open(png_path).convert('RGBA')) if os.path.exists(png_path) else None

    def _from_cairosvg():
        if not os.path.exists(path):
            return None
        import cairosvg
        png = cairosvg.svg2png(url=path, output_width=px, output_height=px)
        return np.asarray(PILImage.open(BytesIO(png)).convert('RGBA'))

    def _from_convert():
        if not os.path.exists(path):
            return None
        import subprocess
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
            tmp = tf.name
        subprocess.run(['convert', '-background', 'none', '-density', '300',
                        path, '-resize', f'{px}x{px}', f'png32:{tmp}'],
                       check=True, capture_output=True, timeout=30)
        out = np.asarray(PILImage.open(tmp).convert('RGBA'))
        try:
            os.remove(tmp)
        except Exception:
            pass
        return out

    _try(_from_png, "PNG next to SVG")
    _try(_from_cairosvg, "cairosvg")
    _try(_from_convert, "ImageMagick convert")

    if arr is None:
        print(f"[DEBUG] Badge emblem unavailable for {path}; using the drawn banner.")
    _ICON_CACHE[path] = arr
    return arr


def resolve_badge_icon(px=512):
    for cand in [FROSTBYTE_ICON] + _ICON_FALLBACKS:
        a = load_badge_icon(cand, px=px)
        if a is not None:
            return a
    return None


def _grid_step(span_deg):
    """Pick a 'nice' graticule step (deg) so an axis spanning span_deg gets at
    most ~9 gridlines — avoids the crowded 10° labels on wide (global) views."""
    for s in (2, 5, 10, 15, 20, 30, 45, 60):
        if span_deg / s <= 9:
            return s
    return 90


def _style_map_frame(ax, color=GLASS_ACCENT, lw=2.0):
    """Recolor the cartopy map's outer frame to the FrostByte cyan line (handles
    both the modern 'geo' spine and the legacy outline_patch API)."""
    try:
        ax.spines['geo'].set_edgecolor(color)
        ax.spines['geo'].set_linewidth(lw)
    except Exception:
        try:
            ax.outline_patch.set_edgecolor(color)
            ax.outline_patch.set_linewidth(lw)
        except Exception:
            pass


def _add_frost_map_features(ax, res='50m', states=True, borders=True):
    """Cyan coastlines over a near-black halo + dotted country/state lines, the
    FrostByte/tropical_wpac look (ported from sat.py)."""
    ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=COAST_HALO,
                   linewidth=2.6, zorder=2.4)
    ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=GLASS_ACCENT,
                   linewidth=1.3, zorder=2.5)
    if borders:
        ax.add_feature(cfeature.BORDERS.with_scale(res), edgecolor=GLASS_ACCENT,
                       linestyle=':', linewidth=0.9, alpha=0.85, zorder=2.5)
    if states:
        ax.add_feature(cfeature.STATES.with_scale(res), edgecolor=GLASS_ACCENT,
                       linestyle=':', linewidth=0.6, alpha=0.6, zorder=2.5)


def _frost_title_header(ax, title_top, title_bottom=None, badge="FROSTBYTE"):
    """FrostByte glass header in the top margin, pinned to the SETTLED map
    position (ported from sat.py): a compact frosted title bar on the map's left
    edge (auto-fit to text, shrinking so it clears the byline), the emblem at the
    top-right with a byline to its left, and the bar top aligned to the emblem
    top. Placed in figure coordinates from ax.get_position() so it lines up
    regardless of cartopy's aspect adjustment."""
    fig = ax.figure
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        # The legacy plate/emblem geometry args no longer apply — the
        # banner spans the image and sizes itself off the figure.
        fb_banner.draw_top_banner(fig, title_top, title_bottom)
        return

    try:
        fig.canvas.draw()
    except Exception:
        pass
    pos = ax.get_position()
    fw, fh = fig.get_size_inches()
    map_left, map_right, map_top = pos.x0, pos.x1, pos.y1

    emblem_h_in, gap_in = 0.85, 0.10
    emblem_h = emblem_h_in / fh
    emblem_w = emblem_h_in / fw
    gap = gap_in / fh
    emblem_x0 = map_right - emblem_w
    emblem_y0 = map_top + gap
    emblem_top = emblem_y0 + emblem_h
    emblem_cy = emblem_y0 + emblem_h / 2.0

    icon = resolve_badge_icon()
    if icon is not None:
        iax = fig.add_axes([emblem_x0, emblem_y0, emblem_w, emblem_h], zorder=25)
        iax.imshow(icon, interpolation='antialiased')
        iax.axis('off')
        iax.patch.set_alpha(0.0)
    else:
        bax = fig.add_axes([emblem_x0, emblem_y0, emblem_w, emblem_h], zorder=25)
        bax.set_axis_off()
        bax.set_xlim(0, 1)
        bax.set_ylim(0, 1)
        bax.add_patch(FancyBboxPatch((0.04, 0.04), 0.92, 0.92, boxstyle="round,pad=0,rounding_size=0.14",
                      transform=bax.transAxes, facecolor=GLASS_ACCENT, alpha=0.9, edgecolor='white', lw=1.6))
        bax.text(0.5, 0.5, "FB", transform=bax.transAxes, color='white', weight='bold',
                 fontsize=15, ha='center', va='center', path_effects=TEXT_OUTLINE)

    _byline = fig.text(emblem_x0 - 0.006, emblem_cy, "created by: Evan J. Lane",
                       color='#9AA0A6', fontsize=9, ha='right', va='center', zorder=25)

    bar_top = emblem_top
    bar_h = 0.62 / fh
    bar_y0 = bar_top - bar_h
    bar_x0 = map_left
    pad_x = 0.010
    x_text = bar_x0 + pad_x
    y_title = bar_top - bar_h * (0.34 if title_bottom else 0.5)
    ts = 16
    t1 = fig.text(x_text, y_title, title_top, color='white', weight='bold', fontsize=ts,
                  ha='left', va='center', zorder=22, path_effects=TEXT_OUTLINE)
    try:
        fig.canvas.draw()
        _rend = fig.canvas.get_renderer()
        _inv = fig.transFigure.inverted()
        _bb_by = _byline.get_window_extent(_rend)
        _right_limit = _inv.transform((_bb_by.x0, _bb_by.y0))[0] - 0.012
        for _ in range(16):
            bb = t1.get_window_extent(_rend)
            title_right = _inv.transform((bb.x1, bb.y0))[0]
            if title_right <= _right_limit or ts <= 6:
                break
            ts -= 1
            t1.set_fontsize(ts)
    except Exception:
        _lt = len(title_top)
        t1.set_fontsize(16 if _lt <= 40 else 12 if _lt <= 54 else 10)
    texts = [t1]
    if title_bottom:
        y_sub = bar_top - bar_h * 0.72
        t2 = fig.text(x_text, y_sub, title_bottom, color=GLASS_ACCENT, weight='bold', fontsize=11,
                      ha='left', va='center', zorder=22, path_effects=TEXT_OUTLINE)
        texts.append(t2)

    try:
        renderer = fig.canvas.get_renderer()
        inv = fig.transFigure.inverted()
        right = bar_x0
        for t in texts:
            bb = t.get_window_extent(renderer)
            right = max(right, inv.transform((bb.x1, bb.y0))[0])
        bar_w = (right - bar_x0) + 2 * pad_x
    except Exception:
        bar_w = 0.42
    bar_w = min(bar_w, (emblem_x0 - 0.015) - bar_x0)
    bar_w = max(bar_w, 0.12)

    fig.add_artist(FancyBboxPatch((bar_x0, bar_y0), bar_w, bar_h,
                   boxstyle="round,pad=0,rounding_size=0.006", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, lw=2.0,
                   zorder=20, clip_on=False, mutation_aspect=fh / fw))


def style_legend(legend):
    if not legend:
        return
    fr = legend.get_frame()
    fr.set_facecolor(GLASS_FILL)
    fr.set_edgecolor(GLASS_ACCENT)
    fr.set_alpha(0.9)
    fr.set_linewidth(2.0)
    try:
        fr.set_boxstyle("round,pad=0.4,rounding_size=0.04")
    except Exception:
        pass
    for txt in legend.get_texts():
        txt.set_color('white')
        txt.set_path_effects(pe_stroke)


# ====================================================================
# DATA
# ====================================================================
def _hazard_category(hazard):
    """Normalize an AWC hazard string to one of HAZARD_CATEGORIES (or 'other')."""
    h = (hazard or '').upper().strip()
    for cat, spec in HAZARD_CATEGORIES.items():
        for k in spec['keys']:
            if k in h:
                return cat
    return 'other'


def _cat_color(cat):
    return HAZARD_CATEGORIES.get(cat, OTHER_CATEGORY)['color'] if cat != 'other' \
        else OTHER_CATEGORY['color']


def _cat_label(cat):
    return HAZARD_CATEGORIES[cat]['label'] if cat in HAZARD_CATEGORIES else OTHER_CATEGORY['label']


def _coords_to_lonlat(coords):
    """AWC coords are a list of {'lat','lon'} dicts. Return [(lon, lat), ...],
    dropping any malformed points. Needs >=3 points to be a polygon."""
    out = []
    for p in coords or []:
        try:
            lon = float(p['lon'])
            lat = float(p['lat'])
        except (KeyError, TypeError, ValueError):
            continue
        out.append((lon, lat))
    return out


def _fmt_epoch(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime('%d/%H%MZ')
    except Exception:
        return '—'


def fetch_features(feeds):
    """Pull the requested AWC feeds and return a flat list of normalized
    feature dicts: {kind, hazard, cat, lonlat, valid_from, valid_to}."""
    feats = []
    for feed in feeds:
        url = f"{AWC_BASE}/{feed}?format=json"
        try:
            r = requests.get(url, timeout=20)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            print(f"[WARN] {feed}: fetch failed ({e}).")
            continue
        for rec in data or []:
            lonlat = _coords_to_lonlat(rec.get('coords'))
            if len(lonlat) < 3:
                continue
            if feed == 'airsigmet':
                kind = rec.get('airSigmetType', 'AIRMET')
                hazard = rec.get('hazard', '')
                vf, vt = rec.get('validTimeFrom'), rec.get('validTimeTo')
            else:  # isigmet
                kind = 'SIGMET'
                hazard = rec.get('hazard', '')
                vf, vt = rec.get('validTimeFrom'), rec.get('validTimeTo')
            feats.append({
                'kind': kind,
                'hazard': hazard,
                'cat': _hazard_category(hazard),
                'lonlat': lonlat,
                'valid_from': vf,
                'valid_to': vt,
            })
    return feats


def _in_extent(lonlat, extent, pad=8.0):
    """True if any vertex falls within the map extent (padded), so we don't
    draw features that are entirely off-map."""
    lon_min, lon_max, lat_min, lat_max = extent
    for lon, lat in lonlat:
        if (lon_min - pad) <= lon <= (lon_max + pad) and \
           (lat_min - pad) <= lat <= (lat_max + pad):
            return True
    return False


# ====================================================================
# PLOT
# ====================================================================
def generate_map(region='conus', hazard='all', out_path=None):
    region = (region or 'conus').lower()
    if region not in REGIONS:
        print(f"[WARN] Unknown region '{region}'; defaulting to conus.")
        region = 'conus'
    spec = REGIONS[region]
    extent = spec['extent']

    feats = fetch_features(spec['feeds'])

    # Hazard filter
    hazard = (hazard or 'all').lower()
    if hazard != 'all':
        feats = [f for f in feats if f['cat'] == hazard]

    # Extent filter (skip for global — show everything)
    if region not in ('global',):
        feats = [f for f in feats if _in_extent(f['lonlat'], extent)]

    now = datetime.now(timezone.utc)
    is_global = region == 'global'
    res = '110m' if is_global else '50m'

    # --- Aspect-fit figure: size the map box to the data aspect so there is no
    # empty background band above/below the map (the old fixed 16x10 left a wide
    # dark gap). A fixed header strip on top holds the title bar + emblem. ---
    lon_min, lon_max, lat_min, lat_max = extent
    data_aspect = (lon_max - lon_min) / max(1e-6, (lat_max - lat_min))
    LONG_IN = 14.5
    if data_aspect >= 1.0:
        map_w_in, map_h_in = LONG_IN, LONG_IN / data_aspect
    else:
        map_h_in, map_w_in = LONG_IN, LONG_IN * data_aspect
    HEADER_IN, SIDE_IN, BOT_IN = 1.15, 0.55, 0.55
    fig_w = map_w_in + 2 * SIDE_IN
    fig_h = map_h_in + HEADER_IN + BOT_IN

    fig = plt.figure(figsize=(fig_w, fig_h))
    ax = fig.add_axes([SIDE_IN / fig_w, BOT_IN / fig_h,
                       map_w_in / fig_w, map_h_in / fig_h], projection=ccrs.PlateCarree())
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ax.set_facecolor(OCEAN_COLOR)
    ax.add_feature(cfeature.OCEAN.with_scale(res), facecolor=OCEAN_COLOR, edgecolor='none', zorder=0)
    ax.add_feature(cfeature.LAND.with_scale(res), facecolor=LAND_COLOR, edgecolor='none', zorder=0)

    # FrostByte cyan coastlines/borders/states (+ near-black halo), sat.py theme.
    _add_frost_map_features(ax, res=res, states=not is_global)
    _style_map_frame(ax)

    # Interstate roads (US primary roads shapefile) — black under, white over —
    # for zoomed US-overlapping views only (invisible/slow at global scale).
    if GLOBAL_ROAD_GEOMS and region in ('conus', 'us', 'epac', 'atlantic'):
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='black',
                          facecolor='none', linewidth=1.0, zorder=3)
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='white',
                          facecolor='none', linewidth=0.5, zorder=3.1)

    # Lat/lon graticule with white bold, black-outlined labels (sat.py look).
    # Step scales with the span so labels never crowd (e.g. global -> 45°/20°,
    # CONUS -> 10°/5°) — keeps ~5-9 lines per axis on every region.
    xstep = _grid_step(lon_max - lon_min)
    ystep = _grid_step(lat_max - lat_min)
    gl = ax.gridlines(draw_labels=True, color=GRIDLINE_COLOR, linestyle='--',
                      alpha=0.4, linewidth=1.0, zorder=4,
                      xlocs=range(-180, 181, xstep), ylocs=range(-90, 91, ystep))
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': TEXT_OUTLINE}
    gl.ylabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': TEXT_OUTLINE}

    # City dots + outlined labels (US gazetteer; self-filters to the extent).
    hubs = {'New York', 'Los Angeles', 'Miami', 'Seattle', 'Chicago', 'Houston'}
    show = [c for c in cities if (c['name'] in hubs) or not is_global]
    vis = [c for c in show if lon_min <= c['lon'] <= lon_max and lat_min <= c['lat'] <= lat_max]
    if vis:
        ax.scatter([c['lon'] for c in vis], [c['lat'] for c in vis], color=CITY_DOT_COLOR,
                   s=25, edgecolors='black', linewidths=0.5, transform=ccrs.PlateCarree(), zorder=12)
        for c in vis:
            ax.text(c['lon'] + 0.4, c['lat'] - 0.4, c['name'], transform=ccrs.PlateCarree(),
                    color='white', fontsize=9, weight='bold', ha='left', va='top',
                    zorder=12, path_effects=TEXT_OUTLINE)

    # Draw hazard polygons, tallying categories for the legend.
    cats_present = {}
    for f in feats:
        cat = f['cat']
        color = _cat_color(cat)
        is_sig = f['kind'] == 'SIGMET'
        poly = MplPolygon(
            f['lonlat'], closed=True, transform=ccrs.PlateCarree(),
            facecolor=color, alpha=0.22 if is_sig else 0.14,
            edgecolor=color, linewidth=1.8 if is_sig else 1.2,
            linestyle='-' if is_sig else (0, (5, 3)), zorder=15 if is_sig else 14)
        ax.add_patch(poly)
        cats_present[cat] = cats_present.get(cat, 0) + 1

    # Legend from categories present (canonical order).
    order = list(HAZARD_CATEGORIES.keys()) + ['other']
    handles = []
    for cat in order:
        if cat in cats_present:
            handles.append(Patch(facecolor=_cat_color(cat), edgecolor='white',
                                  alpha=0.5, label=f"{_cat_label(cat)}  ({cats_present[cat]})"))
    handles.append(Patch(facecolor='none', edgecolor='white', linewidth=1.8, label='SIGMET (solid)'))
    handles.append(Patch(facecolor='none', edgecolor='white', linewidth=1.2,
                         linestyle='--', label='AIRMET / Outlook (dashed)'))
    leg = ax.legend(handles=handles, loc='lower left', fontsize=9, framealpha=0.9,
                    title='Active Hazards')
    if leg and leg.get_title():
        leg.get_title().set_color(GLASS_ACCENT)
        leg.get_title().set_fontweight('bold')
        leg.get_title().set_path_effects(pe_stroke)
    style_legend(leg)

    total = len(feats)
    if total == 0:
        ax.text(0.5, 0.5, 'No active AIRMETs / SIGMETs\nfor this region & filter',
                transform=ax.transAxes, ha='center', va='center', color='#DDDDDD',
                fontsize=18, fontweight='bold', path_effects=TEXT_OUTLINE, zorder=20)

    # Header last, so it pins to the settled map position.
    haz_txt = 'All hazards' if hazard == 'all' else _cat_label(hazard)
    title = f"AIRMETs / SIGMETs — {spec['title']}"
    subtitle = (f"{haz_txt}  •  {total} active  •  Source: NWS AWC (ADDS)  •  "
                f"Valid {now.strftime('%Y-%m-%d %H%MZ')}")
    _frost_title_header(ax, title, subtitle)

    # Output
    if out_path is None:
        os.makedirs(fb_paths.OUTPUT_DIR, exist_ok=True)
        stamp = now.strftime('%Y%m%d_%H%M%SZ')
        hz = 'all' if hazard == 'all' else hazard
        out_path = os.path.join(fb_paths.OUTPUT_DIR, f"airsigmet_{region}_{hz}_{stamp}.png")
    else:
        d = os.path.dirname(out_path)
        if d:
            os.makedirs(d, exist_ok=True)

    # Bottom-right: the Active Hazards legend owns the map's bottom-left.
    if draw_map_watermark:
        draw_map_watermark(ax, corner='br')
    plt.savefig(out_path, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    # Sentinel line the GUI greps for (DYNAMIC_CONUS preview hook).
    print(f"✅ Generated {out_path}")
    print(f"Saved: {out_path}  ({total} features)")
    return out_path


def main():
    ap = argparse.ArgumentParser(description="FrostByte AIR/SIGMET hazard map (NWS AWC/ADDS).")
    ap.add_argument('--region', default='conus',
                    help="conus | global | atlantic | pacific | epac (default: conus)")
    ap.add_argument('--hazard', default='all',
                    help="all | convective | turb | ice | ifr | ash (default: all)")
    ap.add_argument('--out', default=None, help="Explicit output PNG path (optional).")
    args = ap.parse_args()
    try:
        generate_map(region=args.region, hazard=args.hazard, out_path=args.out)
    except Exception as e:
        print(f"Error generating AIR/SIGMET map: {e}")
        traceback.print_exc()
        raise


if __name__ == '__main__':
    main()
