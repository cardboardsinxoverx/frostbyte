import datetime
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
import fb_banner        # opt-in broadcast banner (FB_BANNER_THEME=1)
import fb_point_sounding   # a lat,lon in the station slot -> gridded column
# --- end FrostByte paths ---
import pytz
import requests
import random
import matplotlib.pyplot as plt
import matplotlib
matplotlib.use('Agg') # Keep 'Agg' backend for non-GUI thread
import matplotlib.patheffects as pe
import matplotlib.transforms as mtransforms
import matplotlib.ticker as ticker
import sharppy.sharptab.profile as profile
import sharppy.sharptab.params as params
import sharppy.sharptab.winds as winds
import sharppy.sharptab.interp as interp
import sharppy.sharptab.utils as sharp_utils
import sharppy.sharptab.thermo as thermo
from sharppy.databases import sars as sars_db
from metpy.units import units
import mplcursors
# FrostByte anti-tamper dynamic background (guarded; never fatal).
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

# --- APPLYING FROSTBYTE THEME GLOBALS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
GRIDLINE_COLOR = '#3932A0'
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

# Force Matplotlib global parameters for the dark theme
plt.rcParams.update({
    'text.color': 'white',
    'axes.labelcolor': 'white',
    'xtick.color': 'white',
    'ytick.color': 'white',
    'axes.edgecolor': 'white',
    'figure.facecolor': FIG_BG_COLOR,
    'axes.facecolor': AXES_BG_COLOR
})
# --- END THEME SETTINGS ---

# =================================================================
# --- FROSTBYTE GLASSY THEME EXTENSION ---
# Frosted-glass panels, glossy "gel" gradient bars and a TV-style
# broadcast header, in the spirit of the GA WX map but tuned for the
# dark FROSTBYTE sounding palette.
# =================================================================
import colorsys
import matplotlib.colors as mcolors
from matplotlib.patches import FancyBboxPatch
from io import BytesIO, StringIO
import tempfile
from PIL import Image as PILImage

GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL   = '#222A35'   # Cool dark slate for the frosted body
GLASS_ALPHA  = 0.62        # Frosted translucency
GLASS_SHINE  = 0.10        # Strength of the top sheen


def _glossy_gradient(base_color, n_points=256):
    """Build a vertical 'hard gel' gradient (bright reflection top -> base ->
    dark horizon -> soft reflective bottom). Returns an (n, 1, 3) image array
    so imshow renders it as horizontal bands from top to bottom."""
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
                    alpha=GLASS_ALPHA, radius=0.012, zorder=18, shine=True, rim=True):
    """Draw a frosted-glass rounded panel using figure-level artists so it
    layers cleanly with existing zorder-ordered figtext/HUD elements.

    Pass a low zorder (e.g. 1) to sit *behind* grid lines and labels, or a
    high zorder (e.g. 20) to back a floating HUD whose text is drawn above it.
    Set rim=False to keep the frosted body but drop the cyan outline / top
    highlight (e.g. when interior grid lines carry the accent instead)."""
    # Soft drop shadow (offset down/right)
    fig.add_artist(FancyBboxPatch(
        (x + 0.0015, y - 0.0020), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor='black', edgecolor='none', alpha=0.30,
        transform=fig.transFigure, zorder=zorder - 0.2, clip_on=False))
    # Frosted body
    fig.add_artist(FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fill, edgecolor='none', alpha=alpha,
        transform=fig.transFigure, zorder=zorder, clip_on=False))
    # Upper sheen band ("glass" reflection)
    if shine:
        fig.add_artist(FancyBboxPatch(
            (x + radius * 0.4, y + h * 0.5), max(w - radius * 0.8, 0.001), h * 0.46,
            boxstyle=f"round,pad=0,rounding_size={radius * 0.7}",
            facecolor='white', edgecolor='none', alpha=GLASS_SHINE,
            transform=fig.transFigure, zorder=zorder + 0.1, clip_on=False))
    # Bright accent rim
    if rim:
        fig.add_artist(FancyBboxPatch(
            (x, y), w, h,
            boxstyle=f"round,pad=0,rounding_size={radius}",
            facecolor='none', edgecolor=accent, linewidth=1.6, alpha=0.9,
            transform=fig.transFigure, zorder=zorder + 0.2, clip_on=False))
        # Thin top highlight line
        fig.add_artist(plt.Line2D(
            [x + radius, x + w - radius], [y + h - 0.0010, y + h - 0.0010],
            color='white', alpha=0.28, linewidth=1.0,
            transform=fig.transFigure, zorder=zorder + 0.25, clip_on=False))


def draw_banner_flush(fig, main_title, sub_title, stamp=None,
                      accent=GLASS_ACCENT, h_in=None, lite_span=None):
    """Broadcast banner across the TOP of the finished Skew-T image.

    Call AFTER reframe_to_content: that bakes the content's tight bbox into
    [0,1], so growing the figure by `h_in` here opens an empty band that the
    banner fills edge to edge, flush with the top of the product and touching
    nothing below it. The save then writes the whole figure (no tight bbox) so
    those edges survive to the PNG.

    Height defaults to fb_banner's width-proportional size, so this ~30-inch
    canvas wears the same-looking banner as an 18-inch map rather than a ribbon
    half the apparent size.

    The minimal look grows the canvas only by the band its one row needs
    (LITE_BAND of the FINISHED height), not by the plate's height: the plate's
    inch-and-a-half left an empty strip under the row (Evan, 2026-09-21: "get
    rid of the extra background space at the top of the image"). It carries
    FROSTBYTE on a second blue row, as the maps do. `lite_span` is the row's
    (left, right) in figure fractions -- the Skew-T's left edge through the
    hodograph's right (Evan, 2026-09-21: "flush with the right edge of the
    hodograph"); None spans the figure."""
    if fb_banner.lite():
        h0 = float(fig.get_size_inches()[1]) or 1.0
        fb_banner.make_room_on_top(
            fig, fb_banner.LITE_BAND * h0 / (1.0 - fb_banner.LITE_BAND))
        left, right = lite_span or (0.0, 1.0)
        fb_banner.draw_lite_banner(fig, main_title, sub_title, left, right,
                                   stamp=stamp, accent=accent, top=1.0,
                                   brand=fb_banner.LITE_BRAND, exact_span=True)
        return
    if h_in is None:
        h_in = fb_banner.default_h_in(fig)
    fb_banner.make_room_on_top(fig, h_in)
    fb_banner.draw_banner(fig, main_title, sub_title, 0.0, 1.0, top=1.0,
                          stamp=stamp, icon=load_badge_icon(), accent=accent,
                          h_in=h_in)


def draw_glass_header(fig, main_title, sub_title, accent=GLASS_ACCENT, stamp=None):
    """TV-style glossy header: a glassy gradient title bar with an accent rim.
    The location now rides in `sub_title` (e.g. "Atlanta, GA - FFC - <time>"),
    so the old right-hand location badge is gone; the FrostByte emblem sits in
    that top-right corner instead (falling back to a drawn gel badge if the
    emblem icon can't be loaded).

    Under FB_BANNER_THEME=1 this hands off to the state maps' broadcast banner
    (fb_banner), which carries the emblem in a left-hand bezel and puts `stamp`
    — the sounding's OFFICIAL time (its launch cycle, or the model run behind a
    BUFKIT forecast profile) — in the right-hand chip."""
    # --- Main title bar. Its height matches the emblem's so the bar's top edge
    # is level with the top of the emblem to its right (both share bottom `by`). ---
    bx, by, bw, bh = 0.02, 0.970, 0.90, 0.078
    if fb_banner.banner_enabled():
        # The banner is drawn LATER (draw_banner_flush, after reframe_to_content
        # has baked the tight bbox into [0,1]) so it can sit flush with the top
        # of the finished image and span its full width. Drawing it here would
        # send it through the reframe, which insets it by the content pad.
        return
    ax_h = fig.add_axes([bx, by, bw, bh], zorder=30)
    ax_h.set_axis_off(); ax_h.set_xlim(0, 1); ax_h.set_ylim(0, 1)
    im = ax_h.imshow(_glossy_gradient('#11314d'), aspect='auto', extent=[0, 1, 0, 1], zorder=1)
    clip = FancyBboxPatch((0.0, 0.0), 1.0, 1.0, boxstyle="round,pad=0,rounding_size=0.07",
                          transform=ax_h.transAxes, facecolor='none', edgecolor='none')
    ax_h.add_patch(clip); im.set_clip_path(clip)
    ax_h.plot([0.02, 0.98], [0.93, 0.93], color='white', alpha=0.45, lw=1.2,
              transform=ax_h.transAxes, zorder=3)
    ax_h.add_patch(FancyBboxPatch((0.003, 0.04), 0.994, 0.92, boxstyle="round,pad=0,rounding_size=0.07",
                                  transform=ax_h.transAxes, facecolor='none', edgecolor=accent,
                                  linewidth=2.2, zorder=4))
    fig.text(bx + 0.012, by + bh / 2, main_title.upper(), color='white', fontsize=26, fontweight='bold',
             ha='left', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=3, foreground='black')])
    fig.text(bx + bw - 0.012, by + bh / 2, sub_title, color='#BFEFFF', fontsize=15, fontweight='bold',
             ha='right', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])
    # Byline nested just below the title bar, right edge aligned to the bar's right edge.
    fig.text(bx + bw, by - 0.006, "created by: Evan J. Lane", color='#9AA0A6', fontsize=9,
             ha='right', va='top', zorder=33)

    # --- FrostByte emblem in the old badge corner (bottom aligned to the bar) ---
    emblem_left = draw_frostbyte_icon(fig, x_right=0.982, y_bottom=by, size_frac=0.078, show_credit=False)
    if emblem_left is None:
        # Emblem unavailable -> fall back to a compact square glossy "FB" gel badge
        # that occupies the SAME footprint as the emblem, so it never collides with
        # the right-aligned sub-title.
        fig_w_in, fig_h_in = fig.get_size_inches()
        cw = (0.078 * fig_h_in) / fig_w_in           # square in inches, == emblem width
        cx = 0.982 - cw
        ax_b = fig.add_axes([cx, by, cw, 0.078], zorder=30)
        ax_b.set_axis_off(); ax_b.set_xlim(0, 1); ax_b.set_ylim(0, 1)
        im_b = ax_b.imshow(_glossy_gradient(accent), aspect='auto', extent=[0, 1, 0, 1], zorder=1)
        clip_b = FancyBboxPatch((0.0, 0.0), 1.0, 1.0, boxstyle="round,pad=0,rounding_size=0.12",
                                transform=ax_b.transAxes, facecolor='none', edgecolor='none')
        ax_b.add_patch(clip_b); im_b.set_clip_path(clip_b)
        ax_b.add_patch(FancyBboxPatch((0.02, 0.02), 0.96, 0.96, boxstyle="round,pad=0,rounding_size=0.12",
                                      transform=ax_b.transAxes, facecolor='none', edgecolor='white',
                                      linewidth=2.0, zorder=4))
        ax_b.text(0.5, 0.5, "FB", color='white', fontsize=24, fontweight='bold',
                  ha='center', va='center', zorder=5, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])


# =================================================================
# --- FROSTBYTE EMBLEM BADGE (ported from tropical_wpac.py) ---
# Rasterizes the FrostByte SVG emblem (with a same-named .png / cairosvg /
# ImageMagick fallback chain) and drops it into the header's top-right corner.
# =================================================================
ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
FROSTBYTE_ICON = os.path.join(ICON_DIR, 'frostbyte_metoc_icon.svg')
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
            logger.debug(f"badge: {why} failed ({e}).")
            return
        if cand is None:
            return
        if _icon_looks_valid(cand):
            arr = cand
        else:
            logger.debug(f"badge: {why} produced a degenerate (likely all-dark) "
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
        logger.warning(f"Badge emblem unavailable/garbled for {path}; using the drawn "
                       f"FROSTBYTE banner. For the emblem, install librsvg2-bin and run "
                       f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None, show_credit=True):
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
    # Tiny, unobtrusive credit just LEFT of the badge, vertically centered on it.
    if show_credit:
        try:
            fig.text(x0 - 0.006, y_bottom + size_frac / 2.0, "created by: Evan J. Lane",
                     ha='right', va='center', fontsize=8, color='#9AA0A6', zorder=34)
        except Exception:
            pass
    return x0


def style_axes_blue_border(ax, accent=GLASS_ACCENT, lw=2.0):
    """Recolor an axes' own border (its four spines) from the default white to the
    FrostByte cyan 'blue-theme' line, matching the map frame in tropical_wpac.py.
    Tick marks and labels are left white for readability; only the frame changes."""
    if ax is None:
        return
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_edgecolor(accent)
        spine.set_linewidth(lw)
# --- END FROSTBYTE GLASSY THEME EXTENSION ---

import metpy.calc as mpcalc
from metpy.plots import SkewT, Hodograph
from metpy.units import units
from matplotlib.patches import Rectangle
from metpy.plots.wx_symbols import sky_cover
from metpy.plots import add_metpy_logo
from matplotlib.cm import ScalarMappable
from scipy.interpolate import interp1d
import numpy as np
# Compat shim: restore the numpy scalar-type aliases removed in NumPy >= 1.24.
# Legacy SHARPpy (e.g. databases/pwv.py, used by the convective profile that
# powers the SARS analog search) still references np.float/np.int/etc. These were
# only aliases for the Python builtins, so restoring them is behavior-preserving.
# The hasattr probe itself must run with FutureWarning muted: numpy's __getattr__
# emits one for np.object/np.str ("will be defined as the corresponding scalar")
# before raising the AttributeError that hasattr turns into False.
import warnings
for _alias, _builtin in (('float', float), ('int', int), ('bool', bool), ('object', object), ('str', str)):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', FutureWarning)
        _present = hasattr(np, _alias)
    if not _present:
        setattr(np, _alias, _builtin)

# --- Warning hygiene for SHARPpy internals (message-anchored, nothing else) ---
# SHARPpy profiles are masked arrays by design (masked = missing level), and its
# interp.generic_interp_pres/_hght feed them straight through np.interp, relying
# on the masked->nan coercion numpy narrates here; SHARPpy re-masks the nans on
# the way out, so the conversion is the intended behavior, not a data problem.
warnings.filterwarnings('ignore', message=r'Warning: converting a masked element to nan\.')
# sharppy.databases.sars loads its hail/supercell databases with np.loadtxt;
# the files contain a blank line 2, which numpy >= 1.23 flags against its
# internal 50000-row read chunk. Harmless, and outside this script's control.
warnings.filterwarnings('ignore', message=r'Input line \d+ contained no data')
import pandas as pd
from matplotlib.colors import Normalize, LinearSegmentedColormap
from siphon.simplewebservice.wyoming import WyomingUpperAir
# Iowa State / IEM RAOB archive — used as a fallback when Wyoming hasn't
# ingested the latest cycle yet (IEM reads the same near-real-time NWS feed
# that SPC does, and also carries special/off-hour soundings).
try:
    from siphon.simplewebservice.iastate import IAStateUpperAir
    _IEM_AVAILABLE = True
except Exception:
    IAStateUpperAir = None
    _IEM_AVAILABLE = False
from matplotlib.collections import LineCollection
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
import asyncio
import logging
import pint
import re

# Configure logging (will print to your GUI's terminal)
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Station tables
#
# Three networks feed this module, and they are not the same set:
#
#   skewt_raob_sites.RAOB_SITES      the OBSERVED network — the sites that
#                                    actually launch a balloon. Only these can
#                                    answer an observed request.
#   skewt_fcst_sites.FORECAST_SITES  ~1300 BUFKIT model-profile sites.
#   EXTRA_BUFKIT_SITES               airports that predate that table (below).
#
# STATIONS is the UNION of all three: every code the module can plot something
# for, and the coordinate lookup the analysis search and the plot header read.
# It is deliberately NOT the observed network — for years it was treated as
# one, which is how the map picker came to offer HOU, LAX, ORD and DFW as
# sounding sites. None of those has ever flown a radiosonde; the balloons near
# them go up at LCH, NKX, ILX and FWD, under codes STATIONS did not even have.
# Anything asking "is there an observed sounding here?" wants skewt_raob_sites.
# ---------------------------------------------------------------------------

# Airports that are BUFKIT sites but not radiosonde sites. They were in the old
# hand-typed STATIONS dict, and scripts/gen_skewt_fcst_sites.py skips any code
# already present in skewt.py — so they never made it into FORECAST_SITES and
# have to stay here or their model soundings stop resolving.
# {code: (lat, lon, place, bufkit id)}; the id is '' where NCEP writes no
# file for the site, which leaves the coordinate usable for the analysis
# search — it borrows the nearest site that does have one — without promising
# a direct forecast fetch that would 404. The old table pointed EET and VQQ at
# KBMX and KCRG, neither of which is a BUFKIT id; their own KEET and KVQQ are.
EXTRA_BUFKIT_SITES = {
    'ASH': (42.78, -71.51, 'Nashua, NH', ''),        # no BUFKIT file
    'AUS': (30.19, -97.67, 'Austin, TX', 'KAUS'),
    'BOS': (42.36, -71.01, 'Boston, MA', 'KBOS'),
    'DEN': (39.86, -104.67, 'Denver, CO', 'KDEN'),
    'DFW': (32.90, -97.04, 'Dallas, TX', 'KDFW'),
    'EET': (33.17, -86.77, 'Alabaster, AL', 'KEET'),
    'ELP': (31.81, -106.38, 'El Paso, TX', 'KELP'),
    'GGG': (32.38, -94.71, 'Longview, TX', 'KGGG'),
    'GPT': (30.41, -89.07, 'Gulfport, MS', 'KGPT'),
    'HOU': (29.65, -95.28, 'Houston, TX', 'KHOU'),
    'IND': (39.72, -86.29, 'Indianapolis, IN', 'KIND'),
    'JFK': (40.64, -73.78, 'New York, NY', 'KJFK'),
    'LAS': (36.08, -115.15, 'Las Vegas, NV', 'KLAS'),
    'LAX': (33.94, -118.41, 'Los Angeles, CA', 'KLAX'),
    'LBB': (33.66, -101.82, 'Lubbock, TX', 'KLBB'),
    'MIA': (25.79, -80.29, 'Miami, FL', 'KMIA'),
    'MSP': (44.88, -93.22, 'Minneapolis, MN', 'KMSP'),
    'OKC': (35.39, -97.60, 'Oklahoma City, OK', 'KOKC'),
    'ORD': (41.98, -87.90, 'Chicago, IL', 'KORD'),
    'PDX': (45.59, -122.60, 'Portland, OR', 'KPDX'),
    'PHL': (39.87, -75.24, 'Philadelphia, PA', 'KPHL'),
    'PHX': (33.43, -112.01, 'Phoenix, AZ', 'KPHX'),
    'RAP': (44.05, -103.21, 'Rapid City, SD', 'KRAP'),
    'SAN': (32.73, -117.19, 'San Diego, CA', 'KSAN'),
    'SAT': (29.53, -98.47, 'San Antonio, TX', 'KSAT'),
    'SEA': (47.45, -122.31, 'Seattle, WA', 'KSEA'),
    'SFO': (37.62, -122.37, 'San Francisco, CA', 'KSFO'),
    'SJT': (31.35, -100.50, 'San Angelo, TX', 'KSJT'),
    'STL': (38.75, -90.37, 'St. Louis, MO', 'KSTL'),
    'TLH': (30.39, -84.35, 'Tallahassee, FL', 'KTLH'),
    'TPA': (27.98, -82.53, 'Tampa, FL', 'KTPA'),
    'TVC': (44.74, -85.58, 'Traverse City, MI', 'KTVC'),
    'VQQ': (30.22, -81.88, 'Cecil Field, FL', 'KVQQ'),
}
# The old table also carried 'TIH' -> 'XTIH' (Perth) and 'FNY' -> 'XFNY'
# (Moscow). Those ids are invented — no feed has ever answered to either — so
# both are gone; Perth is back as YPPH, its real ICAO, in skewt_raob_sites.

# There is no alias table any more. The old one sent FFC to KATL, and OUN, ILX,
# MPX and five others to a K-prefixed id that IEM answers with a 422 — because
# BUFKIT files an airport under its ICAO (KTLH) but an NWS upper-air office
# under its bare code (OUN, FFC, ILX). skewt_raob_sites now records the id each
# site's file is ACTUALLY named, checked against the mtarchive listing, so
# Peachtree City gets Peachtree City's column instead of Atlanta's. A site with
# no model profile anywhere is left unmapped on purpose: fetch_analysis_sounding
# then borrows the nearest one that has a file, which is honest about what it
# did, where a hand-guessed stand-in silently goes stale.

STATIONS = {}           # {code: (lat, lon)} — the union, see above
NWS_STATIONS = {}       # {code: BUFKIT id}
ICAO_LOCATIONS = {}     # {ICAO or BUFKIT id: 'Place, ST'} for the header badge
# {other name the user might type: the code the tables above are keyed by}.
# The tables key on the bare code (FFC), but the ICAO of the launch site (KFFC)
# and SPC's file name (KEY for Key West) are just as reasonable to type, and
# the fetch already accepts all three — skewt_raob_sites.idents() hands each
# feed the name it wants. Without this index everything that then LOOKS the
# station up misses: the coordinates on the title, the place on the header
# badge, the analysis search radius.
STATION_ALIASES = {}

for _code, (_lat, _lon, _place, _bid) in EXTRA_BUFKIT_SITES.items():
    STATIONS[_code] = (_lat, _lon)
    if _bid:
        NWS_STATIONS[_code] = _bid
        ICAO_LOCATIONS[_bid] = _place
        STATION_ALIASES[_bid] = _code           # KPDX -> PDX

# The observed network. Its coordinates are the LAUNCH point and win over the
# airport ones above wherever a code appears in both — the header badge, the
# analysis search radius and the map dot all want where the balloon left the
# ground, not where the airliners are.
try:
    import skewt_raob_sites
    RAOB_SITES = skewt_raob_sites.RAOB_SITES
    for _code, _row in RAOB_SITES.items():
        STATIONS[_code] = (_row[0], _row[1])
        ICAO_LOCATIONS[_row[3]] = _row[2]
        # The launch site's ICAO and SPC's file name, both pointing back at the
        # key. Plain assignment for the ICAO so a radiosonde site wins over an
        # airport of the same name, the way its coordinates do just above;
        # setdefault for the SPC id, which is usually the ICAO minus its K and
        # so collides with a bare code that is already somebody else's key.
        STATION_ALIASES[_row[3]] = _code                    # KFFC -> FFC
        if _row[5]:
            STATION_ALIASES.setdefault(_row[5], _code)      # KEY  -> EYW
        _bid = _row[7]
        if _bid:
            NWS_STATIONS[_code] = _bid
            ICAO_LOCATIONS.setdefault(_bid, _row[2])
except Exception as _e:                                   # optional companion
    skewt_raob_sites = None
    RAOB_SITES = {}
    logger.warning(f"skewt_raob_sites unavailable, observed sites limited: {_e}")

# Model forecast profiles exist for a far wider set: NCEP writes a BUFKIT
# sounding for every NWS BUFR site, ~1300 of which resolve to a real ICAO. That
# table lives in skewt_fcst_sites.py (it would drown this file) and is folded in
# here; existing entries always win, so nothing above is overwritten.
try:
    import skewt_fcst_sites
    skewt_fcst_sites.merge_into(STATIONS, NWS_STATIONS, ICAO_LOCATIONS)
    FORECAST_ONLY = set(skewt_fcst_sites.FORECAST_SITES) - set(RAOB_SITES)
except Exception as _e:                                   # optional companion
    skewt_fcst_sites = None
    FORECAST_ONLY = set()
    logger.warning(f"skewt_fcst_sites unavailable, forecast sites limited: {_e}")


def resolve_cycle(hour, now=None):
    """The most recent synoptic cycle at `hour`: today's if it has already
    happened, yesterday's if not. Lives in skewt_avail so the GUI's map picker
    — which greys the sites that didn't fly at the selected hour — resolves
    "12Z" to exactly the balloon this module will go and fetch. Reimplemented
    here only for the case where that companion module is missing."""
    try:
        import skewt_avail
        return skewt_avail.resolve_cycle(hour, now)
    except Exception:                                     # noqa: BLE001
        now = now or datetime.datetime.now(pytz.UTC)
        cycle = now.replace(hour=int(hour) % 24, minute=0, second=0,
                            microsecond=0)
        return cycle - datetime.timedelta(days=1) if cycle > now else cycle


def canonical_station(station_code):
    """The key STATIONS / RAOB_SITES are actually keyed by, for whichever of a
    station's names the user typed.

    `$skewt KFFC 12Z` fetches fine — idents() hands SPC the 'FFC' it wants —
    but every TABLE lookup downstream was still being done with the string the
    user typed, and KFFC is not a key. That is how a sounding ended up titled
    "Latitude: nan, Longitude: nan" while plotting Peachtree City's balloon
    perfectly well. Resolution order:

      the code as typed -> the alias index (launch ICAO, SPC id) -> the same
      bare-code/K-ICAO surgery idents() falls back to, tried both ways

    Returns the code unchanged when nothing resolves, so callers can keep
    using it as a label."""
    sc = str(station_code).strip().upper()
    if sc in STATIONS:
        return sc
    alias = STATION_ALIASES.get(sc)
    if alias:
        return alias
    # Not in any table: guess the way idents() does. Right for a US airport,
    # wrong for everything else — which is what the tables above are for.
    guess = sc[1:] if (len(sc) == 4 and sc.startswith("K")) else f"K{sc}"
    if guess in STATIONS:
        return guess
    return sc


def station_coordinates(station_code, df=None):
    """(lat, lon) for a station, or (None, None) when nothing knows.

    Never NaN. The old inline lookup fell back to `df.get('latitude',
    [np.nan])[0]`, which yields NaN for every source but Wyoming (SPC and IEM
    send levels only), and NaN then rode all the way onto the saved PNG. A
    station we cannot place is a fact worth representing honestly, so callers
    get None and drop the clause instead of printing it.

    `df` is the fetched sounding, checked last: Wyoming's page carries the
    launch point in its header, and for an international site that no table
    here has ever heard of, that is the only coordinate in the building."""
    row = STATIONS.get(canonical_station(station_code))
    if row:
        try:
            lat, lon = float(row[0]), float(row[1])
            if np.isfinite(lat) and np.isfinite(lon):
                return lat, lon
        except (TypeError, ValueError):
            pass
    if df is not None:
        try:
            lat = float(df['latitude'].iloc[0])
            lon = float(df['longitude'].iloc[0])
            if np.isfinite(lat) and np.isfinite(lon):
                return lat, lon
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    logger.warning(f"No coordinates for station {station_code}; "
                   f"the plot will omit them.")
    return None, None


def diagram_title(station_lat, station_lon):
    """The Skew-T axes title, with the coordinates appended only when there are
    coordinates. A station nothing could place used to print "Latitude: nan,
    Longitude: nan" — onto the axes, and from there onto the saved PNG. NaN is
    checked as well as None: station_coordinates never returns one, but this is
    the single place that decides whether the clause is printable."""
    try:
        ok = (station_lat is not None and station_lon is not None
              and np.isfinite(float(station_lat)) and np.isfinite(float(station_lon)))
    except (TypeError, ValueError):
        ok = False
    if not ok:
        return 'Skew-T Log-P Diagram'
    return (f'Skew-T Log-P Diagram - Latitude: {station_lat:.2f}, '
            f'Longitude: {station_lon:.2f}')


def station_location_label(station_code):
    """Return a recognizable place name for the header badge.

    A radiosonde site answers with where the BALLOON goes up, not where its
    BUFKIT stand-in is: FFC is Peachtree City even though its model profile is
    borrowed from Atlanta. Everything else falls back to the BUFKIT id's place,
    then the id itself, then the raw code."""
    station_code = canonical_station(station_code)
    row = RAOB_SITES.get(station_code)
    if row:
        return row[2]
    icao = NWS_STATIONS.get(station_code)
    if icao and icao in ICAO_LOCATIONS:
        return ICAO_LOCATIONS[icao]
    extra = EXTRA_BUFKIT_SITES.get(station_code)
    if extra:                      # a site with no BUFKIT id still has a place
        return extra[2]
    return icao if icao else station_code

# NOTE: the per-run output dir is resolved at SAVE time in generate_skewt_plot
# with an explicit 'skewt' product rather than by fb_paths.output_dir()'s
# __main__ inference, so the PNG files under skewt/ for whoever calls the
# function — the GUI runs this as a subprocess, but anything importing it
# would otherwise land its sounding under its own name.

def parse_bufkit_text(bufkit_text, forecast_hour):
    lines = bufkit_text.splitlines()
    model_run = None
    
    for line in lines:
        if 'TIME =' in line:
            match = re.search(r'TIME =\s*(\d{6}/\d{4})', line)
            if match:
                time_str = match.group(1)
                try:
                    model_run = datetime.datetime.strptime(time_str, "%y%m%d/%H%M").replace(tzinfo=pytz.UTC)
                    break
                except ValueError:
                    continue
                    
    if not model_run:
        raise ValueError("Could not find a valid model run time in BUFKIT file.")
        
    profile_starts = []
    for i, line in enumerate(lines):
        if 'STIM =' in line:
            try:
                stim = int(line.split('=')[1].strip())
                profile_starts.append((stim, i))
            except (IndexError, ValueError):
                continue
                
    if not profile_starts:
        raise ValueError("No valid STIM entries found in BUFKIT file.")
        
    closest_stim, start_idx = min(profile_starts, key=lambda x: abs(x[0] - forecast_hour))
    valid_time = model_run + datetime.timedelta(hours=closest_stim)
    
    end_idx = len(lines)
    for stim, idx in profile_starts:
        if idx > start_idx:
            end_idx = idx
            break
            
    profile_lines = lines[start_idx:end_idx]
    data_start = None
    
    for i, line in enumerate(profile_lines):
        if line.strip().startswith('PRES'):
            data_start = i
            break
            
    if data_start is None:
        raise ValueError(f"No sounding data found for forecast hour {closest_stim}.")
        
    header = profile_lines[data_start].split()
    data_lines = [line.split() for line in profile_lines[data_start + 1:] if line.strip() and not line.startswith('%')]
    
    if not data_lines:
        raise ValueError(f"No data rows found for forecast hour {closest_stim}.")
        
    header_len = len(header)
    valid_data_lines = [line for line in data_lines if len(line) == header_len]
    
    if not valid_data_lines:
        raise ValueError(f"No valid data lines found for forecast hour {closest_stim} with {header_len} columns.")
        
    df = pd.DataFrame(valid_data_lines, columns=header)
    df = df.apply(pd.to_numeric, errors='coerce')
    
    return df, valid_time

# Per-model BUFKIT file layout on the two raw-file mirrors. Both are
# <root>/<cycle>/<prefix>_<site>.buf, but the dir and prefix spellings differ
# between them (MTArchive calls the NAM nest nam4km, Penn State calls it
# namnest), so each carries its own pair:
#   {mtarchive dir}, {mtarchive prefix}, {psu dir}, {psu prefix}, {cycle hours}
# The stride matters for the cycle walk-back: GFS/NAM run 4x/day, RAP and the
# HRRR run hourly.
BUFKIT_LAYOUT = {
    'gfs':  ('gfs', 'gfs3', 'GFS', 'gfs3', 6),
    'gfsm': ('gfs', 'gfs3', 'GFS', 'gfs3', 6),
    'nam':  ('nam', 'nam', 'NAM', 'nam', 6),
    'namm': ('nam4km', 'nam4km', 'NAMNEST', 'namnest', 6),
    'rap':  ('rap', 'rap', 'RAP', 'rap', 1),
    'hrrr': ('hrrr', 'hrrr', 'HRRR', 'hrrr', 1),
}


def hydrostatic_heights(pressure_hpa, tmpc, dwpc):
    """Geopotential heights derived from the sounding's own thermal structure.

    BUFKIT text as the IEM webservice serves it carries PRES/TMPC/TMWC/DWPC/
    THTE/DRCT/SKNT/OMEG and **no height column**, so heights have to be derived.
    Doing that from the standard atmosphere is materially wrong for every
    layer-depth quantity built on top of them — 0-1/0-6 km bulk shear, storm-
    relative helicity, the 0-500 m vector behind the critical angle, LCL and EL
    heights AGL. Measured on a 96F / 77F-dewpoint Georgia profile, the standard
    atmosphere runs ~370 m short by 480 hPa, so a "0-6 km" shear was really
    being measured over 6.4 km.

    Integrating the hypsometric equation over the profile's own virtual
    temperature fixes that with no extra data:

        dz = (Rd * Tv_bar / g) * ln(p_bottom / p_top)

    The MSL datum is anchored to the standard height of the surface pressure.
    That anchor is arbitrary, and harmless: everything downstream uses height
    DIFFERENCES or AGL (`z - z[0]`).

    Returns a metres array, or None if the calculation fails — callers should
    fall back to `pressure_to_height_std` rather than losing the profile.
    """
    try:
        p = np.asarray(pressure_hpa, dtype=float)
        if p.size < 2:
            return None
        pq = p * units.hPa
        w = mpcalc.saturation_mixing_ratio(pq, np.asarray(dwpc, dtype=float) * units.degC)
        tv = mpcalc.virtual_temperature(
            np.asarray(tmpc, dtype=float) * units.degC, w).to('K').magnitude
        Rd, g = 287.047, 9.80665
        z = np.empty(p.size, dtype=float)
        z[0] = mpcalc.pressure_to_height_std(pq[0]).to('m').magnitude
        for k in range(1, p.size):
            z[k] = z[k - 1] + (Rd * 0.5 * (tv[k] + tv[k - 1]) / g) * np.log(p[k - 1] / p[k])
        if not np.all(np.isfinite(z)):
            return None
        return z
    except Exception as e:                            # noqa: BLE001
        logger.debug(f"hydrostatic heights failed: {e}")
        return None


def bufkit_run_time(text):
    """The model run stamped in a BUFKIT file's `TIME = yymmdd/hhmm` line."""
    m = re.search(r'TIME\s*=\s*(\d{6})/(\d{2})\d{2}', text)
    if not m:
        return None
    try:
        return datetime.datetime.strptime(m.group(1) + m.group(2),
                                          "%y%m%d%H").replace(tzinfo=pytz.UTC)
    except ValueError:
        return None


async def fetch_bufkit_file_async(site_id, model_lower, cycles_back=6):
    """Pull a raw BUFKIT file straight from the mirrors, newest cycle first.

    This is the wide net behind the IEM webservice: MTArchive carries a .buf
    for every site NCEP writes (~2200 of them), whereas the IEM API only
    answers for the subset in its own station table — so a perfectly valid
    site like AKO 422s there while gfs3_ako.buf sits on the mirror. Returns
    the file text or None."""
    import urllib.request
    layout = BUFKIT_LAYOUT.get(model_lower)
    if not layout:
        return None
    sub, prefix, psu_sub, psu_prefix, stride = layout
    sid = site_id.lower()
    utc_now = datetime.datetime.now(pytz.UTC)
    # Snap to the model's cycle grid, then step back one cycle at a time.
    anchor = utc_now.replace(minute=0, second=0, microsecond=0)
    anchor -= datetime.timedelta(hours=anchor.hour % stride)

    for step in range(cycles_back):
        cycle_time = anchor - datetime.timedelta(hours=step * stride)
        cycle_str = f"{cycle_time.hour:02d}"
        date_path = cycle_time.strftime("%Y/%m/%d")

        url = (f"https://mtarchive.geol.iastate.edu/{date_path}/bufkit/"
               f"{cycle_str}/{sub}/{prefix}_{sid}.buf")
        try:
            response = await asyncio.to_thread(requests.get, url, timeout=8)
            if response.status_code == 200 and 'TIME =' in response.text:
                return response.text
        except Exception:
            pass

        # Penn State's tree is cycle-only — no date — so the hourly models keep
        # 24 rolling dirs and "10" means YESTERDAY's 10Z until today's run
        # lands. Fetching blind there silently hands back a day-old sounding,
        # so the run stamp inside the file has to match the cycle we asked for.
        ftp_url = (f"ftp://ftp.meteo.psu.edu/pub/bufkit/{psu_sub}/"
                   f"{cycle_str}/{psu_prefix}_{sid}.buf")
        try:
            def fetch_ftp():
                req = urllib.request.Request(ftp_url)
                with urllib.request.urlopen(req, timeout=6) as resp:
                    return resp.read().decode('utf-8', errors='replace')
            text = await asyncio.to_thread(fetch_ftp)
            if bufkit_run_time(text) == cycle_time:
                return text
        except Exception:
            pass

    return None


async def fetch_bufkit_data_async(station_code, model, forecast_hour, max_retries=10, retry_delay=2):
    nws_station = NWS_STATIONS.get(station_code)
    if not nws_station:
        # Usually a radiosonde site with no model profile of its own — Rapid
        # City, Upton, Gray. Say what the user can ask for instead rather than
        # substituting silently: the analysis branch is allowed to borrow a
        # neighbour because it reports which site it used, and a forecast
        # labelled UNR that is quietly RAP is a different kind of answer.
        near = nearest_forecast_sites(*STATIONS[station_code][:2], model,
                                      count=2) if station_code in STATIONS else []
        alt = (" Nearest BUFKIT site"
               + ("s: " if len(near) > 1 else ": ")
               + ", ".join(f"{c} ({d:.0f} km)" for c, d in near)
               + ".") if near else ""
        raise ValueError(
            f"{station_code} is a radiosonde site with no {model.upper()} "
            f"BUFKIT profile of its own.{alt}")

    bufkit_text = None
    model_lower = model.lower()

    if skewt_fcst_sites and not skewt_fcst_sites.has_model(station_code, model_lower):
        logger.warning(f"{station_code} isn't listed as a {model.upper()} "
                       f"forecast-sounding site (it carries "
                       f"{skewt_fcst_sites.FORECAST_SITES[station_code][4]}) "
                       "— trying anyway.")

    # ROUTE 1: Iowa State IEM API (Extremely fast & reliable for core models)
    if model_lower in ['gfs', 'gfsm', 'nam', 'namm', 'rap']:
        api_models = {'gfs': 'GFS', 'gfsm': 'GFS', 'nam': 'NAM', 'namm': 'NAMNEST', 'rap': 'RAP'}
        target_model = api_models[model_lower]
        url = f"https://mesonet.agron.iastate.edu/api/1/nws/bufkit.txt?station={nws_station.upper()}&model={target_model}"

        for attempt in range(max_retries):
            try:
                response = await asyncio.to_thread(requests.get, url, timeout=10)
                if response.status_code == 200 and 'TIME =' in response.text:
                    bufkit_text = response.text
                    break
                # 422 is IEM's "unknown station for this model" — a hard no,
                # not a transient. Stop burning retries and let ROUTE 2 (which
                # carries far more sites) answer instead.
                if response.status_code == 422:
                    break
            except Exception:
                pass
            await asyncio.sleep(retry_delay)

    # ROUTE 2: raw .buf off MTArchive / Penn State. The only route for the HRRR,
    # and the safety net for every other model when IEM doesn't know the site.
    if not bufkit_text:
        bufkit_text = await fetch_bufkit_file_async(nws_station, model_lower)

    if not bufkit_text:
        raise ValueError(f"Failed to fetch BUFKIT file. Ensure {model.upper()} provides data for {station_code}.")

    # Parse the successfully fetched text
    for attempt in range(max_retries):
        try:
            df, valid_time = await asyncio.to_thread(parse_bufkit_text, bufkit_text, forecast_hour)
            
            df.replace(-9999.00, np.nan, inplace=True)
            required_cols = ['PRES', 'TMPC', 'DWPC', 'DRCT', 'SKNT']
            # Carry HGHT through the row filtering when the source has it, so a
            # real geopotential stays aligned with the rows that survive. Only
            # the required columns gate dropna — a file with an all-missing
            # HGHT must not delete the whole profile.
            keep = required_cols + (['HGHT'] if 'HGHT' in df.columns else [])
            df = (df[keep].copy()
                  .dropna(subset=required_cols)
                  .drop_duplicates(subset=['PRES'], keep='last'))
            raw_hght = None
            if 'HGHT' in df.columns:
                _hh = df.pop('HGHT')
                if _hh.notna().all():
                    raw_hght = _hh.to_numpy(dtype=float)
            df.rename(columns={'PRES': 'pressure', 'TMPC': 'temperature', 'DWPC': 'dewpoint'}, inplace=True)
            
            wind_speed = df['SKNT'].values * units.knots
            wind_dir = df['DRCT'].values * units.degrees
            u, v = mpcalc.wind_components(wind_speed, wind_dir)
            
            df['u'] = u.to('m/s').magnitude
            df['v'] = v.to('m/s').magnitude
            
            # Prefer a real HGHT column when the source carries one (the raw
            # mirror files do; the IEM webservice does not), then the profile's
            # own hydrostatic thicknesses, and only then the standard
            # atmosphere. See hydrostatic_heights() for why this matters.
            _h = raw_hght
            if _h is None:
                _h = hydrostatic_heights(df['pressure'].to_numpy(),
                                         df['temperature'].to_numpy(),
                                         df['dewpoint'].to_numpy())
            if _h is None:
                _h = mpcalc.pressure_to_height_std(
                    df['pressure'].to_numpy() * units.hPa).to('meters').magnitude
            df['height'] = _h
            
            return df, valid_time
            
        except Exception as e:
            if attempt == max_retries - 1: 
                raise e
            await asyncio.sleep(retry_delay)
            
    return None, None


# =========================================================================
# --- 0-HOUR ANALYSIS SOUNDING ---
# Forecast hour 0 of the freshest model run at the nearest BUFKIT site. This
# is the default the GUI offers, and it exists because the observed branch
# below plots the LAST RADIOSONDE: ask for a sounding at 20Z and you get the
# 12Z balloon, eight hours stale, from whichever of the ~70 launch sites
# happens to be closest — which for most of the country is not close. The
# numbers that come off that profile disagree with what every other FrostByte
# product is reading, because fb_sounding and the city discussion already work
# off model soundings. f00 at ~1,300 BUFKIT sites is the same column as the
# model analyzed it, near enough to the point to be about the point.
# =========================================================================

# Models worth asking for an analysis profile, best first. The HRRR and RAP
# run hourly, so their f00 is at most an hour old and usually minutes; the NAM
# nest, NAM and GFS are the 6-hourly fallbacks for a site the CAMs skip.
ANALYSIS_MODELS = ('hrrr', 'rap', 'namm', 'nam', 'gfs')


def nearest_forecast_sites(lat, lon, model, count=3, max_km=250.0):
    """BUFKIT sites near a point that carry `model`, closest first.

    Returns [(code, distance_km)]. Equirectangular distance is plenty at these
    ranges and avoids dragging in a geodesy dependency for a tie-break between
    sites tens of km apart.

    The pool is the MERGED station table, not skewt_fcst_sites.FORECAST_SITES.
    That table is the forecast-ONLY network: the radiosonde sites were already
    in STATIONS so they were left out of it, even though NCEP writes a BUFKIT
    profile for them too. Searching the forecast table alone sent Norman past
    OUN and OKC to Ardmore, 104 km away, for a profile that exists under its
    own code. `has_model` answers True for a code it doesn't know, which is
    exactly right here — those are the hand-curated observed sites, and the
    fetch is the real authority.
    """
    out = []
    for code, rec in STATIONS.items():
        if code not in NWS_STATIONS:          # no BUFKIT id to fetch with
            continue
        try:
            slat, slon = float(rec[0]), float(rec[1])
        except (IndexError, TypeError, ValueError):
            continue
        if skewt_fcst_sites is not None and \
                not skewt_fcst_sites.has_model(code, model or ''):
            continue
        d = float(np.hypot((slat - lat) * 111.0,
                           (slon - lon) * 111.0 * np.cos(np.radians(lat))))
        if d <= max_km:
            out.append((code, d))
    out.sort(key=lambda r: r[1])
    return out[:count]


async def fetch_analysis_sounding(station_code, model=None, max_km=250.0):
    """Forecast hour 0 of the freshest run at, or nearest to, `station_code`.

    Walks ANALYSIS_MODELS (or just `model`) and, within each, the nearest sites
    carrying it, taking the first combination that answers. Failing over rather
    than giving up is what makes this reliable: a single site can be missing
    from a cycle, and the CAMs are not written everywhere.

    Retries are deliberately short here. `fetch_bufkit_data_async` defaults to
    10 attempts two seconds apart, which is right when there is one site to ask
    and wrong when there are up to fifteen combinations behind it.

    Returns (df, valid_time, site_code, model_used, distance_km).
    """
    rec = STATIONS.get(station_code)
    if not rec:
        raise ValueError(f"Unknown station {station_code} — no coordinates to "
                         "search around for an analysis sounding.")
    lat, lon = float(rec[0]), float(rec[1])

    models = ((model.lower(),) if model else ANALYSIS_MODELS)
    last_err = None
    for mdl in models:
        sites = nearest_forecast_sites(lat, lon, mdl, max_km=max_km)
        # No site table (or nothing in range): the requested station is still
        # worth one try — it may well be a BUFKIT site itself.
        if not sites and station_code in NWS_STATIONS:
            sites = [(station_code, 0.0)]
        for code, dist in sites:
            try:
                df, valid_time = await fetch_bufkit_data_async(
                    code, mdl, 0, max_retries=2, retry_delay=1)
            except Exception as e:                        # noqa: BLE001
                last_err = e
                logger.info(f"analysis: {code} {mdl.upper()} f00 unavailable "
                            f"({type(e).__name__})")
                continue
            if df is not None and not df.empty:
                logger.info(f"analysis: {mdl.upper()} f00 at {code} "
                            f"({dist:.0f} km from {station_code}), "
                            f"valid {valid_time:%Y-%m-%d %HZ}")
                return df, valid_time, code, mdl, dist

    raise ValueError(
        f"No 0-hour analysis sounding within {max_km:.0f} km of "
        f"{station_code}. (last: {last_err})")


async def _fetch_source_df(source_fn, time, ident, retries=3, retry_delay=2):
    """Returns (df, status). df is a DataFrame on success, else None.
    status is 'no-data', or an error string describing a real failure."""
    last_exc = None
    for attempt in range(retries):
        try:
            df = await asyncio.to_thread(source_fn, time, ident)
            if df is None or df.empty:
                return None, 'no-data'
            return df, 'ok'
        except Exception as e:
            msg = str(e).lower()
            if 'no data' in msg or 'not found' in msg or '404' in msg:
                return None, 'no-data'
            last_exc = e
            if attempt < retries - 1:
                await asyncio.sleep(retry_delay)
    err = f"{type(last_exc).__name__}: {last_exc}"
    logger.warning(f"Source errored for {ident}: {err}")
    return None, err


def _spc_request(time, site_id):
    """Fetch one observed sounding from SPC's tabular text feed. SPC posts from
    a faster stream than the public archives (Wyoming/IEM), so it usually has
    the current 00Z/12Z cycle while those still lag. Returns a DataFrame with
    columns pressure/height/temperature/dewpoint/direction/speed (speed in
    KNOTS) or None if SPC has no file for this station/time. Raises on network
    errors so _fetch_source_df can retry.

    URL pattern (from SHARPpy's own datasources/standard.xml):
        https://www.spc.noaa.gov/exper/soundings/{YYMMDDHH}_OBS/{srcid}.txt
    File is SPC tabular format: a %RAW% block of comma-separated columns
    LEVEL(hPa), HGHT(m), TEMP(C), DWPT(C), WDIR(deg), WSPD(kt); missing = -9999.
    SPC only carries the synoptic 00Z/12Z observed cycles.
    """
    # SPC ids are the bare 3-letter code (FFC, OAX, TUS) — strip a leading K.
    sid = site_id[1:] if (site_id.startswith('K') and len(site_id) == 4) else site_id
    url = f"https://www.spc.noaa.gov/exper/soundings/{time:%y%m%d%H}_OBS/{sid}.txt"
    resp = requests.get(url, headers={"User-Agent": "FrostByte/1.0 (skewt)"}, timeout=20)
    if resp.status_code == 404:
        return None  # no sounding for this station/cycle
    resp.raise_for_status()
    text = resp.text
    if '%RAW%' not in text:
        return None
    block = text.split('%RAW%', 1)[1].split('%END%', 1)[0]

    rows = []
    for line in block.splitlines():
        parts = [p.strip() for p in line.split(',')]
        if len(parts) < 6:
            continue
        try:
            pres, hght, tmp, dwp, wdir, wspd = (float(parts[i]) for i in range(6))
        except ValueError:
            continue
        rows.append({'pressure': pres, 'height': hght, 'temperature': tmp,
                     'dewpoint': dwp, 'direction': wdir, 'speed': wspd})
    if not rows:
        return None
    df = pd.DataFrame(rows).replace(-9999.0, np.nan)
    df = df.dropna(subset=['pressure', 'temperature'])
    return df if not df.empty else None


def _iem_json_request(time, site_id):
    """Fetch one observed sounding from IEM's JSON RAOB webservice (the live
    source the dead siphon wrappers used to wrap). Returns a DataFrame with
    columns pressure/height/temperature/dewpoint/direction/speed (speed in
    KNOTS) or None if IEM carries no profile for this station/time. Raises on
    network/HTTP errors so _fetch_source_df can retry.

    Confirmed JSON shape:
        {"profiles": [{"station": "KOAX", "valid": "...Z",
                       "profile": [{"pres":..,"hght":..,"tmpc":..,
                                    "dwpc":..,"drct":..,"sknt":..}, ...]}],
         "generated_at": "...Z"}
    """
    ts = f"{time:%Y-%m-%dT%H:%M:%S}Z"
    resp = requests.get(
        "https://mesonet.agron.iastate.edu/json/raob.py",
        params={"station": site_id, "ts": ts},
        headers={"User-Agent": "FrostByte/1.0 (skewt)"},
        timeout=20,
    )
    resp.raise_for_status()
    profiles = (resp.json() or {}).get("profiles") or []
    if not profiles:
        return None
    levels = profiles[0].get("profile") or []
    if not levels:
        return None

    df = pd.DataFrame(levels).rename(columns={
        "pres": "pressure", "hght": "height",
        "tmpc": "temperature", "dwpc": "dewpoint",
        "drct": "direction", "sknt": "speed",
    })
    keep = ["pressure", "height", "temperature", "dewpoint", "direction", "speed"]
    df = df[[c for c in keep if c in df.columns]].apply(pd.to_numeric, errors="coerce")
    df = df.dropna(subset=["pressure", "temperature"])
    return df if not df.empty else None


def _wyoming_request(time, site_id):
    """Fetch one observed sounding from the University of Wyoming upper-air
    archive — the GLOBAL source. Unlike SPC and IEM (North America only),
    Wyoming carries international RAOBs such as Perth (YPPH), so this is what
    makes non-US stations work at all.

    The legacy weather.uwyo.edu/cgi-bin/sounding path (the one siphon's
    WyomingUpperAir wraps) now 302-redirects to a rebuilt wsgi service on
    weather.arcc.uwyo.edu whose layout siphon can't parse: a single <PRE> data
    block (no second metadata <pre>), wind SPED in m/s (classic Wyoming was
    knots), and no "Station number/Observation time" labels. So we hit the new
    endpoint and parse it ourselves.

    `site_id` is the ICAO (YPPH, KOAX) OR the numeric WMO id — and which one
    works is per-station, not per-country. Wyoming answers to the ICAO for
    Fairbanks and Perth but only to the number for Albany (72518), Key West
    (72201), Phoenix (74626) and every Canadian and Mexican site, so
    fetch_sounding_data tries the table's ICAO and then its WMO number rather
    than assuming either. Returns a DataFrame with pressure/height/temperature/dewpoint/
    direction/speed (speed converted to KNOTS to match the rest of the pipeline)
    plus constant latitude/longitude columns, or None if Wyoming has no profile
    for this station/cycle. Raises on network/HTTP/empty-body errors so
    _fetch_source_df can retry (the service intermittently returns an empty body).
    """
    resp = requests.get(
        "https://weather.arcc.uwyo.edu/wsgi/sounding",
        params={"id": site_id, "type": "TEXT:LIST",
                "datetime": f"{time:%Y-%m-%d %H:%M:%S}"},
        headers={"User-Agent": "FrostByte/1.0 (skewt)"},
        timeout=25,
    )
    resp.raise_for_status()
    html = resp.text
    if not html.strip():
        raise ValueError("empty response from Wyoming")  # transient -> retry
    # A valid page for a station/cycle that simply has no sounding.
    if re.search(r"Unable to retrieve the data|Can't get", html, re.I):
        return None
    blocks = re.findall(r"<pre[^>]*>(.*?)</pre>", html, re.S | re.I)
    if not blocks:
        return None
    table = re.sub(r"<[^>]+>", "", blocks[0])
    data_lines = [ln for ln in table.splitlines()
                  if re.match(r"\s*-?\d", ln) and re.search(r"\d\.\d", ln)]
    if not data_lines:
        return None
    # Classic Wyoming fixed-width layout, 7-char columns:
    #   PRES HGHT TEMP DWPT RELH MIXR DRCT SPED THTA THTE THTV  -> keep 0,1,2,3,6,7.
    # read_fwf (not str.split) so blank significant-level fields map to NaN.
    cols = ["pressure", "height", "temperature", "dewpoint", "direction", "speed"]
    df = pd.read_fwf(StringIO("\n".join(data_lines)), widths=[7] * 8,
                     usecols=[0, 1, 2, 3, 6, 7], names=cols)
    df = df.apply(pd.to_numeric, errors="coerce").dropna(subset=["pressure", "temperature"])
    if df.empty:
        return None
    # The rebuilt feed reports SPED in m/s; everything downstream expects knots.
    if "m/s" in table:
        df["speed"] = df["speed"] * 1.9438445  # m/s -> knots
    m = re.search(r"Latitude:\s*(-?\d+\.?\d*)\s*Longitude:\s*(-?\d+\.?\d*)", html, re.I)
    if m:
        df["latitude"] = float(m.group(1))
        df["longitude"] = float(m.group(2))
    return df.reset_index(drop=True)


async def fetch_sounding_data(time, station_code, data_type, max_retries=10, retry_delay=2):
    # --- Multi-source fetch ---
    # Primary: SPC tabular feed (fastest; carries the current 00Z/12Z cycle
    # while Wyoming/IEM archives still lag). Then IEM's live JSON webservice.
    # The old siphon WyomingUpperAir/IAStateUpperAir paths wrap endpoints that
    # have gone dead for current obs (Wyoming retired its legacy /cgi-bin feed),
    # so they're kept only as last-ditch fallbacks in case they come back.
    raw = None
    source_used = None
    errors = []

    # --- The station's id at each source ---
    # These three feeds do NOT agree on what a station is called, and the
    # differences are not derivable from the code: Key West is KEYW to IEM but
    # "KEY" to SPC, Phoenix is KPSR but "74626", and Wyoming wants the WMO
    # number for Albany and everything in Canada and Mexico. skewt_raob_sites
    # carries all three names per site, so ask it first.
    #
    # The old string surgery survives as the fallback for a code that is not a
    # radiosonde site: pad a bare 3-letter code (OAX) to its ICAO for the feeds
    # that key on one, strip a leading K back off for SPC. A 4-letter id is
    # ALREADY a complete ICAO — US "KOAX" or international "YPPH" — and must
    # never be padded (that produced the invalid 5-char "KYPPH", which IEM then
    # doubled into the "KKYPPH" the user saw).
    sc = station_code.strip().upper()
    if skewt_raob_sites is not None:
        icao, wmo, spc_id = skewt_raob_sites.idents(sc)
    else:
        icao = f"K{sc}" if len(sc) == 3 else sc
        spc_id = sc[1:] if (sc.startswith('K') and len(sc) == 4) else sc
        wmo = ""
    is_us = len(sc) == 3 or sc.startswith('K')

    # Primary: SPC tabular feed (fastest for the current US cycle). Bare id, and
    # only for a site SPC actually files — it stops at North America, so an
    # international station has no id here and asking would just burn a 404.
    if spc_id:
        raw, status = await _fetch_source_df(_spc_request, time, spc_id,
                                             retries=3, retry_delay=retry_delay)
        if raw is not None:
            source_used = f"SPC ({spc_id})"
        else:
            errors.append(f"SPC[{spc_id}]: {status}")

    # Next: IEM live JSON webservice (North America). IEM keys on the ICAO; try
    # that, then the bare 3-letter code as a backup. Never sends a 5-char id.
    iem_idents = [icao, sc] if len(sc) == 3 else [icao]
    if raw is None:
        for ident in dict.fromkeys(iem_idents):  # de-dup, preserve order
            raw, status = await _fetch_source_df(_iem_json_request, time, ident,
                                                 retries=3, retry_delay=retry_delay)
            if raw is not None:
                source_used = f"IEM JSON ({ident})"
                break
            errors.append(f"IEM-JSON[{ident}]: {status}")

    # Fallback: University of Wyoming archive — the GLOBAL source. This is the
    # only one of these feeds that carries international stations (e.g. Perth /
    # YPPH). Which name it answers to is per-station, so try the ICAO and then
    # the WMO number: Canada, Mexico and a scattering of US sites are indexed
    # only by the number, and asking under the ICAO returns a valid page with
    # no data in it — indistinguishable from "didn't launch" unless we retry.
    if raw is None:
        for ident in dict.fromkeys([i for i in (icao, wmo) if i]):
            raw, status = await _fetch_source_df(_wyoming_request, time, ident,
                                                 retries=3, retry_delay=retry_delay)
            if raw is not None:
                source_used = f"University of Wyoming ({ident})"
                break
            errors.append(f"Wyoming[{ident}]: {status}")

    # Last-ditch: legacy siphon IEM wrapper (US only — it internally K-pads the
    # id, so it can't handle international ICAOs and would just re-create KKYPPH).
    if raw is None and _IEM_AVAILABLE and is_us:
        raw, status = await _fetch_source_df(IAStateUpperAir.request_data, time, spc_id,
                                             retries=2, retry_delay=retry_delay)
        if raw is not None:
            source_used = f"Iowa State / IEM legacy ({spc_id})"
        else:
            errors.append(f"IEM-legacy[{spc_id}]: {status}")

    if raw is None:
        raise ValueError(
            f"No observed sounding for {time:%Y-%m-%d %HZ} at {station_code}. "
            f"Source results -> " + " | ".join(errors)
        )

    logger.info(f"Observed sounding {station_code} {time:%Y-%m-%d %HZ} fetched from {source_used}")

    df = raw.copy()

    # --- Strip numpy masking (IAStateUpperAir/IEM returns MaskedArray columns) ---
    # Pandas preserves the masking, so `df[col].values * units.X` would yield a
    # MaskedArray instead of a pint Quantity and later `.magnitude` calls would
    # fail. Coerce every numeric column to a plain float64 array with NaN for any
    # masked/invalid value. Harmless no-op for Wyoming's already-plain columns.
    for col in df.columns:
        if col in ('station', 'time', 'valid'):
            continue
        try:
            vals = np.ma.asarray(df[col].values, dtype='float64')
            df[col] = np.ma.filled(np.ma.masked_invalid(vals), np.nan)
        except (ValueError, TypeError):
            pass  # non-numeric column (e.g. station id) — leave as-is

    # --- Normalize wind columns to u/v in KNOTS (downstream expects knots) ---
    # Wyoming returns u_wind/v_wind (knots); IEM returns direction/speed (deg/knots).
    if 'u_wind' in df.columns and 'v_wind' in df.columns:
        df.rename(columns={'u_wind': 'u', 'v_wind': 'v'}, inplace=True)
    elif 'direction' in df.columns and 'speed' in df.columns:
        spd = np.asarray(df['speed'].to_numpy(), dtype='float64')
        drc = np.asarray(df['direction'].to_numpy(), dtype='float64')
        u_kt, v_kt = mpcalc.wind_components(spd * units.knots, drc * units.degrees)
        df['u'] = np.asarray(u_kt.to('knots').magnitude, dtype='float64')
        df['v'] = np.asarray(v_kt.to('knots').magnitude, dtype='float64')

    # Bulletproof ALL sensors! Hygrometers (dewpoint) frequently freeze and fail
    # in the upper atmosphere long before the balloon pops. This ensures dropna()
    # never truncates the stratosphere just because one sensor dropped out.
    for col in ['u', 'v', 'dewpoint', 'temperature', 'height']:
        if col in df.columns:
            df[col] = df[col].interpolate(method='linear').bfill().ffill()

    df = df.dropna(subset=['pressure'])
    df = df.sort_values(by='pressure', ascending=False).drop_duplicates(subset=['pressure'], keep='first')

    return df


def calculate_temperature_advection(p, u, v, lat):
    try:
        f = mpcalc.coriolis_parameter(lat * units.degrees)
        R_d = 287 * units('J/(kg K)')
        p_pa = p.to('Pa')
        
        delta_p = np.diff(p_pa)
        delta_u = np.diff(u)
        delta_v = np.diff(v)
        
        p_avg = (p_pa[:-1] + p_pa[1:]) / 2
        dTdx_layers = - (f * p_avg / R_d) * (delta_v / delta_p)
        dTdy_layers = (f * p_avg / R_d) * (delta_u / delta_p)
        
        n = len(p)
        dTdx = np.zeros(n) * dTdx_layers.units
        dTdy = np.zeros(n) * dTdy_layers.units
        
        dTdx[0] = dTdx_layers[0]
        dTdy[0] = dTdy_layers[0]
        dTdx[-1] = dTdx_layers[-1]
        dTdy[-1] = dTdy_layers[-1]
        
        for k in range(1, n-1):
            dTdx[k] = (dTdx_layers[k-1] + dTdx_layers[k]) / 2
            dTdy[k] = (dTdy_layers[k-1] + dTdy_layers[k]) / 2
            
        advection = -(u * dTdx + v * dTdy)
        
        return (advection * 3600 * units('s/hour')).to('degC/hour')
        
    except Exception as e:
        logger.error(f"Error calculating temperature advection: {e}")
        return np.full(len(p), np.nan) * units('degC/hour')

def calculate_total_totals(p, T, Td):
    try:
        idx_850 = np.argmin(np.abs(p - 850 * units.hPa))
        idx_500 = np.argmin(np.abs(p - 500 * units.hPa))
        
        T_850 = T[idx_850].to('degC')
        Td_850 = Td[idx_850].to('degC')
        T_500 = T[idx_500].to('degC')
        
        TT = (T_850.magnitude + Td_850.magnitude) - 2 * T_500.magnitude
        return TT * units.dimensionless
        
    except Exception as e:
        logger.error(f"Error calculating Total Totals: {e}")
        return np.nan * units.dimensionless

def label_ccl(skew, p, T, Td):
    try:
        e_surface = mpcalc.saturation_vapor_pressure(Td[0])
        w_surface = mpcalc.mixing_ratio(e_surface, p[0])
        e_p = (w_surface * p) / (0.622 + w_surface)
        diff = (T - mpcalc.dewpoint(e_p)).magnitude
        idx = np.where(np.diff(np.sign(diff)) != 0)[0]
        
        if len(idx) > 0:
            p1 = p[idx[0]]
            p2 = p[idx[0]+1]
            diff1 = diff[idx[0]]
            diff2 = diff[idx[0]+1]
            
            p_CCL = p1 - (p1 - p2) * (diff1 / (diff1 - diff2))
            T_CCL = np.interp(p_CCL.magnitude, p.magnitude[::-1], T.magnitude[::-1]) * T.units
            
            skew.ax.scatter(T_CCL, p_CCL, color='#FF1493', marker='o', s=50)
            skew.ax.text(T_CCL.magnitude + 2, p_CCL.magnitude, 'CCL', fontsize=10, color='#FF1493', path_effects=TEXT_OUTLINE)
            
    except Exception as e:
        logger.warning(f"Could not calculate CCL: {e}")

def label_mixing_ratios(skew, path_effects=None):
    mixing_ratios = [1, 2, 4, 8, 16]  # g/kg
    label_pressure = 850 * units.hPa
    
    for mr in mixing_ratios:
        try:
            w = (mr / 1000.0) * units('kg/kg')
            e = (w * label_pressure) / (0.622 + w)
            Td = mpcalc.dewpoint(e)
            
            x_pos = Td.to('degC').magnitude + 5
            y_pos = label_pressure.magnitude
            
            skew.ax.text(
                x_pos, y_pos, f'{mr} g/kg',
                fontsize=13, color='#02a312',
                verticalalignment='center',
                horizontalalignment='left',
                path_effects=path_effects
            )
        except Exception as e:
            pass

def dry_adiabatic_descent(p_start, T_start, pressures):
    try:
        lapse_rate = 9.8 * units('K/km')
        z_start = mpcalc.pressure_to_height_std(p_start).to('km')
        z_levels = mpcalc.pressure_to_height_std(pressures).to('km')
        
        dz = z_levels - z_start
        T_start_K = T_start.to('K')
        delta_T = lapse_rate * dz
        T_profile_K = T_start_K - delta_T
        
        return T_profile_K.to('degC')
        
    except Exception as e:
        return np.full(len(pressures), np.nan) * units.degC


# --- HIGH-RESOLUTION EIL SCANNER (SHARPPY APPROXIMATION) ---
def calculate_custom_eil(p, T, Td, cape_limit=100, cin_limit=-250):
    """
    Fixed & robust version.
    - Properly handles pressure array direction for np.interp
    - Tries strict limit (100 J/kg) first, then relaxed (50 J/kg) for marginal soundings
    - Returns a real Effective Inflow Layer instead of always falling back to 0-3 km
    """
    logger.info("Initializing High-Resolution EIL scanner (5hPa interpolation)...")
    try:
        p_mag = p.to('hPa').magnitude          # surface (high p) → top (low p)
        T_mag = T.to('degC').magnitude
        Td_mag = Td.to('degC').magnitude

        # --- Build high-resolution grid (surface down to 100 hPa) ---
        p_interp_mag = np.arange(p_mag[0], 100, -5)
        if p_interp_mag[0] != p_mag[0]:
            p_interp_mag = np.concatenate(([p_mag[0]], p_interp_mag))

        # np.interp REQUIRES increasing x-axis → reverse for interpolation
        p_asc = p_mag[::-1]
        T_asc = T_mag[::-1]
        Td_asc = Td_mag[::-1]

        T_interp = np.interp(p_interp_mag, p_asc, T_asc) * units.degC
        Td_interp = np.interp(p_interp_mag, p_asc, Td_asc) * units.degC
        p_interp = p_interp_mag * units.hPa

        def _find_valid_layer(cape_lim):
            valid = []
            for i in range(len(p_interp)):
                if p_interp[i] < 100 * units.hPa:
                    break
                p_slice = p_interp[i:]          # must be high-p → low-p for MetPy
                T_slice = T_interp[i:]
                Td_slice = Td_interp[i:]

                try:
                    prof = mpcalc.parcel_profile(p_slice, T_slice[0], Td_slice[0]).to('degC')
                    layer_cape, layer_cin = mpcalc.cape_cin(p_slice, T_slice, Td_slice, prof)

                    if (layer_cape.magnitude >= cape_lim and 
                        layer_cin.magnitude >= cin_limit and 
                        not np.isnan(layer_cape.magnitude)):
                        valid.append(i)
                except Exception:
                    continue
            return valid

        # First try strict limit (what most people use)
        valid_indices = _find_valid_layer(cape_limit)

        # If nothing found (common on marginal soundings like this one), relax to 50 J/kg
        if not valid_indices:
            logger.info("No layers met cape_limit=100 — retrying with relaxed limit=50 J/kg")
            valid_indices = _find_valid_layer(50)

        if not valid_indices:
            logger.warning("EIL Scanner still failed after relaxed limit.")
            return None, None

        # Take the lowest contiguous layer starting from the first valid index
        base_idx = valid_indices[0]
        top_idx = valid_indices[0]
        for j in range(1, len(valid_indices)):
            if valid_indices[j] == valid_indices[j-1] + 1:
                top_idx = valid_indices[j]
            else:
                break

        p_bot = p_interp[base_idx]
        p_top = p_interp[top_idx]

        logger.info(f"✅ Target EIL Calculated Successfully: Base = {p_bot:.1f~P} | Top = {p_top:.1f~P}")
        return p_bot, p_top

    except Exception as e:
        logger.error(f"High-Res EIL Calc Error: {e}")
        return None, None


def guess_precip_type(p, T, Td, wet_bulb, z, wb0_height):
    """
    Advanced column-based precip type diagnosis using the full thermodynamic profile.
    Looks at wet-bulb zero crossings, melting layer depth, warm nose aloft.
    """
    try:
        if len(p) < 5 or wet_bulb is None:
            return "❓ Unknown", "Low", "Insufficient vertical resolution"

        # --- NEW: DRY COLUMN / NO PRECIP CHECK ---
        # Look for a saturated cloud deck below 400 hPa. If the closest the 
        # temperature and dewpoint ever get to each other is > 4°C apart, 
        # the column is generally too dry to support measurable surface precipitation.
        valid_p_idx = np.where(p.magnitude > 400)[0] 
        if len(valid_p_idx) > 0:
            min_dewpoint_depression = np.min((T[valid_p_idx] - Td[valid_p_idx]).magnitude)
            if min_dewpoint_depression > 5.0:
                return "None", "High", "Column too dry for precipitation (Min Dewpoint Depression > 5°C)"
        # ----------------------------------------

        surface_wb = wet_bulb[0].to('degC').magnitude
        wb0_agl = np.nan
        
        if wb0_height is not None and not np.isnan(wb0_height.magnitude):
            wb0_agl = wb0_height.to('m').magnitude

        has_warm_nose = False
        warm_nose_height = 0.0
        
        for i in range(min(8, len(T))):
            if z[i].magnitude > 600 and T[i].magnitude > 0.5:
                has_warm_nose = True
                warm_nose_height = max(warm_nose_height, z[i].magnitude)
                break

        cold_layer_depth = wb0_agl if not np.isnan(wb0_agl) else 0.0

        print(f"Cold layer depth: {cold_layer_depth} m")
        print(f"Warm nose height: {warm_nose_height} m")
        if np.isnan(wb0_agl) or wb0_agl < 150:
            if surface_wb < -1.5: 
                return "Snow", "High", "Deep cold column — no significant melting layer detected"
            else: 
                return "Rain", "Medium-High", "Surface wet-bulb near/above freezing; limited cold layer"
                
        if surface_wb > +1.0: 
            return "Rain", "High", "Strong surface melting; wet-bulb well above 0°C throughout low levels"
            
        elif surface_wb > -0.5 and has_warm_nose: 
            return "Freezing Rain", "Medium-High", f"Warm nose at ~{int(warm_nose_height)}m + near-freezing surface"
            
        elif surface_wb < -2.5 and not has_warm_nose: 
            return "Snow", "High", "Persistent cold column; melting level too high"
            
        elif has_warm_nose and cold_layer_depth > 600: 
            return "Sleet / Ice Pellets", "Medium", f"Warm nose (~{int(warm_nose_height)}m) + deep cold layer"
            
        else: 
            return "Wintry Mix", "Medium", "Complex thermal profile — mixed snow/rain/sleet possible"
            
    except Exception as e:
        logger.error(f"Error guessing precip type: {e}")
        return "❓ Unknown", "Low", "Profile analysis failed"

def reframe_to_content(fig, pad_in=0.15):
    """Reposition every figure-fraction artist so the figure's true content
    bounding box (what ``bbox_inches='tight'`` captures) fills the [0,1] canvas.

    Several panels/tables are intentionally placed at negative figure fractions
    (e.g. the bottom mini-graphs at y=-0.06, the composites grid down to -0.074)
    and above 1.0 (the header). The saved PNG keeps them via bbox_inches='tight',
    but an on-screen canvas only rasterizes [0,1] and clips them off. This bakes
    the tight bbox into the figure geometry so an interactive / scrollable window
    renders the identical layout (and mplcursors hover keeps working). Absolute
    sizes in inches are preserved — only a `pad_in` inch margin is added around
    the content. Returns the same figure; a no-op (logged) on any failure."""
    try:
        fig.canvas.draw()
        try:
            renderer = fig.canvas.get_renderer()
            bbox = fig.get_tightbbox(renderer)
        except Exception:
            bbox = fig.get_tightbbox()
        if bbox is None:
            return fig

        w0, h0 = fig.get_figwidth(), fig.get_figheight()
        x0 = bbox.x0 - pad_in
        y0 = bbox.y0 - pad_in
        new_w = (bbox.x1 + pad_in) - x0
        new_h = (bbox.y1 + pad_in) - y0
        if new_w <= 0 or new_h <= 0:
            return fig

        # Remaps from OLD figure-fraction -> NEW figure-fraction (abs inches preserved)
        def rx(fx): return (fx * w0 - x0) / new_w
        def ry(fy): return (fy * h0 - y0) / new_h
        def rw(fw): return (fw * w0) / new_w
        def rh(fh): return (fh * h0) / new_h

        from matplotlib.lines import Line2D
        from matplotlib.patches import Rectangle, FancyBboxPatch
        from matplotlib.text import Text as _Text

        # Axes (includes colorbars, insets, twins) — child artists ride along.
        # Locator-managed axes (e.g. a colorbar with extend arrows, whose
        # locator re-shrinks the active box on every draw) must be remapped
        # from their ORIGINAL box, otherwise the shrink compounds.
        for ax in list(fig.axes):
            try:
                pos = ax.get_position(original=ax.get_axes_locator() is not None)
                ax.set_position([rx(pos.x0), ry(pos.y0), rw(pos.width), rh(pos.height)])
            except Exception:
                pass

        # Figure-level text (plt.figtext / fig.text)
        for t in list(fig.texts):
            try:
                x, y = t.get_position()
                t.set_position((rx(x), ry(y)))
            except Exception:
                pass

        # Figure-level artists/patches/lines (glass panels, grid lines, borders).
        # All were added in figure-fraction via fig.add_artist(transform=transFigure).
        for a in list(fig.artists) + list(fig.patches) + list(fig.lines):
            try:
                if isinstance(a, Line2D):
                    a.set_xdata([rx(v) for v in np.atleast_1d(a.get_xdata())])
                    a.set_ydata([ry(v) for v in np.atleast_1d(a.get_ydata())])
                elif isinstance(a, (FancyBboxPatch, Rectangle)):
                    a.set_x(rx(a.get_x())); a.set_y(ry(a.get_y()))
                    a.set_width(rw(a.get_width())); a.set_height(rh(a.get_height()))
                elif isinstance(a, _Text):
                    x, y = a.get_position(); a.set_position((rx(x), ry(y)))
            except Exception:
                pass

        fig.set_size_inches(new_w, new_h)
        return fig
    except Exception as e:
        logger.error(f"reframe_to_content failed (leaving figure as-is): {e}")
        return fig


# ---------------------------------------------------------------------------
# Interactive export — hands the finished profile to fb_skewt_web, which drops
# a browser-side copy of this sounding next to the PNG. Everything the plot
# already computed is reused; nothing new is calculated here, so the HTML can
# never disagree with the figure about what the sounding says.
# ---------------------------------------------------------------------------
def _emit_interactive(out_dir, basename, *, png_name, station_code, title,
                      banner_stamp, station_lat, station_lon,
                      p, z, T, Td, u, v, sb_stats, ml_stats, mu_stats,
                      srwind, RM, LM, MW, eil_pbot, eil_ptop,
                      index_columns, format_value):
    import fb_skewt_web

    def _mag(q, unit=None):
        """A plain float list out of a pint Quantity (or a bare array)."""
        if unit is not None:
            try:
                q = q.to(unit)
            except Exception:
                pass
        return list(np.asarray(getattr(q, 'magnitude', q), dtype=float))

    def _knots(vec):
        """A (u, v) storm-motion pair in knots, or None. SHARPpy hands these
        back in knots already; MetPy's bunkers_storm_motion uses m/s."""
        if vec is None:
            return None
        try:
            a, b = vec[0], vec[1]
            if hasattr(a, 'to'):
                a, b = a.to('knots').magnitude, b.to('knots').magnitude
            a, b = float(a), float(b)
            if not (np.isfinite(a) and np.isfinite(b)) or -9999.0 in (a, b):
                return None
            return (a, b)
        except Exception:
            return None

    # Both movers come out of SHARPpy's bunkers_storm_motion (rstu, rstv, lstu,
    # lstv, all knots) — that is the storm motion the figure's effective-inflow
    # SRH was measured against, and taking the pair from one source keeps the
    # hodograph's two markers straddling the same shear vector. MetPy's are the
    # fallback. MW stays MetPy's 0-6 km mean wind, which is a different
    # quantity from the effective-layer mean the movers deviate off of.
    rm = lm = None
    try:
        if srwind is not None and len(srwind) >= 4:
            rm = _knots((srwind[0], srwind[1]))
            lm = _knots((srwind[2], srwind[3]))
    except Exception:
        rm = lm = None
    if rm is None:
        rm = _knots(RM)
    if lm is None:
        lm = _knots(LM)

    indices = []
    for group, items in index_columns:
        for label, value, color in items:
            try:
                text = format_value(label, value)
            except Exception:
                text = 'N/A'
            indices.append({'group': group, 'label': label,
                            'value': text, 'color': color})

    return fb_skewt_web.emit(
        out_dir, basename,
        meta={'station': station_code,
              'location': station_location_label(station_code),
              'title': title,
              'stamp': banner_stamp or '',
              'lat': None if station_lat is None else float(station_lat),
              'lon': None if station_lon is None else float(station_lon),
              'generated': datetime.datetime.now(pytz.UTC).strftime('%Y-%m-%d %H:%MZ')},
        p=_mag(p, 'hPa'), z=_mag(z, 'm'), t=_mag(T, 'degC'), td=_mag(Td, 'degC'),
        u_kt=_mag(u, 'knots'), v_kt=_mag(v, 'knots'),
        parcels={'sb': sb_stats, 'ml': ml_stats, 'mu': mu_stats},
        storm={'rm': rm, 'lm': lm, 'mw': _knots(MW)},
        eil=({'pbot': eil_pbot, 'ptop': eil_ptop}
             if eil_pbot is not None and eil_ptop is not None else None),
        indices=indices,
        png_name=png_name)


async def generate_skewt_plot(args):
    """
    Generate an enhanced Skew-T diagram from analysis, observed or forecast
    sounding data. This function is designed to be called from the FrostByte
    GUI.

      <station> analysis [model]      0-hour model profile at the nearest
                                      BUFKIT site (the default; see
                                      fetch_analysis_sounding)
      <station> <XXZ>                 last radiosonde at that synoptic cycle
      <station> <model> <fhr>         model forecast sounding

    A lat,lon pair is accepted anywhere <station> is, and reads the gridded
    model column at that coordinate instead of a site's BUFKIT profile — the
    only route to a sounding outside BUFKIT's US site list. See
    fb_point_sounding for what that trades away near the ground.

      <lat,lon> analysis [model]      model column at the point, valid now
      <lat,lon> <model> <fhr>         model column at the point, forecast
    """
    logger.info(f"Received skewt command with args: {args}")
    utc_time = datetime.datetime.now(pytz.UTC)
    banner_stamp = None       # official time for the banner chip; set per branch
    # Winds arrive in knots from the radiosonde feeds and in m/s from the
    # BUFKIT parser, so the unit fix below keys on WHERE the profile came from
    # — not on how many arguments were passed, which stopped being the same
    # question once analysis mode joined the observed branch's arity.
    observed = False

    try:
        point = fb_point_sounding.parse_point(args[0]) if args else None
        if point is not None:
            # --- the model column at a COORDINATE, not at a site ---
            # A lat,lon in the station slot means the caller wants the profile
            # over that spot: the mesoanalysis right-click, or anywhere BUFKIT
            # simply has no site. Same two arities as a station takes, so
            # `34.2,-85.1 analysis` and `34.2,-85.1 rap 6` both read the way
            # their station equivalents do.
            lat, lon = point
            if len(args) >= 2 and re.match(r'^\d{2}Z$', args[1].upper()):
                # No balloon has ever been launched from an arbitrary
                # coordinate. Say so rather than quietly serving a model
                # column under the cycle label the user asked for.
                raise ValueError(
                    f"{args[1].upper()} is an OBSERVED sounding cycle, and "
                    f"observations come from launch sites, not coordinates. "
                    f"Use a station code for a radiosonde, or "
                    f"'{args[0]} analysis' for the model column at that point.")
            if len(args) >= 3 and args[1].upper() not in ('ANALYSIS', 'ANL', 'F00'):
                want_model, fhr = args[1].lower(), int(args[2])
            else:
                want_model = args[2].lower() if len(args) == 3 else None
                fhr = 0
            df, valid_time, model = await asyncio.to_thread(
                fb_point_sounding.point_profile, lat, lon, want_model, fhr)

            station_code = fb_point_sounding.format_point(lat, lon)
            station_lat, station_lon = lat, lon
            kind = "Analysis 0-hr" if not fhr else f"Forecast {fhr}-hr"
            title = (f"{station_code} {model.upper()} {kind} "
                     f"({valid_time.strftime('%Y-%m-%d %HZ')})")
            banner_stamp = (
                f"{model.upper()} ANALYSIS {valid_time:%H}Z" if not fhr else
                f"{model.upper()} RUN "
                f"{(valid_time - datetime.timedelta(hours=fhr)):%H}Z")

        elif len(args) in (2, 3) and args[1].upper() in ('ANALYSIS', 'ANL', 'F00'):
            # --- 0-hour model analysis at the nearest BUFKIT site ---
            requested = args[0].upper()
            want_model = args[2].lower() if len(args) == 3 else None
            df, valid_time, station_code, model, dist_km = \
                await fetch_analysis_sounding(requested, want_model)

            station_lat, station_lon = station_coordinates(station_code, df)
            title = (f"{station_code} {model.upper()} Analysis 0-hr "
                     f"({valid_time.strftime('%Y-%m-%d %HZ')})")
            # f00 IS the run, so valid time and run time are the same clock —
            # no forecast hour to subtract the way the forecast branch does.
            banner_stamp = f"{model.upper()} ANALYSIS {valid_time:%H}Z"
            if station_code != requested:
                logger.info(f"{requested} has no analysis profile; using "
                            f"{station_code} at {dist_km:.0f} km.")

        elif len(args) == 2:
            observed = True
            station_code = args[0].upper()
            sounding_time = args[1].upper()

            # --- NEW: Allow any valid XXZ time using regex ---
            if not re.match(r'^\d{2}Z$', sounding_time):
                raise ValueError("Invalid time format. Use 'XXZ' (e.g., '00Z', '06Z', '12Z', '18Z').")
                
            # Extract the integer hour from the string (e.g., '06Z' -> 6)
            hour = int(sounding_time.replace('Z', ''))
            
            if not (0 <= hour <= 23):
                raise ValueError("Hour must be between 00Z and 23Z.")
                
            # The most recent cycle at that hour: today's if it has happened,
            # yesterday's if not. Shared with the map picker (which greys the
            # sites that didn't fly at it) so the two can't disagree about
            # which balloon "12Z" means at 07Z in the morning.
            now = resolve_cycle(hour, utc_time)
            
            # Try the requested cycle; if it isn't available yet anywhere,
            # step back through previous synoptic cycles (12h, then 24h) so the
            # user gets the most recent real sounding instead of a hard failure.
            df = None
            last_err = None
            requested = now
            for back_hours in (0, 12, 24):
                cand = requested - datetime.timedelta(hours=back_hours)
                try:
                    df = await fetch_sounding_data(cand, station_code, "observed")
                    now = cand  # label the plot with the cycle we actually got
                    if back_hours:
                        logger.info(f"{station_code} {requested:%HZ} not available; "
                                    f"fell back to {cand:%Y-%m-%d %HZ}")
                    break
                except ValueError as e:
                    last_err = e
                    continue
            if df is None:
                raise ValueError(
                    f"No observed sounding for {station_code} at {requested:%HZ} or the "
                    f"previous two cycles. Latest cycles may not be ingested yet. "
                    f"(last: {last_err})"
                )
                
            station_lat, station_lon = station_coordinates(station_code, df)
            title = f"{station_code} - {now.strftime('%Y-%m-%d %HZ')}"
            # Official clock for the banner chip: the cycle actually launched
            # (which the fallback loop above may have stepped back to).
            banner_stamp = f"OBS {now:%H}Z"

        elif len(args) == 3:
            station_code = args[0].upper()
            model = args[1].lower()
            forecast_hour = int(args[2])
            
            df, valid_time = await fetch_bufkit_data_async(station_code, model, forecast_hour)
            if df is None: 
                raise ValueError("Failed to fetch data (df is None).")
                
            station_lat, station_lon = station_coordinates(station_code, df)
            title = f"{station_code} {model.upper()} Forecast {forecast_hour}-hr ({valid_time.strftime('%Y-%m-%d %HZ')})"
            # Official clock for the banner chip: the model RUN behind this
            # profile (valid time minus the forecast hour), not the valid time
            # the title already carries.
            banner_stamp = (f"{model.upper()} RUN "
                            f"{(valid_time - datetime.timedelta(hours=forecast_hour)):%H}Z")

        else:
            raise ValueError("Usage: `$skewt <station> analysis [model]`, "
                             "`$skewt <station> <time>` or "
                             "`$skewt <station> <model> <forecast_hour>`")

        z = df['height'].values * units.m
        p = df['pressure'].values * units.hPa
        T = df['temperature'].values * units.degC
        Td = df['dewpoint'].values * units.degC
        
        # --- FIX THE MASSIVE WIND SPEED BUG ---
        if observed:
            # Observed Wyoming data is in KNOTS, we must convert to m/s
            u = (df['u'].values * units.knots).to('m/s')
            v = (df['v'].values * units.knots).to('m/s')
        else:
            # BUFKIT data (forecast AND analysis) was already converted to m/s
            # in the parser
            u = df['u'].values * units('m/s')
            v = df['v'].values * units('m/s')
        
        sort_indices = np.argsort(-p.magnitude)
        z = z[sort_indices]
        p = p[sort_indices]
        T = T[sort_indices]
        Td = Td[sort_indices]
        u = u[sort_indices]
        v = v[sort_indices]
        
        wind_spd_kts = np.sqrt(u**2 + v**2).to('knots').magnitude
        z_km = z.to('km').magnitude
        Td = np.minimum(Td, T)

        T_kelvin = T.to('kelvin')
        Td_kelvin = Td.to('kelvin')

        # --- SHARPPY INTEGRATION (FIXED) ---
        # 1. Clean the arrays (SHARPpy hates NaNs and expects strict missing flags)
        p_list = list(np.nan_to_num(p.magnitude, nan=-9999.0))
        t_list = list(np.nan_to_num(T.magnitude, nan=-9999.0))
        td_list = list(np.nan_to_num(Td.magnitude, nan=-9999.0))
        z_list = list(np.nan_to_num(z.magnitude, nan=-9999.0))
        
        # --- HEIGHT SANITIZER (GLOBAL BALLOON FIX) ---
        # SHARPpy crashes if balloon data has duplicate or decreasing heights.
        # We enforce strict monotonicity by bumping bad heights by 1 meter.
        for i in range(1, len(z_list)):
            if z_list[i] != -9999.0 and z_list[i-1] != -9999.0:
                if z_list[i] <= z_list[i-1]:
                    z_list[i] = z_list[i-1] + 1.0
        
        # 2. SHARPpy expects Wind Direction & Speed, NOT U & V components! 
        wdir_list = list(np.nan_to_num(mpcalc.wind_direction(u, v).to('degrees').magnitude, nan=-9999.0))
        wspd_list = list(np.nan_to_num(np.sqrt(u**2 + v**2).to('knots').magnitude, nan=-9999.0))

        # --- STRATOSPHERE EXTENDER ---
        # If the balloon pops while the storm is still accelerating, SHARPpy will run out 
        # of data before the updraft hits 0 m/s. We append an artificial isothermal 
        # stratosphere up to 10 hPa to give it enough runway to calculate the MPL.
        if len(p_list) > 0 and p_list[-1] > 10.0 and p_list[-1] != -9999.0:
            top_p, top_t, top_z = p_list[-1], t_list[-1], z_list[-1]
            while top_p > 10.0:
                top_p = max(10.0, top_p - 5.0)
                top_z += 300.0  # Approx height gain per 5 hPa aloft
                p_list.append(top_p)
                t_list.append(top_t)         # Isothermal
                td_list.append(-99.0)        # Bone dry
                z_list.append(top_z)
                wdir_list.append(wdir_list[-1])
                wspd_list.append(wspd_list[-1])

        p_s, t_s, td_s = np.array(p_list), np.array(t_list), np.array(td_list)
        z_s, wdir_s, wspd_s = np.array(z_list), np.array(wdir_list), np.array(wspd_list)

        # 3. Build the extended profile
        prof_spc = profile.create_profile(profile='default', pres=p_s, hght=z_s, tmpc=t_s, dwpc=td_s, wdir=wdir_s, wspd=wspd_s, missing=-9999.0)

        # 4. Pull the exact SPC Effective Inflow Layer bounds
        spc_eil_pbot, spc_eil_ptop = params.effective_inflow_layer(prof_spc)
        
        # Sanitize SHARPpy's MaskedConstants into plain None so fallback logic triggers correctly
        if np.ma.is_masked(spc_eil_pbot) or np.ma.is_masked(spc_eil_ptop):
            spc_eil_pbot, spc_eil_ptop = None, None
        
        # 5. Get true Bunkers Storm Motion
        srwind = params.bunkers_storm_motion(prof_spc)
        rstu, rstv = srwind[0], srwind[1]  # Cleanly separate the Right Mover U and V components
        
        if spc_eil_pbot is not None and spc_eil_ptop is not None:
            # Convert EIL pressures to meters AGL for the wind scanner
            zbot_agl = interp.to_agl(prof_spc, interp.hght(prof_spc, spc_eil_pbot))
            ztop_agl = interp.to_agl(prof_spc, interp.hght(prof_spc, spc_eil_ptop))
            
            # SHARPpy's winds.helicity ALREADY returns m^2/s^2 (it converts the winds
            # to m/s internally via KTS2MS), so we must NOT re-apply a knots->m/s factor.
            _esrh_raw = winds.helicity(prof_spc, lower=zbot_agl, upper=ztop_agl, stu=rstu, stv=rstv)[0]
            spc_esrh = float(_esrh_raw) if not np.ma.is_masked(_esrh_raw) else np.nan
        else:
            spc_esrh = np.nan
        # -----------------------------------
        
        theta_e = mpcalc.equivalent_potential_temperature(p, T, Td)
        lcl_pressure, lcl_temperature = mpcalc.lcl(p[0], T[0], Td[0])

        p_truncated = p[p >= 100 * units.hPa]
        T_truncated = T[p >= 100 * units.hPa]
        Td_truncated = Td[p >= 100 * units.hPa]

        # Calculate Surface Based Parcel
        try:
            prof = mpcalc.parcel_profile(p_truncated, T[0], Td[0]).to('degC')
            sbcape, sbcin = mpcalc.surface_based_cape_cin(p, T, Td)
        except Exception as e: 
            logger.error(f"Error in SB parcel calc: {e}")
            sbcape = np.nan * units('J/kg')
            sbcin = np.nan * units('J/kg')

        # Calculate Mixed Layer Parcel
        try:
            parcel_p, parcel_t, parcel_td = mpcalc.mixed_parcel(p, T, Td, depth=100 * units.hPa)
            ml_prof = mpcalc.parcel_profile(p_truncated, parcel_t, parcel_td).to('degC')
            mlcape, mlcin = mpcalc.mixed_layer_cape_cin(p, T, Td, depth=100 * units.hPa)
        except Exception as e: 
            logger.error(f"Error in ML parcel calc: {e}")
            mlcape = np.nan * units('J/kg')
            mlcin = np.nan * units('J/kg')

        # Calculate Most Unstable Parcel
        try:
            mu_p, mu_t, mu_td, _ = mpcalc.most_unstable_parcel(p, T, Td, depth=300 * units.hPa)
            
            # Create a pressure array starting exactly at the MU parcel level
            p_mu_ascent = p_truncated[p_truncated <= mu_p]
            if len(p_mu_ascent) == 0 or p_mu_ascent[0] != mu_p:
                p_mu_ascent = np.insert(p_mu_ascent.magnitude, 0, mu_p.magnitude) * units.hPa
                
            mu_prof = mpcalc.parcel_profile(p_mu_ascent, mu_t, mu_td).to('degC')
            mucape, mucin = mpcalc.most_unstable_cape_cin(p, T, Td, depth=300 * units.hPa)
            
            # --- TRUE MAXIMUM PARCEL LEVEL (MPL) VIA SHARPPY ---
            try:
                mupcl = params.parcelx(prof_spc, flag=3) # flag=3 is Most Unstable
                
                # Safely extract SHARPpy's value, bypassing MaskedConstants
                try:
                    mpl_val = float(mupcl.mplpres) if hasattr(mupcl, 'mplpres') and not np.ma.is_masked(mupcl.mplpres) else np.nan
                except Exception:
                    mpl_val = np.nan
                
                if not np.isnan(mpl_val) and mpl_val > 0 and mpl_val != -9999.0:
                    true_mpl_p = mpl_val * units.hPa
                    # Ask SHARPpy to map the pressure to height using our new extended stratosphere
                    mpl_h_val = interp.hght(prof_spc, mpl_val)
                    if not np.ma.is_masked(mpl_h_val) and mpl_h_val != -9999.0:
                        mpl_height = float(mpl_h_val) * units.m
                    else:
                        mpl_height = np.nan * units.m
                else:
                    true_mpl_p = None
                    mpl_height = np.nan * units.m
            except Exception as e:
                logger.error(f"Error calculating true MPL: {e}")
                true_mpl_p = None
                mpl_height = np.nan * units.m
                
        except Exception as e:
            logger.error(f"Error in MU parcel calc: {e}")
            mucape = np.nan * units('J/kg')
            mucin = np.nan * units('J/kg')
            mu_p = None
            mu_prof = None
            p_mu_ascent = None
            true_mpl_p = None
            mpl_height = np.nan * units.m
            
        # Calculate Downdraft Profile
        try:
            valid_idx = np.where((p > 500 * units.hPa) & (~np.isnan(theta_e.magnitude)))[0]
            if len(valid_idx) > 0:
                min_idx = valid_idx[np.argmin(theta_e[valid_idx].magnitude)]
                down_prof = dry_adiabatic_descent(p[min_idx], T[min_idx], p_truncated) 
            else:
                down_prof = None
        except Exception as e: 
            logger.error(f"Error calculating downdraft: {e}")
            down_prof = None

        # Kinematics
        RM, LM, MW = mpcalc.bunkers_storm_motion(p, u, v, z)
        
        # --- Build storm motion directly from the most reliable source ---
        try:
            # Safely extract plain floats. Explicitly check for masks and SHARPpy's missing flag (-9999.0)
            if 'rstu' in locals() and not np.ma.is_masked(rstu) and float(rstu) != -9999.0 and not np.isnan(float(rstu)):
                su_val = float(rstu) * 0.514444
                sv_val = float(rstv) * 0.514444
            elif RM[0] is not None and not np.ma.is_masked(RM[0]):
                su_val = float(RM[0].to('m/s').magnitude)
                sv_val = float(RM[1].to('m/s').magnitude)
            else:
                su_val, sv_val = 0.0, 0.0
        except Exception:
            su_val, sv_val = 0.0, 0.0

        # Force brand-new quantities from raw floats. MetPy cannot reject this.
        # This completely prevents MaskedConstants from infecting the downstream Slinky/Hodograph math.
        storm_u = units.Quantity(su_val, 'm/s')
        storm_v = units.Quantity(sv_val, 'm/s')

        _, _, total_helicity1 = mpcalc.storm_relative_helicity(z, u, v, depth=1 * units.km, storm_u=storm_u, storm_v=storm_v)
        _, _, total_helicity3 = mpcalc.storm_relative_helicity(z, u, v, depth=3 * units.km, storm_u=storm_u, storm_v=storm_v)
        _, _, total_helicity6 = mpcalc.storm_relative_helicity(z, u, v, depth=6 * units.km, storm_u=storm_u, storm_v=storm_v)

        bshear1 = mpcalc.bulk_shear(p, u, v, height=z, depth=1 * units.km)
        bshear3 = mpcalc.bulk_shear(p, u, v, height=z, depth=3 * units.km)
        bshear6 = mpcalc.bulk_shear(p, u, v, height=z, depth=6 * units.km)
        
        bshear1_mag = np.sqrt(bshear1[0]**2 + bshear1[1]**2) if bshear1 is not None else np.nan * units('m/s')
        bshear3_mag = np.sqrt(bshear3[0]**2 + bshear3[1]**2) if bshear3 is not None else np.nan * units('m/s')
        bshear6_mag = np.sqrt(bshear6[0]**2 + bshear6[1]**2) if bshear6 is not None else np.nan * units('m/s')
        
        li = mpcalc.lifted_index(p, T, Td)
        si = mpcalc.showalter_index(p, T, Td)
        
        # Bulk Richardson Number = CAPE / BRN-shear, where BRN-shear is
        # ½·|mean 0-6 km wind − mean 0-500 m wind|² (density-weighted) — NOT the
        # 0-6 km endpoint bulk shear. SHARPpy's parcelx computes this canonically on
        # the MU parcel (pcl.brn), so use it; fall back to a MetPy mean-wind estimate
        # with SBCAPE only if the SHARPpy parcel is unavailable.
        brn = np.nan * units.dimensionless
        try:
            if 'mupcl' in locals() and mupcl is not None and not np.ma.is_masked(mupcl.brn) and np.isfinite(float(mupcl.brn)):
                brn = float(mupcl.brn) * units.dimensionless
            else:
                z_agl_m = (z - z[0]).to('m').magnitude
                m6 = z_agl_m <= 6000.0
                m05 = z_agl_m <= 500.0
                if m6.sum() >= 2 and m05.sum() >= 1 and not np.isnan(sbcape.magnitude):
                    du = (u[m6].mean() - u[m05].mean()).to('m/s').magnitude
                    dv = (v[m6].mean() - v[m05].mean()).to('m/s').magnitude
                    brn_shear = 0.5 * (du**2 + dv**2)
                    if brn_shear > 0:
                        brn = (sbcape.magnitude / brn_shear) * units.dimensionless
        except Exception as e:
            logger.error(f"Error calculating BRN: {e}")
            brn = np.nan * units.dimensionless
        
        idx_850 = np.where(p == p[np.argmin(np.abs(p - 850 * units.hPa))])[0][0]
        idx_500 = np.where(p == p[np.argmin(np.abs(p - 500 * units.hPa))])[0][0]
        shear_850_500 = np.sqrt((u[idx_850] - u[idx_500])**2 + (v[idx_850] - v[idx_500])**2)

        sbcape_val = sbcape.magnitude
        bshear_val = bshear6_mag.magnitude
        
        # Critical angle: angle between the 10 m–500 m shear vector and the 10 m
        # storm-relative inflow (Esterheld & Giuliano 2008); ~90° favors purely
        # streamwise inflow. It is a purely KINEMATIC quantity (not a function of
        # CAPE). We gate the display on CAPE>=1 only so it blanks in non-convective
        # profiles, then defer to MetPy's implementation with our storm motion.
        try:
            if (sbcape_val is None or np.isnan(sbcape_val) or sbcape_val < 1
                    or storm_u is None or np.isnan(storm_u.magnitude)):
                critical_angle = np.nan * units.degrees
            else:
                critical_angle = mpcalc.critical_angle(p, u, v, z, storm_u, storm_v).to('degrees')
        except Exception as e:
            logger.error(f"Error calculating critical angle: {e}")
            critical_angle = np.nan * units.degrees

        try: 
            sweat = mpcalc.sweat_index(p, T, Td, np.sqrt(u**2 + v**2).to('knots'), mpcalc.wind_direction(u, v))
        except Exception: 
            sweat = np.nan * units.dimensionless

        wet_bulb = mpcalc.wet_bulb_temperature(p, T_kelvin, Td_kelvin)
        kindex = mpcalc.k_index(p, T_kelvin, Td_kelvin)
        total_totals = calculate_total_totals(p, T, Td)
        temperature_advection = calculate_temperature_advection(p, u, v, station_lat)
        
        lfc_pressure, lfc_temperature = mpcalc.lfc(p, T, Td)
        el_pressure, el_temperature = mpcalc.el(p, T, Td)
        
        idx = np.where(T.magnitude < 0)[0]
        p_freeze = None
        if len(idx) > 0 and idx[0] > 0 and T[idx[0]] != T[idx[0]-1]:
            p_freeze = p[idx[0]-1] + (0 * units.degC - T[idx[0]-1]) * (p[idx[0]] - p[idx[0]-1]) / (T[idx[0]] - T[idx[0]-1]) 

        try:
            e_p = (mpcalc.mixing_ratio(mpcalc.saturation_vapor_pressure(Td[0]), p[0]) * p) / (0.622 + mpcalc.mixing_ratio(mpcalc.saturation_vapor_pressure(Td[0]), p[0]))
            diff = (T - mpcalc.dewpoint(e_p)).magnitude
            idx = np.where(np.diff(np.sign(diff)) != 0)[0]
            
            if len(idx) > 0:
                p1 = p[idx[0]]
                p2 = p[idx[0]+1]
                diff1 = diff[idx[0]]
                diff2 = diff[idx[0]+1]
                
                p_CCL = p1 - (p1 - p2) * (diff1 / (diff1 - diff2))
                T_CCL = np.interp(p_CCL.magnitude, p.magnitude[::-1], T.magnitude[::-1]) * T.units
                ccl_height = np.interp(p_CCL.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m
                Tc = (T_CCL.to('K') * (p[0] / p_CCL) ** 0.286).to('degC')
            else: 
                p_CCL = None
                T_CCL = None
                ccl_height = np.nan * units.m
                Tc = np.nan * units.degC
        except Exception: 
            p_CCL = None
            T_CCL = None
            ccl_height = np.nan * units.m
            Tc = np.nan * units.degC

        max_T = np.max(T) if len(T) > 0 else np.nan * units.degC
        
        if lcl_pressure is not None:
            # AGL height (subtract the surface height z[0]) — significant_tornado and
            # the storm-hazard `lcl_m < 1000` test both expect an AGL LCL height.
            lcl_height = (np.interp(lcl_pressure.magnitude, p.magnitude[::-1], z.magnitude[::-1]) - z[0].to('m').magnitude) * units.m
        else:
            lcl_height = np.nan * units.m
            
        if lfc_pressure is not None and not np.isnan(lfc_pressure.magnitude):
            lfc_height = np.interp(lfc_pressure.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m 
        else:
            lfc_height = np.nan * units.m
            
        if el_pressure is not None and not np.isnan(el_pressure.magnitude):
            el_height = np.interp(el_pressure.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m 
        else:
            el_height = np.nan * units.m
            
        if p_freeze is not None and not np.isnan(p_freeze.magnitude):
            fl_height = np.interp(p_freeze.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m 
        else:
            fl_height = np.nan * units.m

        # Fix scalar arrays from MetPy
        variables_to_check = [
            ('total_helicity1', total_helicity1), 
            ('total_helicity3', total_helicity3), 
            ('total_helicity6', total_helicity6), 
            ('bshear1_mag', bshear1_mag), 
            ('bshear3_mag', bshear3_mag), 
            ('bshear6_mag', bshear6_mag)
        ]
        
        for var_name, var in variables_to_check:
            if isinstance(var.magnitude, np.ndarray): 
                if var.magnitude.size > 0:
                    locals()[var_name] = var[0] 
                else:
                    locals()[var_name] = np.nan * var.units
        try:
            # Attempt to calculate EBWD for the true SPC formulation
            ebwd_ms = np.nan
            if spc_eil_pbot is not None and mupcl is not None and hasattr(mupcl, 'elpres') and float(mupcl.elpres) > 0:
                el_msl = interp.hght(prof_spc, float(mupcl.elpres))
                if float(el_msl) > 0:
                    el_agl = interp.to_agl(prof_spc, float(el_msl))
                    ebwd_top_msl = interp.to_msl(prof_spc, float(el_agl) * 0.5)
                    ebwd_top = float(interp.pres(prof_spc, ebwd_top_msl))
                    
                    if ebwd_top > 0:
                        ebwd_u, ebwd_v = winds.wind_shear(prof_spc, pbot=float(spc_eil_pbot), ptop=ebwd_top)
                        if float(ebwd_u) != -9999.0:
                            ebwd_ms = np.sqrt(float(ebwd_u)**2 + float(ebwd_v)**2) * 0.514444 # Knots to m/s
        
            # Route 1: True Effective SCP
            if 'spc_esrh' in locals() and not np.isnan(spc_esrh) and not np.isnan(ebwd_ms):
                esrh_m2s2 = spc_esrh * units('m^2/s^2')
                ebwd_vector = ebwd_ms * units('m/s')
                super_comp = mpcalc.supercell_composite(mucape, esrh_m2s2, ebwd_vector).to_base_units()
                
            # Route 2: Fixed-Layer Fallback SCP
            else:
                super_comp = mpcalc.supercell_composite(mucape, total_helicity3, bshear6_mag).to_base_units()
        
            sig_tor = mpcalc.significant_tornado(sbcape, lcl_height, total_helicity1, bshear6_mag).to_base_units()
        
        except Exception as e: 
            logger.error(f"Error calculating composite parameters: {e}")
            sig_tor = np.nan * units.dimensionless
            super_comp = np.nan * units.dimensionless

            
        if isinstance(sig_tor.magnitude, np.ndarray): 
            sig_tor = sig_tor[0] if sig_tor.magnitude.size > 0 else np.nan * units.dimensionless
        if isinstance(super_comp.magnitude, np.ndarray): 
            super_comp = super_comp[0] if super_comp.magnitude.size > 0 else np.nan * units.dimensionless

        RH = mpcalc.relative_humidity_from_dewpoint(T, Td) * 100
        p_mag = p.magnitude
        z_mag = z.magnitude
        T_mag = T.magnitude

        # --- BULLETPROOF SHIP CALCULATION ---
        try:
            if 500 >= np.nanmin(p_mag) and 500 <= np.nanmax(p_mag):
                z_500 = np.interp(500, p_mag[::-1], z_mag[::-1])
                T_500_val = np.interp(500, p_mag[::-1], T_mag[::-1])
            else:
                z_500 = np.nan
                T_500_val = np.nan

            if 700 >= np.nanmin(p_mag) and 700 <= np.nanmax(p_mag):
                z_700 = np.interp(700, p_mag[::-1], z_mag[::-1])
                T_700_val = np.interp(700, p_mag[::-1], T_mag[::-1])
                Td_700_val = np.interp(700, p_mag[::-1], Td.to('degC').magnitude[::-1])
            else:
                z_700 = np.nan
                T_700_val = np.nan
                Td_700_val = np.nan

            if not np.isnan(T_500_val) and not np.isnan(T_700_val) and z_500 > z_700:
                lr_700_500_val = (T_700_val - T_500_val) / ((z_500 - z_700) / 1000.0)
            else:
                lr_700_500_val = np.nan

            # Mixing ratio of the MOST-UNSTABLE parcel (g/kg), per the SPC definition.
            # Fall back to the 700 mb mixing ratio only if the MU parcel is unavailable.
            mumr_val = np.nan
            try:
                if 'mu_td' in locals() and mu_td is not None and 'mu_p' in locals() and mu_p is not None:
                    _e_mu = mpcalc.saturation_vapor_pressure(mu_td)
                    mumr_val = mpcalc.mixing_ratio(_e_mu, mu_p).to('g/kg').magnitude
            except Exception:
                mumr_val = np.nan
            if np.isnan(mumr_val) and not np.isnan(Td_700_val):
                _e700 = mpcalc.saturation_vapor_pressure(Td_700_val * units.degC)
                mumr_val = mpcalc.mixing_ratio(_e700, 700 * units.hPa).to('g/kg').magnitude

            mucape_val = mucape.magnitude if mucape is not None and hasattr(mucape, 'magnitude') else np.nan
            shear_val = bshear6_mag.to('m/s').magnitude if bshear6_mag is not None and hasattr(bshear6_mag, 'magnitude') else np.nan

            if all(not np.isnan(v) for v in [mucape_val, mumr_val, lr_700_500_val, T_500_val, shear_val]):
                # --- SPC input caps ---
                shr  = min(max(shear_val, 7.0), 27.0)   # 0-6 km shear confined to 7-27 m/s
                mr   = min(max(mumr_val, 11.0), 13.6)   # MU mixing ratio confined to 11-13.6 g/kg
                t500 = min(T_500_val, -5.5)             # 500 mb temp confined to <= -5.5 C
                ship_val = (mucape_val * mr * lr_700_500_val * (-t500) * shr) / 42000000.0
                # --- SPC multiplicative corrections for marginal environments ---
                if mucape_val < 1300:
                    ship_val *= (mucape_val / 1300.0)
                if lr_700_500_val < 5.8:
                    ship_val *= (lr_700_500_val / 5.8)
                fzl_agl = ((fl_height - z[0]).to('m').magnitude
                           if (fl_height is not None and not np.isnan(fl_height.magnitude)) else np.nan)
                if not np.isnan(fzl_agl) and fzl_agl < 2400:
                    ship_val *= (fzl_agl / 2400.0)
                ship = ship_val * units.dimensionless
            else:
                ship = np.nan * units.dimensionless
        except Exception as e:
            logger.error(f"Error calculating SHIP: {e}")
            ship = np.nan * units.dimensionless

        # Energy-Helicity Index (0-3 km): SBCAPE * SRH(0-3 km) / 160000 (Hart & Korotky).
        # Uses SBCAPE (not MUCAPE) to match the conventional EHI definition.
        ehi = (sbcape * total_helicity3) / 160000

        PWAT = mpcalc.precipitable_water(p, Td).to('inch').magnitude
        WB_surface = wet_bulb[0].to('degC').magnitude
        
        idx_wb0 = np.where(wet_bulb.magnitude < 0)[0]
        if len(idx_wb0) > 0 and idx_wb0[0] > 0 and (wet_bulb[idx_wb0[0]].magnitude - wet_bulb[idx_wb0[0]-1].magnitude) != 0:
            p1 = p[idx_wb0[0]-1]
            p2 = p[idx_wb0[0]]
            wb1 = wet_bulb[idx_wb0[0]-1].magnitude
            wb2 = wet_bulb[idx_wb0[0]].magnitude
            
            p_wb0 = p1 + (0 - wb1) * (p2 - p1) / (wb2 - wb1)
            wb0_height = np.interp(p_wb0.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m
        else: 
            wb0_height = np.nan * units.m

        surface_RH = mpcalc.relative_humidity_from_dewpoint(T[0], Td[0]) * 100 * units.percent
        surface_wet_bulb = wet_bulb[0].to('degC')
        
        precip_type, precip_conf, precip_reason = guess_precip_type(p, T, Td, wet_bulb, z, wb0_height)
        logger.info(f"Precipitation Type Diagnosis: {precip_type} | Confidence: {precip_conf} | Reason: {precip_reason}")

    except Exception as e:
        logger.error(f"Couldn't prepare the sounding data: {e}", exc_info=True)
        raise e

    try:
        # NOTE: no constrained layout here — every axes in this figure is
        # placed with an absolute rect, so the engine has no gridspec to
        # manage; it would only warn "no gridspecs with layoutgrids" per draw.
        fig = plt.figure(figsize=(30, 15))
        fig.set_facecolor(FIG_BG_COLOR)

        text_outline = TEXT_OUTLINE

        # --- EXACT ALIGNMENT ZONE ---
        skew = SkewT(fig, rotation=45, rect=[0.02, 0.18, 0.44, 0.77], aspect='auto')
        skew.ax.set_facecolor(AXES_BG_COLOR)
        skew.ax.margins(y=0)

        x1_vals = np.linspace(-100, 40, 8)
        x2_vals = np.linspace(-90, 50, 8)
        
        for i in range(0, 8): 
            skew.shade_area(y=[1050, 100], x1=x1_vals[i], x2=x2_vals[i], color='cyan', alpha=0.1, zorder=1)

        # --- RE-ADD AND CAPTURE THE TRACES ---
        t_line = skew.plot(p, T, 'r', linewidth=2, label='Temperature', path_effects=text_outline)[0]
        td_line = skew.plot(p, Td, 'g', linewidth=2, label='Dewpoint', path_effects=text_outline)[0]
        wb_line = skew.plot(p, wet_bulb.to('degC'), 'b', linestyle='--', linewidth=2, label='Wet Bulb', path_effects=text_outline)[0]

        # =================================================================
        # --- INTERACTIVE HOVER TRACING (mplcursors) ---
        # =================================================================
        try:
            # 1. Trace the Skew-T Lines (Temp, Dewpoint, Wetbulb).
            # The hodograph line (colored_line) is plotted later, so its cursor is
            # attached further down once that artist exists — see "HODOGRAPH HOVER".
            skew_cursor = mplcursors.cursor([t_line, td_line, wb_line], hover=True)
            @skew_cursor.connect("add")
            def on_skew_add(sel):
                # Format: Temp °C \n Pressure hPa
                sel.annotation.set_text(f"{sel.target[0]:.1f} °C\n{sel.target[1]:.0f} hPa")
                sel.annotation.get_bbox_patch().set(facecolor='#2B2B2B', edgecolor='white', alpha=0.9)
                sel.annotation.set_color('white')

            # Prevent garbage collection of the cursor (hodograph cursor appended later)
            fig._cursors = [skew_cursor]

        except Exception as e:
            logger.error(f"Interactive cursor failed to load: {e}")

        if 'prof' in locals() and prof is not None:
            skew.plot(p_truncated, prof, 'white', linewidth=2.5, label='SB Parcel')
            
        if 'ml_prof' in locals() and ml_prof is not None: 
            skew.plot(p_truncated, ml_prof, 'm', linewidth=2, label='ML Parcel', ls=(0, (5, 5)))
            
        if 'mu_prof' in locals() and mu_prof is not None and 'p_mu_ascent' in locals() and p_mu_ascent is not None: 
            skew.plot(p_mu_ascent, mu_prof, 'y', linewidth=2, label='MU Parcel', ls=(0, (2, 2)))
            
        if 'down_prof' in locals() and down_prof is not None: 
            skew.plot(p_truncated, down_prof, color='#a87308', linestyle='-.', linewidth=2.5, label='Downdraft')
        
        # Mask the data so barbs are only drawn at or below 100 hPa
        barb_mask = p >= 100 * units.hPa
        _barbs = skew.plot_barbs(p[barb_mask][::2], u[barb_mask][::2].to('knots'), v[barb_mask][::2].to('knots'), color='white', path_effects=text_outline)
        # Out of the tight bbox: the collection reports a box reaching ~0.9 in
        # above the diagram (far past any barb's ink), and reframe_to_content
        # kept that much empty canvas over the whole product.
        try:
            _barbs.set_in_layout(False)
        except Exception:
            pass
        skew.ax.set_xlim(-40, 60)
        
        if prof is not None:
            try: 
                skew.shade_cin(p_truncated, T_truncated, prof, Td_truncated) 
                skew.shade_cape(p_truncated, T_truncated, prof)
            except Exception: 
                pass

        skew.ax.axvline(0, color='cyan', linestyle='--', linewidth=2)
        skew.ax.set_xlabel('Temperature (°C)', weight='bold', color=GLASS_ACCENT, path_effects=text_outline)
        skew.ax.set_ylabel(f'Pressure ({p.units:~P})', weight='bold', color=GLASS_ACCENT, path_effects=text_outline)

        for label in skew.ax.get_xticklabels(): 
            label.set_path_effects(text_outline)
            
        for label in skew.ax.get_yticklabels(): 
            label.set_path_effects(text_outline)

        skew.plot_dry_adiabats(linewidth=1.5, color='brown', label='Dry Adiabat', ls=(0, (3, 1, 1, 1)))
        skew.plot_moist_adiabats(linewidth=1.5, color='purple', label='Moist Adiabat', ls='-.')
        skew.plot_mixing_lines(linewidth=1.5, color='#02a322', label='Mixing Ratio (g/kg)', ls=(5, (10, 3)))
        
        label_mixing_ratios(skew, path_effects=text_outline)
        label_ccl(skew, p, T, Td)

        # ====================== EIL BAR (SHARPpy SPC Method) ======================
        if spc_eil_pbot is not None and spc_eil_ptop is not None:
            eil_pbot = spc_eil_pbot * units.hPa
            eil_ptop = spc_eil_ptop * units.hPa
        else:
            # Fallback to Surface-to-LCL (or 3km) if the environment is completely stable
            eil_pbot = p[0]
            if lcl_pressure is not None and not np.isnan(lcl_pressure.magnitude):
                eil_ptop = lcl_pressure
            else:
                idx_3km = np.argmin(np.abs((z - z[0]).magnitude - 3000))
                eil_ptop = p[idx_3km]

        # Draw the purple I-bar + labels
        if eil_pbot is not None and eil_ptop is not None and hasattr(eil_pbot, 'magnitude') and not np.isnan(eil_pbot.magnitude):
            try:
                eil_zbot = np.interp(eil_pbot.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m
                eil_ztop = np.interp(eil_ptop.magnitude, p.magnitude[::-1], z.magnitude[::-1]) * units.m

                eil_zbot_agl = (eil_zbot - z[0]).to('m')
                eil_ztop_agl = (eil_ztop - z[0]).to('m')

                trans = mtransforms.blended_transform_factory(skew.ax.transAxes, skew.ax.transData)

                skew.ax.plot([0.035, 0.065], [eil_pbot.magnitude, eil_pbot.magnitude], color='#9b30ff', linewidth=3, transform=trans, zorder=10)
                skew.ax.plot([0.035, 0.065], [eil_ptop.magnitude, eil_ptop.magnitude], color='#9b30ff', linewidth=3, transform=trans, zorder=10)
                skew.ax.plot([0.05, 0.05], [eil_pbot.magnitude, eil_ptop.magnitude], color='#9b30ff', linewidth=3, transform=trans, zorder=10)

                # Top label (height AGL)
                skew.ax.text(0.04, eil_ptop.magnitude, f"{int(eil_ztop_agl.magnitude)}m", color='#9b30ff', fontsize=11, ha='right', va='center', transform=trans, path_effects=text_outline, zorder=10)

                # SHARPpy ESRH value label
                if 'spc_esrh' in locals() and not np.isnan(spc_esrh):
                    skew.ax.text(0.06, eil_ptop.magnitude, f"{int(spc_esrh)} m²/s²", color='#9b30ff', fontsize=11, ha='left', va='center', transform=trans, path_effects=text_outline, zorder=10)

                # Bottom label
                bot_label = 'SFC' if eil_zbot_agl.magnitude < 50 else f"{int(eil_zbot_agl.magnitude)}m"
                skew.ax.text(0.04, eil_pbot.magnitude, bot_label, color='#9b30ff', fontsize=11, ha='right', va='center', transform=trans, path_effects=text_outline, zorder=10)

            except Exception as e:
                logger.error(f"EIL bar error: {e}")
        # ====================== END EIL BAR ======================

        # ====================== 700-500 hPa LAPSE RATE BRACKET ======================
        if 'lr_700_500_val' in locals() and not np.isnan(lr_700_500_val):
            try:
                # Use a blended transform: X is a percentage of plot width (0.12), Y is data (hPa)
                trans_lr = mtransforms.blended_transform_factory(skew.ax.transAxes, skew.ax.transData)
                x_pos = 0.12 # 12% from the left edge, safely away from the EIL bar
                
                # Draw the vertical line and horizontal ticks
                skew.ax.plot([x_pos, x_pos], [700, 500], color='red', linewidth=2, transform=trans_lr, zorder=10)
                skew.ax.plot([x_pos - 0.015, x_pos + 0.015], [700, 700], color='red', linewidth=2, transform=trans_lr, zorder=10)
                skew.ax.plot([x_pos - 0.015, x_pos + 0.015], [500, 500], color='red', linewidth=2, transform=trans_lr, zorder=10)
                
                # Add the text label right above the 500 hPa tick
                skew.ax.text(x_pos, 480, f"{lr_700_500_val:.1f} °C/km", color='red', fontsize=11, ha='center', va='bottom', transform=trans_lr, path_effects=text_outline, zorder=10)
            except Exception as e:
                logger.error(f"Lapse rate bar error: {e}")
        # ============================================================================

        def plot_point(skew, pressure, temperature, marker, color, label):
            cond1 = pressure is not None
            cond2 = temperature is not None
            if cond1 and cond2:
                cond3 = not np.isnan(pressure.magnitude)
                cond4 = not np.isnan(temperature.magnitude)
                if cond3 and cond4:
                    cond5 = 100 <= pressure.magnitude <= 1000
                    # cond6 removed: Allow cold high-altitude temperatures (like the EL) to plot naturally
                    if cond5:
                        skew.ax.scatter(temperature, pressure, marker=marker, s=50, color=color, zorder=6)
                        skew.ax.text(temperature.magnitude + 2, pressure.magnitude, label, fontsize=10, color=color, path_effects=text_outline, zorder=6)

        # Calculate True MPL environmental temp for plotting (Using the extended array!)
        try:
            mpl_t_env = np.interp(true_mpl_p.magnitude, p_s[::-1], t_s[::-1]) * units.degC if true_mpl_p is not None else None
        except:
            mpl_t_env = None

        # Plot all key levels with strict color mapping
        plot_point(skew, lcl_pressure, lcl_temperature, 'o', '#FFA500', 'LCL')  # Orange
        plot_point(skew, lfc_pressure, lfc_temperature, 'o', '#00FF00', 'LFC')  # Lime
        plot_point(skew, el_pressure, el_temperature, 'o', '#00BFFF', 'EL')     # Deep Sky Blue
        plot_point(skew, true_mpl_p, mpl_t_env, 'o', '#FFD700', 'MPL')          # Gold
        
        if p_freeze is not None:
            plot_point(skew, p_freeze, 0 * units.degC, 'o', '#4D96FF', 'FL')
            
        # CCL is already fully handled and plotted inside label_ccl()

        skew.ax.set_ylim(1000, 100)

        # --- WIND SPEED VS HEIGHT ---
        ax_wind = fig.add_axes([0.48, 0.18, 0.03, 0.77])
        ax_wind.set_facecolor(AXES_BG_COLOR)
        ax_wind.set_yscale('log')
        ax_wind.margins(y=0)
        ax_wind.set_xlim(0, max(60, np.nanmax(wind_spd_kts) + 10))
        
        # Define the colormap and normalizer identical to the Hodograph
        wind_cmap = matplotlib.colormaps['gist_rainbow']
        wind_norm = Normalize(vmin=z.min().magnitude, vmax=z.max().magnitude)
        
        for p_val, z_val, w_val in zip(p.magnitude, z.magnitude, wind_spd_kts):
            if not np.isnan(w_val):
                # Sample the colormap directly based on MSL height
                bar_color = wind_cmap(wind_norm(z_val))
                ax_wind.plot([0, w_val], [p_val, p_val], color=bar_color, linewidth=2)
                
        ax_wind.set_xlabel('Wind (kt)', fontsize=8, weight='bold', color=GLASS_ACCENT, path_effects=text_outline)
        ax_wind.set_title('Wind', fontsize=10, weight='bold', path_effects=text_outline)
        ax_wind.grid(True, axis='x', color='#555555', linestyle=':', linewidth=0.5)
        
        for label in ax_wind.get_xticklabels(): 
            label.set_path_effects(text_outline)
            label.set_fontsize(8)
            
        ax_wind.set_ylim(1000, 100)
        ax_wind.set_yticks([1000, 850, 700, 500, 400, 300, 200, 100])
        ax_wind.yaxis.set_major_formatter(ticker.ScalarFormatter())
        ax_wind.yaxis.set_minor_formatter(ticker.NullFormatter()) 
        
        for label in ax_wind.get_yticklabels(): 
            label.set_path_effects(text_outline)
            label.set_fontsize(8)
            label.set_color('white')

        # --- TEMP ADVECTION ---
        min_len = min(len(temperature_advection.magnitude), len(p))
        t_adv = temperature_advection.magnitude[:min_len]
        p_adv = p[:min_len].magnitude

        ax_adv = fig.add_axes([0.52, 0.18, 0.03, 0.77])
        ax_adv.set_facecolor(AXES_BG_COLOR)
        ax_adv.set_yscale('log')
        ax_adv.margins(y=0)
        ax_adv.set_xlim(-10, 10)
        ax_adv.axvline(0, color='white', linestyle='-', linewidth=1)
        
        ax_adv.plot(t_adv, p_adv, color='white', linewidth=1)
        ax_adv.fill_betweenx(p_adv, 0, t_adv, where=(t_adv > 0), color='red', alpha=0.6)
        ax_adv.fill_betweenx(p_adv, 0, t_adv, where=(t_adv < 0), color='blue', alpha=0.6)
        
        ax_adv.set_xlabel('Adv (°C/hr)', fontsize=8, weight='bold', color=GLASS_ACCENT, path_effects=text_outline)
        ax_adv.set_title('Temp Adv', fontsize=10, weight='bold', path_effects=text_outline)
        ax_adv.grid(True, axis='x', color='#555555', linestyle=':', linewidth=0.5)
        
        for label in ax_adv.get_xticklabels(): 
            label.set_path_effects(text_outline)
            label.set_fontsize(8)
            
        ax_adv.set_ylim(1000, 100)
        ax_adv.tick_params(axis='y', which='both', left=False, right=False, labelleft=False)

        # --- PERFECTLY SQUARE HODOGRAPH ---
        max_wind_val = np.sqrt(u**2 + v**2).max().magnitude
        component_range = max(60, max_wind_val * 1.2)
        
        ax_hodo = plt.axes((0.57, 0.18, 0.385, 0.77)) 
        h = Hodograph(ax_hodo, component_range=component_range)
        ax_hodo.set_facecolor(AXES_BG_COLOR)
        h.ax.margins(0)

        theta = np.linspace(0, 2*np.pi, 100)
        wind_levels = np.linspace(0, component_range, 10)
        
        for level in wind_levels[1:-1]: 
            h.ax.fill(level * np.cos(theta), level * np.sin(theta), color='white', alpha=0.05)
            
        h.add_grid(increment=20, linestyle='--', linewidth=1, color='#555555')
        
        cmap = matplotlib.colormaps['gist_rainbow']
        norm = Normalize(vmin=z.min().magnitude, vmax=z.max().magnitude)
        
        colored_line = h.plot_colormapped(u, v, c=z.magnitude, linewidth=6, cmap=cmap, norm=norm, label='0-12km WIND')

        # --- HODOGRAPH HOVER TRACING (mplcursors) ---
        # Attached here (not in the earlier Skew-T cursor block) because colored_line
        # only exists after plot_colormapped above. Appends to fig._cursors so both the
        # Skew-T and hodograph cursors survive garbage collection.
        try:
            hodo_cursor = mplcursors.cursor(colored_line, hover=True)
            @hodo_cursor.connect("add")
            def on_hodo_add(sel):
                # Format: U m/s \n V m/s
                sel.annotation.set_text(f"U: {sel.target[0]:.1f} m/s\nV: {sel.target[1]:.1f} m/s")
                sel.annotation.get_bbox_patch().set(facecolor='#2B2B2B', edgecolor='white', alpha=0.9)
                sel.annotation.set_color('white')
            if hasattr(fig, '_cursors'):
                fig._cursors.append(hodo_cursor)
            else:
                fig._cursors = [hodo_cursor]
        except Exception as e:
            logger.error(f"Hodograph cursor failed to load: {e}")

        cbar_ax = fig.add_axes([0.965, 0.18, 0.015, 0.77])
        cbar = plt.colorbar(colored_line, cax=cbar_ax, orientation='vertical', extend='both')
        cbar.set_label('Height (m)', color=GLASS_ACCENT, path_effects=text_outline)
        
        for label in cbar.ax.get_yticklabels(): 
            label.set_path_effects(text_outline)

        h.ax.scatter(0, 0, marker='+', color='white', s=200, linewidths=2, zorder=6)
        h.ax.scatter(0, 0, marker='o', facecolors='none', edgecolors='white', s=100, linewidths=1.5, zorder=6)

        ax_hodo.set_xlabel('U component (m/s)', weight='bold', color=GLASS_ACCENT, path_effects=text_outline, labelpad=1.5)
        ax_hodo.set_ylabel('V component (m/s)', weight='bold', color=GLASS_ACCENT, path_effects=text_outline)
        ax_hodo.set_title(f'Hodograph {title}', path_effects=text_outline)

        for label in ax_hodo.get_xticklabels():
            label.set_path_effects(text_outline)
        for label in ax_hodo.get_yticklabels():
            label.set_path_effects(text_outline)

        z_agl = z - z[0]
        idx_6km = np.argmin(np.abs(z_agl.magnitude - 6000))
        idx_3km = np.argmin(np.abs(z_agl.magnitude - 3000))
        idx_1km = np.argmin(np.abs(z_agl.magnitude - 1000))
        
        h.ax.scatter(u[0], v[0], color='blue', marker='o', s=100, edgecolor='white', label='Surface Wind', zorder=4)
        h.ax.scatter(u[idx_6km], v[idx_6km], color='cyan', marker='x', s=100, label='6 km Wind', zorder=4)
        h.ax.text(u[idx_6km].magnitude + 2, v[idx_6km].magnitude + 2, '6 km', color='cyan', fontsize=10, path_effects=text_outline)
        
        # ====================================================================
        # --- SHARPPY HODOGRAPH KINEMATICS (BUNKERS, CORFIDI, MEAN WIND) ---
        # ====================================================================
        
        # Override MetPy points with true SHARPpy Bunkers points
        rm_kts = params.bunkers_storm_motion(prof_spc)

        # Helper to safely extract a float from SHARPpy's output
        def safe_float(val, multiplier=1.0):
            try:
                if np.ma.is_masked(val) or float(val) == -9999.0 or np.isnan(float(val)):
                    return np.nan
                return float(val) * multiplier
            except Exception:
                return np.nan

        rm_u_shp = safe_float(rm_kts[0], 0.514444)
        rm_v_shp = safe_float(rm_kts[1], 0.514444)
        lm_u_shp = safe_float(rm_kts[2], 0.514444)
        lm_v_shp = safe_float(rm_kts[3], 0.514444)
        
        if not np.isnan(rm_u_shp) and not np.isnan(rm_v_shp):
            h.ax.scatter(rm_u_shp, rm_v_shp, color='none', edgecolor='red', marker='o', s=150, linewidths=2, zorder=6, label='Bunkers RM')
            h.ax.scatter(rm_u_shp, rm_v_shp, color='red', marker='+', s=100, linewidths=2, zorder=6)
            
        if not np.isnan(lm_u_shp) and not np.isnan(lm_v_shp):
            h.ax.scatter(lm_u_shp, lm_v_shp, color='white', edgecolor='#00BFFF', marker='o', s=100, zorder=6, label='Bunkers LM')

        # MW (Mean Wind) from SHARPpy
        try:
            mw_raw_u, mw_raw_v = winds.mean_wind(prof_spc, pbot=600, ptop=100)
            mw_u, mw_v = safe_float(mw_raw_u, 0.514444), safe_float(mw_raw_v, 0.514444)
            if not np.isnan(mw_u) and not np.isnan(mw_v):
                h.ax.scatter(mw_u, mw_v, color='white', edgecolor='black', marker='s', s=80, zorder=6, label='Mean Wind')
        except Exception:
            mw_u, mw_v = np.nan, np.nan

        # UP and DP (True SHARPpy Corfidi Vectors)
        try:
            # SHARPpy calculates both Corfidi vectors in a single function call
            # Returns: (up_u, up_v, dn_u, dn_v)
            corfidi_kts = winds.corfidi_mcs_motion(prof_spc)
            
            up_u_shp, up_v_shp = safe_float(corfidi_kts[0], 0.514444), safe_float(corfidi_kts[1], 0.514444)
            dp_u_shp, dp_v_shp = safe_float(corfidi_kts[2], 0.514444), safe_float(corfidi_kts[3], 0.514444)
            
            if not np.isnan(up_u_shp) and not np.isnan(up_v_shp):
                h.ax.scatter(up_u_shp, up_v_shp, color='none', edgecolor='#00BFFF', marker='o', s=60, linewidths=1.5, zorder=7, label='Corfidi UP')
            
            if not np.isnan(dp_u_shp) and not np.isnan(dp_v_shp):
                h.ax.scatter(dp_u_shp, dp_v_shp, color='none', edgecolor='#00BFFF', marker='o', s=60, linewidths=1.5, zorder=7, label='Corfidi DP')
        except Exception as e:
            logger.error(f"Corfidi plotting error: {e}")
            corfidi_kts = [np.nan, np.nan, np.nan, np.nan] # Prevent label block from crashing
            up_u_shp, up_v_shp, dp_u_shp, dp_v_shp = np.nan, np.nan, np.nan, np.nan

        # Helper with safe formatting for missing data (Strips strings to mimic SHARPpy)
        def get_speed_dir_str(u_knots, v_knots):
            if np.ma.is_masked(u_knots) or np.ma.is_masked(v_knots) or np.isnan(float(u_knots)):
                return "---", "---"
            u_f, v_f = float(u_knots), float(v_knots)
            speed = np.sqrt(u_f**2 + v_f**2)
            direction = (np.degrees(np.arctan2(u_f, v_f)) + 180) % 360
            return f"{direction:.0f}", f"{speed:.0f}"

        # Draw the labels natively in exact SHARPpy format (e.g. "230/15 RM")
        if not np.isnan(rm_u_shp) and not np.isnan(rm_v_shp):
            rm_dir_str, rm_spd_str = get_speed_dir_str(rm_kts[0], rm_kts[1])
            h.ax.text(rm_u_shp + 2, rm_v_shp - 2.5, f'{rm_dir_str}/{rm_spd_str} RM', weight='bold', ha='left', va='top', fontsize=10, path_effects=text_outline, color='white')
            
        if not np.isnan(lm_u_shp) and not np.isnan(lm_v_shp):
            lm_dir_str, lm_spd_str = get_speed_dir_str(rm_kts[2], rm_kts[3])
            h.ax.text(lm_u_shp + 2, lm_v_shp - 2.5, f'{lm_dir_str}/{lm_spd_str} LM', weight='bold', ha='left', va='top', fontsize=10, path_effects=text_outline, color='white')
            
        if not np.isnan(mw_u) and not np.isnan(mw_v):
            h.ax.text(mw_u + 2, mw_v - 2.5, 'MW', weight='bold', ha='left', va='top', fontsize=10, path_effects=text_outline, color='white')

        if not np.isnan(up_u_shp) and not np.isnan(up_v_shp):
            up_dir, up_spd = get_speed_dir_str(corfidi_kts[0], corfidi_kts[1])
            h.ax.text(up_u_shp, up_v_shp - 2.5, f'UP={up_dir}/{up_spd}', color='#00BFFF', fontsize=9, fontweight='bold', path_effects=text_outline, ha='center', va='top')

        if not np.isnan(dp_u_shp) and not np.isnan(dp_v_shp):
            dp_dir, dp_spd = get_speed_dir_str(corfidi_kts[2], corfidi_kts[3])
            h.ax.text(dp_u_shp, dp_v_shp - 2.5, f'DP={dp_dir}/{dp_spd}', color='#00BFFF', fontsize=9, fontweight='bold', path_effects=text_outline, ha='center', va='top')

        # --- HODOGRAPH KINEMATIC LINES ---
        # 1. Inflow Vector (RM to Surface) - The "White Dotted" line
        if not np.isnan(rm_u_shp) and not np.isnan(rm_v_shp):
            h.ax.plot([rm_u_shp, u[0].magnitude], [rm_v_shp, v[0].magnitude], 
                      color='white', linewidth=2, linestyle=':', zorder=4)

            # 2. 0-3km RM Bounds (Cyan)
            h.ax.plot([rm_u_shp, u[idx_3km].magnitude], [rm_v_shp, v[idx_3km].magnitude], 
                      color='cyan', linewidth=2, linestyle='--', label='0-3km RM Bounds', zorder=5)

        # --- DYNAMIC EFFECTIVE SRH HODOGRAPH SHADING ---
        if 'eil_pbot' in locals() and eil_pbot is not None and eil_ptop is not None and not np.isnan(eil_pbot.magnitude):
            # 1. Find the closest indices to the EIL top and bottom
            idx_eil_bot = np.argmin(np.abs(p.magnitude - eil_pbot.magnitude))
            idx_eil_top = np.argmin(np.abs(p.magnitude - eil_ptop.magnitude))
            
            # 2. Draw Purple Dashes to frame the Effective Inflow Layer bounds
            h.ax.plot([RM[0].magnitude, u[idx_eil_bot].magnitude], [RM[1].magnitude, v[idx_eil_bot].magnitude], color='#9b30ff', linewidth=2, linestyle='--', zorder=6)
            h.ax.plot([RM[0].magnitude, u[idx_eil_top].magnitude], [RM[1].magnitude, v[idx_eil_top].magnitude], color='#9b30ff', linewidth=2, linestyle='--', zorder=6)

            # 3. Slice the arrays and anchor directly to the updated RM point
            u_esrh = np.concatenate(([RM[0].magnitude], u[idx_eil_bot:idx_eil_top+1].magnitude))
            v_esrh = np.concatenate(([RM[1].magnitude], v[idx_eil_bot:idx_eil_top+1].magnitude))
            
            # 4. Fill the area!
            h.ax.fill(u_esrh, v_esrh, color='#9b30ff', alpha=0.5, edgecolor='white', linewidth=1.5, label='Effective SRH', zorder=2)
            
        else:
            # Fallback to standard 0-3km and 0-1km shading if the environment has no valid EIL
            u_srh3 = np.concatenate(([RM[0].magnitude], u[:idx_3km+1].magnitude))
            v_srh3 = np.concatenate(([RM[1].magnitude], v[:idx_3km+1].magnitude))
            h.ax.fill(u_srh3, v_srh3, color='blue', alpha=0.2, label='0-3km SRH', zorder=1)
            
            u_srh1 = np.concatenate(([RM[0].magnitude], u[:idx_1km+1].magnitude))
            v_srh1 = np.concatenate(([RM[1].magnitude], v[:idx_1km+1].magnitude))
            h.ax.fill(u_srh1, v_srh1, color='cyan', alpha=0.4, label='0-1km SRH', zorder=2)

        # --- RE-SPACED BOTTOM GRAPHS (Avoiding Collision with SARS) ---
        w_ax = 0.075
        h_ax = 0.16
        
        sig_tor_ax = fig.add_axes([0.02, -0.06, w_ax, h_ax])
        for i in range(10): 
            color = '#383838' if i % 2 != 0 else AXES_BG_COLOR
            sig_tor_ax.axhspan(i, i+1, color=color, alpha=0.4, zorder=0)
            
        sig_tor_ax.set_title('Significant Tornado Parameter', fontsize=10, weight='bold', path_effects=text_outline)
        
        if not np.isnan(sig_tor.magnitude):
            sig_tor_ax.bar(0, sig_tor.magnitude.item(), color='blue', width=0.5)
            sig_tor_ax.text(0, sig_tor.magnitude.item() + 0.1, f'{sig_tor.magnitude.item():.1f}', ha='center', va='bottom', fontsize=8, path_effects=text_outline, color='white')
        else: 
            sig_tor_ax.text(0.5, 0.5, 'N/A', transform=sig_tor_ax.transAxes, fontsize=8, ha='center', va='center', path_effects=text_outline, color='white')
            
        sig_tor_ax.axhline(1, color='red', linestyle='--', linewidth=1)
        sig_tor_ax.set_xlim(-0.5, 0.5)
        sig_tor_ax.set_ylim(0, 10)
        sig_tor_ax.set_xticks([])
        sig_tor_ax.set_ylabel('SIG TOR', fontsize=8, color=GLASS_ACCENT, path_effects=text_outline)
        
        for label in sig_tor_ax.get_yticklabels(): 
            label.set_path_effects(text_outline)
            
        sig_tor_ax.grid(True, axis='y', color='#555555', linestyle='--', linewidth=0.5)

        sr_wind_ax = fig.add_axes([0.115, -0.06, w_ax, h_ax])
        u_sr = u - storm_u
        v_sr = v - storm_v
        sr_wind_speed = np.sqrt(u_sr**2 + v_sr**2).to('knots')
        
        for i in range(7): 
            color = '#383838' if i % 2 != 0 else AXES_BG_COLOR
            sr_wind_ax.axvspan(i*10, (i+1)*10, color=color, alpha=0.4, zorder=0)
        
        layers = [
            (0, 2, 'red', 'Lower (0-2 km)'), 
            (4, 6, '#e6d800', 'Mid (4-6 km)'), 
            (9, 11, 'cyan', 'Upper (9-11 km)')
        ]
        
        for i, (lower, upper, color, label) in enumerate(layers):
            mask = (z_km >= lower) & (z_km <= upper)
            if np.any(mask): 
                sr_wind_ax.barh(i, np.mean(sr_wind_speed[mask].magnitude), color=color, height=0.5, label=label)

        sr_wind_ax.axvline(15, color='white', linestyle='-.', linewidth=1, label='15 kts (Severe)')
        sr_wind_ax.axvline(50, color='purple', linestyle='-.', linewidth=1, label='50 kts (Supercell)')
        
        sr_wind_ax.set_xlim(0, 70)
        sr_wind_ax.set_ylim(-0.5, 2.5)
        sr_wind_ax.set_yticks([0, 1, 2])
        sr_wind_ax.set_yticklabels(['Lower', 'Mid', 'Upper'])
        sr_wind_ax.set_xlabel('SR Wind (kts)', fontsize=8, color=GLASS_ACCENT, path_effects=text_outline)
        sr_wind_ax.set_title('Storm Relative Wind\nvs Height', fontsize=10, weight='bold', path_effects=text_outline)
        sr_wind_ax.tick_params(axis='both', labelsize=6)
        
        for label in sr_wind_ax.get_xticklabels():
            label.set_path_effects(text_outline)
        for label in sr_wind_ax.get_yticklabels():
            label.set_path_effects(text_outline)
            
        sr_wind_ax.grid(True, color='#555555', linestyle='--', linewidth='0.5')
        sr_legend = sr_wind_ax.legend(loc='upper right', fontsize=6)
        sr_legend.get_frame().set_edgecolor(GLASS_ACCENT)
        sr_legend.get_frame().set_linewidth(1.2)
        
        for text in sr_legend.get_texts(): 
            text.set_color("white")
            text.set_path_effects(text_outline)

        storm_slinky_ax = fig.add_axes([0.21, -0.06, w_ax, h_ax])
        storm_slinky_ax.set_facecolor(AXES_BG_COLOR)

        x = [0]
        y = [0]
        
        for i in range(1, len(z)):
            if z[i].to('km').magnitude > 3: 
                break
            dt = (z[i] - z[i-1]).to('m').magnitude / 10
            x.append(x[-1] + u_sr[i-1].magnitude * dt)
            y.append(y[-1] + v_sr[i-1].magnitude * dt)

        storm_slinky_ax.plot(x, y, color='purple', linewidth=2, label='Storm Slinky')
        storm_slinky_ax.scatter(x, y, c=z[:len(x)].to('km').magnitude, cmap='brg', s=30)
        storm_slinky_ax.grid(True, color='#555555', linestyle='--', linewidth=0.5)
        
        storm_slinky_ax.axvline(0, color='white', linewidth=2, zorder=0)
        storm_slinky_ax.axhline(0, color='white', linewidth=2, zorder=0)
        
        for i in range(10): 
            color = '#383838' if i % 2 != 0 else AXES_BG_COLOR
            storm_slinky_ax.axvspan(-5000 + i*1000, -4000 + i*1000, color=color, alpha=0.4, zorder=0)
            
        storm_slinky_ax.set_xlabel('X Displacement (m)', fontsize=8, color=GLASS_ACCENT, path_effects=text_outline)
        storm_slinky_ax.set_ylabel('Y Displacement (m)', fontsize=8, color=GLASS_ACCENT, path_effects=text_outline)
        storm_slinky_ax.set_title('Storm Slinky\n(Trajectory starting at (0,0) at LFC)', fontsize=10, weight='bold', path_effects=text_outline)
        storm_slinky_ax.set_xlim(-5000, 5000)
        storm_slinky_ax.set_ylim(-5000, 5000)
        storm_slinky_ax.tick_params(axis='both', labelsize=6)
        
        for label in storm_slinky_ax.get_xticklabels():
            label.set_path_effects(text_outline)
        for label in storm_slinky_ax.get_yticklabels():
            label.set_path_effects(text_outline)

        norm_slinky = Normalize(vmin=0, vmax=3)
        cbar_slinky = plt.colorbar(ScalarMappable(norm=norm_slinky, cmap='brg'), ax=storm_slinky_ax, orientation='vertical', pad=0.01, fraction=0.046)
        cbar_slinky.set_label('Height (km)', color=GLASS_ACCENT, fontsize=8, path_effects=text_outline)
        
        for label in cbar_slinky.ax.get_yticklabels(): 
            label.set_path_effects(text_outline)

        storm_speed = np.sqrt(storm_u.magnitude**2 + storm_v.magnitude**2)
        scale_factor = min(4000 / 20, 5000 / storm_speed) if storm_speed > 0 else 1
        
        scaled_u = storm_u.magnitude * scale_factor
        scaled_v = storm_v.magnitude * scale_factor
        storm_slinky_ax.plot([0, scaled_u], [0, scaled_v], color='white', linewidth=2, label='Storm Motion (RM)')

        if lfc_height is not None and el_height is not None and not np.isnan([lfc_height.magnitude, el_height.magnitude]).any():
            try:
                height_diff = (el_height - lfc_height).to('km').magnitude
                if height_diff == 0:
                    angle_deg = 90.0
                else:
                    angle_deg = abs(np.arctan2(height_diff, (storm_speed * (height_diff * 1000 / 10)) / 1000) * (180 / np.pi))
                    
                storm_slinky_ax.text(4500, 4500, f'Updraft Tilt: {angle_deg:.1f}°', fontsize=8, color='white', ha='right', va='top', path_effects=text_outline)
            except Exception: 
                pass

        storm_slinky_ax.text(4800, -4800, f'Speed: {storm_speed:.1f} m/s', fontsize=6, color='white', ha='right', va='bottom', path_effects=text_outline)
        slinky_legend = storm_slinky_ax.legend(loc='upper left', fontsize=8, frameon=True)
        slinky_legend.get_frame().set_edgecolor(GLASS_ACCENT)
        slinky_legend.get_frame().set_linewidth(1.2)
        
        for text in slinky_legend.get_texts(): 
            text.set_color("white")
            text.set_path_effects(text_outline)

        theta_e_ax = fig.add_axes([0.33, -0.06, w_ax, h_ax])
        theta_e_ax.plot(theta_e, p, color='white', linewidth=1.5, path_effects=[pe.withStroke(linewidth=3.5, foreground='#9b30ff'), pe.Normal()])
        theta_e_ax.set_xlabel('Theta-E (K)', fontsize=8, color=GLASS_ACCENT, path_effects=text_outline)
        theta_e_ax.set_ylabel('Hectopascal (hPa)', fontsize=8, color=GLASS_ACCENT, path_effects=text_outline)
        theta_e_ax.set_title('Theta-e(K)/Pressure(hPa)', fontsize=10, weight='bold', path_effects=text_outline)
        theta_e_ax.invert_yaxis()
        theta_e_ax.set_xlim(280, 360)
        theta_e_ax.set_ylim(1000, 100)
        theta_e_ax.tick_params(axis='both', labelsize=6)
        
        for label in theta_e_ax.get_xticklabels():
            label.set_path_effects(text_outline)
        for label in theta_e_ax.get_yticklabels():
            label.set_path_effects(text_outline)
            
        theta_e_ax.grid(True, color='#555555', linestyle='--', linewidth=0.5)
        
        for i in range(9): 
            color = '#383838' if i % 2 != 0 else AXES_BG_COLOR
            theta_e_ax.axhspan(1000 - i*100, 900 - i*100, color=color, alpha=0.4, zorder=0)

        # Define a function to determine the storm hazard based on the input parameters
        def determine_storm_hazard(sbcape, total_helicity1, lcl_height, bshear6_mag, mucape, PWAT, surface_RH, super_comp, ship):
            # Helper to safely extract float values from MetPy Quantities or Arrays
            def get_val(var, target_unit=None):
                if var is None: return 0.0
                try:
                    # Convert to requested unit if the variable is a Pint Quantity
                    if target_unit and hasattr(var, 'to'):
                        val = var.to(target_unit).magnitude
                    else:
                        val = getattr(var, 'magnitude', var)
                    
                    # Safely extract scalar from 1D numpy arrays
                    if isinstance(val, np.ndarray):
                        val = float(val[0]) if val.size > 0 else 0.0
                        
                    return float(val) if not np.isnan(float(val)) else 0.0
                except Exception:
                    return 0.0

            # Safely extract and sanitize all parameters
            sc_val = get_val(super_comp)
            ship_val = get_val(ship)
            mucape_val = get_val(mucape, 'J/kg')
            sbcape_val = get_val(sbcape, 'J/kg')
            shear_kts = get_val(bshear6_mag, 'knots') # 0-6 km Bulk Shear
            lcl_m = get_val(lcl_height, 'meters')
            srh1_val = get_val(total_helicity1)
            pwat_in = get_val(PWAT)
            rh_val = get_val(surface_RH)

            # 1. High-End Supercell / Large Hail Potential
            # Requires massive composite parameters or a blend of extreme instability and strong shear.
            if (sc_val >= 4.0 and mucape_val >= 1500) or (ship_val >= 1.5 and mucape_val >= 1500 and shear_kts >= 40):
                return "Significant Supercell / Large Hail Potential"

            # 2. Tornado Potential 
            # Requires surface-based instability, low cloud bases, strong low-level spin, and deep shear to sustain the updraft.
            if sbcape_val >= 500 and srh1_val >= 150 and lcl_m < 1000 and shear_kts >= 35:
                return "Tornado Potential"

            # 3. Severe Hail / Wind Potential
            # Needs organized deep-layer shear and solid instability.
            if mucape_val >= 1000 and shear_kts >= 35:
                if pwat_in > 1.6:
                    return "Severe Wind & Hail Potential" # High moisture points toward water-loaded downbursts
                else:
                    return "Severe Hail Potential"

            # 4. Strong Downburst Potential (Inverted-V Profiles)
            # High cloud bases, dry surface air for evaporative cooling, and decent CAPE.
            if sbcape_val >= 800 and rh_val < 50 and lcl_m > 1500:
                return "Strong Downburst Potential"

            # 5. Marginal Severe Potential (The Balancing Act)
            # Either a classic pulse-storm environment (High CAPE, Weak Shear) or an HSLC setup (Low CAPE, Strong Shear).
            if (mucape_val >= 1500 and shear_kts >= 20) or (mucape_val >= 400 and shear_kts >= 40):
                return "Marginal Severe Potential"

            # 6. General Thunderstorms
            # Enough juice to spark lightning, but the kinematics are too weak to organize the storms.
            if mucape_val >= 150:
                return "General Thunderstorms"

            return "No Significant Hazard"

        storm_hazard = determine_storm_hazard(sbcape, total_helicity1, lcl_height, bshear6_mag, mucape, PWAT, surface_RH, super_comp, ship)
        
        bbox_props = dict(facecolor=AXES_BG_COLOR, alpha=0.8, edgecolor='#555555', pad=3)
        
        '''# Add the storm hazard text to the plot
        theta_e_ax.text(0.02, 0.98, f'Storm Hazard: {storm_hazard}', transform=theta_e_ax.transAxes, 
                        verticalalignment='top', bbox=bbox_props, fontsize=8, path_effects=text_outline)'''
        
        # =================================================================
        # --- EXTRACT PARCEL DATA (SHARPpy) ---
        # =================================================================
        def extract_pcl(pcl_obj):
            def sf(val):
                try: return float(val) if not np.ma.is_masked(val) and float(val) != -9999.0 else np.nan
                except: return np.nan
                
            def p_to_h(p_val):
                if np.isnan(p_val) or p_val <= 0: return np.nan
                h = interp.hght(prof_spc, p_val)
                return float(h) if not np.ma.is_masked(h) and h != -9999.0 else np.nan
            
            return {
                'cape': sf(pcl_obj.bplus), 'cin': sf(pcl_obj.bminus), 'li': sf(pcl_obj.li5),
                'lcl': p_to_h(sf(pcl_obj.lclpres)), 'lfc': p_to_h(sf(pcl_obj.lfcpres)),
                'el': p_to_h(sf(pcl_obj.elpres)), 'mpl': p_to_h(sf(pcl_obj.mplpres))
            }

        sb_stats = extract_pcl(params.parcelx(prof_spc, flag=1))
        ml_stats = extract_pcl(params.parcelx(prof_spc, flag=4))
        mu_stats = extract_pcl(params.parcelx(prof_spc, flag=3))

        # --- Shared rectangle for the frosted backing panel AND the cyan grid border.
        # GY0 is the bottom of the LAST index row, so the rounded border doubles as
        # that row's bottom edge (no separate straight line beneath it). GY1 = top. ---
        GX0, GX1 = 0.582, 0.993
        GY0, GY1 = -0.0675, 0.149
        GRID_RADIUS = 0.008

        # --- BACKING PANEL for the parcel table + compact indices stack.
        # Sized just a hair larger than the grid (`_pm`) so only a thin frosted rim
        # frames the cyan edges; its radius matches the border so the corners align.
        # rim=False: no surrounding blue box; the excel grid lines carry the accent instead. ---
        _pm = 0.0015
        add_glass_panel(fig, GX0 - _pm, GY0 - _pm, (GX1 - GX0) + 2 * _pm, (GY1 - GY0) + 2 * _pm,
                        accent=GLASS_ACCENT, zorder=1, radius=GRID_RADIUS, shine=False, rim=False)

        # --- ROUNDED OUTER BOUNDARY for the whole (parcel + indices) grid.
        # A single rounded rect that matches the shadow panel's curved corners.
        # Every grid line below is clipped to this shape, so the perimeter
        # segments curve away at the corners instead of squaring off, and this
        # patch's own cyan edge draws the smooth border that hugs the shadow.
        # It rides on the shared rectangle; its curved bottom IS the last index
        # row's bottom edge (the straight bottom line is skipped below). ---
        grid_border = FancyBboxPatch(
            (GX0, GY0), GX1 - GX0, GY1 - GY0,
            boxstyle=f"round,pad=0,rounding_size={GRID_RADIUS}",
            transform=fig.transFigure, facecolor='none',
            edgecolor=GLASS_ACCENT, linewidth=1.4, zorder=2.5, clip_on=False)
        fig.add_artist(grid_border)

        def _grid_line(xs, ys, **kw):
            """Add a figure-level grid line clipped to the rounded boundary so it
            can't extend past the curved corners."""
            ln = plt.Line2D(xs, ys, transform=fig.transFigure, **kw)
            ln.set_clip_path(grid_border)
            fig.add_artist(ln)

        # --- EXCEL-STYLE GRID FOR PARCEL TABLE ---
        tbl_h_lines = [0.149, 0.128, 0.108, 0.088, 0.068]
        # Shifted right (Starts at 0.582) to clear the SARS box! Outer columns
        # (0.582 / 0.993) snap to the rounded border so the sides sit flush.
        tbl_v_lines = [0.582, 0.665, 0.710, 0.750, 0.795, 0.840, 0.890, 0.945, 0.993]

        for y in tbl_h_lines:
            _grid_line([tbl_v_lines[0], tbl_v_lines[-1]], [y, y], color=GLASS_ACCENT, linewidth=1.0)
        for x in tbl_v_lines:
            _grid_line([x, x], [tbl_h_lines[0], tbl_h_lines[-1]], color=GLASS_ACCENT, linewidth=1.2)

        # --- Render Parcel Table Headers ---
        table_cols = [
            ("PARCEL", 0.590, 'left'), ("CAPE", 0.705, 'right'), ("CIN", 0.745, 'right'), 
            ("LCL", 0.790, 'right'), ("LFC", 0.835, 'right'), ("EL", 0.885, 'right'), 
            ("MPL", 0.940, 'right'), ("LI", 0.985, 'right')
        ]
        
        y_hdr = 0.1385 # Mathematically centered between the top two horizontal lines
        for name, x, align in table_cols:
            plt.figtext(x, y_hdr, name, weight='bold', fontsize=10, color='cyan', ha=align, va='center', path_effects=text_outline)

        # --- Render Parcel Table Rows ---
        def fmt(val, is_h=False, is_li=False):
            if np.isnan(val): return "---"
            if is_li: return f"{val:.0f}"
            if is_h: return f"{val:.0f}m"
            return f"{val:.0f}"

        rows = [
            ("SFC BASE", sb_stats, 0.118),      # Centered between 0.128 and 0.108
            ("MIXED (100mb)", ml_stats, 0.098), # Centered between 0.108 and 0.088
            ("MOST UNSTBL", mu_stats, 0.078)    # Centered between 0.088 and 0.068
        ]

        for name, stats, y in rows:
            plt.figtext(0.590, y, name, weight='bold', fontsize=10, color='white', ha='left', va='center', path_effects=text_outline)
            plt.figtext(0.705, y, fmt(stats['cape']), weight='bold', fontsize=10, color='#FF6B6B', ha='right', va='center', path_effects=text_outline)
            plt.figtext(0.745, y, fmt(stats['cin']), weight='bold', fontsize=10, color='#C780FA', ha='right', va='center', path_effects=text_outline)
            plt.figtext(0.790, y, fmt(stats['lcl'], is_h=True), weight='bold', fontsize=10, color='#FFA500', ha='right', va='center', path_effects=text_outline)
            plt.figtext(0.835, y, fmt(stats['lfc'], is_h=True), weight='bold', fontsize=10, color='#00FF00', ha='right', va='center', path_effects=text_outline)
            plt.figtext(0.885, y, fmt(stats['el'], is_h=True), weight='bold', fontsize=10, color='#00BFFF', ha='right', va='center', path_effects=text_outline)
            plt.figtext(0.940, y, fmt(stats['mpl'], is_h=True), weight='bold', fontsize=10, color='#FFD700', ha='right', va='center', path_effects=text_outline)
            plt.figtext(0.985, y, fmt(stats['li'], is_li=True), weight='bold', fontsize=10, color='white', ha='right', va='center', path_effects=text_outline)
            
        # --- COMPACT INDICES BELOW TABLE ---
        col1_thermo = [
            ('PWAT', PWAT * units.inch, '#6BCB77'), ('Surface RH', surface_RH, '#6BCB77'), 
            ('Sfc Wet Bulb', surface_wet_bulb, '#4D96FF'), ('Max Temp', max_T, '#FF6B6B'), 
            ('Conv Temp', Tc, '#C780FA'), ('TT-INDEX', total_totals, '#FF6B6B'), 
            ('K-INDEX', kindex, '#FF6B6B'), ('Showalter', si, '#C780FA')
        ]

        col2_kinematic = [
            ('0-1km SRH', total_helicity1, '#4D96FF'), ('0-1km SHEAR', bshear1_mag, '#6BCB77'), 
            ('0-3km SRH', total_helicity3, '#4D96FF'), ('0-3km SHEAR', bshear3_mag, '#6BCB77'),
            ('0-6km SRH', total_helicity6, '#4D96FF'), ('0-6km SHEAR', bshear6_mag, '#6BCB77'), 
            ('850-500 Shear', shear_850_500, '#6BCB77'), ('Critical Angle', critical_angle, '#FF6B6B')
        ]

        col3_mixed = [
            ('EHI', ehi, '#4D96FF'), ('BRN', brn, '#4D96FF'), ('SWEAT', sweat, '#FF6B6B'),
            ('SIG TORNADO', sig_tor, '#FF6B6B'), ('SUPER COMP', super_comp, '#FF6B6B'), 
            ('SHIP', ship, '#FF6B6B'), ('CCL', ccl_height, '#FF1493'), ('FL', fl_height, '#4D96FF')
        ]

        def format_value(label, value):
            if value is None: 
                return 'N/A'
                
            if label == 'SHIP': 
                val_mag = getattr(value, 'magnitude', value)
                return f'{val_mag:.1f}' if np.isscalar(val_mag) and not np.isnan(val_mag) else 'N/A'
                
            if label == 'Surface RH': 
                val_mag = getattr(value, 'magnitude', value)
                if np.isscalar(val_mag) and not np.isnan(val_mag):
                    return f'{val_mag:.0f}%' 
                return 'N/A'
                
            elif isinstance(value, pint.Quantity):
                if np.isscalar(value.magnitude):
                    magnitude = value.magnitude
                elif hasattr(value.magnitude, 'size') and value.magnitude.size == 1:
                    magnitude = value.magnitude[0]
                else:
                    magnitude = np.nan
                    
                if label in ['Sfc Wet Bulb', 'Conv Temp', 'Max Temp']: 
                    return f'{magnitude:.1f} °C' if not np.isnan(magnitude) else 'N/A'
                elif label == 'PWAT': 
                    return f'{magnitude:.2f} {value.units}' if not np.isnan(magnitude) else 'N/A'
                elif value.dimensionality == {}: 
                    return f'{magnitude:.0f}' if not np.isnan(magnitude) else 'N/A'
                else: 
                    return f'{value:.0f~P}' if not np.isnan(magnitude) else 'N/A'
            else: 
                return 'N/A' if np.isnan(value) else f'{value:.0f}'

        # --- EXCEL-STYLE GRID FOR COMPACT INDICES ---
        idx_h_lines = [0.062, 0.0485]
        for i in range(8):
            idx_h_lines.append(0.0485 - (i + 1) * 0.0145)
            
        # Shifted right to align with the table above (outer columns snap to border)
        outer_v_lines = [0.582, 0.720, 0.855, 0.993]
        inner_v_lines = [0.675, 0.810, 0.945]

        # Draw horizontal lines for the rows (thin, so tightly-spaced rows don't crowd
        # the text). Skip the last line: the rounded border draws the bottom-row edge.
        for y in idx_h_lines[:-1]:
            _grid_line([outer_v_lines[0], outer_v_lines[-1]], [y, y], color=GLASS_ACCENT, linewidth=0.8)

        # Draw outer bounding boxes (Full height, running down to the rounded bottom
        # edge so the section columns curve away cleanly at the last-row corners)
        for x in outer_v_lines:
            _grid_line([x, x], [idx_h_lines[0], GY0], color=GLASS_ACCENT, linewidth=1.2)

        # Draw inner dividers (Stops below the headers so the title spans across the cells)
        for x in inner_v_lines:
            _grid_line([x, x], [idx_h_lines[1], idx_h_lines[-1]], color=GLASS_ACCENT, linewidth=1.0)

        # Render 3 Compact Columns cleanly into the new grid
        cols = [
            ("THERMODYNAMICS", col1_thermo, 0.590, 0.715, 0.6525), 
            ("KINEMATICS", col2_kinematic, 0.725, 0.850, 0.7875), 
            ("COMPOSITES & LEVELS", col3_mixed, 0.860, 0.985, 0.9225)
        ]
        
        y_hdr_idx = 0.05525 # Mathematically centered in the header row
        for category_title, data_col, x_label, x_val, x_title in cols:
            # Print Category Header (Centered cleanly over the entire grid column)
            plt.figtext(x_title, y_hdr_idx, category_title, weight='bold', fontsize=9, color='cyan', ha='center', va='center', path_effects=text_outline)
            
            # Print Column Data into cells
            for i, (label, value, color) in enumerate(data_col):
                y_pos = 0.04125 - i * 0.0145  # Mathematically centered in the data row
                plt.figtext(x_label, y_pos, label, weight='bold', fontsize=10, color='white', ha='left', va='center', path_effects=text_outline)
                plt.figtext(x_val, y_pos, format_value(label, value), weight='bold', fontsize=10, color=color, ha='right', va='center', path_effects=text_outline)

# =================================================================
        # --- SHARPPY HUD OVERLAYS (LAPSE RATES & KINEMATICS) ---
        # =================================================================
        # 1. LAPSE RATE BOX (Floating in top-right of Skew-T)
        try:
            sfc_p_shp = prof_spc.pres[prof_spc.sfc]
            sfc_z_shp = interp.hght(prof_spc, sfc_p_shp)
            p_3km = interp.pres(prof_spc, sfc_z_shp + 3000)
            p_6km = interp.pres(prof_spc, sfc_z_shp + 6000)

            lr_sfc_3 = params.lapse_rate(prof_spc, sfc_p_shp, p_3km, pres=1)
            lr_3_6 = params.lapse_rate(prof_spc, p_3km, p_6km, pres=1)
            lr_850_500 = params.lapse_rate(prof_spc, 850, 500, pres=1)
            lr_700_500 = params.lapse_rate(prof_spc, 700, 500, pres=1)
            
            lr_data = [
                ("Sfc-3km Agl Lapse Rate =", lr_sfc_3),
                ("3-6km Agl Lapse Rate =", lr_3_6),
                ("850-500mb Lapse Rate =", lr_850_500),
                ("700-500mb Lapse Rate =", lr_700_500)
            ]
            
            add_glass_panel(fig, 0.305, 0.851, 0.152, 0.093, accent='#FF6B6B', zorder=20, shine=False)
            for i, (label, val) in enumerate(lr_data):
                val_str = f"{val:.1f} °C/km" if not np.isnan(val) else "--- °C/km"
                plt.figtext(0.315, 0.92 - (i * 0.018), label, color='white', fontsize=10, ha='left', path_effects=text_outline, zorder=21)
                plt.figtext(0.445, 0.92 - (i * 0.018), val_str, color='#FF6B6B', fontsize=10, weight='bold', ha='right', path_effects=text_outline, zorder=21)
        except Exception as e:
            logger.error(f"Lapse Rate HUD Error: {e}")

        # =================================================================
        # 2. DETAILED KINEMATICS TABLE (Floating in top-right of Hodograph)
        # =================================================================
        try:
            def fmt_vec(u, v):
                try:
                    # Catch SHARPpy MaskedConstants immediately
                    if np.ma.is_masked(u) or np.ma.is_masked(v): return "---/---"
                    
                    # Force to float to catch SHARPpy's -9999.0 missing flags
                    u_f, v_f = float(u), float(v)
                    if np.isnan(u_f) or np.isnan(v_f) or u_f == -9999.0 or v_f == -9999.0: return "---/---"
                    
                    spd = np.sqrt(u_f**2 + v_f**2)
                    dir_deg = (np.degrees(np.arctan2(u_f, v_f)) + 180) % 360
                    return f"{dir_deg:.0f}/{spd:.0f}"
                except Exception:
                    return "---/---"

            def get_layer_kinematics(z_top_agl, p_top=None):
                if p_top is None: p_top = interp.pres(prof_spc, sfc_z_shp + z_top_agl)
                if np.ma.is_masked(p_top) or np.isnan(p_top): return np.nan, np.nan, "---/---", "---/---"
                
                # SRH: SHARPpy's winds.helicity already returns m^2/s^2 (no conversion)
                srh_raw = winds.helicity(prof_spc, 0, z_top_agl, stu=rm_kts[0], stv=rm_kts[1])[0]
                srh_val = float(srh_raw) if not np.ma.is_masked(srh_raw) else np.nan
                
                # Shear
                shr_u, shr_v = winds.wind_shear(prof_spc, pbot=sfc_p_shp, ptop=p_top)
                shr_mag = np.sqrt(shr_u**2 + shr_v**2) if not np.ma.is_masked(shr_u) else np.nan
                
                # Mean Wind & Storm Relative Wind
                mn_u, mn_v = winds.mean_wind(prof_spc, sfc_p_shp, p_top)
                sr_u, sr_v = winds.sr_wind(prof_spc, sfc_p_shp, p_top, stu=rm_kts[0], stv=rm_kts[1])
                
                return srh_val, shr_mag, fmt_vec(mn_u, mn_v), fmt_vec(sr_u, sr_v)

            # Gather the rows
            k_sfc1 = get_layer_kinematics(1000)
            k_sfc3 = get_layer_kinematics(3000)
            k_sfc6 = get_layer_kinematics(6000)
            k_sfc8 = get_layer_kinematics(8000)
            
            # EIL Row
            if spc_eil_pbot is not None and spc_eil_ptop is not None:
                eil_z_bot = interp.to_agl(prof_spc, interp.hght(prof_spc, spc_eil_pbot))
                eil_z_top = interp.to_agl(prof_spc, interp.hght(prof_spc, spc_eil_ptop))
                _srh_eil_raw = winds.helicity(prof_spc, eil_z_bot, eil_z_top, stu=rm_kts[0], stv=rm_kts[1])[0]
                srh_eil = float(_srh_eil_raw) if not np.ma.is_masked(_srh_eil_raw) else np.nan
                shr_eil_u, shr_eil_v = winds.wind_shear(prof_spc, spc_eil_pbot, spc_eil_ptop)
                shr_eil = np.sqrt(shr_eil_u**2 + shr_eil_v**2) if not np.ma.is_masked(shr_eil_u) else np.nan
                mn_eil_u, mn_eil_v = winds.mean_wind(prof_spc, spc_eil_pbot, spc_eil_ptop)
                sr_eil_u, sr_eil_v = winds.sr_wind(prof_spc, spc_eil_pbot, spc_eil_ptop, stu=rm_kts[0], stv=rm_kts[1])
                k_eil = (srh_eil, shr_eil, fmt_vec(mn_eil_u, mn_eil_v), fmt_vec(sr_eil_u, sr_eil_v))
            else:
                k_eil = (np.nan, np.nan, "---/---", "---/---")

            # Cloud Layer (LCL to EL)
            try:
                lcl_p = mupcl.lclpres
                el_p = mupcl.elpres
                lcl_z = interp.to_agl(prof_spc, interp.hght(prof_spc, lcl_p))
                el_z = interp.to_agl(prof_spc, interp.hght(prof_spc, el_p))
                _srh_cld_raw = winds.helicity(prof_spc, lcl_z, el_z, stu=rm_kts[0], stv=rm_kts[1])[0]
                srh_cld = float(_srh_cld_raw) if not np.ma.is_masked(_srh_cld_raw) else np.nan
                shr_cld_u, shr_cld_v = winds.wind_shear(prof_spc, lcl_p, el_p)
                shr_cld = np.sqrt(shr_cld_u**2 + shr_cld_v**2) if not np.ma.is_masked(shr_cld_u) else np.nan
                mn_cld_u, mn_cld_v = winds.mean_wind(prof_spc, lcl_p, el_p)
                sr_cld_u, sr_cld_v = winds.sr_wind(prof_spc, lcl_p, el_p, stu=rm_kts[0], stv=rm_kts[1])
                k_cld = (srh_cld, shr_cld, fmt_vec(mn_cld_u, mn_cld_v), fmt_vec(sr_cld_u, sr_cld_v))
            except Exception:
                k_cld = (np.nan, np.nan, "---/---", "---/---")

            # Effective Shear (EBWD) - Built manually to prevent wrapper crashes
            try:
                # Requires valid EIL base and valid Most Unstable Equilibrium Level
                if spc_eil_pbot is not None and mupcl is not None and hasattr(mupcl, 'elpres') and not np.ma.is_masked(mupcl.elpres) and float(mupcl.elpres) > 0:
                    ebwd_bot = float(spc_eil_pbot)
                    el_msl = interp.hght(prof_spc, float(mupcl.elpres))
                    
                    if not np.ma.is_masked(el_msl) and float(el_msl) > 0:
                        # Find 50% of the MU parcel EL height AGL
                        el_agl = interp.to_agl(prof_spc, float(el_msl))
                        ebwd_top_agl = float(el_agl) * 0.5
                        
                        # Convert target height back to pressure to perform the wind cuts
                        ebwd_top_msl = interp.to_msl(prof_spc, ebwd_top_agl)
                        ebwd_top = float(interp.pres(prof_spc, ebwd_top_msl))
                        
                        if not np.isnan(ebwd_top) and ebwd_top > 0:
                            ebwd_u, ebwd_v = winds.wind_shear(prof_spc, pbot=ebwd_bot, ptop=ebwd_top)
                            if not np.ma.is_masked(ebwd_u) and float(ebwd_u) != -9999.0:
                                shr_ebwd = np.sqrt(float(ebwd_u)**2 + float(ebwd_v)**2)
                                mn_ebwd_u, mn_ebwd_v = winds.mean_wind(prof_spc, pbot=ebwd_bot, ptop=ebwd_top)
                                sr_ebwd_u, sr_ebwd_v = winds.sr_wind(prof_spc, pbot=ebwd_bot, ptop=ebwd_top, stu=rm_kts[0], stv=rm_kts[1])
                                
                                k_ebwd = (np.nan, shr_ebwd, fmt_vec(mn_ebwd_u, mn_ebwd_v), fmt_vec(sr_ebwd_u, sr_ebwd_v)) # SRH is not used for EBWD layer
                            else:
                                k_ebwd = (np.nan, np.nan, "---/---", "---/---")
                        else:
                            k_ebwd = (np.nan, np.nan, "---/---", "---/---")
                    else:
                        k_ebwd = (np.nan, np.nan, "---/---", "---/---")
                else:
                    k_ebwd = (np.nan, np.nan, "---/---", "---/---")
            except Exception as e:
                logger.error(f"EBWD Manual Calc Error: {e}")
                k_ebwd = (np.nan, np.nan, "---/---", "---/---")

            # Render Background Box
            add_glass_panel(fig, 0.755, 0.715, 0.20, 0.232, accent=GLASS_ACCENT, zorder=20, shine=False)
            
            # Headers
            headers = [("Layer", 0.765, 'left'), ("SRH", 0.835, 'right'), ("Shear", 0.865, 'right'), ("MnWind", 0.905, 'right'), ("SRW", 0.945, 'right')]
            for hdr_title, x_pos, align in headers:
                plt.figtext(x_pos, 0.92, hdr_title, color='cyan', fontsize=9, weight='bold', ha=align, path_effects=text_outline, zorder=21)
                
            fig.add_artist(plt.Line2D([0.765, 0.945], [0.915, 0.915], color='#555555', linewidth=1, transform=fig.transFigure, zorder=21))

            # Render Rows
            rows = [
                ("SFC - 1 km", k_sfc1), ("SFC - 3 km", k_sfc3), ("Eff Inflow Layer", k_eil),
                ("SFC - 6 km", k_sfc6), ("SFC - 8 km", k_sfc8), 
                ("LCL - EL (Cloud)", k_cld), ("Eff Shear (EBWD)", k_ebwd)
            ]
            
            y_start = 0.90
            for i, (name, (srh, shr, mn, srw)) in enumerate(rows):
                if name == "SFC - 6 km": y_start -= 0.01  # Add a small gap before 6km like SHARPpy
                y = y_start - (i * 0.016)
                plt.figtext(0.765, y, name, color='white', fontsize=9, ha='left', path_effects=text_outline, zorder=21)
                plt.figtext(0.835, y, f"{srh:.0f}" if not np.isnan(srh) else "---", color='#00BFFF', weight='bold', fontsize=9, ha='right', path_effects=text_outline, zorder=21)
                plt.figtext(0.865, y, f"{shr:.0f}" if not np.isnan(shr) else "---", color='#6BCB77', weight='bold', fontsize=9, ha='right', path_effects=text_outline, zorder=21)
                plt.figtext(0.905, y, mn, color='white', fontsize=9, ha='right', path_effects=text_outline, zorder=21)
                plt.figtext(0.945, y, srw, color='white', fontsize=9, ha='right', path_effects=text_outline, zorder=21)

            # ==========================================
            # NEW: Vector Points in the empty space
            # ==========================================
            # Draw a subtle dashed separator line below the table
            fig.add_artist(plt.Line2D([0.765, 0.945], [0.775, 0.775], color='#555555', linewidth=1, linestyle='--', transform=fig.transFigure, zorder=21))

            # Helper to safely format raw U/V vectors from knots into "DIR/SPD"
            def get_vec_str(u_kt, v_kt):
                try:
                    if np.ma.is_masked(u_kt) or np.ma.is_masked(v_kt): return "---/---"
                    u_f, v_f = float(u_kt), float(v_kt)
                    if np.isnan(u_f) or np.isnan(v_f) or u_f == -9999.0 or v_f == -9999.0: return "---/---"
                    spd = np.sqrt(u_f**2 + v_f**2)
                    dir_deg = (np.degrees(np.arctan2(u_f, v_f)) + 180) % 360
                    return f"{dir_deg:.0f}/{spd:.0f}"
                except:
                    return "---/---"

            # 1. Bunkers Motions (Already in knots from SHARPpy)
            rm_str = get_vec_str(rm_kts[0], rm_kts[1]) if 'rm_kts' in locals() else "---/---"
            lm_str = get_vec_str(rm_kts[2], rm_kts[3]) if 'rm_kts' in locals() else "---/---"
            
            # 2. Mean Wind (Already in knots)
            mw_str = get_vec_str(mw_raw_u, mw_raw_v) if 'mw_raw_u' in locals() else "---/---"
            
            # 3. Corfidi Vectors (Already in knots)
            up_str = get_vec_str(corfidi_kts[0], corfidi_kts[1]) if 'corfidi_kts' in locals() else "---/---"
            dp_str = get_vec_str(corfidi_kts[2], corfidi_kts[3]) if 'corfidi_kts' in locals() else "---/---"
            
            # 4. 6km Wind (Needs on-the-fly conversion from m/s to knots)
            try:
                u6_kt = u[idx_6km].to('knots').magnitude
                v6_kt = v[idx_6km].to('knots').magnitude
                w6_str = get_vec_str(u6_kt, v6_kt)
            except:
                w6_str = "---/---"

            # Layout the points in a clean 2-column grid to fit perfectly inside the remaining bounding box
            y_v1, y_v2, y_v3 = 0.755, 0.740, 0.725
            
            # Column 1 (Left Side)
            plt.figtext(0.765, y_v1, "Bunkers RM:", color='white', fontsize=8, ha='left', path_effects=text_outline, zorder=21)
            plt.figtext(0.845, y_v1, rm_str, color='#FF6B6B', weight='bold', fontsize=8, ha='right', path_effects=text_outline, zorder=21)
            
            plt.figtext(0.765, y_v2, "Bunkers LM:", color='white', fontsize=8, ha='left', path_effects=text_outline, zorder=21)
            plt.figtext(0.845, y_v2, lm_str, color='white', weight='bold', fontsize=8, ha='right', path_effects=text_outline, zorder=21)
            
            plt.figtext(0.765, y_v3, "Mean Wind:", color='white', fontsize=8, ha='left', path_effects=text_outline, zorder=21)
            plt.figtext(0.845, y_v3, mw_str, color='white', weight='bold', fontsize=8, ha='right', path_effects=text_outline, zorder=21)

            # Column 2 (Right Side)
            plt.figtext(0.865, y_v1, "Corfidi UP:", color='white', fontsize=8, ha='left', path_effects=text_outline, zorder=21)
            plt.figtext(0.945, y_v1, up_str, color='#00BFFF', weight='bold', fontsize=8, ha='right', path_effects=text_outline, zorder=21)
            
            plt.figtext(0.865, y_v2, "Corfidi DP:", color='white', fontsize=8, ha='left', path_effects=text_outline, zorder=21)
            plt.figtext(0.945, y_v2, dp_str, color='#00BFFF', weight='bold', fontsize=8, ha='right', path_effects=text_outline, zorder=21)
            
            plt.figtext(0.865, y_v3, "6 km Wind:", color='white', fontsize=8, ha='left', path_effects=text_outline, zorder=21)
            plt.figtext(0.945, y_v3, w6_str, color='cyan', weight='bold', fontsize=8, ha='right', path_effects=text_outline, zorder=21)

        except Exception as e:
            logger.error(f"Kinematics HUD Error: {e}")
        
        # --- DYNAMIC SARS BOX & STACKED LAYOUT (NO COLLISIONS) ---
        precip_colors_dict = {
            'Snow': '#4FC3F7',
            'Rain': '#4DB6AC',
            'Freezing Rain': '#FF8A65',
            'Sleet / Ice Pellets': '#BA68C8',
            'Wintry Mix': '#FFB74D',
            'Unknown': '#90A4AE'
        }
        precip_color = precip_colors_dict.get(precip_type, '#90A4AE')

        # 1. Precip Banner (Shifted down to clear the Wind/Adv x-axis labels above)
        plt.figtext(
            0.49, 0.137, 
            f"Thermodynamic Precip Type:  {precip_type}",
            ha='center', va='center', fontsize=9, fontweight='bold', color=precip_color,
            bbox=dict(boxstyle='round,pad=0.4', facecolor=GLASS_FILL, alpha=0.85, edgecolor="#00BB10", linewidth=1.8, pad=3),
            path_effects=text_outline
        )
        
        plt.figtext(
            0.49, 0.122, 
            f"Confidence: {precip_conf}  •  {precip_reason}", 
            ha='center', va='center', fontsize=8, color='white', style='italic'
        )

        # 2. Storm Hazard Box (Middle)
        plt.figtext(
            0.49, 0.100, 
            f"Storm Hazard:\n{storm_hazard}",
            ha='center', va='center', fontsize=9, fontweight='bold', color="#f70000",
            bbox=dict(boxstyle='round,pad=0.5', facecolor=GLASS_FILL, alpha=0.9, edgecolor='red', linewidth=2.5, pad=4),
            path_effects=[pe.withStroke(linewidth=2.5, foreground="#000000"), pe.Normal()]
        )

        # 3. Dynamic SARS Box (Bottom, themed properly)
        sars_ax = fig.add_axes([0.42, -0.06, 0.14, 0.14])
        sars_ax.set_facecolor(AXES_BG_COLOR)
        sars_ax.set_xticks([])
        sars_ax.set_yticks([])
        
        for spine in sars_ax.spines.values(): 
            spine.set_edgecolor(GLASS_ACCENT)
            spine.set_linewidth(2.0)
            
        sars_ax.text(0.5, 0.88, "SARS - Sounding Analogs", ha='center', va='center', fontsize=9, fontweight='bold', color='white', path_effects=text_outline)
        sars_ax.axhline(0.78, color=GLASS_ACCENT, linewidth=1.5)
        sars_ax.axvline(0.5, ymin=0, ymax=0.78, color=GLASS_ACCENT, linewidth=1.5)
        
        sars_ax.text(0.25, 0.68, "SUPERCELL", ha='center', va='center', fontsize=8, color='white', path_effects=text_outline)
        sars_ax.text(0.75, 0.68, "SGFNT HAIL", ha='center', va='center', fontsize=8, color='white', path_effects=text_outline)
        sars_ax.axhline(0.58, color=GLASS_ACCENT, linewidth=1, linestyle='--')
        
        # --- REAL SARS ANALOGS (SHARPpy SARS databases) ---
        # Call the actual Thompson (supercell) & Jewell (hail) analog searches
        # directly on our SHARPpy profile, mirroring SHARPpy's own get_sars() input
        # prep (profile.py). This avoids building a full convective profile (whose
        # unrelated PWV/severe steps trip on legacy-numpy idioms) while still using
        # the genuine sars_supercell.txt / sars_hail.txt databases and calibrated
        # probabilities. Returns: (quality_matches, types/sizes, num_loose, num_sig, prob).
        sc_soundings, sc_types, sc_loose, tor_prob = [], [], 0, 0.0
        hail_dates, hail_sizes, hail_loose, sig_hail_prob = [], [], 0, 0.0
        sars_ok = False

        def _sf(x, default=np.nan):
            try:
                if np.ma.is_masked(x):
                    return default
                xf = float(x)
                return xf if np.isfinite(xf) else default
            except Exception:
                return default

        try:
            # Parcels: MU (already computed as `mupcl`) for hail, ML for supercell.
            ml_pcl = params.parcelx(prof_spc, flag=4)
            mlcape = _sf(ml_pcl.bplus); mllcl = _sf(ml_pcl.lclhght)
            mucape_s = _sf(mupcl.bplus)
            mumr = _sf(thermo.mixratio(mupcl.pres, mupcl.dwpc))

            h500t = _sf(interp.temp(prof_spc, 500.))
            lapse_rate = _sf(params.lapse_rate(prof_spc, 700., 500., pres=True))

            # Layer shears (kts) built exactly like SHARPpy get_kinematics
            sfc_p = prof_spc.pres[prof_spc.sfc]
            def _shr_kts(top_m):
                pt = interp.pres(prof_spc, interp.to_msl(prof_spc, top_m))
                su, sv = winds.wind_shear(prof_spc, pbot=sfc_p, ptop=pt)
                return _sf(sharp_utils.mag(su, sv))
            shr6_kts = _shr_kts(6000.); shr3_kts = _shr_kts(3000.); shr9_kts = _shr_kts(9000.)

            # 0-1 / 0-3 km SRH (m^2/s^2) with the SHARPpy Bunkers right-mover (rstu/rstv, kts)
            srh1 = _sf(winds.helicity(prof_spc, 0., 1000., stu=rstu, stv=rstv)[0], 0.0)
            srh3 = _sf(winds.helicity(prof_spc, 0., 3000., stu=rstu, stv=rstv)[0], 0.0)
            # An unplaceable station is treated as northern: guessing a
            # hemisphere from nothing would silently flip the sign of every SRH
            # in the SARS search, and the north is where all but a handful of
            # this network's balloons fly.
            if station_lat is not None and station_lat < 0:   # southern hemisphere: left-mover convention negates SRH
                srh1, srh3 = -srh1, -srh3

            # Hail search wants shears in m/s; supercell search wants them in kts.
            hm = sars_db.hail('sars_hail.txt', mumr, mucape_s, h500t, lapse_rate,
                              sharp_utils.KTS2MS(shr6_kts), sharp_utils.KTS2MS(shr9_kts),
                              sharp_utils.KTS2MS(shr3_kts), srh3)
            scm = sars_db.supercell('sars_supercell.txt', mlcape, mllcl, h500t, lapse_rate,
                                    shr6_kts, srh1, shr3_kts, shr9_kts, srh3)

            if scm is not None and len(scm) >= 5:
                sc_soundings = list(scm[0]); sc_types = list(scm[1])
                sc_loose = int(scm[2]); tor_prob = float(scm[4])
            if hm is not None and len(hm) >= 5:
                hail_dates = list(hm[0]); hail_sizes = list(hm[1])
                hail_loose = int(hm[2]); sig_hail_prob = float(hm[4])
            sars_ok = True
        except Exception as e:
            logger.error(f"SARS analog computation failed: {e}")

        # Tornado category -> colour (SIGTOR red, WEAKTOR orange, NONTOR blue)
        _tor_color = {'SIGTOR': 'red', 'WEAKTOR': '#FFA500', 'NONTOR': '#4D96FF'}
        _no_match = "No Quality Matches" if sars_ok else "SARS unavailable"

        # Supercell quality matches (top 3), coloured by tornado category
        if len(sc_soundings) > 0:
            for idx in range(min(3, len(sc_soundings))):
                analog_id = str(sc_soundings[idx]).strip()
                ttype = str(sc_types[idx]).strip().upper()
                color = _tor_color.get(ttype, 'white')
                sars_ax.text(0.25, 0.48 - (idx * 0.10), analog_id, ha='center', va='center',
                             fontsize=7, color=color, path_effects=text_outline)
        else:
            sars_ax.text(0.25, 0.38, _no_match, ha='center', va='center', fontsize=7, color='white', path_effects=text_outline)

        # Significant-hail quality matches (top 3 by size); red if >= 2.0 in
        if len(hail_dates) > 0:
            _pairs = sorted(zip(hail_dates, hail_sizes), key=lambda x: float(x[1]), reverse=True)
            for idx, (hid, hsize) in enumerate(_pairs[:3]):
                color = 'red' if float(hsize) >= 2.0 else '#4D96FF'
                sars_ax.text(0.55, 0.48 - (idx * 0.10), str(hid).strip(), ha='left', va='center',
                             fontsize=7, color=color, path_effects=text_outline)
                sars_ax.text(0.95, 0.48 - (idx * 0.10), f"{float(hsize):.2f}", ha='right', va='center',
                             fontsize=7, color=color, path_effects=text_outline)
        else:
            sars_ax.text(0.75, 0.38, _no_match, ha='center', va='center', fontsize=7, color='white', path_effects=text_outline)

        # Supercell stats: loose-match count + SIGTOR probability (Magenta)
        sars_ax.text(0.25, 0.16, f"({sc_loose} loose matches)", ha='center', va='center', fontsize=6.5, color='#FF1493', path_effects=text_outline)
        sars_ax.text(0.25, 0.05, f"SARS: {int(round(tor_prob * 100))}% TOR", ha='center', va='center', fontsize=8, weight='bold', color='#FF1493', path_effects=text_outline)

        # Hail stats: loose-match count + significant-hail probability (White)
        sars_ax.text(0.75, 0.16, f"({hail_loose} loose matches)", ha='center', va='center', fontsize=6.5, color='white', path_effects=text_outline)
        sars_ax.text(0.75, 0.05, f"SARS: {int(round(sig_hail_prob * 100))}% SIG", ha='center', va='center', fontsize=8, weight='bold', color='white', path_effects=text_outline)

        skew_legend = skew.ax.legend(loc='upper left', fontsize=14, frameon=True, title='Skew-T Legend', title_fontsize=10)
        skew_legend.get_title().set_color("white")
        skew_legend.get_title().set_path_effects(text_outline)
        skew_legend.get_frame().set_edgecolor(GLASS_ACCENT)
        skew_legend.get_frame().set_linewidth(2.0)
        
        for text in skew_legend.get_texts(): 
            text.set_color("white")
            text.set_path_effects(text_outline)

        hodo_legend = h.ax.legend(loc='upper left', fontsize=14, frameon=True, title='Hodograph Legend', title_fontsize=10)
        hodo_legend.get_title().set_color("white")
        hodo_legend.get_title().set_path_effects(text_outline)
        hodo_legend.get_frame().set_edgecolor(GLASS_ACCENT)
        hodo_legend.get_frame().set_linewidth(2.0)
        
        for text in hodo_legend.get_texts(): 
            text.set_color("white")
            text.set_path_effects(text_outline)

        # =================================================================
        # --- FLOATING AGL WIND BARBS (1km, 3km, 6km, 9km) ---
        # =================================================================
        try:
            u_kt = u.to('knots').magnitude
            v_kt = v.to('knots').magnitude
            
            # Find closest altitude indices
            idx_1km = np.argmin(np.abs(z_agl.magnitude - 1000))
            idx_3km = np.argmin(np.abs(z_agl.magnitude - 3000))
            idx_6km = np.argmin(np.abs(z_agl.magnitude - 6000))
            idx_9km = np.argmin(np.abs(z_agl.magnitude - 9000))

            # Dynamically grab exact colors from the Hodograph colormap 
            c_1km = cmap(norm(z[idx_1km].magnitude))
            c_3km = cmap(norm(z[idx_3km].magnitude))
            c_6km = cmap(norm(z[idx_6km].magnitude))
            c_9km = cmap(norm(z[idx_9km].magnitude))

            # Create a completely transparent axes in the bottom-right corner of the Hodograph
            ax_barbs = fig.add_axes([0.74, 0.19, 0.22, 0.11])
            ax_barbs.axis('off')
            ax_barbs.set_xlim(0, 1)
            ax_barbs.set_ylim(0, 1)

            # Define new barb properties
            barb_len = 11
            barb_lw = 2.2
            # The barb shaft is far longer than this little host axes is tall,
            # so with the default clipping the tops get sliced off flat at the
            # axes edge. Every barbs() call below must go through barb_kw so
            # the shafts render unclipped.
            barb_y = 0.55
            barb_kw = dict(length=barb_len, linewidth=barb_lw, clip_on=False)

            # Visibility styling: barbs/labels are drawn IN their own height
            # color (sampled from the hodograph cmap) and haloed in white so
            # the colored glyph pops off the gray backdrop, with a black rim
            # outside the halo so the white edge reads on any background.
            def white_halo(ring=3.6, rim=5.2):
                return [pe.withStroke(linewidth=rim, foreground='black'),
                        pe.withStroke(linewidth=ring, foreground='white'),
                        pe.Normal()]

            # ==========================================
            # 1km & 6km Column
            # ==========================================
            # Draw both barbs slightly higher at [0.25, barb_y]
            ax_barbs.barbs([0.25], [barb_y], [u_kt[idx_6km]], [v_kt[idx_6km]], color=c_6km, path_effects=white_halo(ring=5.2, rim=6.8), **barb_kw)
            ax_barbs.barbs([0.25], [barb_y], [u_kt[idx_1km]], [v_kt[idx_1km]], color=c_1km, path_effects=white_halo(ring=5.2, rim=6.8), **barb_kw)

            # Title Text (Anchored to the left of the labels)
            ax_barbs.text(0.15, 0.125, "1km & 6km AGL\nWind Barbs", ha='right', va='center', fontsize=9, color='white', weight='bold', path_effects=text_outline)

            # Labels below
            ax_barbs.text(0.25, 0.20, "1km", ha='center', va='center', fontsize=9, color=c_1km, weight='bold', path_effects=white_halo())
            ax_barbs.text(0.25, 0.05, "6km", ha='center', va='center', fontsize=9, color=c_6km, weight='bold', path_effects=white_halo())

            # ==========================================
            # 3km & 9km Column
            # ==========================================
            # Draw both barbs slightly higher at [0.75, barb_y]
            ax_barbs.barbs([0.75], [barb_y], [u_kt[idx_9km]], [v_kt[idx_9km]], color=c_9km, path_effects=white_halo(ring=5.2, rim=6.8), **barb_kw)
            ax_barbs.barbs([0.75], [barb_y], [u_kt[idx_3km]], [v_kt[idx_3km]], color=c_3km, path_effects=white_halo(ring=5.2, rim=6.8), **barb_kw)

            # Title Text (Anchored to the left of the labels)
            ax_barbs.text(0.65, 0.125, "3km & 9km AGL\nWind Barbs", ha='right', va='center', fontsize=9, color='white', weight='bold', path_effects=text_outline)

            # Labels below
            ax_barbs.text(0.75, 0.20, "3km", ha='center', va='center', fontsize=9, color=c_3km, weight='bold', path_effects=white_halo())
            ax_barbs.text(0.75, 0.05, "9km", ha='center', va='center', fontsize=9, color=c_9km, weight='bold', path_effects=white_halo())
            
        except Exception as e:
            logger.error(f"Error drawing AGL wind barbs: {e}")

        # =================================================================
        # --- BLUE-THEME GRAPH BORDERS ---
        # Recolor each graph's own white border to the FrostByte cyan line:
        # the Skew-T, the Wind and Temp-Adv columns, the Hodograph, and the
        # four mini-graphs (SigTor / SR-Wind vs Height / Slinky / Theta-e).
        # =================================================================
        for _ax in (skew.ax, ax_wind, ax_adv, ax_hodo,
                    sig_tor_ax, sr_wind_ax, storm_slinky_ax, theta_e_ax):
            style_axes_blue_border(_ax)

        # Location now rides at the front of the header sub-title (e.g.
        # "Atlanta, GA - FFC - <time>"); the old right-hand location badge is
        # replaced by the FrostByte emblem inside draw_glass_header.
        # A station gets its place name in front of the title ("Peachtree City
        # - FFC NAM Forecast 6-hr"). A POINT has no place name to look up, and
        # station_location_label falls back to the code it was handed — which
        # for a point IS the coordinate the title already opens with, printing
        # "34.26N 85.17W - 34.26N 85.17W RAP Analysis 0-hr" across the header.
        _place = None if point is not None else station_location_label(station_code)
        header_sub = f"{_place} - {title}" if _place else title
        draw_glass_header(fig, 'Upper Air Sounding: Skew-T Log-P Diagram', header_sub,
                          stamp=banner_stamp)
        skew.ax.set_title(diagram_title(station_lat, station_lon),
                          color='white', path_effects=text_outline)

        logger.info(f"Skew-T diagram generated and returning figure for {station_code}")

        # The hodograph rides an equal-aspect adjustable='box' axes, so its box
        # only shrinks to the final square at draw time; resolve that now and
        # pin the colorbar to the same vertical span.
        try:
            ax_hodo.apply_aspect()
            hodo_pos = ax_hodo.get_position()
            cbar_pos = cbar_ax.get_position()
            cbar_ax.set_position([cbar_pos.x0, hodo_pos.y0, cbar_pos.width, hodo_pos.height])
        except Exception as e:
            logger.error(f"Colorbar/hodograph height sync failed: {e}")

        # Bake the true content bounds into the figure geometry so the bottom
        # mini-graphs / composites table (placed below fraction 0) and the header
        # (above 1) sit inside [0,1]. This makes the interactive/scrollable window
        # match the saved layout instead of clipping the overhang.
        reframe_to_content(fig)

        # Banner last: it rides in a band grown onto the reframed canvas, so it
        # lands flush with the top of the image and as wide as it.
        if fb_banner.banner_enabled():
            try:
                _span = (skew.ax.get_position().x0, ax_hodo.get_position().x1)
            except Exception:
                _span = None
            draw_banner_flush(fig, 'Upper Air Sounding: Skew-T Log-P Diagram', header_sub,
                              stamp=banner_stamp, lite_span=_span)

        out_dir = fb_paths.output_dir('skewt')   # explicit product -> skewt/<date>/
        os.makedirs(out_dir, exist_ok=True)
        clean_title = title.replace(' ', '_').replace('-', '_').replace(':', '')
        out_path = os.path.join(out_dir, f"skewt_{clean_title}.png")

        try:
            if draw_dynamic_background:
                draw_dynamic_background(fig, panels=None)
            # Banner mode saves the WHOLE figure: reframe_to_content already put
            # the content inside [0,1], and a tight bbox would re-pad the edges
            # the banner is meant to be flush with.
            fig.savefig(out_path, dpi=150, facecolor=fig.get_facecolor(),
                        **({} if fb_banner.banner_enabled() else {'bbox_inches': 'tight'}))
            logger.info(f"✅ Skew-T diagram saved to: {out_path}")
            # The marker every product prints: it is how the GUI learns which
            # file this run made, and what its preview pane then shows.
            print(f"✅ Saved: {out_path}", flush=True)
        except Exception as e:
            logger.error(f"Failed to save Skew-T image: {e}")

        # --- INTERACTIVE COPY -------------------------------------------
        # The PNG is the record; the HTML beside it is the one you can poke
        # at (lift a parcel off any level, sweep a layer for its shear).
        # Best-effort by design: this runs after the figure is finished and
        # saved, so nothing it does can cost us the plot. fb_skewt_web prints
        # the "🌐 Interactive:" marker on its way out — that line, not an
        # attribute on the figure, is what tells the GUI the copy exists.
        try:
            _emit_interactive(
                out_dir, f"skewt_{clean_title}",
                png_name=os.path.basename(out_path),
                station_code=station_code, title=title, banner_stamp=banner_stamp,
                station_lat=station_lat, station_lon=station_lon,
                p=p, z=z, T=T, Td=Td, u=u, v=v,
                sb_stats=sb_stats, ml_stats=ml_stats, mu_stats=mu_stats,
                srwind=locals().get('srwind'),
                RM=locals().get('RM'), LM=locals().get('LM'), MW=locals().get('MW'),
                eil_pbot=locals().get('spc_eil_pbot'),
                eil_ptop=locals().get('spc_eil_ptop'),
                index_columns=[('Thermodynamic', col1_thermo),
                               ('Kinematic', col2_kinematic),
                               ('Composite', col3_mixed)],
                format_value=format_value)
        except Exception as e:
            logger.error(f"Interactive Skew-T export skipped: {e}")

        return fig
    
    except Exception as e:
        logger.error(f"Unexpected error in plotting: {e}", exc_info=True)
        if 'fig' in locals() and fig: 
            plt.close(fig)
        raise e
    
if __name__ == "__main__":
    import sys
    
    # Check if there are enough arguments provided
    if len(sys.argv) < 3:
        print("Usage (Analysis): python3 skewt.py <station> analysis [model]")
        print("Usage (Observed): python3 skewt.py <station> <00Z|12Z>")
        print("Usage (Forecast): python3 skewt.py <station> <model> <forecast_hour>")
        print("Usage (Point):    python3 skewt.py <lat,lon> analysis [rap|gfs]")
        print("                  python3 skewt.py <lat,lon> <rap|gfs> <forecast_hour>")
        sys.exit(1)
        
    # Grab terminal arguments (excluding the script name itself)
    terminal_args = sys.argv[1:]
    
    # Run the async plotting function loop. A failure has to leave a non-zero
    # status behind: the GUI runs this as a subprocess and reads the exit code,
    # so swallowing the exception here reported a sounding that was never
    # plotted as a run that completed successfully.
    try:
        asyncio.run(generate_skewt_plot(terminal_args))
    except Exception as e:
        print(f"Execution failed: {e}")
        sys.exit(1)