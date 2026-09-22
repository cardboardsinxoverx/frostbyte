#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone FrostByte Observed Meteogram Tool.

Extracted from frostbyte.py so the METAR meteogram can be run (and themed)
on its own. Fetches METAR history from aviationweather.gov and renders the
6-panel meteogram in the FrostByte tropical_wpac style: blue-glass title
plate (left), FrostByte emblem badge with byline (right), and cyan
GLASS_ACCENT panel outlines.

Usage:
    python obs_meteogram.py KFFC 72
"""

import argparse
import logging
import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import fb_paths
import fb_banner        # broadcast banner (shared house header)
# --- end FrostByte paths ---
import re
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from io import BytesIO

import requests
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patheffects as pe

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None
# Shared meteogram furniture (caption legends, night shading, adaptive time
# axis, gap handling, twin-axis overlays) -- see fb_meteogram.py.
try:
    import fb_meteogram as fbm
except Exception:                                        # noqa: BLE001
    fbm = None
from matplotlib.patches import Patch, FancyBboxPatch
from matplotlib.lines import Line2D
from matplotlib.ticker import FormatStrFormatter
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
import matplotlib.colors as mcolors
from PIL import Image as PILImage

import metpy.calc as mpcalc
from metpy.units import units

# --- Logging ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')

# --- THEME SETTINGS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

# ====================================================================
# FROSTBYTE GLASSY THEME (tropical_wpac style)
# Blue-glass title plate + FrostByte emblem badge header, cyan
# GLASS_ACCENT panel rims, frosted legends.
# ====================================================================
GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL   = '#222A35'   # Cool dark slate for the frosted body
WIND_DIR_COLOR = '#4DD2FF'  # direction dots -- one tone; speed is the trace

plt.rcParams.update({
    'text.color': 'white',
    'axes.labelcolor': 'white',
    'xtick.color': 'white',
    'ytick.color': 'white',
    'axes.edgecolor': GLASS_ACCENT,   # cyan panel outlines (was white)
    'axes.linewidth': 2.0,
    'figure.facecolor': FIG_BG_COLOR,
    'axes.facecolor': AXES_BG_COLOR,
    'legend.facecolor': AXES_BG_COLOR,
    'legend.edgecolor': GLASS_ACCENT,
    'legend.fancybox': True
})

pe_stroke = [pe.withStroke(linewidth=2, foreground='black')]

# FrostByte emblem badge (replaces the old glossy FROSTBYTE gel bar). Points at
# the same SVG the tropical scripts use; the loader will also use a same-named
# .png if present, or fall back to the drawn gradient banner if neither the
# icon nor an SVG rasterizer is available.
EMBLEM_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
FROSTBYTE_ICON = os.path.join(EMBLEM_DIR, 'frostbyte_metoc_icon.svg')
# Local fallback next to the script (e.g. if run on another machine).
_ICON_FALLBACKS = [os.path.join('./icons', 'frostbyte_metoc_icon.svg')]
_ICON_CACHE = {}

# Weather-symbol icons drawn along the precip panel (unchanged behavior).
ICON_DIR = './icons'

# Shared state-map condition artwork (the "new icons" sprite set) -- powers the
# Sky & Weather ribbon above the panels. Guarded: no module, no ribbon.
try:
    import fb_wxicons
except Exception:                                        # noqa: BLE001
    fb_wxicons = None

# Stoplight operational-impacts band (personnel / logistics / aviation /
# power & infra) -- see fb_impacts.py. Guarded: no module, no band.
try:
    import fb_impacts
except Exception:                                        # noqa: BLE001
    fb_impacts = None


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
    a same-named .png next to the SVG (no runtime deps), cairosvg, then ImageMagick
    `convert`. Each result is sanity-checked, so a weak renderer's black-disc output
    is rejected and the caller falls back to the drawn banner instead. Returns the
    array or None."""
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
        else:
            print(f"[DEBUG] badge: {why} produced a degenerate (likely all-dark) "
                  f"image; rejecting. Use librsvg/cairosvg for the emblem.")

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
        try: os.remove(tmp)
        except Exception: pass
        return out

    _try(_from_png, "PNG next to SVG")
    _try(_from_cairosvg, "cairosvg")
    _try(_from_convert, "ImageMagick convert")

    if arr is None:
        print(f"[DEBUG] Badge emblem unavailable/garbled for {path}; using the drawn "
              f"FROSTBYTE banner. For the emblem, install librsvg2-bin and run "
              f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def resolve_badge_icon(px=512):
    """Try the primary emblem path, then any local fallbacks."""
    for cand in [FROSTBYTE_ICON] + _ICON_FALLBACKS:
        arr = load_badge_icon(cand, px=px)
        if arr is not None:
            return arr
    return None


def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None):
    """Place the square FrostByte emblem with its right edge at x_right and its
    bottom at y_bottom (figure fractions), kept square in inches and sized to
    `size_frac` of the figure height. Returns the badge's left x for layout, or
    None if the icon couldn't be loaded."""
    if icon is None:
        icon = resolve_badge_icon()
    if icon is None:
        return None
    fig_w_in, fig_h_in = fig.get_size_inches()
    w_frac = (size_frac * fig_h_in) / fig_w_in        # square in inches
    x0 = x_right - w_frac
    iax = fig.add_axes([x0, y_bottom, w_frac, size_frac], zorder=13)
    iax.imshow(icon, interpolation='antialiased')
    iax.axis('off')
    iax.patch.set_alpha(0.0)
    # Tiny, unobtrusive credit just LEFT of the badge, vertically centered on it.
    # Plain gray, no box/outline, so it reads as a quiet byline on every chart.
    try:
        fig.text(x0 - 0.006, y_bottom + size_frac / 2.0, "created by: Evan J. Lane",
                 ha='right', va='center', fontsize=7, color='#9AA0A6', zorder=13)
    except Exception:
        pass
    return x0


def draw_frostbyte_banner(fig, x0, y0, w, h, fontsize=12):
    """Draw the FrostByte gradient banner with a white rounded rim (legacy
    fallback used only when the emblem can't be rasterized). The blue gradient
    is clipped to the rim so there's no blue border around the white line."""
    bx = fig.add_axes([x0, y0, w, h], zorder=12)
    bx.set_xlim(0, 1); bx.set_ylim(0, 1); bx.axis('off')
    bx.patch.set_alpha(0.0)  # transparent outside the rim
    base = np.array(mcolors.to_rgb(GLASS_ACCENT))
    grad = np.empty((128, 1, 3))
    for i in range(128):
        grad[i, 0] = np.clip(base * (0.55 + 0.75 * (1 - i / 127.0)), 0, 1)
    rim = FancyBboxPatch((0.02, 0.10), 0.96, 0.80,
                         boxstyle="round,pad=0,rounding_size=0.16", transform=bx.transAxes,
                         facecolor='none', edgecolor='white', lw=1.8, zorder=2)
    bx.add_patch(rim)
    im = bx.imshow(grad, extent=[0.02, 0.98, 0.10, 0.90], aspect='auto',
                   origin='lower', zorder=1)
    im.set_clip_path(rim)  # gradient only inside the rounded rim
    bx.text(0.5, 0.5, "FROSTBYTE", transform=bx.transAxes, ha='center', va='center',
            color='white', fontsize=fontsize, fontweight='bold', path_effects=pe_stroke, zorder=3)
    return bx


def draw_title_plate(fig, x0, y0, h, main_text, accent_text=None,
                     main_fontsize=12.0, accent_fontsize=10.0, max_w=None, pad_x=0.011):
    """FrostByte blue-theme title plate: dark glass fill with a cyan rim. Main
    text in white, with an optional cyan accent line pinned to the bottom. The
    box's bottom edge sits at y0 and its width auto-fits the text (capped at
    max_w if given) so the wrap always contains the title."""
    renderer = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()
    texts = []
    if accent_text is not None:
        texts.append(fig.text(x0 + pad_x, y0 + h - 0.012, main_text, fontsize=main_fontsize, fontweight='bold',
                              color='white', va='top', ha='left', linespacing=1.4, path_effects=pe_stroke, zorder=9))
        texts.append(fig.text(x0 + pad_x, y0 + 0.011, accent_text, fontsize=accent_fontsize, fontweight='bold',
                              color=GLASS_ACCENT, va='bottom', ha='left', path_effects=pe_stroke, zorder=9))
    else:
        texts.append(fig.text(x0 + pad_x, y0 + h / 2.0, main_text, fontsize=main_fontsize, fontweight='bold',
                              color='white', va='center', ha='left', linespacing=1.4, path_effects=pe_stroke, zorder=9))
    right = x0
    for t in texts:
        bb = t.get_window_extent(renderer)
        right = max(right, inv.transform((bb.x1, bb.y0))[0])
    w = (right - x0) + pad_x
    if max_w is not None:
        w = min(w, max_w)
    fig.add_artist(FancyBboxPatch((x0, y0), w, h,
                   boxstyle="round,pad=0,rounding_size=0.010", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.80, edgecolor=GLASS_ACCENT, linewidth=2.0,
                   zorder=8, mutation_aspect=0.5))
    return w


def draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.955,
                          plate_h=0.030, badge_size=0.042):
    """Tropical_wpac-style header band: blue-glass title plate (left, bottom-
    aligned with the emblem) + FrostByte emblem badge with byline (right).
    Falls back to the legacy drawn gradient banner if the emblem is missing."""
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        # x0/x1/plate_h/badge_* describe the legacy plate + emblem band and
        # no longer apply — the banner spans the image and sizes itself.
        fb_banner.draw_top_banner(fig, title)
        return

    icon_left = draw_frostbyte_icon(fig, x1, band_bottom, badge_size)
    if icon_left is None:  # emblem unavailable -> legacy gradient banner
        banner_w = 0.105
        icon_left = x1 - banner_w
        draw_frostbyte_banner(fig, icon_left, band_bottom, banner_w, plate_h)
    n = len(title)
    ts = 18 if n <= 60 else (16 if n <= 80 else (14 if n <= 100 else 12))
    draw_title_plate(fig, x0, band_bottom, plate_h, title, None,
                     main_fontsize=ts, max_w=icon_left - x0 - 0.012)
# ====================================================================


def style_legend(legend):
    """Theme dynamic legends with the FrostByte blue-glass look: GLASS_FILL body
    + 2pt cyan GLASS_ACCENT rim (matching the title plate), rounded corners,
    outlined white text."""
    if not legend: return
    fr = legend.get_frame()
    fr.set_facecolor(GLASS_FILL)
    fr.set_edgecolor(GLASS_ACCENT)
    fr.set_alpha(0.85)
    fr.set_linewidth(2.0)
    try:
        fr.set_boxstyle("round,pad=0.4,rounding_size=0.04")
    except Exception:
        pass
    if legend.get_title():
        legend.get_title().set_color("white")
        legend.get_title().set_path_effects(TEXT_OUTLINE)
        legend.get_title().set_fontweight('bold')
    for text in legend.get_texts():
        text.set_color("white")
        text.set_path_effects(TEXT_OUTLINE)
        text.set_fontweight('bold')


# --- METAR FETCH & PROCESSING ---
def get_metar_records(icao, hoursback=0, format='json'):
    """Raw API records for a station (kept separate from get_metar so callers
    that need the station's lat/lon -- e.g. day/night icon selection -- can get
    it without a second request)."""
    try:
        metar_url = f'https://aviationweather.gov/api/data/metar?ids={icao}&format={format}&hours={hoursback}'
        response = requests.get(metar_url, timeout=15)
        response.raise_for_status()
        json_data = response.json()

        if not json_data:
            raise ValueError(f"No METAR data found for {icao}.")

        return json_data

    except requests.exceptions.RequestException as e:
        raise Exception(f"Network error fetching METAR data for {icao} (Server may be down): {e}")
    except (KeyError, ValueError) as e:
        raise Exception(f"Error parsing METAR data for {icao}: {e}")


def get_metar(icao, hoursback=0, format='json'):
    return [entry['rawOb'] for entry in get_metar_records(icao, hoursback, format)]


def station_latlon(records):
    """First usable (lat, lon) out of the API records; (None, None) if absent."""
    for entry in records or []:
        try:
            lat, lon = float(entry['lat']), float(entry['lon'])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
        except (KeyError, TypeError, ValueError):
            continue
    return None, None


def extract_cloud_info(metar):
    cloud_levels = {
        "low": [], "mid": [], "high": [], "vertical_visibility": None
    }
    cloud_pattern = re.compile(r'((FEW|SCT|BKN|OVC)(\d{3}))|(VV(\d{3}))')
    cloud_matches = re.findall(cloud_pattern, metar)
    for match in cloud_matches:
        if match[1]:
            cover = match[1]
            altitude_hundreds = int(match[2])
            altitude_ft = altitude_hundreds * 100
            if altitude_ft <= 6500:
                cloud_levels["low"].append((cover, altitude_ft))
            elif 6500 < altitude_ft <= 20000:
                cloud_levels["mid"].append((cover, altitude_ft))
            else:
                cloud_levels["high"].append((cover, altitude_ft))
        if match[4]:
            vv_hundreds = int(match[4])
            cloud_levels["vertical_visibility"] = vv_hundreds * 100
    return cloud_levels


def extract_wind_info(metar):
    wind_direction = np.nan
    wind_speed = np.nan
    wind_gusts = np.nan

    wind_match = re.search(r'(VRB|\d{3})(\d{2,3})(?:G(\d{2,3}))?KT', metar)
    if wind_match:
        dir_str = wind_match.group(1)
        wind_direction = np.nan if dir_str == 'VRB' else int(dir_str)
        wind_speed = int(wind_match.group(2))
        if wind_match.group(3):
            wind_gusts = int(wind_match.group(3))

    return wind_direction, wind_speed, wind_gusts


PRECIP_CODES = [
    'DZ', 'RA', 'SN', 'SG', 'IC', 'PL', 'GR', 'GS', 'UP',
    'SH', 'TS', 'FZ'
]
PRECIP_REGEX = r'(?<!VC)([+-]?(?:' + '|'.join(PRECIP_CODES) + r'))'

# Full present-weather groups (descriptor + phenomenon), including the
# obscurations the precip-only list above deliberately skips. Used for the
# condition symbols, which need FG/BR/HZ/FU/BLSN as much as they need RA/SN.
_WX_DESCRIPTORS = ('MI', 'PR', 'BC', 'DR', 'BL', 'SH', 'TS', 'FZ')
_WX_PHENOMENA = ('DZ', 'RA', 'SN', 'SG', 'IC', 'PL', 'GR', 'GS', 'UP',
                 'BR', 'FG', 'FU', 'VA', 'DU', 'SA', 'HZ', 'PY',
                 'PO', 'SQ', 'FC', 'SS', 'DS')
_WX_PAIRS = set(_WX_DESCRIPTORS) | set(_WX_PHENOMENA)


def extract_present_weather(metar):
    """Every present-weather group in the report ('-SHRA', 'BR', 'VCTS', ...).

    Token-based rather than a loose regex so two-letter fragments inside other
    fields (remarks, station identifiers) can't masquerade as weather.
    """
    groups = []
    for token in metar.split():
        if token in ('RMK', 'TEMPO', 'BECMG', 'NOSIG', 'INTER'):
            break             # remarks and trend forecasts aren't observations
        body = token
        if body.startswith(('+', '-')):
            body = body[1:]
        if body.startswith('VC'):
            body = body[2:]
        if not body or len(body) % 2 or len(body) > 8:
            continue
        pairs = [body[i:i + 2] for i in range(0, len(body), 2)]
        if pairs and all(p in _WX_PAIRS for p in pairs):
            if any(p in _WX_PHENOMENA for p in pairs):
                groups.append(token)
    return groups


def extract_visibility(metar):
    """Prevailing visibility in statute miles, or NaN.

    Handles the US statute-mile forms (10SM, 1 1/2SM, M1/4SM, P6SM) and the
    international 4-digit meters group (9999 means 10 km or better). Remarks
    and trend groups are cut first so a TEMPO/BECMG visibility can't
    masquerade as the observed one. CAVOK reads as unrestricted.
    """
    body = re.split(r'\s(?:RMK|TEMPO|BECMG|NOSIG|INTER)(?:\s|$)', metar)[0]
    if 'CAVOK' in body.split():
        return 10.0
    m = re.search(r'(?:^|\s)[MP]?(?:(\d{1,2})\s+)?(\d{1,2}(?:/\d{1,2})?)SM(?=\s|$)', body)
    if m:
        frac = m.group(2)
        if '/' in frac:
            num, den = frac.split('/')
            val = float(num) / float(den)
        else:
            val = float(frac)
        return val + (float(m.group(1)) if m.group(1) else 0.0)
    # International meters group: a bare 4-digit token in the body. Every
    # other 4-digit number in a METAR body wears a prefix or suffix (Q/A
    # altimeter, Z time, KT wind, R.../ RVR), so bare digits are visibility.
    m = re.search(r'(?:^|\s)(\d{4})(?:NDV)?(?=\s|$)', body)
    if m:
        meters = int(m.group(1))
        return 10.0 if meters >= 9999 else meters / 1609.344
    return np.nan


# --- Observed -> fb_impacts column mapping ----------------------------------
# fb_impacts scores the NWS gridded column names (tempF, wind_chill,
# heat_index, wind_speed/wind_gusts in kt, precip_in, vis_sm, ceiling_ft,
# skyCover, relativeHumidity, weather). METARs carry real visibility and
# ceilings, so unlike the forecast side there is no unserved-grid sentinel to
# launder -- but the present-weather flags (thunder / fog / freezing) have to
# be rebuilt from the coded groups, and the irregular observation times have
# to be bucketed onto the true hourly grid the band is drawn on.

# METAR cover -> approximate percent for the scorer's skyCover column (okta
# midpoints; a VV obscured sky is total cover).
_COVER_PCT = {'FEW': 19, 'SCT': 44, 'BKN': 75, 'OVC': 100}


def _ceiling_ft(cloud_layers, vert_vis):
    """Ceiling in feet: lowest broken/overcast base, else the vertical
    visibility for an obscured sky, else NaN (unlimited)."""
    bases = [alt for cover, alt in (cloud_layers or [])
             if cover in ('BKN', 'OVC')]
    if pd.notna(vert_vis):
        bases.append(vert_vis)
    return float(min(bases)) if bases else np.nan


def _sky_cover_pct(cloud_layers, vert_vis):
    covers = [_COVER_PCT.get(cover, 0) for cover, _alt in (cloud_layers or [])]
    if pd.notna(vert_vis):
        covers.append(100)
    return float(max(covers)) if covers else 0.0


def _nws_weather_from_metar(wx_groups):
    """METAR present-weather groups -> the NWS-style [{'weather', 'coverage'}]
    blocks fb_impacts._wx_features scores. An observed phenomenon is
    'definite'; a VC prefix (vicinity: 5-10 SM out, not at the field) derates
    to 'isolated'. BR/HZ deliberately map to nothing -- the parsed visibility
    already carries the restriction, and a mist flag would claim a fog floor
    the vis never reported."""
    out = []
    for tok in wx_groups or []:
        body = tok.lstrip('+-')
        cov = 'definite'
        if body.startswith('VC'):
            body, cov = body[2:], 'isolated'
        pairs = {body[i:i + 2] for i in range(0, len(body), 2)}
        if 'TS' in pairs:
            out.append({'weather': 'thunderstorms', 'coverage': cov})
        for code, kind in (('RA', 'rain'), ('DZ', 'drizzle'), ('SN', 'snow'),
                           ('SG', 'snow'), ('PL', 'ice_pellets'),
                           ('GS', 'ice_pellets'), ('FG', 'fog')):
            if code not in pairs:
                continue
            if 'FZ' in pairs:
                kind = 'freezing_' + kind
            elif 'SH' in pairs and kind in ('rain', 'snow'):
                kind += '_showers'
            out.append({'weather': kind, 'coverage': cov})
    return out


def _hourly_impacts_frame(df):
    """Worst-case-per-hour copy of the observation frame on a complete hourly
    grid, shaped for fb_impacts.compute_impact_rows.

    Two jobs. The impact strips are drawn on a uniform grid and the 6-hr
    rolling rules (ice accretion, flood) count rows, so specials and
    half-hourly stations must be bucketed to true hours or the band shears
    off the panels below and the windows shrink. And within each hour the
    stoplight should answer for the worst the station reported, not whichever
    report happened to land on the hour. An outage hour scores clean --
    missing data is never an impact -- and the gap hatching says why."""
    d = df.reset_index(drop=True)
    src = pd.DataFrame({
        'time': d['time'].dt.floor('h'),
        'tempF': d['tempF'], 'wind_chill': d['wind_chill'],
        'heat_index': d['heat_index'], 'wind_speed': d['wind_speed'],
        'wind_gusts': d['wind_gusts'],
        'precip_in': d['hourly_precipitation_in'],
        'vis_sm': d['vis_sm'],
        'ceiling_ft': [_ceiling_ft(cl, vv) for cl, vv in
                       zip(d['cloud_layers'], d['vertical_visibility'])],
        'skyCover': [_sky_cover_pct(cl, vv) for cl, vv in
                     zip(d['cloud_layers'], d['vertical_visibility'])],
        'relativeHumidity': d['relative_humidity'],
        'temperature': d['temperature'],           # degC, for the icing band
        'wet_bulb': d['wet_bulb'],
        'weather': [_nws_weather_from_metar(g) for g in d['wx_groups']],
    })
    # Worst of the hour, in each variable's own bad direction. The P-group is
    # a running hour total, so its max IS the hour's amount.
    worst = {'tempF': 'min', 'wind_chill': 'min', 'vis_sm': 'min',
             'ceiling_ft': 'min', 'wet_bulb': 'min', 'heat_index': 'max',
             'wind_speed': 'max', 'wind_gusts': 'max', 'precip_in': 'max',
             'skyCover': 'max', 'relativeHumidity': 'max',
             'temperature': 'mean'}
    rows = []
    for hour, g in src.groupby('time', sort=True):
        row = {'time': hour}
        for col, how in worst.items():
            row[col] = getattr(g[col], how)()
        row['weather'] = [w for lst in g['weather'] for w in lst]
        rows.append(row)
    out = pd.DataFrame(rows).set_index('time')
    out = out.reindex(pd.date_range(out.index[0], out.index[-1], freq='h'))
    out['weather'] = [w if isinstance(w, list) else [] for w in out['weather']]
    return out.reset_index().rename(columns={'index': 'time'})


def process_metar_data(metar_list):
    data = {
        "time": [], "temperature": [], "dewpoint": [], "wind_direction": [],
        "wind_speed": [], "wind_gusts": [], "pressure": [], "low_clouds": [],
        "mid_clouds": [], "high_clouds": [], "vertical_visibility": [],
        "present_weather_codes": [], "hourly_precipitation_in": [],
        "cloud_layers": [], "wx_groups": [], "vis_sm": []
    }
    _list_cols = ("present_weather_codes", "cloud_layers", "wx_groups")
    now_utc = datetime.now(timezone.utc)

    for metar in metar_list:
        try:
            time_match = re.search(r'(\d{2})(\d{2})(\d{2})Z', metar)
            if not time_match:
                raise ValueError("No valid time string found.")

            observation_day = int(time_match.group(1))
            observation_hour = int(time_match.group(2))
            observation_minute = int(time_match.group(3))

            temp_dt = now_utc.replace(day=observation_day,
                                     hour=observation_hour,
                                     minute=observation_minute,
                                     second=0, microsecond=0)
            if temp_dt > now_utc:
                if temp_dt.month == 1:
                    temp_dt = temp_dt.replace(year=temp_dt.year - 1, month=12)
                else:
                    temp_dt = temp_dt.replace(month=temp_dt.month - 1)

            data["time"].append(temp_dt)

        except (IndexError, ValueError, AttributeError):
            for key in data.keys():
                if key in _list_cols: data[key].append([])
                else: data[key].append(np.nan)
            continue

        temp_dewpoint_match = re.search(r'(?:^|\s)([M]?\d{2})/([M]?\d{2}|[X]{2})?(?=\s|$)', metar)
        if temp_dewpoint_match:
            temp_str = temp_dewpoint_match.group(1)
            dewpoint_str = temp_dewpoint_match.group(2)

            temp = int(temp_str.replace('M', '-')) if temp_str else np.nan

            if dewpoint_str and 'X' not in dewpoint_str:
                dewpoint = int(dewpoint_str.replace('M', '-'))
            else:
                dewpoint = np.nan

            if not np.isnan(temp) and not np.isnan(dewpoint) and dewpoint > temp:
                dewpoint = temp

            data["temperature"].append(temp)
            data["dewpoint"].append(dewpoint)
        else:
            data["temperature"].append(np.nan)
            data["dewpoint"].append(np.nan)

        direction, speed, gusts = extract_wind_info(metar)
        data["wind_direction"].append(direction)
        data["wind_speed"].append(speed)
        data["wind_gusts"].append(gusts)

        # Altimeter: the US A-group is inHg x 100; most of the world issues a
        # Q-group already in hPa. Prefer Q when a report carries both -- it
        # needs no unit conversion. Both are matched as standalone tokens so
        # a stray A/Q + digits inside another group can't masquerade as QNH.
        q_match = re.search(r'(?:^|\s)Q(\d{4})(?=\s|$)', metar)
        a_match = re.search(r'(?:^|\s)A(\d{4})(?=\s|$)', metar)
        if q_match:
            pressure_hpa = float(q_match.group(1))
        elif a_match:
            pressure_hpa = float(a_match.group(1)) / 100 * 33.8639
        else:
            pressure_hpa = np.nan
        data["pressure"].append(pressure_hpa)

        data["vis_sm"].append(extract_visibility(metar))

        cloud_info = extract_cloud_info(metar)
        # Keep the cover codes themselves (FEW/SCT/BKN/OVC), not just the bases:
        # the sky symbol is picked from cover, the panel plots the heights.
        data["cloud_layers"].append(
            cloud_info["low"] + cloud_info["mid"] + cloud_info["high"])
        data["low_clouds"].append(cloud_info["low"][0][1] if cloud_info["low"] else np.nan)
        data["mid_clouds"].append(cloud_info["mid"][0][1] if cloud_info["mid"] else np.nan)
        data["high_clouds"].append(cloud_info["high"][0][1] if cloud_info["high"] else np.nan)
        data["vertical_visibility"].append(cloud_info["vertical_visibility"] if cloud_info["vertical_visibility"] else np.nan)

        present_weather_matches = re.findall(PRECIP_REGEX, metar)
        valid_present_weather = [pw for pw in present_weather_matches if pw and any(code in pw for code in PRECIP_CODES)]
        data["present_weather_codes"].append(valid_present_weather)
        data["wx_groups"].append(extract_present_weather(metar))

        # Ensure 'P' is preceded by a space (or start of string)
        # and the digits are followed by a space (or end of string).
        hourly_precip_match = re.search(r'(?:^|\s)P(\d{4})(?=\s|$)', metar)
        data["hourly_precipitation_in"].append(float(hourly_precip_match.group(1)) / 100 if hourly_precip_match else np.nan)

    df = pd.DataFrame(data)
    df['time'] = pd.to_datetime(df['time'], errors='coerce')
    df.dropna(subset=['time'], inplace=True)
    df.sort_values(by='time', inplace=True)

    df['temperature'] = pd.to_numeric(df['temperature'], errors='coerce')
    df['dewpoint'] = pd.to_numeric(df['dewpoint'], errors='coerce')
    df['pressure'] = pd.to_numeric(df['pressure'], errors='coerce')

    # --- FILTER SEVERE AWOS GLITCHES ---
    df.loc[df['wind_speed'] > 150, 'wind_speed'] = np.nan
    df.loc[df['wind_gusts'] > 150, 'wind_gusts'] = np.nan

    window_size = 5
    df['temperature_filtered'] = df['temperature'].rolling(window=window_size, center=True).median()
    df['dewpoint_filtered'] = df['dewpoint'].rolling(window=window_size, center=True).median()
    temp_spikes = (df['temperature'] - df['temperature_filtered']).abs() > 5
    dewpoint_spikes = (df['dewpoint'] - df['dewpoint_filtered']).abs() > 5
    df.loc[temp_spikes, 'temperature'] = df['temperature_filtered']
    df.loc[dewpoint_spikes, 'dewpoint'] = df['dewpoint_filtered']

    smoothing_window = 3
    df['temperature_smoothed'] = df['temperature'].rolling(window=smoothing_window, center=True, min_periods=1).mean()
    df['dewpoint_smoothed'] = df['dewpoint'].rolling(window=smoothing_window, center=True, min_periods=1).mean()
    df['temperature_smoothed'] = df['temperature_smoothed'].interpolate(method='linear')
    df['dewpoint_smoothed'] = df['dewpoint_smoothed'].interpolate(method='linear')
    df.dropna(subset=['temperature_smoothed', 'dewpoint_smoothed'], inplace=True)

    df['relative_humidity'] = mpcalc.relative_humidity_from_dewpoint(
        df['temperature_smoothed'].values * units.degC,
        df['dewpoint_smoothed'].values * units.degC
    ) * 100

    wet_bulb_values = []
    for index, row in df.iterrows():
        temp = row['temperature_smoothed']
        dewpoint = row['dewpoint_smoothed']
        pressure = row['pressure']
        if not np.isnan(temp) and not np.isnan(dewpoint) and not np.isnan(pressure):
            try:
                wet_bulb_temp = mpcalc.wet_bulb_temperature(
                    pressure * units.hPa, temp * units.degC, dewpoint * units.degC
                ).to('degF').m
                wet_bulb_values.append(wet_bulb_temp)
            except Exception:
                wet_bulb_values.append(np.nan)
        else:
            wet_bulb_values.append(np.nan)
    df['wet_bulb'] = wet_bulb_values

    return df


def to_heat_index(tempF, dewF):
    tempF = np.array(tempF)
    dewF = np.array(dewF)
    tempC = (tempF - 32) * 5 / 9
    dewC = (dewF - 32) * 5 / 9
    rh = mpcalc.relative_humidity_from_dewpoint(tempC * units.degC, dewC * units.degC) * 100
    rh = np.clip(rh.magnitude, 0, 100)
    c1, c2, c3 = -42.379, 2.04901523, 10.14333127
    c4, c5, c6 = -0.22475541, -6.83783 * (10 ** -3), -5.481717 * (10 ** -2)
    c7, c8, c9 = 1.22874 * (10 ** -3), 8.5282 * (10 ** -4), -1.99 * (10 ** -6)
    heat_index = (c1 + (c2 * tempF) + (c3 * rh) + (c4 * tempF * rh) +
                  (c5 * tempF ** 2) + (c6 * rh ** 2) + (c7 * tempF ** 2 * rh) +
                  (c8 * tempF * rh ** 2) + (c9 * tempF ** 2 * rh ** 2))
    heat_index = np.where(tempF >= 80, heat_index, np.nan)
    return heat_index


def to_wind_chill(tempF, wind_speed):
    wind_speed_mph = wind_speed * 1.15078
    wind_chill = np.where((tempF <= 50) & (wind_speed_mph > 3),
                          35.74 + 0.6215 * tempF - 35.75 * wind_speed_mph**0.16 + 0.4275 * tempF * wind_speed_mph**0.16,
                          np.nan)
    return wind_chill


def generate_meteogram(icao, hoursback):
    """Generates a FrostByte-themed meteogram plot for an ICAO station."""
    icao = icao.upper()
    try:
        records = get_metar_records(icao, hoursback)
        metar_list = [entry['rawOb'] for entry in records]
        stn_lat, stn_lon = station_latlon(records)
        df = process_metar_data(metar_list)
        utc_time = datetime.now(timezone.utc)

        if df.empty:
            print("No valid METAR data available for plotting.")
            return

        df['tempF'] = (df['temperature_smoothed'] * 9 / 5) + 32
        df['dewF'] = (df['dewpoint_smoothed'] * 9 / 5) + 32
        df['heat_index'] = to_heat_index(df['tempF'].values, df['dewF'].values)
        df.loc[df['tempF'] < 80, 'heat_index'] = np.nan
        df['wind_chill'] = to_wind_chill(df['tempF'].values, df['wind_speed'].values)
        df.loc[(df['wind_speed'] <= 5) | (df['tempF'] > 50), 'wind_chill'] = np.nan

        max_temp = df['tempF'].max()
        min_temp = df['tempF'].min()

        max_dew = df['dewF'].max()
        min_dew = df['dewF'].min()
        max_wet_bulb = df['wet_bulb'].max()
        min_wet_bulb = df['wet_bulb'].min()
        max_heat_index = df['heat_index'].max()
        min_heat_index = df['heat_index'].min()
        max_wind_chill = df['wind_chill'].max()
        min_wind_chill = df['wind_chill'].min()

        avg_wind_speed = df['wind_speed'].mean()
        if not df['wind_direction'].dropna().empty:
            wind_dirs_rad = np.deg2rad(df['wind_direction'].dropna())
            mean_sin = np.mean(np.sin(wind_dirs_rad))
            mean_cos = np.mean(np.cos(wind_dirs_rad))
            avg_wind_dir = np.rad2deg(np.arctan2(mean_sin, mean_cos)) % 360
        else:
            avg_wind_dir = np.nan
        avg_rh = df['relative_humidity'].mean()
        max_gust = df['wind_gusts'].max() if 'wind_gusts' in df.columns and not df['wind_gusts'].isnull().all() else np.nan

        # --- PRECIPITATION AGGREGATION ---
        precip_data = df.dropna(subset=['hourly_precipitation_in']).copy()

        # Group by the hour and keep only the row with the maximum precipitation for that hour
        precip_data['hour'] = precip_data['time'].dt.floor('h')
        idx_to_keep = precip_data.groupby('hour')['hourly_precipitation_in'].idxmax()
        precip_data = precip_data.loc[idx_to_keep]

        total_rain = total_snow = total_freezing_rain = total_sleet = total_precip = 0
        for index, row in precip_data.iterrows():
            precip_amount = row['hourly_precipitation_in']
            weather_codes = row['present_weather_codes']

            if any(code in weather_codes for code in ['RA', '+RA', '-RA', 'SHRA', 'TSRA']): total_rain += precip_amount
            elif any(code in weather_codes for code in ['SN', '+SN', '-SN', 'SHSN']): total_snow += precip_amount
            elif any(code in weather_codes for code in ['FZRA', 'FZDZ']): total_freezing_rain += precip_amount
            elif any(code in weather_codes for code in ['PL', 'GS']): total_sleet += precip_amount
            total_precip += precip_amount

        # --- CONDITION SYMBOLS (state-map artwork) ---
        # One symbol per observation, resolved from present weather + cloud
        # cover, with the night art picked from the station's solar elevation
        # at that observation's own time.
        ribbon_conditions, ribbon_nights = [], []
        if fb_wxicons is not None:
            for _, row in df.iterrows():
                when = row['time']
                if stn_lat is not None:
                    day = fb_wxicons.is_daytime(stn_lat, stn_lon, when.to_pydatetime())
                else:
                    day = True
                ribbon_nights.append(not day)
                ribbon_conditions.append(fb_wxicons.condition_from_metar(
                    row.get('wx_groups') or [], row.get('cloud_layers') or [], day))

        # Station time zone drives the local-time axis and the night shading;
        # both fall back to UTC when the API gave us no position.
        tz = fbm.local_tz(stn_lat, stn_lon) if (fbm and stn_lat is not None) else timezone.utc

        # Outages get an explicit break rather than a straight line drawn across
        # hours the station never reported. Only the traced series need it --
        # the scatter/bar/symbol panels read non-numeric columns per row and
        # must keep the untouched frame.
        gaps = fbm.find_gaps(df['time']) if fbm else []
        _line_cols = ['time', 'tempF', 'dewF', 'wet_bulb', 'heat_index',
                      'wind_chill', 'pressure', 'relative_humidity']
        line_df = fbm.break_gaps(df[_line_cols]) if fbm else df

        fig = plt.figure(figsize=(20, 20))
        fig.set_facecolor(FIG_BG_COLOR)

        # Row 0 is the slim Sky & Weather ribbon, the stoplight impacts band
        # sits directly under it (the "so what" before the data), the six data
        # panels follow, and the last row belongs to the summary block (its own
        # row so a longer summary can't walk into the tick labels). Single
        # column since the wind colorbar was retired -- the panels get that
        # width back.
        have_impacts = fb_impacts is not None and not df.empty
        # Coastal stations grow a Marine row (small-craft ladder, spray,
        # pilotage vis); the band gets a fifth strip's worth of height. No
        # station position or no geometry -> False -> the familiar four rows.
        marine_row = False
        if have_impacts and stn_lat is not None:
            try:
                marine_row = fb_impacts.is_coastal(stn_lat, stn_lon)
            except Exception:
                marine_row = False
        n_rows = 9 if have_impacts else 8
        # 1.35 summary row: the box pins to the canvas bottom and grows
        # upward, so the row must be tall enough that the block tops out
        # BELOW the UTC label row in the gutter above (matches
        # forecast_meteogram).
        ratios = [0.40] + ([0.98 if marine_row else 0.80] if have_impacts else []) + [1] * 6 + [1.35]
        gs = fig.add_gridspec(n_rows, 1, height_ratios=ratios)
        first_panel = 2 if have_impacts else 1
        axs = []
        for i in range(6):
            ax = fig.add_subplot(gs[i + first_panel, 0])
            if i > 0: ax.sharex(axs[0])
            ax.set_facecolor(AXES_BG_COLOR)
            axs.append(ax)
        ribbon_ax = fig.add_subplot(gs[0, 0], sharex=axs[0])
        ribbon_ax.set_facecolor(AXES_BG_COLOR)
        impacts_ax = None
        if have_impacts:
            impacts_ax = fig.add_subplot(gs[1, 0], sharex=axs[0])
            impacts_ax.set_facecolor(AXES_BG_COLOR)
            # The strips span exactly the observed hours; keep the panels'
            # normal x margins instead of letting the image snap every shared
            # axis tight.
            impacts_ax.use_sticky_edges = False
        summary_ax = fig.add_subplot(gs[n_rows - 1, 0])

        # 0. Temperature Plots
        if not df[['tempF', 'dewF']].isnull().all().any():
            plt.sca(axs[0])
            plt.plot(line_df['time'], line_df['tempF'], label='Temperature', linewidth=3, color='#FF6B6B')
            plt.plot(line_df['time'], line_df['dewF'], label='Dewpoint', linewidth=3, color='#6BCB77')
            plt.plot(line_df['time'], line_df['wet_bulb'], label='Wet Bulb', linewidth=3, linestyle='dotted', color='#4D96FF')
            plt.plot(line_df['time'], line_df['heat_index'], label='Heat Index', linestyle='--', color='#C780FA')
            plt.plot(line_df['time'], line_df['wind_chill'], label='Wind Chill', linestyle='--', color='cyan')
            axs[0].set_ylabel('Temperature (°F)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
            if fbm:
                fbm.annotate_extremes(axs[0], df['time'], df['tempF'],
                                      color='#FF6B6B', fmt='{:.0f}°F',
                                      text_outline=TEXT_OUTLINE)
                # Every trace on the panel calls its own extremes, in plot
                # order (matches forecast_meteogram), so the dodge stacks
                # coincident labels the way the legend reads them.
                if not df['dewF'].isnull().all():
                    fbm.annotate_extremes(axs[0], df['time'], df['dewF'],
                                          color='#6BCB77', fmt='{:.0f}°F',
                                          text_outline=TEXT_OUTLINE)
                if not df['wet_bulb'].isnull().all():
                    fbm.annotate_extremes(axs[0], df['time'], df['wet_bulb'],
                                          color='#4D96FF', fmt='{:.0f}°F',
                                          text_outline=TEXT_OUTLINE)
                # The apparent-temperature traces call their own high/low --
                # the number a briefer reads in a heat or cold regime
                # (matches forecast_meteogram). All-NaN outside their regimes.
                if not df['heat_index'].isnull().all():
                    fbm.annotate_extremes(axs[0], df['time'], df['heat_index'],
                                          color='#C780FA', fmt='{:.0f}°F',
                                          text_outline=TEXT_OUTLINE)
                if not df['wind_chill'].isnull().all():
                    fbm.annotate_extremes(axs[0], df['time'], df['wind_chill'],
                                          color='cyan', fmt='{:.0f}°F',
                                          text_outline=TEXT_OUTLINE)
                # Only worth the ink when the period actually goes near freezing.
                if np.nanmin(df['tempF'].values) <= 45 and np.nanmax(df['tempF'].values) >= 20:
                    fbm.freezing_line(axs[0], text_outline=TEXT_OUTLINE)
                fbm.caption_legend(axs[0], text_outline=TEXT_OUTLINE)
            else:
                style_legend(axs[0].legend(loc='upper left', fontsize=10, frameon=True))
        else:
            axs[0].axhline(0, color='white')
            axs[0].set_ylabel('Temperature (°F)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)

        # 1. Wind Plot (Upgraded Gusts)
        valid_wind_data = df.dropna(subset=['wind_direction', 'wind_speed'], how='any')
        plot_wind = valid_wind_data[valid_wind_data['wind_speed'] >= 1]

        if not plot_wind.empty:
            # Dots carry DIRECTION and nothing else. Speed used to be a turbo
            # ramp on these markers, keyed by a colorbar in its own figure
            # column -- but the sustained trace below states the same number
            # outright, so the ramp was one encoding too many and the colorbar
            # was a whole column spent on a key for it. The gust X's went for
            # the same reason: they only repeated the direction of the dot
            # underneath them.
            axs[1].scatter(plot_wind['time'], plot_wind['wind_direction'],
                           color=WIND_DIR_COLOR, edgecolor='#0B1622', linewidth=0.8,
                           label='Direction', s=150, zorder=2)

            axs[1].set_yticks([0, 90, 180, 270, 360])
            axs[1].set_yticklabels(['N', 'E', 'S', 'W', 'N'])
            axs[1].set_ylim(0, 360)
            axs[1].set_ylabel('Wind Direction (°)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
            if fbm:
                # Speed in knots on a twin axis: the turbo dots give the shape
                # at a glance, the trace gives the actual number.
                speed_src = fbm.break_gaps(
                    df[['time', 'wind_speed', 'wind_gusts']])
                twin1 = fbm.speed_axis(axs[1], speed_src['time'],
                                       speed_src['wind_speed'],
                                       speed_src['wind_gusts'],
                                       accent=GLASS_ACCENT,
                                       text_outline=TEXT_OUTLINE)
                h, l = axs[1].get_legend_handles_labels()
                if twin1 is not None:
                    th, tl = twin1.get_legend_handles_labels()
                    h, l = h + th, l + tl
                fbm.caption_legend(axs[1], h, l, text_outline=TEXT_OUTLINE)
            else:
                style_legend(axs[1].legend(loc='upper left', fontsize=10, frameon=True))
        else:
            axs[1].axhline(0, color='white')
            axs[1].set_ylabel('Wind Direction (°)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)

        # 2. Pressure Plot
        # Single-series panels carry no legend: the y label already names the
        # trace, so the box was pure furniture sitting on the data.
        if not df['pressure'].isnull().all():
            axs[2].plot(line_df['time'], line_df['pressure'], label='Pressure (hPa)', linewidth=3, color='#E066FF')
            axs[2].set_ylabel('Pressure (hPa)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
            axs[2].yaxis.set_major_formatter(FormatStrFormatter('%.2f'))
            if not fbm:
                style_legend(axs[2].legend(loc='upper left', fontsize=10, frameon=True))
        else:
            axs[2].axhline(0, color='white')
            axs[2].set_ylabel('Pressure (hPa)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)

        # 3. Cloud Plot
        axs[3].scatter(df['time'], df['low_clouds'], color='#6BCB77', label='Low Clouds', marker='s')
        axs[3].scatter(df['time'], df['mid_clouds'], color='#4D96FF', label='Mid Clouds', marker='o')
        axs[3].scatter(df['time'], df['high_clouds'], color='#FF6B6B', label='High Clouds', marker='^')
        axs[3].scatter(df['time'], df['vertical_visibility'], color='#C780FA', label='Vertical Visibility', marker='v')
        axs[3].set_ylabel('Cloud Base (ft)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        if fbm:
            fbm.caption_legend(axs[3], text_outline=TEXT_OUTLINE)
        else:
            style_legend(axs[3].legend(loc='upper left', fontsize=10, frameon=True))
        axs[3].set_ylim(0)

        # 4. Precipitation Plot
        if not precip_data.empty:
            bar_width = timedelta(hours=0.8)
            for index, row in precip_data.iterrows():
                precip_amount = row['hourly_precipitation_in']
                weather_codes = row['present_weather_codes']
                timestamp = row['time']
                color = 'gray'
                if any(code in weather_codes for code in ['RA', '+RA', '-RA', 'SHRA', 'TSRA']): color = '#6BCB77'
                elif any(code in weather_codes for code in ['SN', '+SN', '-SN', 'SHSN']): color = '#4D96FF'
                elif any(code in weather_codes for code in ['FZRA', 'FZDZ']): color = '#C780FA'
                elif any(code in weather_codes for code in ['PL', 'GS']): color = '#FF6B6B'
                axs[4].bar(timestamp, precip_amount, width=bar_width, color=color, zorder=2)
            axs[4].set_ylabel('Precipitation (in)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
            axs[4].set_ylim(bottom=0)

            legend_elements = [
                Patch(facecolor='#6BCB77', edgecolor='white', label='Rain'),
                Patch(facecolor='#4D96FF', edgecolor='white', label='Snow'),
                Patch(facecolor='#C780FA', edgecolor='white', label='Freezing Rain'),
                Patch(facecolor='#FF6B6B', edgecolor='white', label='Sleet')
            ]
            if fbm:
                # Hourly bars answer "how hard"; the running total answers
                # "how much has fallen", which is what a storm total is.
                twin4, _acc = fbm.accumulation_axis(
                    axs[4], precip_data['time'], precip_data['hourly_precipitation_in'],
                    accent=GLASS_ACCENT, text_outline=TEXT_OUTLINE)
                handles = list(legend_elements)
                if twin4 is not None:
                    handles.append(Line2D([], [], color='#FFFFFF', linewidth=2.2,
                                          drawstyle='steps-post', label='Accumulated'))
                fbm.caption_legend(axs[4], handles,
                                   [h.get_label() for h in handles],
                                   text_outline=TEXT_OUTLINE)
            else:
                style_legend(axs[4].legend(handles=legend_elements, loc='upper left',
                                           fontsize=10, frameon=True))
        else:
            axs[4].axhline(0, color='white')
            axs[4].set_ylabel('Precipitation (in)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)

        # Precip-type symbols ride the bars themselves: the same state-map
        # artwork, small, over each hour that actually reported precipitation.
        if fb_wxicons is not None and not precip_data.empty:
            from matplotlib.offsetbox import OffsetImage as _OI, AnnotationBbox as _AB
            # Headroom first, so a symbol sitting on the tallest bar still has
            # somewhere to go.
            y_top = (axs[4].get_ylim()[1] or 1.0) * 1.28
            axs[4].set_ylim(top=y_top)
            # Cap the strip at ~45 symbols so a long history doesn't smear them
            # into each other.
            span_h = max(1.0, (df['time'].max() - df['time'].min()).total_seconds() / 3600.0)
            min_gap_h = span_h / 45.0
            last_t = None
            for _, row in precip_data.iterrows():
                timestamp = row['time']
                if pd.isna(timestamp):
                    continue
                if last_t is not None and (timestamp - last_t).total_seconds() / 3600.0 < min_gap_h:
                    continue
                day = (fb_wxicons.is_daytime(stn_lat, stn_lon, timestamp.to_pydatetime())
                       if stn_lat is not None else True)
                _, path = fb_wxicons.condition_from_metar(
                    row.get('wx_groups') or [], row.get('cloud_layers') or [], day)
                # An hourly total can be reported by an observation that itself
                # has no weather group (the rain ended) -- skip rather than
                # stamp a sun on a precipitation bar.
                if not fb_wxicons.is_precip_icon(path):
                    continue
                arr = fb_wxicons.load_icon(path, glow=True)
                if arr is None:
                    continue
                y = min(row['hourly_precipitation_in'] + 0.05 * y_top, 0.80 * y_top)
                axs[4].add_artist(_AB(_OI(arr, zoom=0.22),
                                      (mdates.date2num(timestamp), y),
                                      xycoords='data', frameon=False,
                                      box_alignment=(0.5, 0.0), zorder=5))
                last_t = timestamp

        # 5. Relative Humidity
        if not df['relative_humidity'].isnull().all():
            rh_array = line_df['relative_humidity'].values
            rh_band = 5
            rh_lower = np.maximum(0, rh_array - rh_band)
            rh_upper = np.minimum(100, rh_array + rh_band)
            axs[5].fill_between(line_df['time'], rh_lower, rh_upper, color='#4D96FF', alpha=0.3, label='RH Range')
            axs[5].plot(line_df['time'], rh_array, color='#4D96FF', label='Relative Humidity (%)', linewidth=2)
            axs[5].set_ylabel('Relative Humidity (%)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
            if not fbm:
                style_legend(axs[5].legend(loc='upper left', fontsize=10, frameon=True))
            axs[5].set_ylim(0, 100)
        else:
            axs[5].axhline(0, color='white')
            axs[5].set_ylabel('Relative Humidity (%)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)

        # Operational impacts band: each category scored 0..1 per hour, drawn
        # as a green->amber->red gradient strip so the color shifts with the
        # timing of the impact; the winning driver (HEAT, TSTM, IFR...) is
        # stamped on runs. No TAF here: this band describes observed history,
        # so the tags are synthesized from the observations themselves.
        if impacts_ax is not None:
            try:
                idf = _hourly_impacts_frame(df)
                impact_rows = fb_impacts.compute_impact_rows(idf, taf=None,
                                                             marine=marine_row)
                handles, labels = fb_impacts.draw_impacts_panel(
                    impacts_ax, idf['time'], impact_rows,
                    accent=GLASS_ACCENT, text_outline=TEXT_OUTLINE)
                # The band is a short axes and the caption offset is an axes
                # fraction, so it needs a higher anchor than the tall panels
                # to get the same absolute daylight above the rim (matches
                # forecast_meteogram).
                if fbm:
                    fbm.caption_legend(impacts_ax, handles, labels,
                                       text_outline=TEXT_OUTLINE, y=1.15)
                else:
                    style_legend(impacts_ax.legend(
                        handles, labels, loc='lower left',
                        bbox_to_anchor=(0.0, 1.15), ncol=len(handles),
                        fontsize=9, frameon=True))
            except Exception as e:                       # noqa: BLE001
                logging.warning(f"Impacts band unavailable: {e}")
                impacts_ax.axis('off')
                impacts_ax = None

        # Summary Text Box
        if not df.empty:
            # Helper function to cleanly handle missing values (N/A) for HI/WC
            def fmt_t(val): return f"{val:.1f} °F" if pd.notna(val) else "N/A"

            # Widen the box by combining stats horizontally
            precip_text = (
                f"--- Meteogram Summary ---\n"
                f"Precipitation:  Sum {total_precip:.2f}\"  |  Rain {total_rain:.2f}\"  |  Snow {total_snow:.2f}\"  |  Ice {total_freezing_rain:.2f}\"  |  Sleet {total_sleet:.2f}\"\n"
                f"Temperature:  Max {fmt_t(max_temp)}  |  Min {fmt_t(min_temp)}\n"
                f"Dewpoint:  Max {fmt_t(max_dew)}  |  Min {fmt_t(min_dew)}\n"
                f"Wet Bulb:  Max {fmt_t(max_wet_bulb)}  |  Min {fmt_t(min_wet_bulb)}\n"
            )

            # Conditionally render Heat Index / Wind Chill lines only if they actually occurred
            if pd.notna(max_heat_index) or pd.notna(min_heat_index):
                precip_text += f"Heat Index:  Max {fmt_t(max_heat_index)}  |  Min {fmt_t(min_heat_index)}\n"

            if pd.notna(max_wind_chill) or pd.notna(min_wind_chill):
                precip_text += f"Wind Chill:  Max {fmt_t(max_wind_chill)}  |  Min {fmt_t(min_wind_chill)}\n"

            dir_str = f"{avg_wind_dir:.0f}°" if pd.notna(avg_wind_dir) else "N/A"
            precip_text += f"Average Wind:  {avg_wind_speed:.1f} knots @ {dir_str}"

            if not np.isnan(max_gust):
                precip_text += f"  |  Max Gust: {max_gust:.1f} knots"

            precip_text += f"\nAverage RH:  {avg_rh:.1f}%\n"
            if gaps:
                precip_text += (f"Observation gaps:  {len(gaps)} "
                                f"(hatched on the panels)\n")

            # Sun/moon rise-set and lunar illumination, lifted from astro.py's
            # ephemeris: the night-ops line on a mission forecast.
            if fbm and stn_lat is not None:
                astro = fbm.astro_line(stn_lat, stn_lon, tz=tz)
                if astro:
                    precip_text += astro + "\n"

            if fbm:
                fbm.summary_panel(summary_ax, precip_text, accent=GLASS_ACCENT,
                                  fill=GLASS_FILL, text_outline=TEXT_OUTLINE)
            else:
                summary_ax.axis('off')
                summary_ax.text(
                    0.5, 0.98, precip_text, transform=summary_ax.transAxes,
                    fontsize=11, verticalalignment='top', horizontalalignment='center', color='white', weight='bold',
                    bbox=dict(boxstyle='round,pad=0.6', facecolor=GLASS_FILL, alpha=0.85, edgecolor=GLASS_ACCENT, linewidth=2.0),
                    path_effects=TEXT_OUTLINE
                )
        else:
            summary_ax.axis('off')

        # Night / civil-twilight shading and the outage hatching go on before
        # the axis chrome so the panel rims and grid stay on top of them.
        if fbm and not df.empty:
            # The ribbon's background IS the sky (astro.py's twilight
            # gradient); the flat night shading covers the data panels only.
            if stn_lat is not None:
                fbm.twilight_ribbon(ribbon_ax, df['time'].min(), df['time'].max(),
                                    stn_lat, stn_lon)
            night_axes = ([impacts_ax] if impacts_ax is not None else []) + axs
            fbm.shade_night(night_axes, df['time'].min(), df['time'].max(),
                            stn_lat, stn_lon)
            fbm.mark_gaps(axs, gaps, label_ax=axs[0], text_outline=TEXT_OUTLINE)
            if impacts_ax is not None:
                # Outage hours score clean green on the strips; the hatch has
                # to ride above their imshow (zorder 2) to say why.
                fbm.mark_gaps([impacts_ax], gaps, zorder=3.5)

        # Final Formatting
        for ax in axs:
            ax.tick_params(axis='y', colors='white')
            plt.setp(ax.get_yticklabels(), path_effects=TEXT_OUTLINE, weight='bold')

            # Cyan GLASS_ACCENT panel outlines (tropical_wpac style)
            for spine in ax.spines.values():
                spine.set_color(GLASS_ACCENT); spine.set_linewidth(2.0)

            ax.grid(True, color='#555555', linestyle=':', alpha=0.5, zorder=0)
            ymin, ymax = ax.get_ylim()
            y_ticks = ax.get_yticks()
            if len(y_ticks) > 1:
                y_ticks_filtered = [y for y in y_ticks if ymin <= y <= ymax]
                if len(y_ticks_filtered) > 1:
                    for i in range(len(y_ticks_filtered) - 1):
                        if i % 2 == 0:
                            ax.axhspan(y_ticks_filtered[i], y_ticks_filtered[i+1], color='#383838', alpha=0.4, zorder=0)

        # Time axis last: it needs every panel already populated so the tick
        # density can be picked from the real span.
        if fbm and not df.empty:
            fbm.time_axis(axs, df['time'].min(), df['time'].max(), tz=tz,
                          accent=GLASS_ACCENT, text_outline=TEXT_OUTLINE,
                          utc_row_ax=axs[-1], xlabel_ax=axs[-1])
        else:
            for ax in axs:
                ax.xaxis.set_major_locator(mdates.HourLocator(interval=12))
                ax.xaxis.set_minor_locator(mdates.HourLocator(interval=3))
                ax.xaxis.set_major_formatter(mdates.DateFormatter('%d %H:%M'))
                ax.tick_params(axis='x', labelbottom=True, colors='white')
                plt.setp(ax.get_xticklabels(), path_effects=TEXT_OUTLINE,
                         rotation=60, fontsize=9, ha='right', weight='bold')

        # Ribbon panel chrome: no y ticks, no date labels (the panels below
        # carry those), same cyan rim as the rest of the stack.
        ribbon_ax.set_ylabel('Sky &\nWeather', color=GLASS_ACCENT, weight='bold',
                             fontsize=10, path_effects=TEXT_OUTLINE)
        ribbon_ax.tick_params(axis='x', labelbottom=False, length=0)
        ribbon_ax.tick_params(axis='y', length=0)
        ribbon_ax.set_yticks([])
        for spine in ribbon_ax.spines.values():
            spine.set_color(GLASS_ACCENT); spine.set_linewidth(2.0)

        # Impacts band chrome: category names are its y ticks (set by the
        # draw), date labels stay with the data panels, same cyan rim as the
        # rest of the stack.
        if impacts_ax is not None:
            impacts_ax.set_ylabel('Impacts', color=GLASS_ACCENT, weight='bold',
                                  fontsize=10, path_effects=TEXT_OUTLINE)
            for spine in impacts_ax.spines.values():
                spine.set_color(GLASS_ACCENT); spine.set_linewidth(2.0)

        # Roomier gutters than the old layout: they now carry both the caption
        # legends above each panel and that panel's own time labels.
        gs.update(hspace=0.62, left=0.05, right=0.95, top=0.95, bottom=0.045)

        # Condition symbols go on AFTER gs.update: the ribbon's final width and
        # height decide the icon zoom and how many runs fit without colliding.
        if fb_wxicons is not None and ribbon_conditions:
            drawn = fb_wxicons.draw_icon_ribbon(
                ribbon_ax, df['time'], ribbon_conditions,
                night_flags=ribbon_nights, accent=GLASS_ACCENT,
                text_outline=TEXT_OUTLINE)
            logging.info(f"Sky & Weather ribbon: {drawn} condition symbols.")

        # Tropical_wpac-style header: title plate (left) + emblem badge (right).
        # Drawn AFTER gs.update so the emblem's right edge can be pinned to the panels'
        # true right border (read from the repositioned axes) rather than the colorbar's
        # right edge at 0.95.
        draw_frostbyte_header(
            fig,
            f'Meteogram for {icao} - Last {hoursback} hours (Generated at: {utc_time.strftime("%Y-%m-%d %H:%M UTC")})',
            x1=axs[0].get_position().x1
        )

        filename = f'meteogram_{icao}_{utc_time.strftime("%Y%m%d_%H%M")}.png'
        out_path = os.path.join(fb_paths.output_dir(), filename)

        # Anti-tamper texture, same as the forecast meteogram (this chart was
        # the odd one out in the family).
        if draw_dynamic_background:
            bg_panels = [ribbon_ax] + ([impacts_ax] if impacts_ax is not None else []) + axs
            draw_dynamic_background(fig, panels=bg_panels)
        # FrostByte watermark, bottom-left of the panel stack's lowest panel.
        if draw_map_watermark:
            draw_map_watermark(axs[-1], frac=0.5, pad_frac=0.12)

        if fb_banner.banner_enabled():
            # Natural extent: a tight-crop lets any label that pokes past the
            # figure edge widen the canvas, leaving a gutter the full-bleed
            # banner never reaches (see forecast_meteogram's save).
            plt.savefig(out_path, format='png', dpi=150, facecolor=fig.get_facecolor())
        else:
            plt.savefig(out_path, format='png', dpi=150, facecolor=fig.get_facecolor(),
                        bbox_inches='tight', pad_inches=0.1)

        print(f"✅ Generated {out_path}")

        plt.close(fig)

        # Interactive copy next to the PNG. Non-fatal: the figure is already
        # saved and reported, so a failure costs only the browser-side copy.
        try:
            _emit_interactive(df, icao, out_path)
        except Exception as e:                               # noqa: BLE001
            logging.warning(f"Interactive meteogram export skipped "
                            f"({type(e).__name__}): {e}")

    except Exception as e:
        print(f"An error occurred generating the meteogram: {str(e)}")
        logging.error(f"Error in meteogram command for {icao}: {traceback.format_exc()}")


# ---------------------------------------------------------------------------
# Interactive export — the observed traces the figure above just drew, handed
# to fb_meteogram_web for a browser-side copy next to the PNG. Cloud bases and
# precip are scatter/bar on the figure and lines here; everything else matches
# one for one. Nothing is recomputed.
# ---------------------------------------------------------------------------
# Precip-type colors, matching the figure's bar coloring one for one.
_PRECIP_COLORS = (
    (('RA', '+RA', '-RA', 'SHRA', 'TSRA'), '#6BCB77'),      # rain
    (('SN', '+SN', '-SN', 'SHSN'),         '#4D96FF'),      # snow
    (('FZRA', 'FZDZ'),                     '#C780FA'),      # freezing rain
    (('PL', 'GS'),                         '#FF6B6B'),      # sleet
)


def _precip_type_color(codes):
    """The figure's precip-type color for one hour's weather groups. Order
    matters and mirrors the figure's if/elif chain: freezing rain reported
    alongside rain is FREEZING rain, and the chain has to agree or the two
    products color the same hour differently."""
    codes = codes if isinstance(codes, (list, tuple)) else []
    for group, color in _PRECIP_COLORS:
        if any(c in codes for c in group):
            return color
    return 'gray'


def _precip_series(df):
    """Hourly precipitation as type-colored bars, or None when the period was
    dry. Bars rather than a line: the value is the hour's TOTAL, so joining
    bucket to bucket would imply a rate between them."""
    import fb_meteogram_web as W
    if 'hourly_precipitation_in' not in df.columns:
        return None
    amounts = df['hourly_precipitation_in']
    if amounts.isnull().all() or float(np.nansum(amounts.values)) <= 0:
        return None
    codes = (df['present_weather_codes'] if 'present_weather_codes' in df.columns
             else [[]] * len(df))
    return W.series("precip", "Hourly precipitation", list(amounts), "#6BCB77",
                    2.0, emphasis=True, mode="bars",
                    point_colors=[_precip_type_color(c) for c in codes])


def _rh_band(df):
    """The figure's +/-5 point RH envelope, clipped to 0-100, or no band when
    the frame carries no humidity at all."""
    import fb_meteogram_web as W
    if 'relative_humidity' not in df.columns or df['relative_humidity'].isnull().all():
        return []
    rh = np.asarray(getattr(df['relative_humidity'].values, 'magnitude',
                            df['relative_humidity'].values), dtype=float)
    return [W.band("rhband", "RH range (±5)", np.maximum(0, rh - 5),
                   np.minimum(100, rh + 5), "#4D96FF", 0.30)]


def _emit_interactive(df, icao, png_path):
    import fb_meteogram_web as W

    def line(key, label, name, color, width=2.0, dash=None, emphasis=False,
             mode="line"):
        if name not in df.columns:
            return None
        return W.series(key, label, list(df[name]), color, width, dash,
                        emphasis=emphasis, mode=mode)

    def keep(*items):
        return [s for s in items if s is not None]

    panels = [
        W.panel("temp", "Temperature (°F)", unit="°F", color="#FF6B6B", digits=1,
                series_=keep(
                    line("t", "Temperature", "tempF", "#FF6B6B", 3.0, emphasis=True),
                    line("td", "Dewpoint", "dewF", "#6BCB77", 3.0),
                    line("hx", "Heat index", "heat_index", "#C780FA", 1.6, [6, 3]),
                    line("wc", "Wind chill", "wind_chill", "#00FFFF", 1.6, [6, 3]))),
        W.panel("wind", "Wind (kt)", unit="kt", color="#00BFFF", digits=1, floor=0,
                series_=keep(
                    line("spd", "Sustained", "wind_speed", "#00BFFF", 2.4, emphasis=True),
                    line("gst", "Gusts", "wind_gusts", "#FFD700", 1.8, [4, 2]))),
        # Direction is CIRCULAR: a line from 350 to 10 degrees draws a stripe
        # down the whole panel at every wrap, which is why the figure scatters
        # it against a fixed N/E/S/W ladder. Same treatment here.
        W.panel("wdir", "Wind direction", unit="°", color="#FFD700", digits=0,
                yticks=[(0, "N"), (90, "E"), (180, "S"), (270, "W"), (360, "N")],
                series_=keep(line("dir", "Direction", "wind_direction",
                                  "#FFD700", 1.6, emphasis=True, mode="dots"))),
        W.panel("pres", "Pressure (hPa)", unit="hPa", color="#E066FF", digits=2,
                series_=keep(line("p", "Pressure", "pressure", "#E066FF",
                                  3.0, emphasis=True))),
        # Cloud bases exist only in the hours a layer was actually reported, so
        # they are scatter on the figure too — joining two reports six hours
        # apart draws a ceiling trend nobody observed.
        W.panel("cloud", "Cloud base (ft)", unit="ft", color="#6BCB77", digits=0,
                floor=0,
                series_=keep(
                    line("low", "Low clouds", "low_clouds", "#6BCB77", 1.6,
                         emphasis=True, mode="dots"),
                    line("mid", "Mid clouds", "mid_clouds", "#4D96FF", 1.6,
                         mode="dots"),
                    line("high", "High clouds", "high_clouds", "#FF6B6B", 1.6,
                         mode="dots"),
                    line("vv", "Vertical visibility", "vertical_visibility",
                         "#C780FA", 1.6, mode="dots"))),
        # Hourly precipitation, colored by type the way the figure's bars are:
        # a tenth of an inch of freezing rain and a tenth of rain are not the
        # same hour, and the color is the only thing that says so.
        W.panel("precip", "Precipitation (in)", unit="in", color="#6BCB77",
                digits=2, floor=0,
                series_=keep(_precip_series(df))),
        # relative_humidity is already scaled to percent upstream. The figure
        # draws a +/-5 point band around it to own the observation's slop;
        # the same band travels here rather than implying a precision the
        # dewpoint-derived value does not have.
        W.panel("rh", "Relative humidity (%)", unit="%", color="#4D96FF",
                digits=0, floor=0,
                series_=keep(line("rh", "Relative humidity", "relative_humidity",
                                  "#4D96FF", 2.2, emphasis=True)),
                bands=_rh_band(df)),
    ]
    panels = [p for p in panels if p["series"]]

    base = os.path.splitext(os.path.basename(png_path))[0]
    return W.emit(
        os.path.dirname(png_path) or ".", base,
        meta={"title": f"Observed Meteogram — {icao}",
              "subtitle": "METAR observations",
              "location": icao,
              "stamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %HZ"),
              "slug": base},
        times=list(df['time']), panels=panels,
        png_name=os.path.basename(png_path))


def main():
    parser = argparse.ArgumentParser(description="Standalone FrostByte Observed Meteogram Generator")
    parser.add_argument('icao', type=str, help='ICAO airport code (e.g., KFFC).')
    parser.add_argument('hoursback', type=int, help='Number of hours of history to show (e.g., 72).')
    args = parser.parse_args()

    if not os.path.exists(ICON_DIR):
        logging.warning(f"Icon directory not found at: {ICON_DIR}. Meteogram weather icons will be missing.")

    generate_meteogram(args.icao, args.hoursback)


if __name__ == "__main__":
    main()
