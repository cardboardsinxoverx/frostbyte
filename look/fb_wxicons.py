#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Shared FrostByte weather-condition icon set.

This is the same artwork the state maps (ga_wx_old.py and its ports) plot next
to each city card -- the 110px "new icons" sprite sheet, drawn with the soft
white glow so the symbol reads over a dark panel. The state maps kept the
lookup table, the glow filter and the METAR -> condition rules inline; this
module lifts them out so the meteograms (observed and forecast) can plot the
same symbols from the same table.

What lives here:

  * ``apply_glow_effect``   -- the state-map glow (dilate + blur + composite).
  * ``is_daytime``          -- solar elevation, so night art is picked at the
                               right hours anywhere on the globe, for a past
                               observation time or a forecast valid time.
  * ``condition_from_metar``-- METAR present weather + cloud layers -> symbol.
  * ``condition_from_nws``  -- api.weather.gov gridpoint ``weather`` +
                               ``skyCover`` -> symbol.
  * ``draw_icon_ribbon``    -- plots a run-compressed strip of those symbols
                               along a slim shared-x axis (the meteogram's
                               "Sky & Weather" panel), with night shading.

The classifiers return ``(label, filename)``; the filename already carries the
night variant (``...n@2x.png``) when it exists, so callers never deal with the
day/night suffix themselves.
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

import logging
import math
import os
from datetime import datetime, timezone

import numpy as np

try:                                            # portable install paths
    import fb_paths
    _BASE = fb_paths.BASE_DIR
except Exception:                               # noqa: BLE001 - dev checkout
    _BASE = _fb_sources.ROOT

ICON_DIR = os.path.join(_BASE, 'icons', 'new icons')

log = logging.getLogger('fb_wxicons')


# ====================================================================
# GLOW  (ported from the state maps so the symbols match exactly)
# ====================================================================
def apply_glow_effect(icon_array, glow_color=(255, 255, 255, 150), blur_radius=10):
    """Takes a numpy image array, adds a soft glowing background, and expands
    the canvas so the glow isn't clipped."""
    from PIL import Image, ImageFilter

    if isinstance(icon_array, np.ndarray):
        arr = icon_array
        if arr.dtype != np.uint8:
            arr = (np.clip(arr, 0, 1) * 255).astype(np.uint8)
        pil_img = Image.fromarray(arr).convert('RGBA')
    else:
        pil_img = icon_array.convert('RGBA')

    padding = int(blur_radius * 2.5)
    new_size = (pil_img.width + 2 * padding, pil_img.height + 2 * padding)

    expanded_img = Image.new('RGBA', new_size, (0, 0, 0, 0))
    expanded_img.paste(pil_img, (padding, padding), pil_img)

    alpha = expanded_img.split()[-1]
    glow_layer = Image.new('RGBA', new_size, glow_color)
    glow_layer.putalpha(alpha)
    glow_layer = glow_layer.filter(ImageFilter.MaxFilter(5))
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    final_img = Image.new('RGBA', new_size, (0, 0, 0, 0))
    final_img.paste(glow_layer, (0, 0), glow_layer)
    final_img.paste(expanded_img, (0, 0), expanded_img)

    return np.array(final_img) / 255.0


# ====================================================================
# ICON TABLE
# Every entry is (day file, night file). A missing night file falls back
# to the day art at load time, so entries can name the ideal sprite even
# where the set only ships one.
# ====================================================================
_UNKNOWN = 'na@2x.png'

ICONS = {
    # --- sky only ---
    'clear':            ('sunny@2x.png',        'clearn@2x.png'),
    'mostly_clear':     ('fair@2x.png',         'fairn@2x.png'),
    'partly_cloudy':    ('pcloudy@2x.png',      'pcloudyn@2x.png'),
    'mostly_cloudy':    ('mcloudy@2x.png',      'mcloudyn@2x.png'),
    'overcast':         ('cloudy@2x.png',       'cloudy@2x.png'),

    # --- obscuration ---
    'fog':              ('fog@2x.png',          'fogn@2x.png'),
    'haze':             ('hazy@2x.png',         'hazyn@2x.png'),
    'smoke':            ('smoke@2x.png',        'smoken@2x.png'),
    'dust':             ('dust@2x.png',         'dustn@2x.png'),

    # --- rain, by sky cover ---
    'rain_partly':      ('pcloudyr@2x.png',     'pcloudyrn@2x.png'),
    'rain_mostly':      ('mcloudyr@2x.png',     'mcloudyrn@2x.png'),
    'rain':             ('rain@2x.png',         'rainn@2x.png'),
    'showers':          ('showers@2x.png',      'showersn@2x.png'),
    'heavy_rain':       ('showers@2x.png',      'showersn@2x.png'),
    'drizzle':          ('drizzle@2x.png',      'drizzlen@2x.png'),

    # --- thunder, by sky cover ---
    'tstorm_partly':    ('pcloudyt@2x.png',     'pcloudytn@2x.png'),
    'tstorm_mostly':    ('mcloudyt@2x.png',     'mcloudytn@2x.png'),
    'tstorm':           ('tstorm@2x.png',       'tstormn@2x.png'),

    # --- snow, by sky cover ---
    'snow_partly':      ('pcloudys@2x.png',     'pcloudysn@2x.png'),
    'snow_mostly':      ('mcloudys@2x.png',     'mcloudysn@2x.png'),
    'snow':             ('snow@2x.png',         'snown@2x.png'),
    'snow_showers':     ('snowshowers@2x.png',  'snowshowersn@2x.png'),
    'flurries_partly':  ('pcloudysf@2x.png',    'pcloudysfn@2x.png'),
    'flurries_mostly':  ('mcloudysf@2x.png',    'mcloudysfn@2x.png'),
    'flurries':         ('flurries@2x.png',     'flurriesn@2x.png'),
    'blowing_snow':     ('blowingsnow@2x.png',  'blowingsnow@2x.png'),

    # --- mixed / frozen ---
    'wintry_mix':       ('wintrymix@2x.png',    'wintrymixn@2x.png'),
    'rain_and_snow':    ('rainandsnow@2x.png',  'rainandsnown@2x.png'),
    'rain_to_snow':     ('raintosnow@2x.png',   'raintosnown@2x.png'),
    'snow_to_rain':     ('snowtorain@2x.png',   'snowtorainn@2x.png'),
    'sleet':            ('sleet@2x.png',        'sleetn@2x.png'),
    'sleet_snow':       ('sleetsnow@2x.png',    'sleetsnown@2x.png'),
    'freezing_rain':    ('freezingrain@2x.png', 'freezingrain@2x.png'),
    'freezing_drizzle': ('fdrizzle@2x.png',     'fdrizzlen@2x.png'),

    # --- severe ---
    'hail':             ('sleet@2x.png',        'sleetn@2x.png'),
    'tornado':          ('tstorm@2x.png',       'tstormn@2x.png'),

    'unknown':          (_UNKNOWN,              _UNKNOWN),
}

# Plot priority when the ribbon is too narrow to show every run: the weather
# that matters wins the slot over a stretch of quiet sky.
SEVERITY = {
    'tornado': 100, 'hail': 95,
    'tstorm': 90, 'tstorm_mostly': 89, 'tstorm_partly': 88,
    'freezing_rain': 85, 'freezing_drizzle': 83, 'sleet': 82, 'sleet_snow': 81,
    'wintry_mix': 80, 'rain_to_snow': 78, 'snow_to_rain': 78, 'rain_and_snow': 77,
    'blowing_snow': 76,
    'snow': 70, 'snow_showers': 69, 'snow_mostly': 68, 'snow_partly': 67,
    'flurries': 60, 'flurries_mostly': 59, 'flurries_partly': 58,
    'heavy_rain': 55, 'showers': 50, 'rain': 48, 'rain_mostly': 47,
    'rain_partly': 46, 'drizzle': 40,
    'fog': 35, 'dust': 33, 'smoke': 32, 'haze': 30,
    'overcast': 20, 'mostly_cloudy': 15, 'partly_cloudy': 12,
    'mostly_clear': 8, 'clear': 5, 'unknown': 0,
}

LABELS = {
    'clear': 'Clear', 'mostly_clear': 'Mostly Clear', 'partly_cloudy': 'Partly Cloudy',
    'mostly_cloudy': 'Mostly Cloudy', 'overcast': 'Overcast',
    'fog': 'Fog', 'haze': 'Haze', 'smoke': 'Smoke', 'dust': 'Blowing Dust',
    'rain_partly': 'Rain', 'rain_mostly': 'Rain', 'rain': 'Rain',
    'showers': 'Showers', 'heavy_rain': 'Heavy Rain', 'drizzle': 'Drizzle',
    'tstorm_partly': 'T-Storms', 'tstorm_mostly': 'T-Storms', 'tstorm': 'T-Storms',
    'snow_partly': 'Snow', 'snow_mostly': 'Snow', 'snow': 'Snow',
    'snow_showers': 'Snow Showers', 'blowing_snow': 'Blowing Snow',
    'flurries_partly': 'Flurries', 'flurries_mostly': 'Flurries', 'flurries': 'Flurries',
    'wintry_mix': 'Wintry Mix', 'rain_and_snow': 'Rain/Snow',
    'rain_to_snow': 'Rain to Snow', 'snow_to_rain': 'Snow to Rain',
    'sleet': 'Sleet', 'sleet_snow': 'Sleet/Snow',
    'freezing_rain': 'Freezing Rain', 'freezing_drizzle': 'Freezing Drizzle',
    'hail': 'Hail', 'tornado': 'Tornado', 'unknown': 'Unknown',
}


SKY_KEYS = {'clear', 'mostly_clear', 'partly_cloudy', 'mostly_cloudy', 'overcast',
            'fog', 'haze', 'smoke', 'dust', 'unknown'}


def is_precip_icon(path):
    """True when the icon actually depicts falling weather -- used to keep a
    sun symbol off a precipitation bar when the hour's weather block is empty
    but the accumulation isn't."""
    return _key_of(path) not in SKY_KEYS


def icon_file(key, is_day=True):
    """Resolve a condition key to an on-disk icon path (night art when it
    exists and it's night). Returns None when nothing is available."""
    day, night = ICONS.get(key, ICONS['unknown'])
    for name in ([night, day] if not is_day else [day, night]):
        path = os.path.join(ICON_DIR, name)
        if os.path.exists(path):
            return path
    fallback = os.path.join(ICON_DIR, _UNKNOWN)
    return fallback if os.path.exists(fallback) else None


_IMG_CACHE = {}


def load_icon(path, glow=True, glow_color=(255, 255, 255, 140), blur_radius=8):
    """Load an icon PNG as an RGBA float array, glow applied, memoized."""
    if not path:
        return None
    ck = (path, bool(glow), glow_color, blur_radius)
    if ck in _IMG_CACHE:
        return _IMG_CACHE[ck]
    try:
        from PIL import Image
        # PIL (not plt.imread) so the grayscale+alpha sprites in the set come
        # back as proper RGBA instead of a 2-channel array.
        img = Image.open(path).convert('RGBA')
        arr = (apply_glow_effect(img, glow_color=glow_color, blur_radius=blur_radius)
               if glow else np.array(img) / 255.0)
    except Exception as exc:                             # noqa: BLE001
        log.warning('Could not load weather icon %s: %s', path, exc)
        arr = None
    _IMG_CACHE[ck] = arr
    return arr


def condition(key, is_day=True):
    """``key`` -> ``(label, icon path)``."""
    return LABELS.get(key, key.replace('_', ' ').title()), icon_file(key, is_day)


# ====================================================================
# DAY / NIGHT  (solar elevation -- works for any lat/lon and any valid time,
# past or future, without a timezone database)
# ====================================================================
def solar_elevation(lat, lon, when=None):
    """Solar elevation angle in degrees (NOAA low-precision equations)."""
    when = when or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    else:
        when = when.astimezone(timezone.utc)

    doy = when.timetuple().tm_yday
    hours = when.hour + when.minute / 60.0 + when.second / 3600.0

    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (hours - 12.0) / 24.0)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(gamma)
                       - 0.032077 * math.sin(gamma)
                       - 0.014615 * math.cos(2 * gamma)
                       - 0.040849 * math.sin(2 * gamma))
    decl = (0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
            - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
            - 0.002697 * math.cos(3 * gamma) + 0.001480 * math.sin(3 * gamma))

    # UTC in, so the timezone term of the standard formula drops out.
    tst = (hours * 60.0) + eqtime + 4.0 * lon
    ha = math.radians((tst / 4.0) - 180.0)
    lat_r = math.radians(lat)
    cos_z = (math.sin(lat_r) * math.sin(decl)
             + math.cos(lat_r) * math.cos(decl) * math.cos(ha))
    return 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, cos_z))))


def is_daytime(lat, lon, when=None):
    """True between sunrise and sunset (standard -0.833 deg refracted horizon)."""
    try:
        return solar_elevation(lat, lon, when) > -0.833
    except Exception:                                    # noqa: BLE001
        return True


# ====================================================================
# CLASSIFIERS
# ====================================================================
def _sky_from_metar(cloud_layers):
    """METAR layer list [(cover, ft), ...] -> sky key."""
    covers = {c for c, _ in (cloud_layers or []) if c}
    if 'OVC' in covers:
        return 'overcast'
    if 'BKN' in covers:
        return 'mostly_cloudy'
    if 'SCT' in covers:
        return 'partly_cloudy'
    if 'FEW' in covers:
        return 'mostly_clear'
    return 'clear'


def _sky_from_percent(pct):
    """Sky-cover percent -> sky key (NWS forecast breakpoints)."""
    if pct is None or (isinstance(pct, float) and math.isnan(pct)):
        return None
    if pct <= 25:
        return 'clear'
    if pct <= 50:
        return 'mostly_clear'
    if pct <= 69:
        return 'partly_cloudy'
    if pct <= 87:
        return 'mostly_cloudy'
    return 'overcast'


def _tier(base, sky):
    """Pick the sky-flavored variant of a precip symbol: the broken/overcast
    art for a solid deck, the partly/mostly-cloudy art otherwise."""
    if sky in ('clear', 'mostly_clear', 'partly_cloudy'):
        return f'{base}_partly'
    if sky == 'mostly_cloudy':
        return f'{base}_mostly'
    return base


def condition_from_metar(weather_codes, cloud_layers, is_day=True):
    """METAR present-weather codes + cloud layers -> ``(label, icon path)``.

    Priority follows the state maps: tornado > hail > freezing > snow >
    thunder > rain > obscuration > sky.
    """
    raw = ' '.join(weather_codes or [])
    sky = _sky_from_metar(cloud_layers)
    key = None

    if 'FC' in raw:
        key = 'tornado'
    elif 'GR' in raw or 'GS' in raw:
        key = 'hail'
    elif 'FZRA' in raw or 'ZR' in raw:
        key = 'freezing_rain'
    elif 'FZDZ' in raw:
        key = 'freezing_drizzle'
    elif 'PL' in raw:
        key = 'sleet_snow' if 'SN' in raw else 'sleet'
    elif 'SN' in raw and 'RA' in raw:
        key = 'wintry_mix'
    elif 'SN' in raw or 'SG' in raw:
        if 'BLSN' in raw or 'DRSN' in raw:
            key = 'blowing_snow'
        elif 'SHSN' in raw:
            key = 'snow_showers'
        elif '-SN' in raw:
            key = _tier('flurries', sky)
        else:
            key = _tier('snow', sky)
    elif 'IC' in raw:
        key = 'sleet'
    elif 'TS' in raw:
        key = _tier('tstorm', sky)
    elif 'RA' in raw:
        if '+RA' in raw:
            key = 'heavy_rain'
        elif 'SHRA' in raw:
            key = 'showers'
        else:
            key = _tier('rain', sky)
    elif 'DZ' in raw:
        key = 'drizzle'
    elif 'UP' in raw:
        key = 'unknown'
    elif 'FU' in raw:
        key = 'smoke'
    elif any(c in raw for c in ('DU', 'SA', 'PO', 'SS', 'DS', 'VA')):
        key = 'dust'
    elif 'FG' in raw:
        key = 'fog'
    elif 'BR' in raw:
        key = 'fog'
    elif 'HZ' in raw:
        key = 'haze'

    return condition(key or sky, is_day)


# api.weather.gov gridpoint weather types -> our keys.
_NWS_WEATHER = {
    'rain': 'rain', 'rain_showers': 'showers', 'drizzle': 'drizzle',
    'thunderstorms': 'tstorm',
    'snow': 'snow', 'snow_showers': 'snow_showers', 'blowing_snow': 'blowing_snow',
    'sleet': 'sleet', 'ice_crystals': 'sleet', 'hail': 'hail',
    'freezing_rain': 'freezing_rain', 'freezing_drizzle': 'freezing_drizzle',
    'freezing_spray': 'freezing_rain',
    'fog': 'fog', 'ice_fog': 'fog', 'freezing_fog': 'fog',
    'haze': 'haze', 'smoke': 'smoke', 'volcanic_ash': 'smoke',
    'blowing_dust': 'dust', 'blowing_sand': 'dust', 'dust': 'dust',
    'water_spouts': 'tornado', 'funnel_cloud': 'tornado',
}

# Rank inside one forecast hour when the grid lists several weather entries.
_NWS_RANK = ['tornado', 'hail', 'tstorm', 'freezing_rain', 'freezing_drizzle',
             'sleet', 'blowing_snow', 'snow', 'snow_showers', 'showers', 'rain',
             'drizzle', 'fog', 'dust', 'smoke', 'haze']


# Forecast coverage wording, kept short enough to sit under an icon.
_NWS_COVERAGE = {
    'slight_chance': 'Slight Chc', 'chance': 'Chance', 'likely': 'Likely',
    'isolated': 'Iso', 'scattered': 'Sct', 'numerous': 'Num',
    'areas': 'Areas', 'patchy': 'Patchy',
    'definite': '', 'widespread': '', 'occasional': '', 'frequent': '',
    'intermittent': '', 'periods': '',
}


def condition_from_nws(weather_values, sky_cover=None, is_day=True):
    """api.weather.gov gridpoint ``weather`` value (a list of
    ``{coverage, weather, intensity}`` dicts, possibly empty) plus ``skyCover``
    percent -> ``(label, icon path)``."""
    sky = _sky_from_percent(sky_cover) or 'partly_cloudy'

    picks, intensities, coverages = [], {}, {}
    for entry in (weather_values or []):
        if not isinstance(entry, dict):
            continue
        key = _NWS_WEATHER.get((entry.get('weather') or '').lower())
        if key:
            picks.append(key)
            intensities[key] = (entry.get('intensity') or '').lower()
            coverages[key] = (entry.get('coverage') or '').lower()

    if not picks:
        return condition(sky, is_day)

    picks.sort(key=lambda k: _NWS_RANK.index(k) if k in _NWS_RANK else 99)
    key = picks[0]
    coverage = _NWS_COVERAGE.get(coverages.get(key, ''), '')

    # Rain + snow in the same hour is a mix, not whichever ranked first.
    frozen = {'snow', 'snow_showers', 'sleet'}
    liquid = {'rain', 'showers', 'drizzle'}
    if set(picks) & frozen and set(picks) & liquid:
        key = 'rain_and_snow'
    elif key in ('rain', 'snow', 'tstorm'):
        if key == 'rain' and intensities.get('rain') == 'heavy':
            key = 'heavy_rain'
        elif key == 'snow' and intensities.get('snow') in ('very_light', 'light'):
            key = _tier('flurries', sky)
        else:
            key = _tier(key, sky)

    label, path = condition(key, is_day)
    return (f'{coverage} {label}'.strip() if coverage else label), path


# ====================================================================
# RIBBON PANEL
# ====================================================================
def _key_of(path):
    """Icon path -> condition key (for severity ranking)."""
    name = os.path.basename(path or '')
    for key, (day, night) in ICONS.items():
        if name in (day, night):
            return key
    return 'unknown'


def draw_icon_ribbon(ax, times, conditions, night_flags=None, *,
                     labels=True, accent='#00BFFF', label_fontsize=8,
                     text_outline=None, glow=True, icon_frac=0.62,
                     night_color='#12161F', day_color='#243044'):
    """Draw a strip of weather symbols along ``ax`` (a slim panel sharing the
    meteogram's x axis).

    ``times``       - datetimes, one per step.
    ``conditions``  - ``(label, icon path)`` per step, as the classifiers return.
    ``night_flags`` - optional per-step booleans; night stretches get shaded.

    Runs of the same symbol collapse to one icon at the run's midpoint, and if
    the panel is too narrow for every run the higher-severity weather keeps its
    slot. Returns the number of icons actually drawn.
    """
    import matplotlib.dates as mdates
    from matplotlib.offsetbox import OffsetImage, AnnotationBbox

    times = list(times)
    conditions = list(conditions)
    if not times or not conditions:
        return 0

    ax.set_ylim(0, 1)
    ax.set_yticks([])

    xs = [mdates.date2num(t) for t in times]

    # --- night shading -------------------------------------------------
    if night_flags is not None:
        flags = list(night_flags)
        start = None
        for i, night in enumerate(flags):
            if night and start is None:
                start = i
            elif not night and start is not None:
                ax.axvspan(xs[start], xs[i], color=night_color, alpha=0.95, zorder=0)
                start = None
        if start is not None:
            ax.axvspan(xs[start], xs[-1], color=night_color, alpha=0.95, zorder=0)
        # daylight gets the lighter slate so the two read as a diurnal strip
        start = None
        for i, night in enumerate(flags):
            if not night and start is None:
                start = i
            elif night and start is not None:
                ax.axvspan(xs[start], xs[i], color=day_color, alpha=0.95, zorder=0)
                start = None
        if start is not None:
            ax.axvspan(xs[start], xs[-1], color=day_color, alpha=0.95, zorder=0)

    # --- collapse to runs ----------------------------------------------
    runs = []                                   # (start, end, label, path)
    for i, cond in enumerate(conditions):
        label, path = (cond or (None, None))
        if not path:
            continue
        if runs and runs[-1][3] == path and i == runs[-1][1] + 1:
            runs[-1][1] = i
        else:
            runs.append([i, i, label, path])
    if not runs:
        return 0

    # --- how many fit ---------------------------------------------------
    fig = ax.figure
    bbox = ax.get_position()
    ax_w_px = max(1.0, bbox.width * fig.get_figwidth() * fig.dpi)
    ax_h_px = max(1.0, bbox.height * fig.get_figheight() * fig.dpi)

    probe = load_icon(runs[0][3], glow=glow)
    if probe is None:
        return 0
    src_h, src_w = probe.shape[0], probe.shape[1]
    zoom = (ax_h_px * icon_frac) / src_h
    icon_w_px = src_w * zoom

    x0, x1 = min(xs), max(xs)
    span = (x1 - x0) or 1.0

    def to_px(xval):
        return (xval - x0) / span * ax_w_px

    # Each entry claims the wider of its symbol and its caption, so captions
    # can't run into each other when two short runs sit side by side.
    char_px = label_fontsize * 0.68 * fig.dpi / 72.0
    half_w = []
    for _, _, label, _ in runs:
        w = icon_w_px
        if labels and label:
            w = max(w, len(label) * char_px)
        half_w.append(w * 0.62)

    # Severity first, then the longest-lived condition, so a two-hour squall
    # line outranks a wall of "Partly Cloudy".
    order = sorted(range(len(runs)),
                   key=lambda i: (-SEVERITY.get(_key_of(runs[i][3]), 0),
                                  -(runs[i][1] - runs[i][0])))

    placed = []                                 # (x_px, run index)
    for i in order:
        s, e, _, _ = runs[i]
        xc = (xs[s] + xs[e]) / 2.0
        px = to_px(xc)
        if all(abs(px - p) >= half_w[i] + half_w[j] for p, j in placed):
            placed.append((px, i))
    placed.sort()

    drawn = 0
    for _, i in placed:
        s, e, label, path = runs[i]
        arr = load_icon(path, glow=glow)
        if arr is None:
            continue
        xc = (xs[s] + xs[e]) / 2.0
        y_icon = 0.60 if labels else 0.50
        ab = AnnotationBbox(OffsetImage(arr, zoom=zoom), (xc, y_icon),
                            xycoords=('data', 'axes fraction'),
                            frameon=False, box_alignment=(0.5, 0.5), zorder=4)
        ax.add_artist(ab)
        if labels and label:
            ax.text(xc, 0.10, label, transform=ax.get_xaxis_transform(),
                    ha='center', va='bottom', fontsize=label_fontsize,
                    color='white', weight='bold',
                    path_effects=text_outline, zorder=5, clip_on=True)
        drawn += 1

    for spine in ax.spines.values():
        spine.set_color(accent)
        spine.set_linewidth(2.0)

    return drawn
