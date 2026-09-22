#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone FrostByte Forecast Meteogram Tool.

Pulls high-resolution gridded forecast data from the National Weather Service (NWS)
and generates a meteogram matching the FrostByte theme.
"""

import argparse
import asyncio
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
import logging
import tempfile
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
# axis, twin-axis overlays) -- see fb_meteogram.py.
try:
    import fb_meteogram as fbm
except Exception:                                        # noqa: BLE001
    fbm = None
from matplotlib.patches import Patch, FancyBboxPatch
from matplotlib.lines import Line2D
from PIL import Image as PILImage
from matplotlib.ticker import FormatStrFormatter
import matplotlib.colors as mcolors

import metpy.calc as mpcalc
from metpy.units import units
import airportsdata

# --- Logging ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')

# --- THEME SETTINGS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

plt.rcParams.update({
    'text.color': 'white',
    'axes.labelcolor': 'white',
    'xtick.color': 'white',
    'ytick.color': 'white',
    'axes.edgecolor': '#00BFFF',   # cyan GLASS_ACCENT panel outlines (was white)
    'axes.linewidth': 2.0,
    'figure.facecolor': FIG_BG_COLOR,
    'axes.facecolor': AXES_BG_COLOR,
    'legend.facecolor': AXES_BG_COLOR,
    'legend.edgecolor': '#00BFFF',
    'legend.fancybox': True
})

# ====================================================================
# FROSTBYTE GLASSY THEME (tropical_wpac style)
# Blue-glass title plate + FrostByte emblem badge header, cyan
# GLASS_ACCENT panel rims, frosted legends.
# ====================================================================
GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL   = '#222A35'   # Cool dark slate for the frosted body
WIND_DIR_COLOR = '#4DD2FF'  # direction dots -- one tone; speed is the trace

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
# Nearest-active-TAF decode: the band's tags carry the issued TAF codes inside
# the TAF window. Guarded twice -- module here, network at call time.
try:
    import fb_taf
except Exception:                                        # noqa: BLE001
    fb_taf = None
# ECMWF IFS open-data point backend: fills the same hourly frame for points
# outside NDFD coverage (overseas fields). Guarded: no module, no fallback.
try:
    import fb_ecmwf_point
except Exception:                                        # noqa: BLE001
    fb_ecmwf_point = None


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
                          plate_h=0.030, badge_size=0.042, badge_align='bottom',
                          main_fontsize=None, sub=None):
    """Tropical_wpac-style header band: blue-glass title plate (left) + FrostByte
    emblem badge with byline (right). `badge_align` controls the emblem's
    vertical placement relative to the title plate: 'bottom' (default, shares the
    plate's bottom edge — legacy behaviour for the rest of the suite) or 'center'
    (emblem vertically centred on the plate, so a larger badge stays balanced).
    `main_fontsize` overrides the auto title point-size (used by cards that scale
    the whole header to the product size); None keeps the length-based default.
    Falls back to the legacy drawn gradient banner if the emblem is missing."""
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        # x0/x1/plate_h/badge_* describe the legacy plate + emblem band and
        # no longer apply — the banner spans the image and sizes itself.
        # `sub` (small second line) falls back to the banner's own default
        # (legacy title tail, then the generation time) when not given.
        fb_banner.draw_top_banner(fig, title, sub=sub)
        return

    badge_bottom = band_bottom
    if badge_align == 'center':
        badge_bottom = band_bottom + plate_h / 2.0 - badge_size / 2.0
    icon_left = draw_frostbyte_icon(fig, x1, badge_bottom, badge_size)
    if icon_left is None:  # emblem unavailable -> legacy gradient banner
        banner_w = 0.105
        icon_left = x1 - banner_w
        draw_frostbyte_banner(fig, icon_left, band_bottom, banner_w, plate_h)
    n = len(title)
    ts = main_fontsize if main_fontsize is not None else \
        (18 if n <= 60 else (16 if n <= 80 else (14 if n <= 100 else 12)))
    draw_title_plate(fig, x0, band_bottom, plate_h, title, sub,
                     main_fontsize=ts, accent_fontsize=8.5,
                     max_w=icon_left - x0 - 0.012)
# ====================================================================


def _legend_color(label):
    """Worded entries take the accent, entries carrying a number stay white --
    the same call fb_meteogram makes for the caption legends."""
    if fbm:
        return fbm.legend_text_color(label, accent=GLASS_ACCENT)
    return 'white' if any(ch.isdigit() for ch in label) else GLASS_ACCENT


def style_legend(legend):
    """Theme dynamic legends with the frosted-glass look (cyan rim, translucent
    slate body, rounded corners) plus outlined accent text."""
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
        legend.get_title().set_color(_legend_color(legend.get_title().get_text()))
        legend.get_title().set_path_effects(TEXT_OUTLINE)
        legend.get_title().set_fontweight('bold')
    for text in legend.get_texts():
        text.set_color(_legend_color(text.get_text()))
        text.set_path_effects(TEXT_OUTLINE)
        text.set_fontweight('bold')

# --- METEOROLOGICAL CALCULATIONS ---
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

# --- NWS DATA PARSING ---
def parse_iso_duration(duration_str):
    days, hours = 0, 0
    match_days = re.search(r'P(\d+)D', duration_str)
    match_hours = re.search(r'T(\d+)H', duration_str)
    if match_days: days = int(match_days.group(1))
    if match_hours: hours = int(match_hours.group(1))
    return max(1, (days * 24) + hours)

# Gridpoint variables served as block accumulations rather than instantaneous
# values; a multi-hour block is spread as an hourly rate.
ACCUMULATION_VARS = {'quantitativePrecipitation', 'snowfallAmount', 'iceAccumulation'}


def get_var_df(grid_props, var_name):
    data = grid_props.get(var_name, {}).get('values', [])
    records = []
    for item in data:
        val = item['value']
        if val is None: val = np.nan
        try:
            start_str, dur_str = item['validTime'].split('/')
            start_time = datetime.fromisoformat(start_str).astimezone(timezone.utc)
            hours = parse_iso_duration(dur_str)
            
            # --- FIXED ACCUMULATION LOGIC ---
            # If the variable is an accumulation (QPF, snow, ice) and the block is
            # longer than 1 hour, divide the total by the hours for an hourly rate.
            if var_name in ACCUMULATION_VARS and hours > 0 and not np.isnan(val):
                val = val / hours
            # --------------------------------
                
            for i in range(hours):
                records.append({'time': start_time + timedelta(hours=i), var_name: val})
        except Exception:
            continue
    df = pd.DataFrame(records)
    if not df.empty:
        df = df.groupby('time').mean().reset_index()
    return df

def get_weather_df(grid_props):
    """The gridpoint ``weather`` variable, expanded to one row per hour.

    Kept out of get_var_df because its values are lists of
    ``{coverage, weather, intensity}`` dicts, not numbers -- there is nothing
    to average, so the block value is simply repeated across its own hours.
    """
    records = []
    for item in grid_props.get('weather', {}).get('values', []):
        try:
            start_str, dur_str = item['validTime'].split('/')
            start_time = datetime.fromisoformat(start_str).astimezone(timezone.utc)
            hours = parse_iso_duration(dur_str)
            value = [v for v in (item.get('value') or [])
                     if isinstance(v, dict) and v.get('weather')]
            for i in range(hours):
                records.append({'time': start_time + timedelta(hours=i), 'weather': value})
        except Exception:
            continue
    df = pd.DataFrame(records)
    if not df.empty:
        df = df.drop_duplicates(subset='time', keep='first').reset_index(drop=True)
    return df


def _station_label(entry, icao):
    """'City, State (ICAO)' from an airportsdata record, degrading through
    airport name and bare ICAO as fields go missing."""
    city = entry.get('city') or entry.get('name') or icao
    # Territories (Guam, ...) carry no subdivision; the ISO country code keeps
    # the place anchored ("Yigo, GU") instead of a bare city name.
    subd = entry.get('subd') or entry.get('country') or ''
    return f"{city}, {subd} ({icao})" if subd else f"{city} ({icao})"


def _nearest_station(lat, lon, max_deg=1.0):
    """Place label for the closest airport to a bare lat/lon, or None when
    nothing is within `max_deg` (open water, deep wilderness)."""
    try:
        import math
        airports = airportsdata.load('ICAO')
        coslat2 = math.cos(math.radians(lat)) ** 2
        best, best_d = None, max_deg ** 2
        for icao, e in airports.items():
            d = (e['lat'] - lat) ** 2 + (e['lon'] - lon) ** 2 * coslat2
            if d < best_d:
                best, best_d = (e, icao), d
        return _station_label(*best) if best else None
    except Exception:                                    # noqa: BLE001
        return None


def fetch_nws_forecast(lat, lon, hours_forward):
    headers = {'User-Agent': 'FrostbyteForecastTool/1.0'}
    
    logging.info(f"Fetching NWS grid data for {lat}, {lon}...")
    points_url = f"https://api.weather.gov/points/{lat},{lon}"
    response = requests.get(points_url, headers=headers, timeout=10)
    
    if response.status_code == 404:
        raise ValueError(
            f"NWS API returned 404 for {lat}, {lon}. The gridded forecast only "
            f"covers US states and territories -- an overseas field (Japan, "
            f"Europe, ...) has no NDFD grid. Guam and the other territories do. "
            f"(If this was a typed lat/lon, also check the longitude sign.)")
    response.raise_for_status()
    
    points_data = response.json()
    
    grid_url = points_data['properties']['forecastGridData']
    logging.info("Downloading hourly gridded forecast variables...")
    grid_response = requests.get(grid_url, headers=headers, timeout=15)
    grid_response.raise_for_status()
    grid_props = grid_response.json()['properties']
    
    variables = [
        'temperature', 'dewpoint', 'relativeHumidity', 'windDirection',
        'windSpeed', 'windGust', 'probabilityOfPrecipitation', 'skyCover', 'quantitativePrecipitation',
        # Impact-band drivers. Population varies by WFO (visibility is often
        # empty outside events); every one degrades to "no impact" when absent.
        'visibility', 'ceilingHeight', 'snowfallAmount', 'iceAccumulation',
        'probabilityOfThunder'
    ]
    
    now_utc = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    df_times = pd.DataFrame({'time': [now_utc + timedelta(hours=i) for i in range(hours_forward)]})
    master_df = df_times

    for var in variables:
        temp_df = get_var_df(grid_props, var)
        if not temp_df.empty:
            master_df = pd.merge(master_df, temp_df, on='time', how='left')
        else:
            master_df[var] = np.nan
            
    # Present-weather blocks (rain/snow/thunder/fog...) for the condition symbols.
    wx_df = get_weather_df(grid_props)
    if not wx_df.empty:
        master_df = pd.merge(master_df, wx_df, on='time', how='left')
    else:
        master_df['weather'] = None

    return finalize_forecast_frame(master_df)


def finalize_forecast_frame(master_df):
    """Fills, sentinels, unit conversions and derived indices -- shared by the
    NWS grid path and the ECMWF open-data fallback, so both backends hand the
    plot and the impacts band an identical frame."""
    if 'windGust' in master_df.columns:
        master_df['windGust'] = master_df['windGust'].fillna(0)
    for zvar in ('quantitativePrecipitation', 'snowfallAmount', 'iceAccumulation',
                 'probabilityOfThunder'):
        if zvar in master_df.columns:
            master_df[zvar] = master_df[zvar].fillna(0)

    # Ceiling / visibility semantics: a served block whose value is None (or the
    # negative NDFD sentinel) means "no ceiling", and many WFOs leave visibility
    # unpopulated outside events. Both read as unrestricted, and must be pinned
    # BEFORE the global ffill so a real ceiling from an earlier block can't
    # bleed forward across clear hours.
    master_df['ceilingHeight'] = master_df['ceilingHeight'].mask(
        master_df['ceilingHeight'] <= 0).fillna(12192.0)      # 40,000 ft in m
    master_df['visibility'] = master_df['visibility'].fillna(16093.44)  # 10 SM in m

    master_df.ffill(inplace=True)
    
    # --- Data Conversions ---
    master_df['tempF'] = (master_df['temperature'] * 1.8) + 32
    master_df['dewF'] = (master_df['dewpoint'] * 1.8) + 32
    
    master_df['wind_speed'] = master_df['windSpeed'] / 1.852
    master_df['wind_gusts'] = master_df['windGust'] / 1.852
    
    master_df['precip_in'] = master_df['quantitativePrecipitation'] / 25.4
    master_df['snow_in'] = master_df['snowfallAmount'] / 25.4
    master_df['ice_in'] = master_df['iceAccumulation'] / 25.4
    master_df['vis_sm'] = master_df['visibility'] / 1609.344
    master_df['ceiling_ft'] = master_df['ceilingHeight'] * 3.28084
    master_df['thunder_prob'] = master_df['probabilityOfThunder']

    master_df['heat_index'] = to_heat_index(master_df['tempF'].values, master_df['dewF'].values)
    master_df['wind_chill'] = to_wind_chill(master_df['tempF'].values, master_df['wind_speed'].values)
    master_df.loc[(master_df['wind_speed'] <= 5) | (master_df['tempF'] > 50), 'wind_chill'] = np.nan
    
    wet_bulb_values = []
    for index, row in master_df.iterrows():
        temp = row['temperature'] 
        dewpoint = row['dewpoint'] 
        if not np.isnan(temp) and not np.isnan(dewpoint):
            try:
                wet_bulb_temp = mpcalc.wet_bulb_temperature(
                    1013.25 * units.hPa, temp * units.degC, dewpoint * units.degC
                ).to('degF').m
                wet_bulb_values.append(wet_bulb_temp)
            except Exception:
                wet_bulb_values.append(np.nan)
        else:
            wet_bulb_values.append(np.nan)
    master_df['wet_bulb'] = wet_bulb_values
    
    return master_df

def generate_forecast_meteogram(df, lat, lon, hours_forward, place=None,
                                model_tag=None):
    utc_time = datetime.now(timezone.utc)
    
    max_temp = df['tempF'].max()
    min_temp = df['tempF'].min()
    
    # --- NEW PARAMETERS ---
    max_dew = df['dewF'].max()
    min_dew = df['dewF'].min()
    max_wet_bulb = df['wet_bulb'].max()
    min_wet_bulb = df['wet_bulb'].min()
    max_heat_index = df['heat_index'].max()
    min_heat_index = df['heat_index'].min()
    max_wind_chill = df['wind_chill'].max()
    min_wind_chill = df['wind_chill'].min()
    # ----------------------
    
    avg_wind_speed = df['wind_speed'].mean()
    avg_rh = df['relativeHumidity'].mean()
    max_gust = df['wind_gusts'].max()
    total_precip = df['precip_in'].sum()

    active_wind = df[df['wind_speed'] > 0].dropna(subset=['windDirection'])
    if not active_wind.empty:
        wind_dirs_rad = np.deg2rad(active_wind['windDirection'])
        avg_wind_dir = np.rad2deg(np.arctan2(np.mean(np.sin(wind_dirs_rad)), np.mean(np.cos(wind_dirs_rad)))) % 360
    else:
        avg_wind_dir = np.nan

    # --- CONDITION SYMBOLS (state-map artwork) ---
    # One symbol per forecast hour, from the gridded present weather plus sky
    # cover, with the night art picked from the solar elevation at that valid
    # hour for this point.
    ribbon_conditions, ribbon_nights = [], []
    if fb_wxicons is not None:
        for _, row in df.iterrows():
            when = row['time']
            when = when.to_pydatetime() if hasattr(when, 'to_pydatetime') else when
            day = fb_wxicons.is_daytime(lat, lon, when)
            ribbon_nights.append(not day)
            wx = row.get('weather')
            ribbon_conditions.append(fb_wxicons.condition_from_nws(
                wx if isinstance(wx, list) else [], row.get('skyCover'), day))

    # Point time zone drives the local-time axis and the night shading.
    tz = fbm.local_tz(lat, lon) if fbm else timezone.utc

    # Nearest active TAF: codes the impacts band inside its validity and
    # scopes the precip panel's P/6-group stamps. Guarded -- no TAF, no stamps.
    taf = None
    if fb_taf is not None:
        try:
            taf = fb_taf.fetch_nearest_taf(lat, lon)
        except Exception as e:                           # noqa: BLE001
            logging.info(f"No active TAF for impact codes: {e}")

    fig = plt.figure(figsize=(20, 20))
    fig.set_facecolor(FIG_BG_COLOR)

    # Row 0 is the slim Sky & Weather ribbon, the stoplight impacts band sits
    # directly under it (the "so what" before the data), the six data panels
    # follow, and the last row belongs to the summary block (its own row so a
    # longer summary can't walk into the tick labels).
    have_impacts = fb_impacts is not None and not df.empty
    # Coastal sites grow a Marine row (small-craft ladder, spray, pilotage
    # vis), so the band gets a fifth strip's worth of height. Geometry miss ->
    # False -> the familiar four rows.
    marine_row = False
    if have_impacts:
        try:
            marine_row = fb_impacts.is_coastal(lat, lon)
        except Exception:
            marine_row = False
    n_rows = 9 if have_impacts else 8
    # 1.35 summary row: the box pins to the canvas bottom and grows upward,
    # so the row must be tall enough that a nine-line block tops out BELOW
    # the UTC label row hanging in the gutter above -- rim visible all
    # around, nothing overlapped.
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
        # The strips span exactly the forecast hours; keep the panels' normal
        # x margins instead of letting the image snap every shared axis tight.
        impacts_ax.use_sticky_edges = False
    summary_ax = fig.add_subplot(gs[n_rows - 1, 0])

    # 0. Temperature Plots
    axs[0].plot(df['time'], df['tempF'], label='Temperature', linewidth=3, color='#FF6B6B')
    axs[0].plot(df['time'], df['dewF'], label='Dewpoint', linewidth=3, color='#6BCB77')
    axs[0].plot(df['time'], df['wet_bulb'], label='Wet Bulb', linewidth=3, linestyle='dotted', color='#4D96FF')
    axs[0].plot(df['time'], df['heat_index'], label='Heat Index', linestyle='--', color='#C780FA')
    axs[0].plot(df['time'], df['wind_chill'], label='Wind Chill', linestyle='--', color='cyan')
    axs[0].set_ylabel('Temperature (°F)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
    if fbm:
        fbm.annotate_extremes(axs[0], df['time'], df['tempF'], color='#FF6B6B',
                              fmt='{:.0f}°F', text_outline=TEXT_OUTLINE)
        # Every trace on the panel calls its own extremes, in plot order, so
        # the dodge stacks coincident labels the way the legend reads them.
        if not df['dewF'].isnull().all():
            fbm.annotate_extremes(axs[0], df['time'], df['dewF'],
                                  color='#6BCB77', fmt='{:.0f}°F',
                                  text_outline=TEXT_OUTLINE)
        if not df['wet_bulb'].isnull().all():
            fbm.annotate_extremes(axs[0], df['time'], df['wet_bulb'],
                                  color='#4D96FF', fmt='{:.0f}°F',
                                  text_outline=TEXT_OUTLINE)
        # The apparent-temperature traces get their own high/low callouts --
        # the number a briefer actually reads off this panel in a heat or cold
        # regime. Guarded: the series are all-NaN outside their regimes.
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

    # 1. Wind Plot (Upgraded Gusts)
    valid_wind_data = df.dropna(subset=['windDirection', 'wind_speed'])
    plot_wind = valid_wind_data[valid_wind_data['wind_speed'] >= 1]
    
    if not plot_wind.empty:
        # Dots carry DIRECTION and nothing else. Speed used to be a turbo ramp
        # on these markers, keyed by a colorbar in its own figure column -- but
        # the sustained trace below states the same number outright, so the ramp
        # was one encoding too many and the colorbar was a whole column spent on
        # a key for it. The gust X's went for the same reason: they only
        # repeated the direction of the dot underneath them.
        axs[1].scatter(plot_wind['time'], plot_wind['windDirection'],
                       color=WIND_DIR_COLOR, edgecolor='#0B1622', linewidth=0.8,
                       label='Direction', s=150, zorder=2)

        axs[1].set_yticks([0, 90, 180, 270, 360])
        axs[1].set_yticklabels(['N', 'E', 'S', 'W', 'N'])
        axs[1].set_ylim(0, 360)
        axs[1].set_ylabel('Wind Direction (°)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        if fbm:
            # Speed in knots on a twin axis: the turbo dots give the shape at a
            # glance, the trace gives the actual number.
            twin1 = fbm.speed_axis(axs[1], df['time'], df['wind_speed'],
                                   df['wind_gusts'], accent=GLASS_ACCENT,
                                   text_outline=TEXT_OUTLINE)
            h, l = axs[1].get_legend_handles_labels()
            if twin1 is not None:
                th, tl = twin1.get_legend_handles_labels()
                h, l = h + th, l + tl
            fbm.caption_legend(axs[1], h, l, text_outline=TEXT_OUTLINE)
        else:
            style_legend(axs[1].legend(loc='upper left', fontsize=10, frameon=True))

    # 2. Probability of Precipitation Plot
    # Single-series panels carry no legend: the y label already names the
    # trace, so the box was pure furniture sitting on the data.
    if not df['probabilityOfPrecipitation'].isnull().all():
        axs[2].fill_between(df['time'], 0, df['probabilityOfPrecipitation'], color='#4D96FF', alpha=0.4)
        axs[2].plot(df['time'], df['probabilityOfPrecipitation'], color='#4D96FF', linewidth=2, label='Precip Probability (%)')
        axs[2].set_ylabel('Precip Prob (%)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        axs[2].set_ylim(0, 100)
        if not fbm:
            style_legend(axs[2].legend(loc='upper left', fontsize=10, frameon=True))
    else:
        axs[2].text(0.5, 0.5, 'Precipitation Probability Unavailable', color='white', ha='center', va='center', transform=axs[2].transAxes)

    # 3. Sky Cover Plot 
    if not df['skyCover'].isnull().all():
        axs[3].fill_between(df['time'], 0, df['skyCover'], color='#8D9EFF', alpha=0.4)
        axs[3].plot(df['time'], df['skyCover'], color='#8D9EFF', linewidth=2, label='Sky Cover (%)')
        axs[3].set_ylabel('Sky Cover (%)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        axs[3].set_ylim(0, 100)
        if not fbm:
            style_legend(axs[3].legend(loc='upper left', fontsize=10, frameon=True))

    # 4. Precipitation Plot
    if not df['precip_in'].isnull().all():
        bar_width = timedelta(hours=0.8)
        axs[4].bar(df['time'], df['precip_in'], width=bar_width, color='#6BCB77', zorder=2, label='QPF (Rain/Liquid)')
        axs[4].set_ylabel('Precipitation (in)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        axs[4].set_ylim(bottom=0)
        if fbm:
            # Hourly bars answer "how hard"; the running total answers "how
            # much", which is what a storm total is.
            twin4, _acc = fbm.accumulation_axis(axs[4], df['time'], df['precip_in'],
                                                accent=GLASS_ACCENT,
                                                text_outline=TEXT_OUTLINE)
            handles, labels = axs[4].get_legend_handles_labels()
            if twin4 is not None:
                handles.append(Line2D([], [], color='#FFFFFF', linewidth=2.2,
                                      drawstyle='steps-post', label='Accumulated'))
                labels.append('Accumulated')
            fbm.caption_legend(axs[4], handles, labels, text_outline=TEXT_OUTLINE)
        else:
            style_legend(axs[4].legend(loc='upper left', fontsize=10, frameon=True))

        # Precip-type symbols ride the bars: the same state-map artwork over
        # each hour the grid actually forecasts measurable QPF.
        if fb_wxicons is not None and ribbon_conditions:
            from matplotlib.offsetbox import OffsetImage as _OI, AnnotationBbox as _AB
            # Headroom first, so a symbol sitting on the tallest bar still has
            # somewhere to go.
            y_top = (axs[4].get_ylim()[1] or 1.0) * 1.28
            axs[4].set_ylim(top=y_top)
            span_h = max(1.0, len(df) - 1)
            min_gap_h = span_h / 45.0
            last_t = None
            for (idx, row), cond in zip(df.iterrows(), ribbon_conditions):
                amount = row['precip_in']
                if not (amount and amount > 0.001) or pd.isna(row['time']):
                    continue
                if last_t is not None and (row['time'] - last_t).total_seconds() / 3600.0 < min_gap_h:
                    continue
                # The gridded weather blocks are coarser than QPF, so some wet
                # hours carry no weather type -- don't stamp a sun on a bar.
                if not fb_wxicons.is_precip_icon(cond[1]):
                    continue
                arr = fb_wxicons.load_icon(cond[1], glow=True)
                if arr is None:
                    continue
                y = min(amount + 0.05 * y_top, 0.80 * y_top)
                axs[4].add_artist(_AB(_OI(arr, zoom=0.22),
                                      (mdates.date2num(row['time']), y),
                                      xycoords='data', frameon=False,
                                      box_alignment=(0.5, 0.0), zorder=5))
                last_t = row['time']

        # METAR P/6-group logic on the bars, regular digits, TAF-scoped: the
        # hourly amounts wear the intensity sign (- light / + heavy at the
        # 0.10 / 0.30 in/hr coding breaks) and the synoptic hours carry their
        # 6-group total. Outside the TAF validity nothing is stamped -- the
        # panel keeps its everyday look, and the coding ends where the
        # processable TAF ends.
        if taf is not None:
            tv0, tv1 = taf['valid']
            y_top2 = axs[4].get_ylim()[1] or 1.0
            for _, row in df.iterrows():
                t, amt = row['time'], row['precip_in']
                if pd.isna(amt) or amt < 0.05 or not (tv0 <= t < tv1):
                    continue
                sign = '+' if amt > 0.30 else ('-' if amt < 0.10 else '')
                axs[4].text(mdates.date2num(t), 0.02 * y_top2,
                            f"{sign}{amt:.2f}", rotation=90, ha='center',
                            va='bottom', fontsize=7, color='white',
                            fontweight='bold', path_effects=TEXT_OUTLINE,
                            zorder=6, clip_on=True)
            for t in df['time']:
                if t.hour % 6 != 0 or not (tv0 < t <= tv1):
                    continue
                window = df[(df['time'] > t - timedelta(hours=6)) &
                            (df['time'] <= t)]
                tot = window['precip_in'].sum()
                if tot >= 0.01:
                    # Below the panel, under its tick labels: the top band
                    # already carries the caption legend, the precip icons
                    # and the accumulation line.
                    axs[4].text(mdates.date2num(t), -0.34, f'6h {tot:.2f}"',
                                transform=axs[4].get_xaxis_transform(),
                                ha='center', va='top', fontsize=8,
                                color='#9FE8FF', fontweight='bold',
                                path_effects=TEXT_OUTLINE, zorder=6,
                                clip_on=False)

    # 5. Relative Humidity
    if not df['relativeHumidity'].isnull().all():
        rh_array = df['relativeHumidity'].values
        rh_lower = np.maximum(0, rh_array - 5)
        rh_upper = np.minimum(100, rh_array + 5)
        axs[5].fill_between(df['time'], rh_lower, rh_upper, color='#4D96FF', alpha=0.3)
        axs[5].plot(df['time'], rh_array, color='#4D96FF', label='Relative Humidity (%)', linewidth=2)
        axs[5].set_ylabel('Relative Humidity (%)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        if not fbm:
            style_legend(axs[5].legend(loc='upper left', fontsize=10, frameon=True))
        axs[5].set_ylim(0, 100)

    # Operational impacts band: each category scored 0..1 per hour, drawn as a
    # green->amber->red gradient strip so the color shifts with the timing of
    # the impact; the winning driver (HEAT, TSTM, IFR...) is stamped on runs.
    if impacts_ax is not None:
        try:
            impact_rows = fb_impacts.compute_impact_rows(df, taf=taf,
                                                         marine=marine_row)
            handles, labels = fb_impacts.draw_impacts_panel(
                impacts_ax, df['time'], impact_rows,
                accent=GLASS_ACCENT, text_outline=TEXT_OUTLINE)
            if taf:
                # Provenance rides the caption row: a blank swatch, just text.
                handles.append(Patch(facecolor='none', edgecolor='none'))
                labels.append(f"Codes: {taf['station']} TAF")
            # The band is a short axes and the caption offset is an axes
            # fraction, so it needs a higher anchor than the tall panels to
            # end up with the same absolute daylight above the rim.
            if fbm:
                fbm.caption_legend(impacts_ax, handles, labels,
                                   text_outline=TEXT_OUTLINE, y=1.15)
            else:
                style_legend(impacts_ax.legend(handles, labels, loc='lower left',
                                               bbox_to_anchor=(0.0, 1.15),
                                               ncol=len(handles), fontsize=9,
                                               frameon=True))
        except Exception as e:                           # noqa: BLE001
            logging.warning(f"Impacts band unavailable: {e}")
            impacts_ax.axis('off')
            impacts_ax = None

    # Summary Text Box
    if not df.empty:
        # Helper function to cleanly handle missing values (N/A) for HI/WC
        def fmt_t(val): return f"{val:.1f} °F" if pd.notna(val) else "N/A"
        
        precip_text = (
            f"--- Forecast Summary ({hours_forward} hrs) ---\n"
            f"Total Precipitation (QPF): {total_precip:.2f}\"\n"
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
        
        if not np.isnan(max_gust) and max_gust > 0:
            precip_text += f"  |  Max Gust: {max_gust:.1f} knots"
            
        precip_text += f"\nAverage RH:  {avg_rh:.1f}%\n"

        # Sun/moon rise-set and lunar illumination, lifted from astro.py's
        # ephemeris: the night-ops line on a mission forecast.
        if fbm:
            astro = fbm.astro_line(lat, lon, tz=tz)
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

    # Night / civil-twilight shading goes on before the axis chrome so the
    # panel rims and grid stay on top of it.
    if fbm and not df.empty:
        # The ribbon's background IS the sky (astro.py's twilight gradient);
        # the flat night shading covers the data panels only.
        fbm.twilight_ribbon(ribbon_ax, df['time'].min(), df['time'].max(),
                            lat, lon)
        night_axes = ([impacts_ax] if impacts_ax is not None else []) + axs
        fbm.shade_night(night_axes, df['time'].min(), df['time'].max(),
                        lat, lon)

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

    # Ribbon panel chrome: no y ticks, no date labels (the panels below carry
    # those), same cyan rim as the rest of the stack.
    ribbon_ax.set_ylabel('Sky &\nWeather', color=GLASS_ACCENT, weight='bold',
                         fontsize=10, path_effects=TEXT_OUTLINE)
    ribbon_ax.tick_params(axis='x', labelbottom=False, length=0)
    ribbon_ax.tick_params(axis='y', length=0)
    ribbon_ax.set_yticks([])
    for spine in ribbon_ax.spines.values():
        spine.set_color(GLASS_ACCENT); spine.set_linewidth(2.0)

    # Impacts band chrome: category names are its y ticks (set by the draw),
    # date labels stay with the data panels, same cyan rim as the stack.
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
    # The place reads first; the numbers ride the small line under it. Without
    # a resolvable place (mid-ocean lat/lon), the coordinates stay the title.
    if place:
        header_title = f'Forecast Meteogram for {place} - Next {hours_forward} Hours'
        header_sub = (f'({lat}, {lon})   ·   '
                      f'Generated {utc_time.strftime("%Y-%m-%d %H:%M UTC")}')
    else:
        header_title = (f'Forecast Meteogram for Lat: {lat}, Lon: {lon} - '
                        f'Next {hours_forward} Hours')
        header_sub = f'Generated {utc_time.strftime("%Y-%m-%d %H:%M UTC")}'
    if model_tag:
        # The reader must know which model is talking (NDFD is the silent
        # default; the overseas fallback says so).
        header_sub += f'   ·   {model_tag}'
    draw_frostbyte_header(
        fig, header_title, sub=header_sub,
        x1=axs[0].get_position().x1
    )

    filename = f'fcst_meteogram_{lat}_{lon}_{utc_time.strftime("%Y%m%d_%H%M")}.png'
    out_path = os.path.join(fb_paths.output_dir(), filename)
    
    if draw_dynamic_background:
        bg_panels = [ribbon_ax] + ([impacts_ax] if impacts_ax is not None else []) + axs
        draw_dynamic_background(fig, panels=bg_panels)  # graph → texture panels
    # FrostByte watermark, bottom-left of the panel stack's lowest panel.
    if draw_map_watermark:
        draw_map_watermark(axs[-1], frac=0.5, pad_frac=0.12)

    # Save the figure at its natural extent: bbox_inches='tight' let any label
    # that pokes past the figure edge WIDEN the canvas, leaving a dark gutter
    # the full-bleed banner and background texture never reach (the banner was
    # narrower than the product image). The figure already sizes itself -- the
    # banner grows the canvas on top -- so the plain save is the flush crop.
    # facecolor inherits the navy retone that draw_dynamic_background applies.
    plt.savefig(out_path, format='png', dpi=150, facecolor=fig.get_facecolor())
    logging.info(f"✅ Generated {out_path}")
    plt.close(fig)

    # Interactive copy next to the PNG — the same six panels, hoverable for
    # the exact value at each forecast hour. Non-fatal: the figure is already
    # saved and reported, so a failure here costs only the browser-side copy.
    try:
        _emit_interactive(df, lat, lon, place, out_path)
    except Exception as e:                                   # noqa: BLE001
        logging.warning(f"Interactive meteogram export skipped "
                        f"({type(e).__name__}): {e}")


# ---------------------------------------------------------------------------
# Interactive export — mirrors the six data panels above. Every series is a
# column the figure already plotted, so the two read the same numbers.
# ---------------------------------------------------------------------------
def _emit_interactive(df, lat, lon, place, png_path):
    import fb_meteogram_web as W

    def cols(name):
        """A DataFrame column as a plain list, or None when the frame has no
        such column (the NWS grid does not always carry every element)."""
        return list(df[name]) if name in df.columns else None

    def line(key, label, name, color, width=2.0, dash=None, emphasis=False,
             mode="line"):
        vals = cols(name)
        return None if vals is None else W.series(key, label, vals, color,
                                                  width, dash, emphasis=emphasis,
                                                  mode=mode)

    def keep(*items):
        return [s for s in items if s is not None]

    panels = [
        W.panel("temp", "Temperature (°F)", unit="°F", color="#FF6B6B", digits=1,
                series_=keep(
                    line("t", "Temperature", "tempF", "#FF6B6B", 3.0, emphasis=True),
                    line("td", "Dewpoint", "dewF", "#6BCB77", 3.0),
                    line("wb", "Wet bulb", "wet_bulb", "#4D96FF", 2.0, [2, 2]),
                    line("hx", "Heat index", "heat_index", "#C780FA", 1.6, [6, 3]),
                    line("wc", "Wind chill", "wind_chill", "#00FFFF", 1.6, [6, 3]))),
        W.panel("wind", "Wind (kt)", unit="kt", color="#00BFFF", digits=1, floor=0,
                series_=keep(
                    line("spd", "Sustained", "wind_speed", "#00BFFF", 2.4, emphasis=True),
                    line("gst", "Gusts", "wind_gusts", "#FFD700", 1.8, [4, 2]))),
        W.panel("pop", "Precip probability (%)", unit="%", color="#4D96FF",
                digits=0, floor=0,
                series_=keep(line("pop", "PoP", "probabilityOfPrecipitation",
                                  "#4D96FF", 2.2, emphasis=True))),
        W.panel("sky", "Sky cover (%)", unit="%", color="#8D9EFF",
                digits=0, floor=0,
                series_=keep(line("sky", "Sky cover", "skyCover", "#8D9EFF",
                                  2.2, emphasis=True))),
        # Bars, like the figure: each value is that hour's accumulation, not a
        # rate sampled at the top of the hour.
        W.panel("qpf", "Precipitation (in)", unit="in", color="#6BCB77",
                digits=2, floor=0,
                series_=keep(
                    line("qpf", "QPF (liquid)", "precip_in", "#6BCB77", 2.2,
                         emphasis=True, mode="bars"),
                    line("snow", "Snowfall", "snow_in", "#BFE9FF", 1.8,
                         mode="bars"),
                    line("ice", "Ice accretion", "ice_in", "#FF9F45", 1.8,
                         mode="bars"))),
        W.panel("rh", "Relative humidity (%)", unit="%", color="#4D96FF",
                digits=0, floor=0,
                series_=keep(line("rh", "Relative humidity", "relativeHumidity",
                                  "#4D96FF", 2.2, emphasis=True))),
    ]
    # A panel whose every element is missing from the grid would draw an empty
    # frame; drop it rather than ship a blank.
    panels = [p for p in panels if p["series"]]

    hemi_ns, hemi_ew = ('N' if lat >= 0 else 'S'), ('E' if lon >= 0 else 'W')
    where = place or f"{abs(lat):.2f}°{hemi_ns}, {abs(lon):.2f}°{hemi_ew}"
    base = os.path.splitext(os.path.basename(png_path))[0]
    return W.emit(
        os.path.dirname(png_path) or ".", base,
        meta={"title": f"Forecast Meteogram — {where}",
              "subtitle": (f"{abs(lat):.2f}°{hemi_ns}, {abs(lon):.2f}°{hemi_ew}"
                           f" · NWS gridded forecast"),
              "location": where, "lat": float(lat), "lon": float(lon),
              "stamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %HZ"),
              "slug": base},
        times=list(df['time']), panels=panels,
        png_name=os.path.basename(png_path))

def main():
    parser = argparse.ArgumentParser(description="Standalone FrostByte Forecast Meteogram Generator")
    parser.add_argument('location', type=str, help="ICAO or Lat/Lon separated by a slash (e.g., KATL or 34.16/-84.79)")
    parser.add_argument('--hoursforward', type=int, default=72, help="Number of hours to forecast forward (default: 72)")
    
    args = parser.parse_args()
    loc_input = args.location.strip()
    
    # 1. Check if the input is a Lat/Lon format
    if '/' in loc_input:
        try:
            lat_str, lon_str = loc_input.split('/')
            lat = round(float(lat_str), 4)
            lon = round(float(lon_str), 4)
        except ValueError:
            logging.error("Invalid location format. Please use 'lat/lon' format (e.g., 34.1652/-84.7954).")
            return
        place = _nearest_station(lat, lon)

    # 2. If it's not a Lat/Lon, assume it's an ICAO code
    else:
        icao = loc_input.upper()
        if len(icao) == 3:
            icao = 'K' + icao  # Assume US if only 3 letters are provided (e.g., "ATL" -> "KATL")

        try:
            airports = airportsdata.load('ICAO')
            if icao in airports:
                lat = round(airports[icao]['lat'], 4)
                lon = round(airports[icao]['lon'], 4)
                place = _station_label(airports[icao], icao)
                logging.info(f"Translated {icao} to Lat: {lat}, Lon: {lon}")
            else:
                logging.error(f"Could not find ICAO code: {icao}")
                return
        except ImportError:
            logging.error("The 'airportsdata' library is not installed. Cannot parse ICAO codes.")
            return

    try:
        model_tag = None
        try:
            df = fetch_nws_forecast(lat, lon, args.hoursforward)
        except ValueError as e:
            # Outside NDFD coverage -> the ECMWF IFS open-data fallback fills
            # the same frame. Any other failure keeps its original message.
            if 'NWS API returned 404' not in str(e) or fb_ecmwf_point is None:
                raise
            logging.info("Outside NDFD coverage; falling back to ECMWF IFS open data...")
            raw, run = fb_ecmwf_point.fetch_ecmwf_point_frame(lat, lon,
                                                              args.hoursforward)
            df = finalize_forecast_frame(raw)
            model_tag = f'ECMWF IFS {run:%d/%HZ} run'
        generate_forecast_meteogram(df, lat, lon, args.hoursforward, place=place,
                                    model_tag=model_tag)
    except Exception as e:
        logging.error(f"Error generating forecast meteogram: {e}", exc_info=True)

if __name__ == "__main__":
    main()