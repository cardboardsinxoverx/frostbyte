import matplotlib
# Force Agg backend
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from matplotlib.path import Path
from matplotlib.collections import LineCollection
import matplotlib.patches as patches
from matplotlib.ticker import MaxNLocator
import numpy as np
import requests
import io
import os
import textwrap
import math
import re
import random
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import qrcode
from astral import LocationInfo
from astral.sun import sun
from scipy.interpolate import make_interp_spline

# ==========================================
# CONFIGURATION & CONSTANTS
# ==========================================

FIG_BG_COLOR = '#121212'
PANEL_BG_COLOR = '#1e1e1e' 
TODAY_BG_COLOR = '#222222'
ACCENT_CYAN = '#00E5FF'
ACCENT_GREEN = '#7FFF00'
ACCENT_RED = '#FF4500'
ACCENT_BLUE = '#00BFFF'

# --- FrostByte portable paths (auto-added) ---
import sys as _sys
_fb_root = os.environ.get('FROSTBYTE_HOME') or os.path.dirname(os.path.abspath(__file__))
while not os.path.isfile(os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != os.path.dirname(_fb_root):
    _fb_root = os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import fb_paths
# --- end FrostByte paths ---

# House banner primitives (the gel bar + the measured text width). The poster
# does not wear draw_banner — it builds its OWN header out of the same parts.
# Guarded, and every helper below degrades to a local twin that draws the same
# thing rather than a different header.
try:
    import fb_banner
except Exception:                                        # noqa: BLE001
    fb_banner = None

# FrostByte anti-tamper background. Guarded so a missing module never takes
# a poster render down. (No in-panel ghost emblem here — the header carries
# the opaque FrostByte icon instead.)
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

# astro.py's photoreal moon renderer (ephem-driven, textured disc + bloom) —
# replaces the flat wedge icon. Guarded: missing astro/ephem falls back to
# the legacy create_moon_icon wedges.
try:
    import astro as _astro
    import ephem as _ephem
except Exception:
    _astro = _ephem = None

ICON_DIR = os.path.join(fb_paths.ICONS_DIR, "new icons")
LOGO_PATH = os.path.join(ICON_DIR, "frostbyte_metoc_icon.png")

# City 7-day poster presets. The whole renderer reads the module globals set by
# _apply_city(), so 7dayjax.py can run this engine with a different preset.
# The city catalog lives in fb_cities so that adding a city is ONE dict entry
# instead of edits here, a new launcher file, and two more in the GUI. The
# literal below is a fallback only — it keeps this engine runnable if it is ever
# copied somewhere without the rest of the project, and is deliberately not the
# place to add cities (fb_cities.validate() cannot check what it cannot see).
try:
    import fb_cities as _fb_cities
    CITIES = {k: _fb_cities.preset(k) for k in _fb_cities.CITIES}
except Exception:                                     # noqa: BLE001
    CITIES = {
        "rome": {"title": "ROME, GA", "station": "KRMG",
                 "lat": "34.2570", "lon": "-85.1647",
                 "loc": "Rome", "region": "Georgia", "tz": "US/Eastern"},
        "jax":  {"title": "JACKSONVILLE, FL", "station": "KJAX",
                 "lat": "30.4941", "lon": "-81.6879",
                 "loc": "Jacksonville", "region": "Florida", "tz": "US/Eastern"},
        "biloxi": {"title": "BILOXI, MS", "station": "KBIX",
                   "lat": "30.3960", "lon": "-88.8853",
                   "loc": "Biloxi", "region": "Mississippi", "tz": "US/Central"},
        "atlanta": {"title": "ATLANTA, GA", "station": "KATL",
                    "lat": "33.7490", "lon": "-84.3880",
                    "loc": "Atlanta", "region": "Georgia", "tz": "US/Eastern"},
        "savannah": {"title": "SAVANNAH, GA", "station": "KSAV",
                     "lat": "32.0809", "lon": "-81.0912",
                     "loc": "Savannah", "region": "Georgia", "tz": "US/Eastern"},
    }


def _apply_city(key):
    global CITY_KEY, CITY_TITLE, STATION_ID, LAT, LON, LOC_NAME, REGION_NAME, TZ_NAME
    cfg = CITIES[key]
    CITY_KEY = key
    CITY_TITLE = cfg["title"]
    STATION_ID = cfg["station"]
    LAT = cfg["lat"]
    LON = cfg["lon"]
    LOC_NAME = cfg["loc"]
    REGION_NAME = cfg["region"]
    TZ_NAME = cfg["tz"]


_apply_city("rome")

# --discussion flags, read in __main__. Defined at module level so importing
# this engine (city_discussion reuses its fetchers) can never NameError inside
# draw_full_graphic.
want_discussion = False
discussion_card = "both"
discussion_engine = None      # None/"auto" = let fb_llm resolve; else local|claude
discussion_model = None       # explicit Claude model id, when one is picked

WIND_DIRS = {
    "N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5,
    "E": 90, "ESE": 112.5, "SE": 135, "SSE": 157.5,
    "S": 180, "SSW": 202.5, "SW": 225, "WSW": 247.5,
    "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5
}

# ==========================================
# PART 1: GRAPHICS ENGINES
# ==========================================

def get_font(size):
    options = ["DejaVuSans-Bold.ttf", "arialbd.ttf", "FreeSansBold.ttf", "LiberationSans-Bold.ttf"]
    for font_name in options:
        try:
            return ImageFont.truetype(font_name, size)
        except OSError:
            continue
    return ImageFont.load_default()

# ======================= HEADER: MARQUEE & RAIL ============================
# The poster's own header, built from the house banner's parts rather than
# wearing the banner itself: two full-bleed gel tiers in the banner's 62/38
# split, bookended by two black cyan-rimmed bezels (emblem left, QR right),
# with the live obs recessed into the cyan tier as a lit window and the rest
# of the obs running along the black rail as a justified ticker.
#
# The old create_ice_gloss_header field is GONE — its pale cyan highlight band
# now arrives as the marquee's own gel, i.e. as a lit surface instead of a
# backdrop. Same optical event, load-bearing this time.
GEL_CYAN, RIM_CYAN = '#00AEEF', ACCENT_BLUE      # surfaces / hardware
TILE_ICE, LABEL_GREY, VALUE_ICE = '#DCEEF9', '#9AA0A6', '#E8F6FF'

# The live window's floor. It is the only surface in the header that is not
# raised, so it is the only gradient that runs the other way: darkest at the
# TOP (the slab overhangs the cut), light pooling on the floor.
WELL_STOPS = ((0.031, 0.067, 0.110),   # #08111C
              (0.051, 0.102, 0.180),   # #0D1A2E
              (0.039, 0.094, 0.188),   # #0A1830  gel horizon
              (0.200, 0.361, 0.522))   # #335C85

# fb_banner's presets, verbatim, for the no-fb_banner path. GEL_CYAN is the
# state maps' #00AEEF on purpose: _banner_gloss special-cases THAT hex to the
# hand-tuned hard-gel stops whose top is a pale icy white-cyan. The house
# #00BFFF falls to the generic HSV ramp, which stays saturated to the top edge
# and loses exactly the highlight this poster is built around.
_GEL_STOPS = {
    GEL_CYAN: ((.82, .97, 1.0), (0., .68, .94), (0., .39, .62), (.13, .63, .88)),
    'black':  ((.40, .40, .40), (.10, .10, .10), (0., 0., 0.), (.15, .15, .15)),
}

# The PANELS loop builds this locally; the header's moon fallback needs it too,
# and needs it at module scope so it can never NameError.
PHASE_MAP = {
    "New Moon": "new", "Waxing Crescent": "waxing_crescent",
    "First Quarter": "first_quarter", "Waxing Gibbous": "waxing_gibbous",
    "Full Moon": "full", "Waning Gibbous": "waning_gibbous",
    "Last Quarter": "third_quarter", "Waning Crescent": "waning_crescent",
}


def _gloss(stops, n=256):
    """The banner's four-stop 'hard gel' ramp as an (n,1,3) image."""
    ct, cu, cl, cb = stops
    half = n // 2
    return np.stack([np.concatenate([np.linspace(ct[i], cu[i], half),
                                     np.linspace(cl[i], cb[i], half)])
                     for i in range(3)], axis=-1).reshape(2 * half, 1, 3)


def _gel(fig, x, y, w, h, color, shine_alpha=0.60, shine_y=0.97, zorder=30):
    """One glossy banner bar — fb_banner._bar when it is around, an identical
    local build when it is not."""
    if fb_banner is not None:
        try:
            return fb_banner._bar(fig, x, y, w, h, color,
                                  shine_alpha=shine_alpha, shine_y=shine_y,
                                  zorder=zorder)
        except Exception:                                # noqa: BLE001
            pass
    ax = fig.add_axes([x, y, w, h], zorder=zorder)
    ax.set_axis_off()
    ax.imshow(_gloss(_GEL_STOPS.get(color, _GEL_STOPS[GEL_CYAN])),
              aspect='auto', extent=[0, 1, 0, 1], zorder=1)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1)
    ax.plot([0, 1], [shine_y, shine_y], color='white', alpha=shine_alpha,
            lw=1.0, transform=ax.transAxes, zorder=3)
    return ax


def _tw(fig, s, fs, weight='bold'):
    """Text width as a figure fraction, MEASURED. Keep measuring even without
    fb_banner: the 0.72-em per-character estimate runs ~12% short on all-caps,
    which would undersize the date chip and let the ticker overrun its lane."""
    if fb_banner is not None:
        try:
            return fb_banner.text_frac_w(fig, s, fs, weight=weight)
        except Exception:                                # noqa: BLE001
            pass
    t = fig.text(0.0, -1.0, s, fontsize=fs, fontweight=weight)
    try:
        return (t.get_window_extent(renderer=fig.canvas.get_renderer()).width
                / (fig.get_size_inches()[0] * fig.dpi))
    except Exception:                                    # noqa: BLE001
        return (len(s) * fs * 0.72) / (fig.get_size_inches()[0] * 72.0)
    finally:
        t.remove()


def _zoom_px(fig, img, px_h):
    """OffsetImage zoom that renders `img` px_h REAL pixels tall.

    zoom is in POINTS: matplotlib multiplies it by dpi/72, so the
    `target / img.shape[0]` idiom used elsewhere in this file draws 1.81x the
    number written down at dpi 130."""
    return 0.1 if img is None else px_h / (img.shape[0] * fig.dpi / 72.0)


def _ink(img, thr=0.35):
    """(x0, x1, y0, y1) of the opaque ink in a gradient-text raster — the glyph
    plus its baked black stroke, i.e. the visual edge. The blurred drop shadow
    is offset (+10,+10) and falls under the threshold."""
    a = img[..., 3] > thr
    ys, xs = np.where(a)
    if not len(xs):
        return 0, img.shape[1], 0, img.shape[0]
    return xs.min(), xs.max() + 1, ys.min(), ys.max() + 1


def _ice(fig, img, x, y, z_nom, max_w, zorder=36, ax=None, span=1.0):
    """Place a create_gradient_text_image raster with its INK left edge on `x`
    and its INK centre on `y`, shrinking only if the ink would outrun `max_w`.

    Anchoring on ink rather than on the raster box is not a nicety: the raster
    carries 30 px of transparent pad plus an 8 px stroke (41 px on 'ROME, GA',
    30 px on 'JACKSONVILLE, FL' — it is NOT a constant), and its ink is not
    vertically centred in its own box.

    ax=None -> figure artist, required whenever the raster sits ON a gel bar.
    Otherwise a child in that axes' 0..1 data coords, `span` being the axes'
    width as a figure fraction."""
    if img is None:
        return 0.0
    k = fig.dpi / 72.0
    Wpx = fig.get_size_inches()[0] * fig.dpi * span
    x0, x1, y0, y1 = _ink(img)
    z = min(z_nom, (max_w * Wpx) / ((x1 - x0) * k))
    dx = img.shape[1] / 2.0 - x0                 # box centre -> ink left, px
    dy = img.shape[0] / 2.0 - (y0 + y1) / 2.0    # box centre -> ink centre, px
    kw = dict(frameon=False, zorder=zorder, box_alignment=(0.5, 0.5))
    if ax is None:
        kw['xycoords'] = 'figure fraction'       # or it lands in display px
        host, Hpx = fig, fig.get_size_inches()[1] * fig.dpi
    else:
        host = ax
        Hpx = ax.get_position().height * fig.get_size_inches()[1] * fig.dpi
    host.add_artist(AnnotationBbox(
        OffsetImage(img, zoom=z),
        (x + (dx * z * k) / Wpx, y - (dy * z * k) / Hpx), **kw))
    return (x1 - x0) * z * k / Wpx


def draw_marquee_header(fig, live_now, extras, head_icon, moon, moon_phase):
    """The poster's broadcast marquee. `moon` is moon_discs[0] — the
    (rgba, is_eclipse) tuple draw_full_graphic already computed; `moon_phase`
    is moon_phases[0], for the no-astro fallback. Returns the bottom edge."""
    fw, fh = fig.get_size_inches()

    # fb_banner.default_h_in(fig)/fh is 0.150123 here — the poster's header band
    # already IS the house banner's height. Snapped to 0.150 so Y0 lands exactly
    # on the alert band's top edge (0.829 + 0.021) and the base rule is flush
    # instead of 0.14 px inside it.
    Y0, H = 0.8500, 0.1500
    h_in = H * fh                                        # 1.350 in
    RAIL_H = H * 0.38                                    # the house 62/38
    MARQ_Y, MARQ_H = Y0 + RAIL_H, H - RAIL_H
    GAP = (0.12 * h_in) / fw                             # the banner's own pad
    BEZ, BLEED = h_in / fw, 0.006                        # square in INCHES
    LX, RX = BEZ + GAP, 1.0 - BEZ - GAP                  # the two vertical rules
    ROUND = f"round,pad=0,rounding_size={(0.12 * h_in) / fw:.6f}"

    # --- the two gel tiers, full bleed ------------------------------------
    axm = _gel(fig, 0.0, MARQ_Y, 1.0, MARQ_H, GEL_CYAN, 0.60, 0.965, 30)
    axm.plot([0, 1], [0.985, 0.985], color='white', alpha=0.85, lw=1.6,
             transform=axm.transAxes, zorder=4)          # second shine
    _gel(fig, 0.0, Y0, 1.0, RAIL_H, 'black', 0.30, 0.94, 30)
    fig.add_artist(plt.Line2D([0, 1], [MARQ_Y, MARQ_Y], color='#05243a',
                              lw=1.2, transform=fig.transFigure, zorder=31))

    # --- LIVE WINDOW: a navy gel bay cut into the cyan tier ----------------
    BX0 = 0.6050
    BW, BY, BH = RX - BX0, MARQ_Y + 0.0045, MARQ_H - 0.0090
    axb = fig.add_axes([BX0, BY, BW, BH], zorder=32)
    axb.set_axis_off()
    axb.imshow(_gloss(WELL_STOPS), aspect='auto', extent=[0, 1, 0, 1], zorder=0)
    axb.imshow(create_glass_panel(), aspect='auto', extent=[0, 1, 0, 1], zorder=0.5)
    axb.set_xlim(0, 1); axb.set_ylim(0, 1)   # imshow inverts y; particles use data coords
    if live_now.get('condition'):
        add_particles(axb, live_now['condition'], count=22)
    if live_now.get('temp') is not None and live_now['temp'] <= 32:
        axb.imshow(create_frosted_overlay(), aspect='auto',
                   extent=[0, 1, 0, 1], zorder=2.5)
    shade = np.zeros((64, 1, 4))                          # the cut's inner shadow
    shade[:, 0, 3] = np.linspace(0.55, 0.0, 64)
    axb.imshow(shade, aspect='auto', extent=[0, 1, 0.86, 1.0], zorder=3)
    axb.plot([0.006, 0.994], [0.018, 0.018], color='#8FE9FF', alpha=0.45,
             lw=1.2, zorder=4)                            # light off the floor
    axb.set_xlim(0, 1); axb.set_ylim(0, 1)

    t = live_now.get('temp')                              # 0 degF IS a reading
    _ice(fig, create_gradient_text_image(
             f"{t}°F" if t is not None else "--°F", 26, 'ice'),
         0.035, 0.635, 0.353, 0.44, zorder=6, ax=axb, span=BW)

    # A blank textDescription is a real thing some stations send (JAX does it),
    # and get_icon_by_text answers it with the "?" glyph. That is the intended
    # handling, not a failure — but the caption should say so rather than
    # leaving the "?" captionless.
    cond = (live_now.get('condition') or '').strip().upper() or "NO REPORT"
    cfs = 11.0
    while cfs > 9.0 and _tw(fig, cond, cfs) > 0.44 * BW:
        cfs -= 0.5
    while len(cond) > 6 and _tw(fig, cond, cfs) > 0.44 * BW:
        cond = cond[:-2].rstrip() + '…'
    axb.text(0.035, 0.19, cond, color='white', fontsize=cfs, fontweight='bold',
             ha='left', va='center', zorder=6,
             path_effects=[pe.withStroke(linewidth=2.4, foreground='black')])

    if head_icon is not None:
        axb.add_artist(AnnotationBbox(
            OffsetImage(head_icon, zoom=_zoom_px(fig, head_icon, 82)),
            (0.610, 0.52), frameon=False, zorder=6))
    # The bay carries TWO discs on a clear night and that is on purpose: the
    # left one is the current-weather icon, this right one is tonight's phase.
    # It gets a label so the pair never reads as a duplicate.
    m_disc, m_ecl = moon if moon else (None, False)
    moon_drawn = False
    if m_disc is not None:
        # astro's core spans ~46% of its canvas, so an 80 px canvas is a ~37 px
        # visible disc. The label and caption pay for it in type size rather
        # than the glyph paying for them — below ~30 px the lunar texture mushes.
        axb.add_artist(AnnotationBbox(
            OffsetImage(m_disc, zoom=_zoom_px(fig, m_disc, 80)),
            (0.855, 0.49), frameon=False, zorder=6))
        moon_drawn = True
    else:
        m_icon = create_moon_icon(PHASE_MAP.get(moon_phase, "new"))
        if m_icon is not None:
            axb.add_artist(AnnotationBbox(
                OffsetImage(m_icon, zoom=_zoom_px(fig, m_icon, 40)),
                (0.855, 0.49), frameon=False, zorder=6))
            moon_drawn = True
    if moon_drawn:
        # Label ABOVE, caption BELOW — the ticker's label-over-value idiom, with
        # the glyph as the value. 6.5/7 pt: a 98 px bay will not take four rows,
        # so waxing/waning and illumination share the caption line.
        illum, waning = moon_illum_state(datetime.now())
        axb.text(0.855, 0.885, "MOON PHASE", color=LABEL_GREY, fontsize=6,
                 fontweight='bold', ha='center', va='center', zorder=7,
                 path_effects=[pe.withStroke(linewidth=1.6, foreground='black')])
        axb.text(0.855, 0.100,
                 f"{'WANING' if waning else 'WAXING'} · {illum:.0f}% LIT",
                 color='#FF6A4D' if m_ecl else VALUE_ICE, fontsize=6.5,
                 fontweight='bold', ha='center', va='center', zorder=7,
                 path_effects=[pe.withStroke(linewidth=1.6, foreground='black')])
        if m_ecl:
            axb.text(0.855, 0.30, "ECLIPSE", fontsize=6, color='#FF6A4D',
                     fontweight='bold', ha='center', va='center', zorder=7,
                     path_effects=[pe.withStroke(linewidth=1.5, foreground='black')])

    # The rim has to beat ax_bay (z32); a child of ax_marquee never could.
    fig.add_artist(mpatches.FancyBboxPatch(
        (BX0, BY), BW, BH, boxstyle=ROUND, facecolor='none',
        edgecolor=RIM_CYAN, linewidth=2.4, transform=fig.transFigure,
        zorder=34, mutation_aspect=1.0, clip_on=False))

    # --- marquee type: the city (ice gradient, figure-level) ---------------
    _ice(fig, create_gradient_text_image(CITY_TITLE, 40, 'ice'),
         LX, MARQ_Y + MARQ_H * 0.5, 0.357, (BX0 - GAP) - LX, zorder=36)

    # --- the rail: sub-title, date chip, ticker ----------------------------
    rcy = Y0 + RAIL_H / 2
    fig.text(LX, rcy, "7-DAY FORECAST", color='white', fontsize=15,
             fontweight='bold', ha='left', va='center', zorder=36,
             path_effects=[pe.withStroke(linewidth=2.8, foreground='black')])
    sub_w = _tw(fig, "7-DAY FORECAST", 15)

    chip = datetime.now().strftime('%a %d %b %Y').upper()
    cbw = _tw(fig, chip, 12) + (0.16 * h_in) / fw
    cbh = RAIL_H * 0.66
    cbx = RX - cbw                                        # pinned to the rule
    _gel(fig, cbx, rcy - cbh / 2, cbw, cbh, GEL_CYAN, 0.55, 0.95, 34)
    fig.text(cbx + cbw / 2, rcy, chip, color='white', fontsize=12,
             fontweight='bold', ha='center', va='center', zorder=36,
             path_effects=[pe.withStroke(linewidth=2.4, foreground='black')])

    # The five stats the glass panel used to carry at 7 pt, plus the three it
    # had no room for, as label-over-value cells justified across the rail.
    cells = []
    if live_now.get('wind_spd') is not None:
        d = round(live_now.get('wind_dir') or 0)
        wd = list(WIND_DIRS)[int((d + 11.25) % 360 // 22.5)]
        cells.append(("WIND", f"{wd} {live_now['wind_spd']} KT", VALUE_ICE))
    if live_now.get('wind_chill') is not None:
        cells.append(("WIND CHILL", f"{live_now['wind_chill']}°F", '#8FD8FF'))
    if live_now.get('barometer') is not None:
        cells.append(("BAROMETER", f"{live_now['barometer']} IN", VALUE_ICE))
    if live_now.get('humidity') is not None:
        cells.append(("HUMIDITY", f"{int(round(live_now['humidity']))}%", VALUE_ICE))
    if extras.get('aqi') is not None:
        a = extras['aqi']
        cells.append(("AIR QUALITY", f"{a}",
                      '#FF7E00' if a > 100 else ('#FFFF00' if a > 50 else VALUE_ICE)))
    if extras.get('pollen'):
        p = extras['pollen'].split(':')[-1].strip().upper()
        cells.append(("POLLEN", p,
                      '#FF7E00' if ('HIGH' in p or 'EXTREME' in p) else VALUE_ICE))
    if live_now.get('elevation') is not None:
        cells.append(("ELEVATION", f"{live_now['elevation']} FT", VALUE_ICE))
    cells.append(("SUN", get_sun_times(LAT, LON, datetime.now())
                  .replace(' AM', 'A').replace(' PM', 'P'), VALUE_ICE))
    cells.append(("UPDATED", datetime.now().strftime('%I:%M %p').lstrip('0'),
                  VALUE_ICE))

    x0, x1 = LX + sub_w + 0.020, cbx - GAP
    widths = [max(_tw(fig, l, 7.5), _tw(fig, v, 11)) for l, v, _ in cells]
    while len(cells) > 1 and sum(widths) + 0.012 * (len(cells) - 1) > x1 - x0:
        cells.pop(); widths.pop()                         # drop from the tail
    gapt = min(0.030, max(0.012,
               ((x1 - x0) - sum(widths)) / max(len(cells) - 1, 1)))
    x = x0
    for i, ((lbl, val, col), cw) in enumerate(zip(cells, widths)):
        if i:
            fig.add_artist(plt.Line2D([x - gapt / 2] * 2,
                                      [Y0 + 0.0125, Y0 + 0.0445],
                                      color=RIM_CYAN, alpha=0.30, lw=0.8,
                                      transform=fig.transFigure, zorder=35))
        fig.text(x, Y0 + RAIL_H * 0.705, lbl, color=LABEL_GREY, fontsize=7.5,
                 fontweight='bold', ha='left', va='center', zorder=36)
        fig.text(x, Y0 + RAIL_H * 0.335, val, color=col, fontsize=11,
                 fontweight='bold', ha='left', va='center', zorder=36,
                 path_effects=[pe.withStroke(linewidth=1.6, foreground='black')])
        x += cw + gapt

    # --- the bookends, drawn late so their rims cap the bars' ends ---------
    for bx in (-BLEED, 1.0 - BEZ):
        fig.add_artist(mpatches.FancyBboxPatch(
            (bx, Y0), BEZ + BLEED, H + BLEED, boxstyle=ROUND,
            facecolor='black', edgecolor=RIM_CYAN, linewidth=3.2,
            transform=fig.transFigure, zorder=38, mutation_aspect=1.0,
            clip_on=False))

    px, py = (0.092 * h_in) / fw, (0.092 * h_in) / fh     # fb_banner's inset
    logo = process_logo(LOGO_PATH) if os.path.exists(LOGO_PATH) else None
    if logo is None and fb_banner is not None:
        try:
            logo = fb_banner.load_emblem()
        except Exception:                                 # noqa: BLE001
            logo = None
    if logo is not None:
        axl = fig.add_axes([px, Y0 + py, BEZ - 2 * px, H - 2 * py], zorder=39)
        axl.axis('off')
        axl.imshow(logo, interpolation='antialiased')
    else:
        fig.text(BEZ / 2, Y0 + H / 2, "FROST\nBYTE", color='white', fontsize=15,
                 fontweight='bold', ha='center', va='center', zorder=39)

    # Dark modules on a pale ice tile: the old white-on-transparent code was
    # INVERTED polarity, which strict scanners refuse. The axes is sized from
    # the code's OWN native pixel count so it lands 1:1 under nearest-neighbour
    # instead of being downscaled into module-row dropout.
    qr = qrcode.QRCode(box_size=4, border=1)
    qr.add_data(f"https://forecast.weather.gov/MapClick.php?lat={LAT}&lon={LON}")
    qr.make(fit=True)
    qarr = np.array(qr.make_image(fill_color="#0A1A24",
                                  back_color=TILE_ICE).convert("RGB")) / 255.0
    qw = min(qarr.shape[0] / (fw * fig.dpi), BEZ - 2 * (6.0 / (fw * fig.dpi)))
    qh = qw * fw / fh                                     # square in inches
    axq = fig.add_axes([1.0 - BEZ + (BEZ - qw) / 2, Y0 + (H - qh) / 2, qw, qh],
                       zorder=39)
    axq.set_axis_off()
    axq.imshow(qarr, interpolation='nearest')

    # --- the header ends HERE, alert band or no alert band -----------------
    fig.add_artist(plt.Line2D([0, 1], [Y0, Y0], color=RIM_CYAN, lw=2.2,
                              transform=fig.transFigure, zorder=40))
    return Y0
# ========================= END HEADER ======================================

def create_glass_panel():
    h, w = 150, 400
    arr = np.zeros((h, w, 4))
    arr[:, :, 0:3] = 1.0 
    arr[:, :, 3] = 0.12  
    noise = np.random.normal(0, 0.05, (h, w))
    arr[:, :, 3] = np.clip(arr[:, :, 3] + noise, 0.05, 0.25)
    return arr

def create_frosted_overlay():
    h, w = 150, 400
    arr = np.zeros((h, w, 4))
    arr[:, :, 0:3] = 0.9 
    arr[:, :, 3] = 0.3    
    noise = np.random.normal(0, 0.1, (h, w))
    arr[:, :, 3] = np.clip(arr[:, :, 3] + noise, 0.1, 0.5)
    return arr

def create_gradient_text_image(text, size, gradient_type='hot'):
    font_size = int(size * 3) 
    font = get_font(font_size)
    stroke_w = 8 
    
    dummy = Image.new("RGBA", (1,1))
    draw_dummy = ImageDraw.Draw(dummy)
    
    bbox = draw_dummy.textbbox((0,0), text, font=font, stroke_width=stroke_w, align='center')
    w = int((bbox[2]-bbox[0]) + 60)
    h = int((bbox[3]-bbox[1]) + 60)
    
    if w <= 0 or h <= 0: return None
    
    txt_x = (w - (bbox[2]-bbox[0])) / 2 - bbox[0]
    txt_y = (h - (bbox[3]-bbox[1])) / 2 - bbox[1]

    shadow = Image.new("RGBA", (w, h), (0,0,0,0))
    draw_shadow = ImageDraw.Draw(shadow)
    draw_shadow.text((txt_x + 10, txt_y + 10), text, fill="black", font=font, stroke_width=stroke_w, stroke_fill="black", align='center')
    shadow = shadow.filter(ImageFilter.GaussianBlur(5))

    outline = Image.new("RGBA", (w, h), (0,0,0,0))
    draw_outline = ImageDraw.Draw(outline)
    draw_outline.text((txt_x, txt_y), text, fill="black", font=font, stroke_width=stroke_w, stroke_fill="black", align='center')

    grad = Image.new("RGBA", (w, h))
    draw_grad = ImageDraw.Draw(grad)
    
    if gradient_type == 'hot': c_top, c_bot = (255, 69, 0), (255, 215, 0)
    elif gradient_type == 'cold': c_top, c_bot = (0, 0, 139), (0, 255, 255)
    elif gradient_type == 'green': c_top, c_bot = (127, 255, 0), (0, 100, 0)
    elif gradient_type == 'ice': c_top, c_bot = (224, 255, 255), (0, 145, 255)
    elif gradient_type == 'white': c_top, c_bot = (255, 255, 255), (180, 180, 180)
    else: c_top, c_bot = (80, 80, 80), (255, 255, 255)

    for y in range(h):
        t = y / h
        r = int(c_top[0] * (1-t) + c_bot[0] * t)
        g = int(c_top[1] * (1-t) + c_bot[1] * t)
        b = int(c_top[2] * (1-t) + c_bot[2] * t)
        draw_grad.line([(0, y), (w, y)], fill=(r,g,b), width=1)

    mask = Image.new("L", (w, h), 0)
    draw_mask = ImageDraw.Draw(mask)
    draw_mask.text((txt_x, txt_y), text, fill=255, font=font, align='center')
    
    grad_text = Image.new("RGBA", (w, h), (0,0,0,0))
    grad_text.paste(grad, (0,0), mask=mask)
    
    combined = Image.alpha_composite(shadow, outline)
    final = Image.alpha_composite(combined, grad_text)
    
    return np.array(final) / 255.0

# ==========================================
# PART 2: ICONS & GRAPHICS
# ==========================================

def create_base_fig(size=(1,1)):
    fig, ax = plt.subplots(figsize=size, dpi=100)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.set_axis_off()
    return fig, ax

def render_fig_to_numpy(fig):
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    plt.close(fig)
    buf.seek(0)
    return plt.imread(buf)

def create_pop_badge(pop_val, holographic=False):
    fig, ax = create_base_fig()
    path_data = [
        (Path.MOVETO, [0.50, 0.98]),
        (Path.CURVE4, [0.42, 0.75, 0.12, 0.55, 0.12, 0.35]),
        (Path.CURVE4, [0.12, 0.05, 0.88, 0.05, 0.88, 0.35]),
        (Path.CURVE4, [0.88, 0.55, 0.58, 0.75, 0.50, 0.98]),
    ]
    verts = []; codes = []
    for cmd, coords in path_data:
        points = list(zip(coords[0::2], coords[1::2]))
        verts.extend(points); codes.extend([cmd] * len(points))
    path = Path(verts, codes)
    
    patch = patches.PathPatch(path, facecolor='#00BFFF', edgecolor='black', lw=4, zorder=1)
    ax.add_patch(patch)

    if holographic and pop_val > 60:
        for i in range(5):
            s = 0.8 - (i*0.1)
            shim = mpatches.Circle((0.5, 0.35), s/2, color=['#ff00ff', '#00ffff', '#ffff00'][i%3], alpha=0.15, zorder=1+i*0.1)
            patch.set_clip_path(path, transform=patch.get_transform()) 
            ax.add_patch(shim)
        ax.add_patch(mpatches.Rectangle((0.48, 0.4), 0.04, 0.3, color='white', alpha=0.6, angle=20, zorder=2))

    ax.text(0.5, 0.28, f"{int(pop_val)}%", color='white', fontsize=20, fontweight='bold', 
            ha='center', va='center', zorder=3, 
            path_effects=[pe.withStroke(linewidth=4, foreground='black')])
            
    return render_fig_to_numpy(fig)

def create_uv_badge(uv_index):
    if uv_index < 0.5: return None
    uv_idx = int(round(uv_index))
    colors = {2: "#00ff00", 5: "#ffff00", 7: "#ff8000", 10: "#ff0000", 100: "#990099"}
    col = "#990099"
    for lim, c in sorted(colors.items()):
        if uv_idx <= lim: col = c; break
    fig, ax = create_base_fig(size=(0.8,0.8))
    ax.add_patch(mpatches.Circle((0.5,0.5), 0.4, color=col, ec='white', lw=2))
    ax.text(0.5,0.5, str(uv_idx), color='black', fontsize=40, fontweight='bold', ha='center', va='center')
    ax.text(0.5,0.8, "UV", color='black', fontsize=12, fontweight='bold', ha='center', va='center')
    return render_fig_to_numpy(fig)

def create_3d_wind_arrow(direction_deg):
    fig, ax = plt.subplots(figsize=(1,1), dpi=120)
    ax.set_xlim(0,1); ax.set_ylim(0,1); ax.axis('off')
    ax.add_patch(mpatches.Rectangle((0.45, 0.1), 0.1, 0.6, color='white', ec='#333', lw=1))
    ax.add_patch(mpatches.Polygon([[0.5,0.9],[0.25,0.6],[0.75,0.6]], color='white', ec='#333', lw=1))
    ax.add_patch(mpatches.Rectangle((0.47, 0.12), 0.04, 0.55, color='#ffffff88'))
    img = render_fig_to_numpy(fig)
    pil = Image.fromarray((img*255).astype('uint8'))
    rotated = pil.rotate(-direction_deg, resample=Image.BICUBIC, expand=False)
    return np.array(rotated)/255.0

def create_moon_icon(phase):
    fig, ax = create_base_fig()
    ax.add_patch(mpatches.Circle((0.5, 0.5), 0.45, color='#333333'))
    if phase == "full": ax.add_patch(mpatches.Circle((0.5, 0.5), 0.45, color='#FFFFDD'))
    elif phase == "first_quarter": ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 270, 90, color='#FFFFDD'))
    elif phase == "third_quarter": ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 90, 270, color='#FFFFDD'))
    elif phase == "waxing_crescent": 
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 270, 90, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#333333'))
    elif phase == "waning_crescent":
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 90, 270, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#333333'))
    elif phase == "waxing_gibbous":
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 270, 90, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#FFFFDD'))
    elif phase == "waning_gibbous":
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 90, 270, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#FFFFDD'))
    return render_fig_to_numpy(fig)

def remove_background(img):
    try:
        img = img.convert("RGBA")
        datas = img.getdata()
        bg_color = datas[0]
        new_data = []
        tolerance = 40 
        for item in datas:
            diff = sum([abs(item[i] - bg_color[i]) for i in range(3)])
            if diff < tolerance: new_data.append((255, 255, 255, 0)) 
            else: new_data.append(item)
        img.putdata(new_data)
        return img
    except: return img

def load_icon_file(filename):
    candidates = [filename]
    if not filename.endswith(".png") and not filename.endswith(".jpg"):
        candidates.append(filename + ".png"); candidates.append(filename + ".jpg")
    base = os.path.splitext(filename)[0]
    candidates.append(base + ".jpg"); candidates.append(base + ".png")

    for f in candidates:
        path = os.path.join(ICON_DIR, f)
        if os.path.exists(path):
            try:
                pil_img = Image.open(path)
                if f.endswith(".jpg") or "prain" in f or "mrain" in f:
                    pil_img = remove_background(pil_img)
                return np.array(pil_img.convert("RGBA")) / 255.0
            except: pass
    return None

def create_split_icon(img_left, img_right):
    if img_left is None or img_right is None: return img_left if img_left is not None else img_right
    rows, cols, ch = img_left.shape
    def place_icon(img, corner):
        pil_img = Image.fromarray((img * 255).astype(np.uint8))
        new_size = (int(cols * 0.55), int(rows * 0.55))
        pil_img = pil_img.resize(new_size, Image.LANCZOS)
        layer = Image.new("RGBA", (cols, rows), (0,0,0,0))
        if corner == 'top_left': layer.paste(pil_img, (2, 2))
        else: layer.paste(pil_img, (cols - new_size[0] - 2, rows - new_size[1] - 2))
        return np.array(layer) / 255.0
    left_layer = place_icon(img_left, 'top_left')
    right_layer = place_icon(img_right, 'bottom_right')
    combined = left_layer + right_layer
    y, x = np.ogrid[:rows, :cols]
    center_diag = (cols + rows) / 2.0
    dist_from_diag = np.abs((x + y) - center_diag)
    is_outline = dist_from_diag < 5.0; is_line = dist_from_diag < 3.0
    combined[is_outline, 0:3] = 0.0; combined[is_outline, 3] = 1.0
    combined[is_line, 0:3] = 1.0; combined[is_line, 3] = 1.0
    return combined

def _get_single_icon_name(text, is_day=True, pop=0):
    t = text.lower()
    if not t or "unknown" in t or t == "up" or " n/a" in t: return "na@2x.png"
    if "rain" in t and "snow" in t and "sleet" not in t and "freezing" not in t: return "rainandsnow@2x.png" if is_day else "rainandsnown@2x.png"
    if "sleet" in t and "snow" in t: return "sleetsnow@2x.png" if is_day else "sleetsnown@2x.png"
    if "freezing" in t and "drizzle" in t: return "fdrizzle@2x.png" if is_day else "fdrizzlen@2x.png"
    if "wintry" in t or "mix" in t or ("rain" in t and "sleet" in t): return "wintrymix@2x.png" if is_day else "wintrymixn@2x.png"
    if "snow" in t and "shower" in t:
        if pop < 25: return "pcloudys@2x.png" if is_day else "pcloudysn@2x.png"
        elif pop < 55: return "mcloudys@2x.png" if is_day else "mcloudysn@2x.png"
        else: return "snowshowers@2x.png" if is_day else "snowshowersn@2x.png"
    if "flurries" in t:
        if pop < 25: return "pcloudysf@2x.png" if is_day else "pcloudysfn@2x.png"
        elif pop < 55: return "mcloudysf@2x.png" if is_day else "mcloudysfn@2x.png"
        else: return "flurries@2x.png" if is_day else "flurriesn@2x.png"
    if "snow" in t:
        if pop < 25: return "pcloudys@2x.png" if is_day else "pcloudysn@2x.png"
        elif pop < 55: return "mcloudys@2x.png" if is_day else "mcloudysn@2x.png"
        else: return "snow@2x.png" if is_day else "snown@2x.png"
    if "sleet" in t or "ice" in t: return "sleet@2x.png"
    if "freezing rain" in t: return "freezingrain@2x.png"
    if "thunder" in t or "storm" in t:
        if pop < 25: return "pcloudyt@2x.png" if is_day else "pcloudytn@2x.png" 
        elif pop < 55: return "mcloudyt@2x.png" if is_day else "mcloudytn@2x.png" 
        else: return "tstorm@2x.png" if is_day else "tstormn@2x.png" 
    if "shower" in t:
        if pop < 25: return "pcloudyr@2x.png" if is_day else "pcloudyrn@2x.png"
        elif pop < 55: return "mcloudyr@2x.png" if is_day else "mcloudyrn@2x.png"
        else: return "showers@2x.png" if is_day else "showersn@2x.png"
    if "rain" in t or "drizzle" in t:
        if pop < 25: return "prain@2x.png" if is_day else "prainn@2x.png"
        elif pop < 75: return "mrain@2x.png" if is_day else "mrainn@2x.png"
        else: return "rain@2x.png" if is_day else "rainn@2x.png"
    if "overcast" in t or "cloudy" in t:
        if "partly" in t: return "pcloudy@2x.png" if is_day else "pcloudyn@2x.png"
        if "mostly" in t: return "mcloudy@2x.png" if is_day else "mcloudyn@2x.png"
        return "cloudy@2x.png"
    if "fog" in t or "mist" in t: return "fog@2x.png"
    if "sunny" in t or "clear" in t or "fair" in t:
        if "partly" in t: return "pcloudy@2x.png" if is_day else "pcloudyn@2x.png"
        if "mostly" in t: return "fair@2x.png" if is_day else "clearn@2x.png"
        return "sunny@2x.png" if is_day else "clearn@2x.png"
    return "na@2x.png"

def get_label_for_precip(t, pop):
    t = t.lower()
    if "rain" in t and "snow" in t: return "RAIN & SNOW"
    if "sleet" in t and "snow" in t: return "SLEET & SNOW"
    if "freezing" in t and "drizzle" in t: return "FRZ. DRIZZLE"
    if "snow" in t and "shower" in t:
        if pop < 25: return "ISO. SNOW SHWRS"
        elif pop < 55: return "SCT. SNOW SHWRS"
        elif pop < 75: return "NUM. SNOW SHWRS"
        else: return "SNOW SHOWERS"
    if "flurries" in t:
        if pop < 25: return "ISO. FLURRIES"
        elif pop < 55: return "SCT. FLURRIES"
        else: return "FLURRIES"
    if "snow" in t:
        if pop < 25: return "SLGT CHC SNOW"
        elif pop < 55: return "CHC SNOW"
        elif pop < 75: return "LIKELY SNOW"
        else: return "SNOW"
    if "thunder" in t or "storm" in t:
        if pop < 25: return "ISO. STORMS"
        elif pop < 55: return "SCT. STORMS"
        elif pop < 75: return "NUM. STORMS"
        else: return "STORMS"
    if "shower" in t:
        if pop < 25: return "ISO. SHOWERS"
        elif pop < 55: return "SCT. SHOWERS"
        elif pop < 75: return "NUM. SHOWERS"
        else: return "SHOWERS"
    if "rain" in t or "drizzle" in t:
        if pop < 25: return "SLGT CHC RAIN"
        elif pop < 55: return "CHC RAIN"
        elif pop < 75: return "LIKELY RAIN"
        else: return "RAIN"
    return None

def get_icon_by_text(text, is_day=True, pop=0):
    t_clean = text.lower().replace("chance ", "").replace("slight ", "")
    split_keywords = [" then ", " becoming ", " until ", " likely ", " and "]
    found_split = None
    if "rain" in t_clean and "snow" in t_clean: found_split = None 
    else:
        for kw in split_keywords:
            if kw in t_clean: found_split = kw; break
    if found_split:
        parts = t_clean.split(found_split)
        if len(parts) >= 2:
            name_1 = _get_single_icon_name(parts[0], is_day, pop)
            name_2 = _get_single_icon_name(parts[1], is_day, pop)
            if name_1 and name_2 and name_1 != name_2 and "na@2x" not in name_1 and "na@2x" not in name_2:
                img_1 = load_icon_file(name_1)
                img_2 = load_icon_file(name_2)
                if img_1 is not None and img_2 is not None:
                    def clean_lbl(s, p):
                        precip_lbl = get_label_for_precip(s, p)
                        if precip_lbl: return precip_lbl
                        if "partly" in s: return "P. SUNNY" if is_day else "P. CLOUDY"
                        if "mostly" in s and "cloud" in s: return "M. CLOUDY"
                        if "mostly" in s and "sun" in s: return "M. SUNNY"
                        if "fog" in s: return "FOG"
                        if "cloud" in s or "overcast" in s: return "CLOUDY"
                        if "clear" in s or "sunny" in s: return "SUNNY" if is_day else "CLEAR"
                        return s.upper().split()[0]
                    lbl = f"{clean_lbl(parts[0], pop)} -> {clean_lbl(parts[1], pop)}"
                    return create_split_icon(img_1, img_2), lbl
    fname = _get_single_icon_name(t_clean, is_day, pop)
    custom_label = get_label_for_precip(t_clean, pop)
    if fname and "na@2x" in fname:
        if "unknown" in t_clean or "up" in t_clean: custom_label = "UNKNOWN PRECIP"
        else: custom_label = "N/A"
    img = load_icon_file(fname)
    if img is None: img = load_icon_file("na@2x.png") 
    if img is None: img = np.zeros((100, 100, 4))
    return img, custom_label

def process_logo(path):
    if not os.path.exists(path): return None
    try:
        img = Image.open(path).convert("RGBA")
        stroke_size = 6; shadow_blur = 12; shadow_offset = (8, 8); padding = 40; shadow_color = (0, 191, 255, 255)
        w, h = img.size; new_w, new_h = w + padding*2, h + padding*2
        original_layer = Image.new("RGBA", (new_w, new_h), (0,0,0,0)); original_layer.paste(img, (padding, padding))
        alpha = original_layer.split()[-1]; grown_shape = alpha.filter(ImageFilter.MaxFilter(stroke_size * 2 + 1))
        outline_layer = Image.new("RGBA", (new_w, new_h), (0,0,0,255)); outline_layer.putalpha(grown_shape)
        shadow_base = Image.new("RGBA", (new_w, new_h), shadow_color); shadow_base.putalpha(grown_shape)
        shadow_layer = shadow_base.filter(ImageFilter.GaussianBlur(shadow_blur))
        final = Image.new("RGBA", (new_w, new_h), (0,0,0,0))
        final.paste(shadow_layer, shadow_offset, shadow_layer); final.paste(outline_layer, (0,0), outline_layer); final.paste(original_layer, (0,0), original_layer)
        return np.array(final) / 255.0
    except: return plt.imread(path)

# ==========================================
# PART 3: ASTRONOMY & DATA
# ==========================================

def get_accurate_moon_phase(date_obj):
    new_moon_ref = datetime(2025, 1, 29); days = (date_obj.replace(hour=0,minute=0,second=0,microsecond=0) - new_moon_ref.replace(hour=0,minute=0,second=0,microsecond=0)).total_seconds() / 86400; phase = days % 29.53059
    if phase < 1.5: return "New Moon"
    elif phase < 5.5: return "Waxing Crescent"
    elif phase < 9.5: return "First Quarter"
    elif phase < 13.5: return "Waxing Gibbous"
    elif phase < 16.5: return "Full Moon"
    elif phase < 20.5: return "Waning Gibbous"
    elif phase < 24.5: return "Last Quarter"
    else: return "Waning Crescent"

def _lunar_eclipse_tonight(date_obj):
    """Scan this calendar day's night (local noon +24h, 20-min steps) for an
    umbral lunar eclipse visible from the city. Returns a make_moon_image
    eclipse dict at max coverage, or None. Geometry mirrors astro.py's
    detect_eclipses (umbra from lunar+solar parallax minus solar radius);
    the ~1 deg moon-parallax refinement is skipped — good enough to flag the
    night and set partial-vs-total for a badge-sized glyph."""
    if _ephem is None:
        return None
    try:
        obs = _ephem.Observer()
        obs.lat, obs.lon = LAT, LON      # strings -> ephem parses as degrees
        obs.elevation = 0
        start = _ephem.Date(date_obj.strftime('%Y/%m/%d 12:00'))
        best = None
        for k in range(73):
            obs.date = _ephem.Date(start + k / 72.0)
            s = _ephem.Sun(obs); mo = _ephem.Moon(obs)
            if mo.alt <= 0:
                continue
            r_sun = (float(s.size) / 3600.0) / 2.0
            r_moon = (float(mo.size) / 3600.0) / 2.0
            dist_km = float(mo.earth_distance) * 149597870.7
            pi_moon = np.degrees(np.arcsin(min(1.0, 6378.137 / dist_km)))
            umbra = 1.02 * (pi_moon + 0.00244 - r_sun)
            anti = ((float(s.az) + np.pi) % (2 * np.pi), -float(s.alt))
            sep = np.degrees(float(_ephem.separation((mo.az, mo.alt), anti)))
            if sep < umbra + r_moon:                     # umbral contact
                depth = umbra + r_moon - sep
                if best is None or depth > best[0]:
                    best = (depth, dict(ox=sep / r_moon, oy=0.0, ur=umbra / r_moon,
                                        total=bool(sep <= umbra - r_moon)))
        return best[1] if best else None
    except Exception:
        return None


def moon_illum_state(date_obj):
    """(illuminated percent, is_waning) for the header's moon-phase cell.

    get_moon_disc computes both of these to draw the disc and returns neither,
    and the phase NAME only carries the direction — so this recomputes them.
    ephem when it is available; otherwise the same synodic-day arithmetic
    get_accurate_moon_phase uses, so the cell still fills in."""
    if _ephem is not None:
        try:
            d = _ephem.Date(date_obj.strftime('%Y/%m/%d 12:00'))
            m = _ephem.Moon(); m.compute(d)
            return float(m.phase), bool(_ephem.next_new_moon(d)
                                        < _ephem.next_full_moon(d))
        except Exception:                                # noqa: BLE001
            pass
    ph = ((date_obj - datetime(2025, 1, 29)).total_seconds() / 86400) % 29.53059
    return (1 - math.cos(2 * math.pi * ph / 29.53059)) / 2 * 100, ph > 29.53059 / 2


def get_moon_disc(date_obj):
    """Moon-phase icon for a calendar day via astro.py's photoreal renderer
    (textured disc, correct terminator, bloom; blood-tinted when that night
    carries an umbral lunar eclipse). Returns (rgba_array, is_eclipse), or
    (None, False) when astro/ephem are unavailable (caller falls back)."""
    if _astro is None or _ephem is None:
        return None, False
    try:
        d = _ephem.Date(date_obj.strftime('%Y/%m/%d 12:00'))
        m = _ephem.Moon(); m.compute(d)
        illum = float(m.phase) / 100.0
        waning = _ephem.next_new_moon(d) < _ephem.next_full_moon(d)
        ecl = _lunar_eclipse_tonight(date_obj)
        img = _astro.make_moon_image(illum, waning, px=360, with_glow=True, eclipse=ecl)
        # The bloom's gaussian tail runs to the square canvas edge, which shows
        # as a faint box on the dark poster panels — fade it out radially.
        n = img.shape[0]
        lin = np.linspace(-_astro.GLYPH_SPAN, _astro.GLYPH_SPAN, n)
        gx, gy = np.meshgrid(lin, lin)
        rr = np.sqrt(gx * gx + gy * gy)
        img[..., 3] *= np.clip((_astro.GLYPH_SPAN - rr) / (_astro.GLYPH_SPAN - 1.55), 0.0, 1.0)
        return img, ecl is not None
    except Exception:
        return None, False


def get_sun_times(lat_str, lon_str, date_obj):
    try:
        loc = LocationInfo(LOC_NAME, REGION_NAME, TZ_NAME, float(LAT), float(LON)); s = sun(loc.observer, date=date_obj.date(), tzinfo=loc.timezone)
        return f"{s['sunrise'].strftime('%I:%M %p').lstrip('0')} ↑ {s['sunset'].strftime('%I:%M %p').lstrip('0')} ↓"
    except: return "Sun Data N/A"

def _api_kt(q):
    """An NWS API speed quantity -> KNOTS, honouring its own unitCode.

    The API reports wind in km/h ('wmoUnit:km_h-1'); this file was multiplying
    that by 1.94384, which is the m/s->kt factor, so every reading came out
    3.6x high (KJAX at 12.96 km/h — 7 kt, i.e. the 24008KT in its METAR — was
    printing as 25 KT). forecast_meteogram.py already divides the same field by
    1.852. Read the unit rather than assuming one, so an upstream switch back
    to m/s cannot resurrect this."""
    if not q or q.get('value') is None:
        return None
    v, u = q['value'], (q.get('unitCode') or '').lower()
    if 'km_h' in u:
        return v / 1.852
    if 'm_s' in u:
        return v * 1.94384
    if 'kt' in u or 'knot' in u:
        return v
    return v / 1.852                      # the API's documented unit today


def get_current_metar():
    try:
        # A LIST, not /observations/latest. Many ASOS sites post an observation
        # every 5 minutes but only DECODE a sky on the hourly METAR: the interim
        # records carry temperature/wind/pressure with textDescription,
        # cloudLayers and rawMessage all empty. KJAX posts eleven such blanks an
        # hour, so /latest handed back a skyless ob ~55 minutes out of 60 and the
        # poster drew the "?" glyph for it. Numbers come from the newest record;
        # the sky comes from the newest record that actually has one.
        r = requests.get(f"https://api.weather.gov/stations/{STATION_ID}/observations?limit=12", headers={"User-Agent": f"({CITY_KEY}_fcst)"}, timeout=12)
        if r.status_code != 200: return {"temp": None, "condition": "N/A"}
        feats = r.json().get("features") or []
        if not feats: return {"temp": None, "condition": "N/A"}
        d = feats[0]["properties"]
        t_c, d_c = d["temperature"]["value"], d["dewpoint"]["value"]
        w_kt, w_gust_kt = _api_kt(d.get("windSpeed")), _api_kt(d.get("windGust"))
        p_pa, v_m, chill_c = d.get("barometricPressure", {}).get("value"), d.get("visibility", {}).get("value"), d.get("windChill", {}).get("value")
        # Station elevation rides the observation itself (metres) — no second
        # request to the /stations endpoint for it.
        elev_m = (d.get("elevation") or {}).get("value")
        raw_cond = next((t for t in ((f["properties"].get("textDescription") or '').strip()
                                     for f in feats) if t), None)
        if raw_cond is None: final_cond = "N/A"
        elif raw_cond == "Unknown Precipitation": final_cond = "Unknown Precip"
        else: final_cond = raw_cond
        return {"temp": round(t_c*1.8+32) if t_c is not None else None, "dew": round(d_c*1.8+32) if d_c is not None else None, "wind_dir": d["windDirection"]["value"], "wind_spd": round(w_kt) if w_kt is not None else 0, "wind_gust": round(w_gust_kt) if w_gust_kt else None, "condition": final_cond, "humidity": d.get("relativeHumidity", {}).get("value"), "barometer": round(p_pa/3386.39, 2) if p_pa else None, "visibility": round(v_m/1609.34, 1) if v_m else None, "wind_chill": round(chill_c*1.8+32) if chill_c is not None else None, "elevation": round(elev_m*3.28084) if elev_m is not None else None}
    except: return {"temp": None, "condition": "Data Unavailable"}

def get_extra_open_meteo_data():
    try:
        url = f"https://air-quality-api.open-meteo.com/v1/air-quality?latitude={LAT}&longitude={LON}&current=us_aqi,uv_index,alder_pollen,birch_pollen,grass_pollen,mugwort_pollen,olive_pollen,ragweed_pollen&timezone=auto"
        r = requests.get(url, timeout=10)
        if r.status_code != 200: return {}
        d = r.json().get('current', {})
        
        # Extract pollen data
        pollens = {k: v for k,v in d.items() if 'pollen' in k and v is not None}
        
        # Default starting point
        pollen_text = "Low Pollen"
        
        if pollens:
            max_p = max(pollens, key=pollens.get)
            val = pollens[max_p]
            
            # FIXED THRESHOLDS: Models often under-report 
            # We treat 1.5+ as "High" to better match Georgia reality
            if val > 1.5: 
                pollen_text = f"High: {max_p.replace('_pollen','').capitalize()}"
            elif val > 0.3: 
                pollen_text = f"Mod: {max_p.replace('_pollen','').capitalize()}"
        
        # GEORGIA SEASONAL OVERRIDE: 
        # If it's March or April, we know the yellow pine dust is active 
        # regardless of what the global model says.
        current_month = datetime.now().month
        if current_month in [3, 4] and "High" not in pollen_text:
            pollen_text = "EXTREME: Pine/Oak"
            
        return {
            "aqi": d.get("us_aqi"), 
            "uv": d.get("uv_index"), 
            "pollen": pollen_text
        }
    except: 
        return {}

def get_active_alerts():
    """Active NWS alerts for the city point (keyless API), as
    [{event, onset, ends}] with tz-naive local datetimes (None when the feed
    omits them). Duplicate events (e.g. day-by-day advisories for one heat
    event) are merged into a single widest onset..ends window."""
    try:
        r = requests.get(f"https://api.weather.gov/alerts/active?point={LAT},{LON}",
                         headers={"User-Agent": f"({CITY_KEY}_fcst)"}, timeout=10)
        if r.status_code != 200: return []
        merged = {}
        for f in r.json().get('features', []):
            p = f.get('properties') or {}
            ev = p.get('event')
            if not ev: continue
            def _dt(*keys):
                for k in keys:
                    v = p.get(k)
                    if v:
                        try:
                            return datetime.fromisoformat(v).astimezone().replace(tzinfo=None)
                        except Exception: pass
                return None
            onset = _dt('onset', 'effective')
            ends = _dt('ends', 'expires')
            cur = merged.get(ev)
            if cur:
                if onset and cur['onset']: cur['onset'] = min(cur['onset'], onset)
                if ends and cur['ends']: cur['ends'] = max(cur['ends'], ends)
            else:
                merged[ev] = {'event': ev, 'onset': onset, 'ends': ends}
        return list(merged.values())
    except: return []


def get_hourly_forecast():
    try:
        headers = {"User-Agent": f"({CITY_KEY}_fcst)"}
        r = requests.get(f"https://api.weather.gov/points/{LAT},{LON}", headers=headers, timeout=10)
        if r.status_code != 200: return {}
        hourly_url = r.json()["properties"]["forecastHourly"]
        r = requests.get(hourly_url, headers=headers, timeout=15)
        if r.status_code != 200: return {}
        hourly_map = {}
        for p in r.json()['properties']['periods']:
            dt = datetime.fromisoformat(p['startTime'].replace("Z", "+00:00")); date_key = dt.date()
            if date_key not in hourly_map: 
                hourly_map[date_key] = {"hours": [], "temps": [], "precip": [], "dew": [], "app_temp": []} 
            hourly_map[date_key]["hours"].append(dt.hour); hourly_map[date_key]["temps"].append(p['temperature'])
            precip_val = p.get('probabilityOfPrecipitation', {}).get('value', 0) or 0
            hourly_map[date_key]["precip"].append(precip_val)
            dew = p.get('dewpoint', {}).get('value', 0)
            if dew: hourly_map[date_key]["dew"].append(round(dew*1.8+32))
            else: hourly_map[date_key]["dew"].append(None)
            t = p['temperature']
            hourly_map[date_key]["app_temp"].append(t)
        return hourly_map
    except: return {}

def get_weather_data():
    try:
        headers = {"User-Agent": f"({CITY_KEY}_fcst)"}
        r = requests.get(f"https://api.weather.gov/points/{LAT},{LON}", headers=headers, timeout=10)
        r.raise_for_status()
        forecast_url = r.json()["properties"]["forecast"]
        r = requests.get(forecast_url, headers=headers, timeout=10)
        periods = r.json()["properties"]["periods"]
        
        daily = {}
        # Get today's date for relative indexing
        now_date = datetime.now().date()
        
        for p in periods:
            # Parse the actual date from the API instead of relying on the 'name' string
            start_time = datetime.fromisoformat(p["startTime"].replace("Z", "+00:00"))
            p_date = start_time.date()
            is_day = p["isDaytime"]
            
            # Use the date object as the dictionary key
            if p_date not in daily:
                daily[p_date] = {"day": None, "night": None}
            
            pop_val = p["probabilityOfPrecipitation"]["value"] or 0
            icon, custom_lbl = get_icon_by_text(p["shortForecast"], is_day=is_day, pop=pop_val)
            final_text = custom_lbl if custom_lbl else p["shortForecast"]
            
            data_packet = {
                "temp": p["temperature"], 
                "text": final_text, 
                "icon_img": icon, 
                "wind_spd": p["windSpeed"], 
                "wind_dir": p["windDirection"], 
                "pop": pop_val
            }
            
            if is_day:
                daily[p_date]["day"] = data_packet
            else:
                daily[p_date]["night"] = data_packet

        ordered_days = []
        na_icon = load_icon_file("na@2x.png")
        
        # Build the 7-day list based on dates
        for i in range(7):
            target_date = now_date + timedelta(days=i)
            day_record = daily.get(target_date, {"day": None, "night": None})
            
            # Handle missing data cases
            if day_record["day"] is None:
                day_record["day"] = {"temp": "--", "text": "FCST PENDING", "icon_img": na_icon, "wind_spd": "", "wind_dir": "", "pop": 0}
            if day_record["night"] is None:
                day_record["night"] = {"temp": "--", "text": "FCST PENDING", "icon_img": na_icon, "wind_spd": "", "wind_dir": "", "pop": 0}
            
            # Labeling logic
            if i == 0:
                day_label = "TODAY"
            else:
                day_label = target_date.strftime("%A").upper()[:3]
                
            try:
                astro_text = get_sun_times(LAT, LON, datetime.now() + timedelta(days=i))
            except:
                astro_text = "Sun Data N/A"
                
            ordered_days.append({
                "day_label": day_label, 
                "astro_text": astro_text, 
                "day_data": day_record["day"], 
                "night_data": day_record["night"]
            })
            
        return {}, ordered_days
    except Exception as e: 
        print(f"Error: {e}")
        return None, []

def draw_hourly_curve(ax, hours, temps, dews=None, night=None, x0=0.05, xw=0.9):
    if len(temps) < 3: return
    # Paired dew-point series (may carry None gaps from the NWS feed).
    dew_pts = [(h, d) for h, d in zip(hours, dews or []) if d is not None]
    # Position: SHIFTED HIGHER (0.20 start) with taller height (0.15).
    # x0/xw: the first panel sits flush on the figure edge, so its y-tick
    # labels need extra left inset or they clip at the canvas border.
    chart_ax = ax.inset_axes([x0, 0.20, xw, 0.15], transform=ax.transAxes); chart_ax.set_facecolor('#00000000')
    chart_ax.grid(True, color='#444444', linestyle='--', linewidth=0.5, alpha=0.5)
    # Suite convention: tick labels cyan #00BFFF with a black outline.
    line_effects = [pe.withStroke(linewidth=3, foreground='white')]; text_effects = [pe.withStroke(linewidth=2.5, foreground='black')]
    for spine_name, spine in chart_ax.spines.items():
        if spine_name in ['top', 'right']: spine.set_visible(False)
        else: spine.set_visible(True); spine.set_linewidth(1.0); spine.set_edgecolor('black'); spine.set_path_effects(line_effects)
    chart_ax.tick_params(axis='both', colors='black', labelcolor='#00BFFF', labelsize=6, width=1.0, length=2, pad=1)
    for label in chart_ax.get_xticklabels(): label.set_fontweight('bold'); label.set_path_effects(text_effects)
    for label in chart_ax.get_yticklabels(): label.set_fontweight('bold'); label.set_path_effects(text_effects)
    for tick in chart_ax.xaxis.get_major_ticks() + chart_ax.yaxis.get_major_ticks(): tick.tick1line.set_path_effects(line_effects); tick.tick2line.set_path_effects(line_effects)
    y_lo = min([min(temps)] + [d for _, d in dew_pts]) - 2
    y_hi = max([max(temps)] + [d for _, d in dew_pts]) + 2
    chart_ax.set_ylim(y_lo, y_hi); chart_ax.set_xlim(min(hours), max(hours))
    chart_ax.yaxis.set_major_locator(MaxNLocator(nbins=3, integer=True)); chart_ax.xaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))

    # Overnight shading: dim the hours before sunrise / after sunset so the
    # diurnal dip reads at a glance. `night` = (sunrise_hr, sunset_hr) floats.
    if night and night[0] is not None:
        sr, ss = night
        xa, xb = chart_ax.get_xlim()
        for a, b in ((xa, min(sr, xb)), (max(ss, xa), xb)):
            if b > a:
                chart_ax.axvspan(a, b, color='#08182E', alpha=0.55, zorder=0.45, lw=0)

    def _smooth(xs, ys):
        try:
            xn = np.linspace(min(xs), max(xs), 100)
            return xn, make_interp_spline(xs, ys, k=3)(xn)
        except: return xs, ys

    # Dew point (green, under) then temperature (red, on top), each with a
    # soft glow pass. Colors match the "Feels/Dew" caption key above the chart.
    if len(dew_pts) >= 3:
        dx, dy = _smooth([p[0] for p in dew_pts], [p[1] for p in dew_pts])
        chart_ax.plot(dx, dy, color='#00FF00', linewidth=1.6, alpha=0.95)
        chart_ax.plot(dx, dy, color='#00FF00', linewidth=5, alpha=0.22)
    x_new, y_new = _smooth(hours, temps)
    chart_ax.plot(x_new, y_new, color=ACCENT_RED, linewidth=2, alpha=1.0); chart_ax.plot(x_new, y_new, color=ACCENT_RED, linewidth=6, alpha=0.3)
    h_idx, l_idx = np.argmax(temps), np.argmin(temps)
    chart_ax.plot(hours[h_idx], temps[h_idx], 'o', color=ACCENT_RED, markersize=4, zorder=10, markeredgecolor='white', markeredgewidth=0.5)
    chart_ax.plot(hours[l_idx], temps[l_idx], 'o', color=ACCENT_BLUE, markersize=4, zorder=10, markeredgecolor='white', markeredgewidth=0.5)

def add_reflection(ax, icon_img, x, y):
    if icon_img is None: return
    try:
        refl = np.flipud(icon_img); rows = refl.shape[0]; alpha_mask = np.linspace(0.3, 0.0, rows).reshape(-1, 1)
        if refl.shape[2] == 4: refl = refl.copy(); refl[:, :, 3] = refl[:, :, 3] * alpha_mask[:, 0]; ax.add_artist(AnnotationBbox(OffsetImage(refl, zoom=0.28), (x, y - 0.08), frameon=False, zorder=5))
    except: pass

def draw_precip_bars(ax, precip_data, hours, ptype_text='', x0=0.05, xw=0.9):
    # Position: TALLER (Height 0.15), ALIGNED X-AXIS, STYLED
    bar_ax = ax.inset_axes([x0, 0.02, xw, 0.15], transform=ax.transAxes)
    # Precip-type tint from the day's forecast wording: rain blue, snow pink,
    # ice/mix purple (broadcast p-type convention). Summer = always blue.
    t = (ptype_text or '').lower()
    if any(k in t for k in ('freezing', 'sleet', 'ice')): bar_col = '#C77DFF'
    elif 'snow' in t or 'flurr' in t:                     bar_col = '#FF9EDB'
    else:                                                 bar_col = '#00BFFF'
    bar_ax.set_facecolor('#00000000')
    
    if not precip_data: precip_data = [0] * len(hours)
    
    if len(hours) != len(precip_data):
        x = range(len(precip_data)); bar_ax.set_xlim(0, len(precip_data))
    else:
        x = hours; bar_ax.set_xlim(min(hours), max(hours))
        
    vals = [min(p, 100) for p in precip_data]
    
    # Bold Axis Lines (White with stroke); labels cyan + black outline (suite convention)
    line_effects = [pe.withStroke(linewidth=3, foreground='white')]
    text_effects = [pe.withStroke(linewidth=2.5, foreground='black')]

    for spine_name, spine in bar_ax.spines.items():
        if spine_name in ['top', 'right']:
            spine.set_visible(False)
        else:
            spine.set_visible(True); spine.set_linewidth(1.5); spine.set_edgecolor('white')
            spine.set_path_effects([pe.withStroke(linewidth=2, foreground='black')])

    # Tick styling - Visible Y ticks and X ticks (RESTORED & STYLED)
    bar_ax.tick_params(axis='x', colors='black', labelcolor='#00BFFF', width=1.5, length=3, labelsize=5, labelbottom=True, pad=1)
    bar_ax.tick_params(axis='y', colors='black', labelcolor='#00BFFF', width=1.5, length=3, labelsize=5, labelleft=True, pad=1)
    
    for label in bar_ax.get_xticklabels() + bar_ax.get_yticklabels():
        label.set_fontweight('bold')
        label.set_path_effects(text_effects)

    bar_ax.set_yticks([25, 50, 75])
    bar_ax.xaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))
    bar_ax.grid(axis='y', linestyle=':', alpha=0.3, color='white')

    bar_ax.bar(x, vals, color=bar_col, alpha=0.7, width=0.8)
    bar_ax.set_ylim(0, 100)

# ==========================================
# STATIC PARTICLE LOGIC
# ==========================================

def _draw_rain(ax, count, col='#9FD4FF', zorder=1):
    """Layered rain: many faint thin background streaks + fewer brighter
    foreground ones, slightly slanted with round caps — reads as depth
    instead of the old uniform hard cyan strokes."""
    for _ in range(int(count * 1.5)):          # far layer: fine drizzle veil
        x = np.random.uniform(0.02, 0.98); y_top = np.random.uniform(0.22, 0.88)
        ln = np.random.uniform(0.025, 0.06)
        ax.plot([x, x - ln * 0.18], [y_top, y_top - ln], color=col,
                lw=np.random.uniform(0.6, 1.0), alpha=np.random.uniform(0.06, 0.16),
                zorder=zorder, solid_capstyle='round')
    for _ in range(int(count * 0.6)):          # near layer: heavier drops
        x = np.random.uniform(0.02, 0.98); y_top = np.random.uniform(0.22, 0.88)
        ln = np.random.uniform(0.05, 0.10)
        ax.plot([x, x - ln * 0.18], [y_top, y_top - ln], color=col,
                lw=np.random.uniform(1.0, 1.5), alpha=np.random.uniform(0.18, 0.35),
                zorder=zorder, solid_capstyle='round')


def _bolt_pts(x0, y0, x1, y1, disp, rounds=4):
    """Fractal midpoint-displacement path between two points. Horizontal
    displacement dominates (and halves each round) so the channel is ragged
    at every scale — the signature look of a real return stroke."""
    pts = [(x0, y0), (x1, y1)]
    d = disp
    for _ in range(rounds):
        out = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            out.append(((a[0] + b[0]) / 2 + np.random.uniform(-d, d),
                        (a[1] + b[1]) / 2 + np.random.uniform(-d, d) * 0.3))
            out.append(b)
        pts = out
        d *= 0.55
    return pts


def _draw_channel(ax, pts, lw_core, alpha_scale=1.0, zorder=2):
    """Layered tapered strokes: violet-blue corona -> pale sheath -> white-hot
    core, each thinning toward the tip like a real channel."""
    segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    taper = np.linspace(1.0, 0.30, len(segs))
    for mult, col, a in ((5.5, '#8FA8FF', 0.10), (2.5, '#DCEBFF', 0.40), (1.0, '#FFFFFF', 0.95)):
        ax.add_collection(LineCollection(
            segs, linewidths=lw_core * mult * taper, colors=col,
            alpha=min(1.0, a * alpha_scale), capstyle='round', zorder=zorder))


def _draw_bolt(ax, x0, y0, length, zorder=2):
    """Fractal lightning: a midpoint-displaced main channel and recursive
    dimmer side branches — the branches fork again, like the real thing.
    (No cloud-base flash: with random bolt origins it read as a stray
    translucent disc whenever it missed the cloud icons — Evan vetoed.)"""
    main = _bolt_pts(x0, y0, x0 + np.random.uniform(-0.10, 0.10), y0 - length, disp=0.09)
    _draw_channel(ax, main, lw_core=0.95, zorder=zorder)

    def _branch(pts, lw, alpha_scale, depth):
        n = len(pts)
        if n < 6 or depth <= 0:
            return
        for _ in range(np.random.randint(2, 4) if depth == 2 else 1):
            bi = np.random.randint(int(n * 0.15), int(n * 0.75))
            bx, by = pts[bi]
            blen = length * np.random.uniform(0.25, 0.55) * (1.0 if depth == 2 else 0.6)
            ex = bx + np.random.choice([-1.0, 1.0]) * blen * np.random.uniform(0.3, 0.8)
            bpts = _bolt_pts(bx, by, ex, by - blen, disp=0.05, rounds=3)
            _draw_channel(ax, bpts, lw_core=lw, alpha_scale=alpha_scale, zorder=zorder)
            _branch(bpts, lw * 0.6, alpha_scale * 0.7, depth - 1)

    _branch(main, 0.6, 0.75, depth=2)


def add_particles(ax, text, count=30):
    t = text.lower()
    # Z-ORDER: 1-2, behind all text/icons (zorder 10)
    if "blowing snow" in t:
        for _ in range(count):
            x = np.random.uniform(0, 1); y = np.random.uniform(0.2, 0.8)
            ax.plot([x, x + np.random.uniform(0.05, 0.12)], [y, y - 0.01],
                    color='white', lw=np.random.uniform(0.6, 1.2),
                    alpha=np.random.uniform(0.15, 0.45), zorder=1, solid_capstyle='round')
    elif "snow" in t or "flurries" in t or "sleet" in t:
        c = 'white' if "snow" in t else '#aaffff'
        half = count // 2
        ax.scatter(np.random.rand(half), np.random.rand(half) * 0.7 + 0.2,
                   s=np.random.uniform(2, 7, half), c=c, edgecolors='none', zorder=1, alpha=0.25)
        ax.scatter(np.random.rand(count - half), np.random.rand(count - half) * 0.7 + 0.2,
                   s=np.random.uniform(6, 16, count - half), c=c, edgecolors='none', zorder=1, alpha=0.55)
    elif "thunder" in t or "storm" in t:
        _draw_rain(ax, count)
        for _ in range(np.random.randint(2, 4)):
            _draw_bolt(ax, np.random.uniform(0.15, 0.85), np.random.uniform(0.55, 0.85),
                       np.random.uniform(0.18, 0.30))
    elif "rain" in t or "shower" in t or "drizzle" in t:
        _draw_rain(ax, count, col='#E0FFFF' if "freezing" in t else '#9FD4FF')

# ==========================================
# MAIN RENDERER
# ==========================================

def draw_full_graphic():
    print("Fetching forecast & Extra Data...")
    curr, data = get_weather_data(); hourly_data = get_hourly_forecast(); extras = get_extra_open_meteo_data()
    if not data: return
    live_now = get_current_metar(); moon_phases = [get_accurate_moon_phase(datetime.now() + timedelta(days=i)) for i in range(7)]
    moon_discs = [get_moon_disc(datetime.now() + timedelta(days=i)) for i in range(7)]
    
    print("Generating Static Image...")
    fig = plt.figure(figsize=(16, 9), facecolor=FIG_BG_COLOR, dpi=130)
    
    # --- HEADER ---
    # The day/night decision moves up here: the marquee's live window needs the
    # header icon, and it used to be computed below the alert band.
    now = datetime.now()
    try:
        loc = LocationInfo(LOC_NAME, REGION_NAME, TZ_NAME, float(LAT), float(LON))
        s = sun(loc.observer, date=now.date(), tzinfo=loc.timezone)
        # Compare tz-aware so cities outside the machine's zone (Biloxi is
        # US/Central) pick the right day/night header icon.
        is_day_now = s['sunrise'] < datetime.now(s['sunrise'].tzinfo) < s['sunset']
    except Exception:
        is_day_now = 6 <= now.hour < 20
    head_icon, _ = get_icon_by_text(live_now['condition'], is_day=is_day_now)
    draw_marquee_header(fig, live_now, extras, head_icon,
                        moon_discs[0], moon_phases[0])

    # --- ACTIVE ALERT TIMELINE BAND ---
    # Each alert draws ONLY over the horizontal span of the 7-day timeline its
    # onset..ends window covers (sub-day precision: a Saturday-afternoon
    # advisory shades just mid-Saturday). Time-overlapping alerts stack into
    # up to two rows, most severe on top; anything unplaceable counts into a
    # "+N" chip at the band's right edge.
    _SEV_COLS = {0: '#B3001B', 1: '#D97700', 2: '#946800'}
    _sev = lambda e: 0 if 'Warning' in e else (1 if 'Watch' in e else 2)
    alerts = get_active_alerts()
    if alerts:
        alerts.sort(key=lambda a: _sev(a['event']))
        t0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        span_hours = 24.0 * 7

        def _x(dt, default):
            if dt is None: return default
            return min(max((dt - t0).total_seconds() / 3600.0 / span_hours, 0.0), 1.0)

        rows = [[], []]; overflow = 0
        for a in alerts:
            x0 = _x(a['onset'], 0.0); x1 = _x(a['ends'], 1.0)
            if x1 - x0 < 0.004: x1 = min(1.0, x0 + 0.004)   # hairline floor
            for r in range(2):
                if all(x1 <= p0 or x0 >= p1 for p0, p1, _ in rows[r]):
                    rows[r].append((x0, x1, a['event'])); break
            else:
                overflow += 1

        nrows = 2 if rows[1] else 1
        ax_band = fig.add_axes([0.0, 0.829, 1.0, 0.021], zorder=9); ax_band.axis('off')
        ax_band.set_xlim(0, 1); ax_band.set_ylim(0, 1)
        for r in range(nrows):
            ry0 = 1.0 - (r + 1) / nrows
            for x0, x1, ev in rows[r]:
                rect = mpatches.Rectangle((x0, ry0), x1 - x0, 1.0 / nrows,
                                          color=_SEV_COLS[_sev(ev)], alpha=0.92, lw=0)
                ax_band.add_patch(rect)
                if x1 - x0 > 0.035:            # too narrow -> color-only sliver
                    txt = ax_band.text((x0 + x1) / 2, ry0 + 0.5 / nrows, ev.upper(),
                                       ha='center', va='center',
                                       fontsize=8 if nrows == 1 else 6, fontweight='bold',
                                       color='white',
                                       path_effects=[pe.withStroke(linewidth=1.8, foreground='black')])
                    txt.set_clip_path(rect)
        if overflow:
            ax_band.text(0.998, 0.5, f"+{overflow}", ha='right', va='center',
                         fontsize=7, fontweight='bold', color='white',
                         path_effects=[pe.withStroke(linewidth=1.8, foreground='black')])

    # --- PANELS ---
    w = 1.0 / 7
    phase_map = {
        "New Moon": "new", "Waxing Crescent": "waxing_crescent", 
        "First Quarter": "first_quarter", "Waxing Gibbous": "waxing_gibbous", 
        "Full Moon": "full", "Waning Gibbous": "waning_gibbous", 
        "Last Quarter": "third_quarter", "Waning Crescent": "waning_crescent"
    }
    
    def get_dynamic_zoom(img_arr, target_height_px):
        if img_arr is None: return 0.1
        current_h = img_arr.shape[0]
        return target_height_px / current_h

    for i, day in enumerate(data):
        # Create the panel and IMMEDIATELY turn off the axis/ticks to remove the 0.0-1.0 marks
        ax = fig.add_axes([i*w, 0.05, w, 0.78])
        ax.axis('off')

        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)

        # Draw background color — slightly translucent so the FrostByte
        # anti-tamper gradient/grain texture bleeds through the panels.
        bg = TODAY_BG_COLOR if i == 0 else PANEL_BG_COLOR
        ax.add_patch(mpatches.Rectangle((0,0), 1, 1, color=bg, alpha=0.82, zorder=0))

        # Day Label & Sun Times
        lbl = datetime.now().strftime("%a").upper() if i == 0 else day['day_label']
        day_img = create_gradient_text_image(lbl, 16, 'ice')
        ax.add_artist(AnnotationBbox(OffsetImage(day_img, zoom=0.5), (0.5, 0.97), frameon=False, zorder=10))
        
        astro_img = create_gradient_text_image(day['astro_text'], 9, 'white')
        ax.add_artist(AnnotationBbox(OffsetImage(astro_img, zoom=0.35), (0.5, 0.92), frameon=False, zorder=10))
        
        # Day Data (High Temp, Icon, POP, Description)
        d_dat = day['day_data']
        y_day_center = 0.75 
        full_text = (d_dat['text'] if d_dat else "") + (day['night_data']['text'] if day['night_data'] else "")
        add_particles(ax, full_text)

        if d_dat:
            h_img = create_gradient_text_image(f"H:{d_dat['temp']}°F", 20, 'hot')
            ax.add_artist(AnnotationBbox(OffsetImage(h_img, zoom=0.5), (0.5, 0.86), frameon=False, zorder=10))
            
            if d_dat['icon_img'] is not None: 
                zoom_val = get_dynamic_zoom(d_dat['icon_img'], 70)
                ax.add_artist(AnnotationBbox(OffsetImage(d_dat['icon_img'], zoom=zoom_val), (0.5, y_day_center), frameon=False, zorder=10))
                add_reflection(ax, d_dat['icon_img'], 0.5, y_day_center)

            if d_dat['pop'] >= 10: 
                pop = create_pop_badge(d_dat['pop'], holographic=True)
                ax.add_artist(AnnotationBbox(OffsetImage(pop, zoom=0.50), (0.78, y_day_center - 0.03), frameon=False, zorder=10))
            
            desc_str = "\n".join(textwrap.wrap((d_dat['text']).upper(), 16)[:2])
            desc_img = create_gradient_text_image(desc_str, 11, 'white')
            ax.add_artist(AnnotationBbox(OffsetImage(desc_img, zoom=0.35), (0.5, 0.65), frameon=False, zorder=10))
            
            # Wind Arrow & Speed
            wspd = str(d_dat['wind_spd']).replace(" mph", "")
            if wspd and wspd != "0":
                 wind_val = 0
                 try: wind_val = WIND_DIRS[d_dat['wind_dir']]
                 except: pass
                 wind_arrow = create_3d_wind_arrow(wind_val)
                 ax.add_artist(AnnotationBbox(OffsetImage(wind_arrow, zoom=0.25), (0.35, 0.58), frameon=False, zorder=10))
                 wind_img = create_gradient_text_image(f"{wspd}", 10, 'white')
                 ax.add_artist(AnnotationBbox(OffsetImage(wind_img, zoom=0.35), (0.60, 0.58), frameon=False, zorder=10))

        # Night Data (Low Temp, Icon, Moon, Description)
        n_dat = day['night_data']
        if n_dat:
            l_img = create_gradient_text_image(f"L:{n_dat['temp']}°F", 16, 'cold')
            ax.add_artist(AnnotationBbox(OffsetImage(l_img, zoom=0.5), (0.5, 0.58), frameon=False, zorder=10))
            
            if n_dat['icon_img'] is not None:
                zoom_val_n = get_dynamic_zoom(n_dat['icon_img'], 70)
                ax.add_artist(AnnotationBbox(OffsetImage(n_dat['icon_img'], zoom=zoom_val_n), (0.5, 0.50), frameon=False, zorder=10))
                add_reflection(ax, n_dat['icon_img'], 0.5, 0.50)

            m_disc, m_ecl = moon_discs[i]
            if m_disc is not None:
                # astro.py glyph: the disc spans ~45% of the 360px canvas, so
                # zoom 0.13 lands ~2x the old wedge icon's on-poster size.
                ax.add_artist(AnnotationBbox(OffsetImage(m_disc, zoom=0.13), (0.85, 0.58), frameon=False, zorder=10))
                if m_ecl:
                    ax.text(0.85, 0.545, "ECLIPSE", fontsize=5.5, color='#FF6A4D',
                            fontweight='bold', ha='center', va='top', zorder=10,
                            transform=ax.transAxes,
                            path_effects=[pe.withStroke(linewidth=1.5, foreground='black')])
            else:
                m_icon = create_moon_icon(phase_map.get(moon_phases[i], "new"))
                ax.add_artist(AnnotationBbox(OffsetImage(m_icon, zoom=0.24), (0.85, 0.58), frameon=False, zorder=10))
            
            desc_img_n = create_gradient_text_image("\n".join(textwrap.wrap((n_dat['text']).upper(), 16)[:2]), 11, 'white')
            ax.add_artist(AnnotationBbox(OffsetImage(desc_img_n, zoom=0.35), (0.5, 0.42), frameon=False, zorder=10))

        # Hourly and Precip Charts
        check_date = (datetime.now() + timedelta(days=i)).date()
        if check_date in hourly_data:
            cx0, cxw = (0.145, 0.815) if i == 0 else (0.05, 0.9)
            try:
                _loc = LocationInfo(LOC_NAME, REGION_NAME, TZ_NAME, float(LAT), float(LON))
                _s = sun(_loc.observer, date=check_date, tzinfo=_loc.timezone)
                night_span = (_s['sunrise'].hour + _s['sunrise'].minute / 60.0,
                              _s['sunset'].hour + _s['sunset'].minute / 60.0)
            except:
                night_span = None
            draw_hourly_curve(ax, hourly_data[check_date]["hours"], hourly_data[check_date]["temps"],
                              dews=hourly_data[check_date]["dew"], night=night_span, x0=cx0, xw=cxw)
            draw_precip_bars(ax, hourly_data[check_date]["precip"], hourly_data[check_date]["hours"],
                             ptype_text=full_text, x0=cx0, xw=cxw)
            
            app_temps = hourly_data[check_date]["app_temp"]
            dews = [d for d in hourly_data[check_date]["dew"] if d is not None]
            if app_temps and dews:
                ax.text(0.35, 0.37, f"Feels: {max(app_temps)}°F", color='#2E64FE', fontsize=7, ha='center', fontweight='bold', path_effects=[pe.withStroke(linewidth=1, foreground='black')], zorder=10)
                ax.text(0.65, 0.37, f"Dew: {int(sum(dews)/len(dews))}°F", color='#00FF00', fontsize=7, ha='center', fontweight='bold', path_effects=[pe.withStroke(linewidth=1, foreground='black')], zorder=10)

        # UV Badge (Today Only)
        if i == 0 and extras.get('uv') and extras.get('uv') > 2:
            uv_badge = create_uv_badge(extras['uv'])
            if uv_badge is not None: 
                ax.add_artist(AnnotationBbox(OffsetImage(uv_badge, zoom=0.25), (0.15, 0.88), frameon=False, zorder=10))
        
        # DRAW SEPARATOR LINE: Draws a thin line between every panel except the first
        if i > 0: 
            ax.plot([0, 0], [0.05, 0.95], color='#444444', lw=1, zorder=2, transform=ax.transAxes)

    # --- FrostByte chrome: quiet credit + anti-tamper bg ---
    try:
        fig.text(0.99, 0.006, "created by: Evan J. Lane",
                 ha='right', va='bottom', fontsize=8, color='#9AA0A6', zorder=50)
    except Exception:
        pass
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)

    # Dual-save, the way every other state product saves: a timestamped copy in
    # the dated folder that nothing ever overwrites, and a stable copy at the
    # product's top level that always points at the latest poster. This wrote
    # one un-stamped file in the dated folder, so the morning poster and the
    # afternoon reissue were the same name on the same day and the second one
    # silently replaced the first.
    out_dir = fb_paths.output_dir("city7day")
    ts = datetime.now().strftime('%Y-%m-%d_%H%M%S')
    # No bbox_inches='tight': the tight pass expands the saved image past the
    # figure canvas (edge tick labels poke out) and paints that ring with the
    # flat facecolor, so the anti-tamper texture visibly stopped short of the
    # borders. The layout is full-bleed by design — save the exact canvas.
    _buf = io.BytesIO()
    plt.savefig(_buf, format='png', dpi=130, facecolor=fig.get_facecolor())
    _png = _buf.getvalue()
    # One render, written twice -- the same bytes, so the archive copy and the
    # latest copy can never disagree.
    with open(os.path.join(out_dir, f"{CITY_KEY}_7day_{ts}.png"), 'wb') as f:
        f.write(_png)
    path = os.path.join(os.path.dirname(out_dir), f"{CITY_KEY}_7day.png")
    with open(path, 'wb') as f:
        f.write(_png)
    print(f"✅ Saved: {path}")
    plt.close()

    # --- Optional AI forecast discussion (--discussion) ---------------------
    # Handed the data THIS run just rendered, not a fresh fetch: NWS reissues
    # every few hours, so a re-fetching discussion can contradict the poster
    # sitting beside it on the timeline. Never fatal — the poster is the
    # product, the discussion is a bonus.
    if want_discussion:
        try:
            import city_discussion
            import fb_progress
            # The discussion is the TAIL of this job, so squeeze its own 0-1
            # narration into the back half of the bar — otherwise its first
            # step yanks the job card back to 10% after the poster already
            # saved. Its terminal lines are unaffected.
            fb_progress.span(0.5, 1.0)
            payload = city_discussion.build_payload(
                CITIES[CITY_KEY], data, hourly=hourly_data, alerts=alerts,
                metar=live_now, extras=extras)
            city_discussion.run(payload, card=discussion_card,
                                backend=discussion_engine,
                                model_id=discussion_model)
        except Exception as e:
            print(f"Forecast discussion skipped ({type(e).__name__}: {e})")

if __name__ == "__main__":
    if "--city" in _sys.argv:
        want = _sys.argv[_sys.argv.index("--city") + 1].lower()
        if want not in CITIES:
            raise SystemExit(f"Unknown city '{want}' — choices: {', '.join(CITIES)}")
        _apply_city(want)
    want_discussion = "--discussion" in _sys.argv
    discussion_card = "both"
    if "--card" in _sys.argv:
        discussion_card = _sys.argv[_sys.argv.index("--card") + 1].lower()
    # Which engine writes the discussion, forwarded to city_discussion.run.
    # "auto" is the same as not asking, so it collapses to None.
    if "--engine" in _sys.argv:
        _eng = _sys.argv[_sys.argv.index("--engine") + 1].lower()
        discussion_engine = None if _eng == "auto" else _eng
    if "--model" in _sys.argv:
        discussion_model = _sys.argv[_sys.argv.index("--model") + 1]
    print(f"FrostByte City 7-Day: {CITY_TITLE}")
    draw_full_graphic()