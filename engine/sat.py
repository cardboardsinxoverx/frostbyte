#!/usr/bin/env python3
# sat.py — Global Satellite Plotter (GOES + EUMETSAT SEVIRI + Himawari)
#
# Requirements:
#   numpy, matplotlib, cartopy, xarray, metpy, siphon, s3fs (for Himawari)
#
from itertools import product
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
import fb_wv
# --- end FrostByte paths ---
import sys
import logging
import socket
# tropycal calls urllib.request.urlopen() with no timeout, so a stalled mirror
# blocks forever and the jtwc -> ucar fallback below never gets its turn (seen
# 2026-07-29: yankton.rap.ucar.edu accepted the connection and sent nothing, an
# 8-minute hang on 3s of CPU). This is a per-read deadline, not a whole-transfer
# one — frame downloads are unaffected, since any healthy transfer sends data far
# more often than this.
socket.setdefaulttimeout(45)
from datetime import datetime as dt, timedelta, timezone
import shutil
import subprocess
import io
import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from glob import glob
import token
import numpy as np
try:
    # Persistent on-disk cache of GOES frames (goes_prefetch.py warms it on a
    # cron). Optional: if absent/broken, the render just streams from S3 as before.
    import fb_goes_cache as _goes_cache
except Exception:
    _goes_cache = None
# sat.py only SAVES images (it never shows an interactive window), so force the
# non-interactive Agg backend BEFORE pyplot is imported. Without this, matplotlib
# picks the Tk backend on desktop Linux and every rendered frame leaks Tk image/
# variable objects that get garbage-collected with no Tk loop running -- the
# "RuntimeError: main thread is not in main loop" spam. Agg has no Tk at all.
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.image as mpimg
import cartopy
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from matplotlib.colors import BoundaryNorm, LinearSegmentedColormap, Normalize
import xarray as xr
from metpy.plots.ctables import registry
import cartopy.io.shapereader as shpreader
from siphon.catalog import TDSCatalog
from metpy.units import units
import matplotlib.patheffects as pe
from matplotlib.patches import FancyBboxPatch
import math

# --- GeoColor (CIRA SLIDER) tile fetch deps: requests + Pillow. Guarded so the
#     rest of sat.py (GOES/EUMETSAT/single-band Himawari) still runs without them.
try:
    import requests
    from io import BytesIO
    from PIL import Image as PILImage
    _GEOCOLOR_DEPS = True
except ImportError:
    _GEOCOLOR_DEPS = False
    logging.warning("requests/Pillow not found; Himawari GeoColor unavailable "
                    "(pip install requests pillow).")
import time 
import tempfile


# --- Try to import s3fs for Himawari, but don't fail if it's not there
try:
    import s3fs
    S3FS_AVAILABLE = True
except ImportError:
    S3FS_AVAILABLE = False
    logging.warning("The s3fs package is missing from this install, so "
                    "Himawari imagery is unavailable (pip install s3fs).")

# --- APPLYING FROSTBYTE THEME GLOBALS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
GRIDLINE_COLOR = '#3932A0'
GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'
COAST_HALO = '#0A141D'   # near-black under-stroke that crisps up the cyan coastline
CITY_DOT_COLOR = '#FFD966'   # gold city dots (matches tropical_wpac's gazetteer)
CITY_LABEL_COLOR = '#EFE3BE'  # city NAMES: a dull warm off-white, the quiet
                              # relative of the gold dot above. Mirrors
                              # weather_maps.CITY_LABEL_COLOR -- the analysis
                              # maps and the imagery carry ONE city style.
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

# --- FrostByte emblem badge (SVG -> RGBA), ported from the sounding/tropical plotters.
# Tries a same-named .png next to the SVG, then cairosvg, then ImageMagick `convert`;
# each candidate is sanity-checked so a weak rasterizer's black-disc is rejected. ---
ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
FROSTBYTE_ICON = os.path.join(ICON_DIR, 'frostbyte_metoc_icon.svg')
_ICON_CACHE = {}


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
    """Rasterize the FrostByte emblem to an RGBA array (cached), or None if it
    can't be loaded (e.g. Pillow missing). The caller then draws a gel fallback."""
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
            logging.debug(f"badge: {why} produced a degenerate image; rejecting.")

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
        logging.warning(f"Badge emblem unavailable for {path}; using drawn FROSTBYTE badge.")
    _ICON_CACHE[path] = arr
    return arr


def _style_map_frame(ax, color=GLASS_ACCENT, lw=2.0):
    """Recolor a cartopy map's outer frame from the default white/gray to the
    FrostByte cyan line. Handles both the modern 'geo' spine and the legacy
    outline_patch API so it works across cartopy versions."""
    try:
        ax.spines['geo'].set_edgecolor(color)
        ax.spines['geo'].set_linewidth(lw)
    except Exception:
        try:
            ax.outline_patch.set_edgecolor(color)
            ax.outline_patch.set_linewidth(lw)
        except Exception as e:
            logging.debug(f"_style_map_frame failed: {e}")


def _add_frost_map_features(ax, res='50m', states=True, borders=True, wv=False,
                            state_res=None):
    """Draw coastlines / country borders / (optionally) state lines in the FrostByte
    cyan accent over a dark halo, matching the tropical_wpac + GeoColor maps. The
    halo (a slightly wider near-black stroke drawn underneath) keeps the cyan
    coastline crisp over bright imagery. `res` is the Natural Earth scale
    ('10m'/'50m'/'110m'); island coastlines come in automatically at 50m/10m.

    wv=True switches the line color to RED (same halo): the WV palette's cold
    end IS teal/light-blue and its bulk is blue, so cyan geography disappears
    into water-vapor imagery — the same reason the weather-map engine draws WV
    charts with red geography. Nothing on a WV product is otherwise red-lined.

    `state_res` is the scale for the admin_1 state/PROVINCE lines specifically.
    The 50m Natural Earth admin_1 set covers only ~9 big countries (US, Canada,
    China, ...) and has ZERO provinces for Mexico, Cuba, the Caribbean, Japan,
    etc., so international province borders need 10m. Default (None): 10m on
    regional views, but fall back to 50m on a full disk (res='110m') so we don't
    stroke all ~4600 world provinces across a hemisphere."""
    line_color = 'red' if wv else GLASS_ACCENT
    if state_res is None:
        state_res = '50m' if res == '110m' else '10m'
    ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=COAST_HALO,
                   linewidth=2.6, zorder=2.4)
    ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=line_color,
                   linewidth=1.3, zorder=2.5)
    if borders:
        ax.add_feature(cfeature.BORDERS.with_scale(res), edgecolor=line_color,
                       linestyle=':', linewidth=0.9, alpha=0.85, zorder=2.5)
    if states:
        # Wrapped: the 10m admin_1 shapefile downloads on first use.
        try:
            ax.add_feature(cfeature.STATES.with_scale(state_res), edgecolor=line_color,
                           linestyle=':', linewidth=0.6, alpha=0.6, zorder=2.5)
        except Exception as _e:
            print(f"[DEBUG] province boundaries unavailable ({type(_e).__name__}); skipping.")


# US county mesh, sat.py's own copy of the layer the weather-map engine and
# radar_mrms carry (sat.py is standalone -- no weather_maps import -- exactly
# like the GLOBAL_MAJOR_ROAD_GEOMS road overlay).
#
# AMBER here, where the map/radar engines use steel blue. Sat imagery is
# fundamentally GREYSCALE (IR, visible, and the warm end of every enhancement),
# and steel is a grey-blue -- tested against a black->white ramp it disappears
# across the entire range, brightest end worst. Amber holds contrast from black
# to white. Pink and lime hold contrast too but both sit INSIDE the IR
# enhancement palette (magenta ~-15/-28, green ~-45/-55) and would read as
# data; amber's only overlap is a narrow band deep inside cold tops, where a
# dotted hairline is still clearly not a cloud.
COUNTY_COLOR = '#E8B23A'
_COUNTY_FEATURES = {}


def _county_feature(scale):
    """metpy USCOUNTIES at `scale` ('20m'/'5m'/'500k'), memoized so an animation
    pays the shapefile load once. None if metpy or the download is unavailable,
    so the caller skips counties instead of failing the frame."""
    if scale not in _COUNTY_FEATURES:
        try:
            from metpy.plots import USCOUNTIES
            _COUNTY_FEATURES[scale] = USCOUNTIES.with_scale(scale)
        except Exception as _e:
            logging.warning(f"County boundaries unavailable ({_e}); skipping.")
            _COUNTY_FEATURES[scale] = None
    return _COUNTY_FEATURES[scale]


def _add_counties(ax, bounds=None, zorder=2.3):
    """Faint county lines under the coast/state lines, so a sector viewer can
    place a cell down to the county the warning will name.

    `bounds` is (lon0, lon1, lat0, lat1); when None the view is read off the
    axes -- so call this AFTER the set_extent block, never from inside
    _add_frost_map_features, which plot_goes calls while the axes still carry
    the raw data extent (the same ordering trap the road overlay hit).

    Self-gating, since sat sectors range from a mesoscale box to a full disk:
    the view must intersect a US box (CONUS / AK+Aleutians / HI / PR) and span
    <=70 deg of longitude. Resolution follows the span like the radar mesh.
    Best-effort throughout: any failure just skips the layer."""
    try:
        if bounds is None:
            bounds = ax.get_extent(ccrs.PlateCarree())
        x0, x1, y0, y1 = bounds
        span = x1 - x0
        if not (0 < span <= 70):
            return
        us_boxes = [(-125.5, -66.0, 23.5, 49.8), (-170.0, -129.0, 51.0, 72.0),
                    (168.0, 180.0, 50.0, 56.0), (-161.0, -154.5, 18.5, 22.5),
                    (-68.0, -64.5, 17.5, 18.7)]
        if not any(x0 < bx1 and x1 > bx0 and y0 < by1 and y1 > by0
                   for bx0, bx1, by0, by1 in us_boxes):
            return
        scale = '20m' if span > 26 else ('5m' if span > 11 else '500k')
        feat = _county_feature(scale)
        if feat is None:
            return
        # Line weight by tier: on a wide view the counties are small on screen
        # and need the weight to register at all; on a tight 500k view they are
        # already big, and the same stroke would read as clutter.
        lw = {'20m': 0.55, '5m': 0.5, '500k': 0.4}[scale]
        # Halo first, like every other line on a sat product. Imagery runs the
        # full range from white cloud tops to near-black land, so a single flat
        # color loses one end or the other: bare steel vanished into bright IR
        # cloud (which is most of an Alaska frame). The dark under-stroke keeps
        # the mesh legible on white without making it shout on dark.
        ax.add_feature(feat, facecolor='none', edgecolor=COAST_HALO,
                       linestyle=':', linewidth=lw * 2.6, alpha=0.5,
                       zorder=zorder - 0.05)
        ax.add_feature(feat, facecolor='none', edgecolor=COUNTY_COLOR,
                       linestyle=':', linewidth=lw, alpha=0.9, zorder=zorder)
    except Exception as _e:
        logging.warning(f"County draw skipped ({type(_e).__name__}: {_e})")


def _dedupe_gridliner_labels(gl):
    """On a curved (Geostationary) crop, cartopy's Gridliner draws each parallel/
    meridian's EDGE label twice -- e.g. '40°N' appears stacked twice on the left
    edge -- because a constant-latitude arc can cross the straight map edge at two
    points. The gridliner rebuilds its labels on EVERY draw, so a one-shot cleanup
    is undone by savefig's re-draw; instead we wrap the per-draw label builder so the
    de-dup re-runs each render, keeping the first label of each text per side and
    hiding the rest. Safe on flat projections (all texts unique -> nothing hidden)
    and a no-op if this cartopy version doesn't expose the internals."""
    orig = getattr(gl, '_draw_gridliner', None)
    if orig is None or getattr(gl, '_fb_dedupe_installed', False):
        return gl

    def _wrapped(*args, **kwargs):
        result = orig(*args, **kwargs)
        for attr in ('left_label_artists', 'right_label_artists',
                     'bottom_label_artists', 'top_label_artists'):
            seen = set()
            for art in (getattr(gl, attr, None) or []):
                txt = art.get_text()
                if not txt:
                    continue
                if txt in seen:
                    art.set_visible(False)
                elif art.get_visible():
                    seen.add(txt)
        return result

    gl._draw_gridliner = _wrapped
    gl._fb_dedupe_installed = True
    return gl


import fb_banner                       # broadcast banner (shared with the maps)
import fb_databar                      # COD-style data bar under the product
from fb_attribution import eumetsat_credit   # EUMETSAT license para. 6 attribution

# Margins, in inches, between the map axes and the edges of the SAVED image.
# The banner and every save site read the same numbers, so the banner always
# lands flush with the finished product's top and side edges instead of
# floating inside them.
FROST_PAD_L_IN = 0.6
FROST_PAD_R_IN = 0.3
FROST_BANNER_GAP_IN = 0.14      # clear air between the banner and the map


def frost_header_top_in(fig):
    """Height (inches) of the band above the map that the header occupies. The
    save sites crop here, so this is what makes the banner flush with the top of
    the image. Scales with the figure like every other banner."""
    if not fb_banner.banner_enabled():
        return 1.15                 # the legacy glass header's hand-tuned band
    return fb_banner.default_h_in(fig) + FROST_BANNER_GAP_IN


KM_PER_DEG = 111.32          # a degree of latitude, near enough for a label


def grid_res_km(span, ncols, degrees=False):
    """The sampling of a drawn image, in km: the ground one column covers.

    `span` is the width the image was blitted at -- projection metres on the
    satellite grids, degrees of longitude when `degrees` -- and `ncols` the
    columns it was blitted with.

    Measured off what reached the canvas rather than looked up in a spec sheet,
    because what a product SHOWS is not the instrument's number: the regional
    crops stride the 2 km fixed grid before they plot it, and a composite lands
    on whatever grid its span asked for. Read this way the strip cannot claim
    detail the picture does not carry. On a geostationary grid it is the nadir
    figure, the same one COD prints."""
    try:
        span = abs(float(span))
        ncols = int(ncols)
        if ncols < 2 or not (span > 0):
            return None
        per = span / ncols
        km = per * KM_PER_DEG if degrees else per / 1000.0
        return km if 0.0 < km < 1000.0 else None
    except Exception:
        return None


def res_note(km):
    """'2.0 km' for the data bar, or None when there is no honest number."""
    if km is None:
        return None
    try:
        km = float(km)
    except Exception:
        return None
    if not (km > 0) or km != km:
        return None
    return f"{km:.1f} km" if km < 10 else f"{km:.0f} km"


def frost_databar(ax, title_top, title_bottom, enabled=True, res=None):
    """COD-style data bar along the bottom edge of the map itself: what this is
    on the left of a pipe, when it is good for on the right, centred, monospace
    caps, cyan on black (see fb_databar).

    INSIDE THE MAP FRAME -- not under the finished plate. The picture is the
    part that travels: cropped out of the plate, screenshotted, pasted into a
    chat, it takes the strip with it, which a caption sitting below the colorbar
    would not. It does not sit ON the picture, though: the strip pushes the
    map's bottom edge down by its own height and takes the band that opens up,
    so a full disk keeps its southern limb.

    Drawn from the header rather than at the save because it needs nothing the
    save knows -- it is placed in AXES fractions, so the colorbars that go on
    afterwards, and whatever shape cartopy finally settles the map into, move it
    with them.

    `enabled=False` skips the strip entirely (no band reserved) -- for products
    whose header already says what the strip would. The rendered-satellite plates
    below opt out on exactly that ground: banner and bar carry the SAME two
    strings there, so the bar is the title twice on one picture. Where the GUI
    shows that imagery with no banner over it, the strip is drawn by the panel
    itself (sector_map.MapPanel.set_databar).

    Returns its height as a fraction of the axes (0.0 when it drew nothing), so
    what else lives in that corner -- the provider attribution -- can sit clear
    of it. Never raises: a caption strip must not be what loses a render."""
    if not enabled:
        return 0.0
    try:
        # credit=False: this strip is drawn by _frost_title_header, under a
        # header that already carries "Chart by Evan J. Lane · FROSTBYTE" (or
        # the legacy byline). The bare picture's strip (save_bare_image) is
        # the one with no header over it, and keeps the credit.
        return fb_databar.draw_on_axes(ax, title_top, title_bottom, res=res,
                                       credit=False)
    except Exception as e:
        logging.warning(f"Data bar skipped: {e}")
        return 0.0


# --- which picture IS the product -------------------------------------------
# TV: the broadcast plate -- banner over the map, scale under it -- with the
# plain picture written beside it as <name>_plain. SIMPLE: the plain picture is
# the product and takes the output path, and no plate is written; an animation
# rendered this way encodes a plain loop, frame for frame.
#
# A module global, set by sat() from its `style=` argument, because the four
# engines are called through a long chain that has no business carrying a
# presentation flag -- the same reason _PROGRESS_ENABLED is one.
_PRODUCT_STYLE = "tv"
PRODUCT_STYLES = ("tv", "simple")


def simple_style():
    """Is this run drawing the plain picture as the product?"""
    return _PRODUCT_STYLE == "simple"


# --- the plain picture, saved beside the plate -------------------------------
# Off during animation: the frame renders write into the run directory that the
# encoder then globs, and a second PNG per frame would either land in the MP4 or
# be mistaken for a frame that failed to number itself. A print-out is a still.
# _render_frame_task and sat_animate's sequential loop switch it off around each
# frame, the way they already do _PROGRESS_ENABLED.
_BARE_IMAGE_ENABLED = True

BARE_SUFFIX = "_plain"


def bare_image_path(preview_path):
    """Where the plain picture goes: beside the plate, same name + _plain."""
    root, ext = os.path.splitext(preview_path or "")
    return f"{root}{BARE_SUFFIX}{ext or '.png'}" if root else None


def bare_image_enabled():
    """Is the plain save on? (FB_BARE_IMAGE=0 opts out; animation frames off.)"""
    return _BARE_IMAGE_ENABLED and str(
        os.environ.get("FB_BARE_IMAGE", "1")).strip().lower() not in (
            "0", "false", "no", "off")


def _bare_graticule(ax):
    """Put a fresh graticule on the plain picture and return its label ticks.

    The plate's gridliner is REPLACED rather than reused. Its labels are set
    outside the axes, and on a geostationary crop -- boundary an arc, axes box a
    rectangle -- "outside the axes" is the corner between the two, which is
    inside the box the plain save crops: half a "50°N" hanging in the black.
    Turning its labels off does not survive savefig's own redraw (the Gridliner
    rebuilds them on every draw; see _dedupe_gridliner_labels), so it goes and
    an unlabelled one takes its place, thinner and dotted where the plate's is
    dashed -- the labels are drawn by _bare_edge_labels, on the picture's own
    edges.

    Spacing is picked for the view rather than fixed at the plate's 10°: that is
    five lines across a CONUS sector and none at all across a 6°-wide storm
    floater, so the step comes down with the span."""
    for gl in [c for c in ax.get_children() if type(c).__name__ == "Gridliner"]:
        try:
            gl.remove()
        except Exception:
            pass
    lon0, lon1, lat0, lat1 = ax.get_extent(ccrs.PlateCarree())
    span = max(abs(lon1 - lon0), abs(lat1 - lat0))
    step = next((d for d in (1, 2, 5, 10, 20, 30) if span / d <= 8), 30)
    xlocs = list(np.arange(-180, 181, step))
    ylocs = list(np.arange(-90, 91, step))
    ax.gridlines(draw_labels=False, xlocs=xlocs, ylocs=ylocs,
                 color=GRIDLINE_COLOR, linestyle=':', linewidth=0.6,
                 alpha=0.55, zorder=9)
    return xlocs, ylocs


def _bare_edge_labels(ax, xlocs, ylocs, floor):
    """Small thin lat/lon labels, set along the picture's own left and bottom
    edges.

    Cartopy will place these inline (x_inline/y_inline) instead, and that
    scatters them through the middle of the scene -- a 40°N sitting on the
    imagery is exactly what a plain picture is trying not to have. It will also
    place them outside the axes, where this save's crop cuts them in half.

    So the edge is found in AXES space and the labels are hung on it: a grid of
    candidate points is tested against the map's drawn boundary, the first hit
    in each row is the left edge and the first in each column is the bottom,
    and each of those points is converted back to a longitude and latitude. A
    tick is then labelled at the edge point closest to it. On a disk they step
    up the limb; on a rectangular sector they sit flush.

    Doing it in axes space is not fussiness. Walking in from lon0 instead breaks
    on any view that crosses the antimeridian -- cartopy reports the extent of
    the Himawari western Pacific as a full -180..180, so "start at the left" put
    every latitude on the RIGHT-hand limb, measured.

    `floor` keeps the bottom row clear of the data bar."""
    pc = ccrs.PlateCarree()
    try:
        boundary = ax.patch.get_transform().transform_path(ax.patch.get_path())
        xs = np.linspace(0.014, 0.986, 140)
        ys = np.linspace(min(floor + 0.012, 0.9), 0.986, 110)
        gx, gy = np.meshgrid(xs, ys)
        disp = ax.transAxes.transform(np.column_stack([gx.ravel(), gy.ravel()]))
        on_map = boundary.contains_points(disp).reshape(gx.shape)
        data = ax.transData.inverted().transform(disp)
        ll = pc.transform_points(ax.projection, data[:, 0], data[:, 1])
        lon = ll[:, 0].reshape(gx.shape)
        lat = ll[:, 1].reshape(gx.shape)
        on_map &= np.isfinite(lon) & np.isfinite(lat)
    except Exception as e:
        logging.warning(f"Plain-image graticule labels skipped: {e}")
        return

    def _first(axis):
        """(row/col index of the first on-map cell, or -1 where there is none)"""
        any_hit = on_map.any(axis=axis)
        idx = on_map.argmax(axis=axis)
        return np.where(any_hit, idx, -1)

    left = _first(1)                    # per row: first column on the map
    bottom = _first(0)                  # per column: first row on the map

    step = (abs(ylocs[1] - ylocs[0]) if len(ylocs) > 1 else 10.0)
    tol = 0.45 * step                   # a tick with no edge near it is not drawn
    style = dict(fontsize=6.5, color='#DCEBF5', zorder=30,
                 transform=ax.transAxes, clip_on=True,
                 path_effects=[pe.withStroke(linewidth=1.2, foreground='black',
                                             alpha=0.85)])

    # WHAT IS ALREADY IN THE CORNER. The GLM frames stack three strike-time rows
    # in the lower left, and the licence attribution sits under them -- the same
    # corner a graticule label walks into. A degree label landed on top of a
    # strike time reads as neither, so a label that would collide is DROPPED:
    # one missing parallel is a small loss, and the line it names is still drawn.
    # Placed labels join the list, so they do not stack on each other either.
    def _boxes():
        try:
            rend = ax.figure.canvas.get_renderer()
        except Exception:
            return None, []
        inv = ax.transAxes.inverted()
        out = []
        for t in ax.texts:
            if t.get_transform() is not ax.transAxes:
                continue            # data-coordinate labels are the map's own
            try:
                out.append(t.get_window_extent(rend).transformed(inv))
            except Exception:
                pass
        return rend, out

    rend, taken = _boxes()
    pad = 0.004

    def _place(x, y, txt, **kw):
        """Draw it, then take it back if it landed on something."""
        t = ax.text(x, y, txt, **kw)
        if rend is None:
            return
        try:
            bb = t.get_window_extent(rend).transformed(ax.transAxes.inverted())
        except Exception:
            return
        grown = bb.expanded(1.0 + pad, 1.0 + pad)
        if any(grown.overlaps(b) for b in taken):
            t.remove()
            return
        taken.append(bb)

    for tick in ylocs:
        rows = [(abs(lat[j, i] - tick), j, i)
                for j, i in enumerate(left) if i >= 0]
        if not rows:
            break
        d, j, i = min(rows)
        if d > tol:
            continue
        _place(xs[i] + 0.004, ys[j], f"{abs(tick):g}°{'N' if tick >= 0 else 'S'}",
               ha='left', va='center', **style)

    for tick in xlocs:
        cols = [(abs(((lon[j, i] - tick + 180.0) % 360.0) - 180.0), j, i)
                for i, j in enumerate(bottom) if j >= 0]
        if not cols:
            break
        d, j, i = min(cols)
        if d > tol:
            continue
        _t = tick if tick <= 180 else tick - 360
        _place(xs[i], ys[j] + 0.004, f"{abs(_t):g}°{'W' if _t < 0 else 'E'}",
               ha='center', va='bottom', **style)


def _plate_colorbar(fig, skip=()):
    """The colorbar the plate already built, or None.

    Found by asking the figure rather than the engine: matplotlib parks the
    Colorbar on the axes it was drawn into, and every scalar product here has
    made one by the time the plain save runs. That is also what makes RGB come
    out right with no test for it -- GeoColor blits an image and never builds
    one, and the swatch keys the RGB recipes draw are patches on a bare axes.

    The LAST one wins where a product built two: that is the Sandwich, whose
    pair is a grayscale visible bar and an IR bar drawn over it, and the colour
    a reader is trying to put a number to is the IR."""
    found = [getattr(a, "_colorbar", None) for a in fig.axes if a not in skip]
    found = [c for c in found if c is not None]
    return found[-1] if found else None


def _bare_scale(ax, floor=0.0):
    """A slim colour scale up the inside of the picture's right edge.

    The plate hangs its colorbar off the bottom of the map, outside the box the
    plain save crops -- so a plain picture of a brightness-temperature field had
    colours and no way to read them. This is the plate's own scale, moved inside
    and made narrow enough to cost the imagery about one percent of its width:
    the strip is 1.2% of the axes, its numbers are set on the map with a thin
    black outline to carry them over bright cloud tops, and the whole thing
    clears the data bar.

    Same mappable, same ticks, same wording as the plate -- copied off it (see
    _plate_colorbar), so the two pictures can never disagree about what a colour
    means. Products with no colorbar get no scale."""
    src = _plate_colorbar(ax.figure)
    if src is None:
        return None
    try:
        fig = ax.figure
        label = src.ax.get_xlabel() or src.ax.get_ylabel()
        ticks = list(src.get_ticks())
        ticklabels = [t.get_text() for t in
                      (src.ax.get_xticklabels() if src.orientation == "horizontal"
                       else src.ax.get_yticklabels())]
        cax = ax.inset_axes([0.955, max(floor + 0.04, 0.10), 0.012, 0.40],
                            zorder=30)
        cb = fig.colorbar(src.mappable, cax=cax, orientation='vertical',
                          extend=getattr(src, "extend", "both"))
        if ticks:
            cb.set_ticks(ticks)
            if any(ticklabels):
                cb.set_ticklabels(ticklabels)
        # Numbers on the INSIDE of the strip: to its right is the edge of the
        # picture, and half a number falling off it is worse than none.
        cax.yaxis.set_ticks_position('left')
        cax.tick_params(labelsize=5.5, length=1.8, width=0.5, pad=1.4,
                        colors='white')
        for t in cax.get_yticklabels():
            t.set_path_effects([pe.withStroke(linewidth=1.2, foreground='black',
                                              alpha=0.85)])
        cb.outline.set_edgecolor(GLASS_ACCENT)
        cb.outline.set_linewidth(0.7)
        if label:
            cax.set_title(label, fontsize=5.5, color='#DCEBF5', pad=2.5,
                          path_effects=[pe.withStroke(linewidth=1.2,
                                                      foreground='black',
                                                      alpha=0.85)])
        return cb
    except Exception as e:
        logging.warning(f"Plain-image scale skipped: {e}")
        return None


def _bare_rgb_key(ax, floor=0.0):
    """The RGB interpretation key, laid across the picture just above the data
    bar. Returns the height it took, in axes fractions.

    An RGB composite has no colour SCALE -- what a colour means is a scene type,
    not a number -- so the plate answers it with a swatch key hung under the
    map, and the plain crop was leaving with nothing at all. A Nighttime
    Microphysics frame is unreadable without it: mint is fog, red is deep
    convection, and neither is guessable from the picture.

    On the imagery rather than under it, and small: one row of chips at 4.4% of
    the axes, two at 3.6% each when the recipe carries six or more. The chips
    are opaque with the house cyan edge, so their labels sit on a solid ground
    and need no backing plate over the scene.

    The recipe comes off the figure, where _draw_rgb_scale left it."""
    key = getattr(ax.figure, "_fb_rgb_key", None)
    if not key:
        return 0.0
    try:
        recipe, _caption = key
        chips = (recipe or {}).get('legend') or []
        if not chips:
            return 0.0
        pad = 0.012                       # clear of the picture's own edges
        if len(chips) >= 6:
            rows, band, fs = 2, 0.036, 5.0
        else:
            rows, band, fs = 1, 0.044, 5.8
        y = floor + 0.010
        if rows == 1:
            rgb_chip_row(ax, chips, y, y + band, fs, TEXT_OUTLINE,
                         gap=0.006, x0=pad, x1=1.0 - pad, clip=True, lw=0.9,
                         zorder=41)
        else:
            split = (len(chips) + 1) // 2
            rgb_chip_row(ax, chips[split:], y, y + band, fs, TEXT_OUTLINE,
                         gap=0.006, x0=pad, x1=1.0 - pad, clip=True, lw=0.9,
                         zorder=41)
            rgb_chip_row(ax, chips[:split], y + band + 0.006,
                         y + 2 * band + 0.006, fs, TEXT_OUTLINE,
                         gap=0.006, x0=pad, x1=1.0 - pad, clip=True, lw=0.9,
                         zorder=41)
        return (band * rows + 0.006 * (rows - 1)) + 0.010
    except Exception as e:
        logging.warning(f"Plain-image RGB key skipped: {e}")
        return 0.0


def save_bare_image(ax, title_top, title_bottom, out_path, required=False,
                    res=None):
    """The picture on its own -- imagery, its graticule, a slim scale (or an RGB
    recipe's swatch key), and the COD-style data bar along the foot. No banner,
    no colorbar hung off the bottom, no margins: the thing you print, or paste
    into a chat, where the strip is the only caption there is.

    Everything it keeps is INSIDE the frame and sized to stay out of the way:
    a dotted graticule with 6.5pt labels walked in from the picture's own edges
    (_bare_graticule, _bare_edge_labels) and a colour scale 1.2% of the axes
    wide up the right side (_bare_scale). The scale is COPIED off the plate's
    own colorbar, which is already built by the time this runs -- same mappable,
    same ticks, same wording -- rather than passed in: the engines hold those in
    branch-local variables that a product taking another path never binds, and
    reading one at this call site would raise an UnboundLocalError out of a
    function whose whole contract is that it cannot lose the product.

    THE PLATE IS NOT THIS. The rendered product carries the banner overhead and
    the scale underneath, and there the strip would be the title twice -- which
    is why the engines pass databar=False to the header. This is the other half
    of that decision: the information the banner was holding has to go somewhere
    when the banner is cropped off, and the strip is where.

    CALLED LAST, and this is not a preference. Drawing the bar takes its band
    out of the map's view, which cartopy pays for by narrowing the settled box
    -- so every layout measured off ax.get_position(), the plate's save bbox
    included, must already be measured and written. The figure is closed
    immediately after, so nothing is put back.

    The corner furniture comes along: the licence attribution and the GLM
    strike-time stamps are axes-fraction text in the band the strip takes, and
    fb_databar lifts that corner clear as it draws (see _lift_texts). The
    watermark is an image rather than text, so it is lifted here.

    `required=True` when this picture IS the product (simple style): the
    animation suppression and FB_BARE_IMAGE, which exist to keep an EXTRA file
    from appearing, have no business cancelling the thing that was asked for.

    Never raises: an extra picture must not be what loses the product."""
    if not out_path or not (required or bare_image_enabled()):
        return None
    try:
        fig = ax.figure
        h = fb_databar.draw_on_axes(ax, title_top, title_bottom, res=res)
        wm = getattr(ax, "_fb_watermark", None)
        if wm is not None and h:
            try:
                wx, wy = wm.xy
                wm.xy = (wx, wy + h)
            except Exception:
                pass
        # The RGB key sits on the strip's shoulders, and the graticule labels
        # and the scale both start above whatever it took.
        key_h = _bare_rgb_key(ax, floor=h)
        xlocs, ylocs = _bare_graticule(ax)
        _bare_edge_labels(ax, xlocs, ylocs, floor=h + key_h + 0.02)
        # The scale runs up the same edge the watermark now stands in, so it
        # starts above the emblem rather than through it.
        _bare_scale(ax, floor=max(h + key_h,
                                  h + getattr(ax, "_fb_watermark_band", 0.0)))
        fig.canvas.draw()               # settle the narrowed box before cropping
        from matplotlib.transforms import Bbox
        fw, fh = fig.get_size_inches()
        pos = ax.get_position()
        # Exactly the map axes: the banner sits above it and the plate's own
        # colorbar below, so cropping to the box is what leaves the picture and
        # everything drawn ON it and drops the rest.
        crop = Bbox.from_extents(pos.x0 * fw, pos.y0 * fh,
                                 pos.x1 * fw, pos.y1 * fh)
        logging.info(f"Saving plain image to: {out_path}")
        fig.savefig(out_path, facecolor=fig.get_facecolor(),
                    bbox_inches=crop, dpi=200)
        return out_path
    except Exception as e:
        logging.warning(f"Plain image skipped: {e}")
        return None


def save_product(fig, ax, title_top, title_bottom, preview, archive=None,
                 bbox=None, res=None):
    """Write this render out in the style the run asked for.

    TV (the default): the plate at `preview` -- what the engines have always
    written, cropped to `bbox` -- and the plain picture beside it as
    <name>_plain, so a print-out is always there without being asked for.

    SIMPLE: the plain picture IS the product and takes `preview`; no plate is
    written. If the plain save fails for any reason the plate is written in its
    place -- the caller is a GUI job or a rota waiting on that exact path, and
    an empty path is a failed product no matter how good the reason.

    `archive` gets a copy of whatever was written, rather than a second render:
    the two are the same picture, and a re-encode of a 5 MB plate is seconds.

    One function for all four engines so the style rule lives in one place --
    they wrote near-identical tails before this, which is how the archive copy
    ended up as a copy in three of them and a re-render in the fourth."""
    kw = dict(facecolor=fig.get_facecolor(), dpi=200)
    if bbox is not None:
        kw["bbox_inches"] = bbox
    try:
        from fb_watermark import draw_map_watermark
        if draw_map_watermark:
            # The same corner rule the header stamps by (see
            # _frost_title_header) -- this is the fallback for a product that
            # never went through it, and the two must not disagree about which
            # corner the mark is in.
            draw_map_watermark(ax, corner=('br' if simple_style() else 'bl'))
    except Exception:
        pass

    wrote = None
    if simple_style():
        wrote = save_bare_image(ax, title_top, title_bottom, preview,
                                required=True, res=res)
        if wrote is None:
            logging.warning("Plain picture unavailable; writing the plate.")
    if wrote is None:
        logging.info(f"Saving preview image to: {preview}")
        fig.savefig(preview, **kw)
        wrote = preview
        if not simple_style():
            save_bare_image(ax, title_top, title_bottom,
                            bare_image_path(preview), res=res)
    if archive:
        logging.info(f"Saving archive image to: {archive}")
        try:
            shutil.copyfile(preview, archive)
        except Exception as e:
            logging.warning(f"Archive copy failed ({e}); re-rendering instead.")
            try:
                fig.savefig(archive, **kw)
            except Exception as e2:
                logging.warning(f"Archive save failed: {e2}")
    return wrote


def _frost_banner_header(ax, title_top, title_bottom, stamp=None, box=None):
    """Broadcast banner for the sat/radar family — same header the map family
    carries, framed to THIS product's image box.

    `box` is (left, right) in figure fractions for products whose save crops to
    a custom bbox (sat.py's engines); the radar/microwave products save the whole
    figure, so they leave it None and the banner bleeds 0..1. Either way the
    banner hangs from the top of the image and keeps FROST_BANNER_GAP_IN of clear
    air above the map — growing the FIGURE when the top margin is too thin,
    because these layouts place their colorbars off the map's box and can't have
    it shrink underneath them."""
    fig = ax.figure
    fw, fh = fig.get_size_inches()
    h_in = fb_banner.default_h_in(fig)
    top_in = h_in + FROST_BANNER_GAP_IN

    pos = ax.get_position()
    room_in = (1.0 - pos.y1) * fh
    if room_in < top_in:
        try:
            fb_banner.make_room_on_top(fig, top_in - room_in)
            fw, fh = fig.get_size_inches()
            pos = ax.get_position()
        except Exception as e:
            logging.warning(f"Banner clearance grow failed: {e}")
            h_in = max((1.0 - pos.y1) * fh - FROST_BANNER_GAP_IN, 0.55)
            top_in = h_in + FROST_BANNER_GAP_IN

    if box is None:
        left, right = 0.0, 1.0
    else:
        left, right = box
    top = min(1.0, (pos.y1 * fh + top_in) / fh)
    fb_banner.draw_banner(fig, title_top, title_bottom or '', left, right,
                          top=top, stamp=stamp, icon=load_badge_icon(),
                          h_in=h_in, min_in=min(0.55, h_in))


def frost_image_box(ax):
    """(left, right) figure fractions of a sat.py engine's saved image — the map
    plus FROST_PAD_L_IN / FROST_PAD_R_IN. Passed to the header so the banner
    spans exactly the image the custom save bbox will crop."""
    fig = ax.figure
    fw, _ = fig.get_size_inches()
    pos = ax.get_position()
    return ((pos.x0 * fw - FROST_PAD_L_IN) / fw,
            (pos.x1 * fw + FROST_PAD_R_IN) / fw)


def _frost_title_header(ax, title_top, title_bottom, badge="FROSTBYTE",
                        stamp=None, box=None, attribution=None, databar=True,
                        res=None):
    """FrostByte glass header in the top margin. A compact frosted title bar is
    pinned to the LEFT edge of the map (auto-fit to its text), the FrostByte
    emblem sits at the top-RIGHT with a small byline to its left, and the bar's
    top is aligned to the emblem's top. Everything is placed in figure
    coordinates derived from the settled map position, so it lines up regardless
    of cartopy's aspect adjustment.

    `attribution`: provider credit required by license (see fb_attribution) --
    drawn in the map's bottom-left corner. Pass it ONLY when that provider's
    pixels are actually in the frame; it rides both header styles.

    `databar`: set False to skip the bottom data-bar strip (see frost_databar).
    Defaults on since radar_mrms, radar_world, sat_tcweb and meso_wpac all
    borrow this header and still want it -- their strip carries what the banner
    does not (the MRMS variable, the source, the live hazard count). The
    rendered-satellite call sites in this file opt out explicitly: on those the
    two lines are word for word the same."""
    fig = ax.figure
    try:
        fig.canvas.draw()          # settle cartopy layout so get_position() is final
    except Exception:
        pass
    # The data bar reads the SAME two strings this header does -- what it is
    # and when it is good for. Drawn here because this is the chokepoint that
    # has them AND the map axes: every sat-family product passes through (the
    # sat.py engines plus radar_mrms, radar_world, sat_tcweb and meso_wpac, all
    # of which borrow this header), so the strip rides them all without a call
    # site each. AFTER the settle: the strip is sized in inches off the map's
    # own box, and cartopy has not finished deciding what that box is until the
    # draw above has run.
    _bar_h = frost_databar(ax, title_top, title_bottom, enabled=databar, res=res)
    # The strip reserves its band by pushing the map's bottom edge DOWN rather
    # than covering the picture, and cartopy pays for the taller view out of the
    # settled box's width. So the map is a few percent narrower than it was one
    # line ago: re-measure before anything is framed to it. The save bboxes read
    # their position after this call and need no help; the caller's `box` was
    # measured before it, and a banner drawn to the old width would hang past
    # the edges of the image the save crops.
    pos = ax.get_position()
    if box is not None:
        box = frost_image_box(ax)
    # FrostByte in-map watermark. This header is the chokepoint every sat-family
    # product passes through with the image axes in hand (sat.py engines +
    # radar_mrms + sat_tcweb + meso_wpac, which all borrow it), so stamping here
    # covers the whole family; animation figures call it once, so the mark rides
    # every frame without stacking.
    #
    # Lifted clear of the strip, which lands in the same corner: the emblem
    # stands 10% of the axes tall on 2.5% of padding, and the bar is deeper than
    # that padding -- so the mark was being cut off at the ankles. pad_frac is
    # in units of the emblem's own height, hence the divide.
    #
    # BOTTOM RIGHT IN THE SIMPLE LOOK. That picture IS the product -- it is the
    # one that travels -- and its bottom left is the busiest corner it has: the
    # provider attribution sits there (a licence term, not decoration) and the
    # GLM strike-time stamps land there too. The right is clear below the
    # colour scale, which _bare_scale then starts above so the two never share
    # the corner. The plate keeps the mark on the left, where its own furniture
    # leaves room.
    try:
        from fb_watermark import draw_map_watermark
        _wm_frac = 0.10
        _wm_corner = 'br' if simple_style() else 'bl'
        # Kept on the axes: save_bare_image draws the strip after this and has
        # to lift the emblem off it, and by then this is the only handle on it.
        ax._fb_watermark = draw_map_watermark(
            ax, frac=_wm_frac, pad_frac=0.25 + _bar_h / _wm_frac,
            corner=_wm_corner)
        # What the emblem takes out of the right edge, for the scale to clear.
        ax._fb_watermark_band = (_wm_frac * 1.25 if _wm_corner == 'br' else 0.0)
    except Exception:
        pass

    # Provider attribution (EUMETSAT license para. 6 and friends): in-map corner,
    # ahead of the banner branch so it survives either header style.
    #
    # Lifted clear of the data bar, which lands in the same corner. This one is a
    # LICENSE TERM, not decoration -- burying it under the strip would be a
    # compliance failure, not a cosmetic one -- so it rides on top of the band
    # the bar took.
    if attribution:
        try:
            ax.text(0.005, 0.006 + _bar_h, attribution, transform=ax.transAxes,
                    fontsize=6.5, color='#D8DCE0', ha='left', va='bottom',
                    zorder=26, path_effects=TEXT_OUTLINE)
        except Exception:
            pass

    if fb_banner.banner_enabled():
        # House header for the whole family (FB_BANNER_THEME=0 opts back out).
        _frost_banner_header(ax, title_top, title_bottom, stamp=stamp, box=box)
        return

    fw, fh = fig.get_size_inches()
    map_left, map_right, map_top = pos.x0, pos.x1, pos.y1

    # --- Emblem: square (in inches), top-right, just above the map top ---
    emblem_h_in, gap_in = 0.85, 0.10
    emblem_h = emblem_h_in / fh
    emblem_w = emblem_h_in / fw
    gap = gap_in / fh
    emblem_x0 = map_right - emblem_w
    emblem_y0 = map_top + gap
    emblem_top = emblem_y0 + emblem_h
    emblem_cy = emblem_y0 + emblem_h / 2.0

    icon = load_badge_icon()
    if icon is not None:
        iax = fig.add_axes([emblem_x0, emblem_y0, emblem_w, emblem_h], zorder=25)
        iax.imshow(icon, interpolation='antialiased')
        iax.axis('off'); iax.patch.set_alpha(0.0)
    else:
        # Fallback: compact gel "FB" badge occupying the emblem square.
        bax = fig.add_axes([emblem_x0, emblem_y0, emblem_w, emblem_h], zorder=25)
        bax.set_axis_off(); bax.set_xlim(0, 1); bax.set_ylim(0, 1)
        bax.add_patch(FancyBboxPatch((0.04, 0.04), 0.92, 0.92, boxstyle="round,pad=0,rounding_size=0.14",
                      transform=bax.transAxes, facecolor=GLASS_ACCENT, alpha=0.9, edgecolor='white', lw=1.6))
        bax.text(0.5, 0.5, "FB", transform=bax.transAxes, color='white', weight='bold',
                 fontsize=15, ha='center', va='center', path_effects=TEXT_OUTLINE)

    # --- Compact title bar: left edge on the map's left edge, top on emblem top ---
    bar_top = emblem_top
    bar_h = 0.62 / fh
    bar_y0 = bar_top - bar_h
    bar_x0 = map_left
    pad_x = 0.010
    x_text = bar_x0 + pad_x
    # The box must not cross the emblem; the TEXT must clear the box's inner-right
    # pad, so it stops one pad_x short of the box's max right. Deriving the text
    # limit from the box limit (not a separate looser value) is what keeps a long
    # title from spilling past the cyan border -- the box always ends >= pad_x to
    # the right of the text.
    box_right_limit = emblem_x0 - 0.012        # box's right edge never passes here
    text_right_limit = box_right_limit - pad_x  # text (+ inner pad) stops here
    y_title = bar_top - bar_h * (0.34 if title_bottom else 0.5)
    ts = 15
    t1 = fig.text(x_text, y_title, title_top, color='white', weight='bold', fontsize=ts,
                  ha='left', va='center', zorder=22, path_effects=TEXT_OUTLINE)
    # Shrink the title until its right edge clears text_right_limit. Force a draw
    # first so get_window_extent returns real laid-out coordinates.
    try:
        fig.canvas.draw()
        _rend = fig.canvas.get_renderer()
        _inv = fig.transFigure.inverted()
        for _try in range(20):                      # 15 -> as low as 5
            bb = t1.get_window_extent(_rend)
            title_right = _inv.transform((bb.x1, bb.y0))[0]
            if title_right <= text_right_limit or ts <= 5:
                break
            ts -= 1
            t1.set_fontsize(ts)
    except Exception:
        _lt = len(title_top)
        t1.set_fontsize(15 if _lt <= 40 else 12 if _lt <= 54 else 10 if _lt <= 66 else 8)
    texts = [t1]
    if title_bottom:
        y_time = bar_top - bar_h * 0.72
        ts2 = 11
        t2 = fig.text(x_text, y_time, title_bottom, color=GLASS_ACCENT, weight='bold', fontsize=ts2,
                      ha='left', va='center', zorder=22, path_effects=TEXT_OUTLINE)
        # Shrink the subtitle too, so long "... | GLM Flashes ... | MRMS Radar"
        # strings clear the border instead of running under it (esp. the ~square
        # meso maps where the bar is narrow).
        try:
            fig.canvas.draw()
            _r2 = fig.canvas.get_renderer()
            _i2 = fig.transFigure.inverted()
            for _try in range(16):                  # 11 -> as low as 5
                bb = t2.get_window_extent(_r2)
                if _i2.transform((bb.x1, bb.y0))[0] <= text_right_limit or ts2 <= 5:
                    break
                ts2 -= 1
                t2.set_fontsize(ts2)
        except Exception:
            pass
        texts.append(t2)

    # Auto-fit bar width to the widest line (+ symmetric padding). Both lines were
    # shrunk to <= text_right_limit, so this naturally lands within box_right_limit;
    # the cap is only a backstop.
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
    bar_w = min(bar_w, box_right_limit - bar_x0)
    bar_w = max(bar_w, 0.12)

    fig.add_artist(FancyBboxPatch((bar_x0, bar_y0), bar_w, bar_h,
                   boxstyle="round,pad=0,rounding_size=0.006", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, lw=2.0,
                   zorder=20, clip_on=False, mutation_aspect=fh / fw))

    # --- Byline directly UNDER the title bar, left-aligned to its left edge ---
    fig.text(bar_x0 + pad_x, bar_y0 - 0.010, "created by: Evan J. Lane",
             color='#9AA0A6', fontsize=9, ha='left', va='top', zorder=25)

# --- Configuration ---

# ---------------------------------------------------------------------------
# Frozen-app path resolution.
# When this script is bundled (PyInstaller .exe/AppImage, conda constructor, a
# .deb/.dmg, etc.) the working directory is NOT the project folder, so relative
# paths like './shapefiles/...' silently break and cartopy can't write its
# downloaded feature cache into a read-only install. These two helpers split the
# difference: read-only bundled assets vs. a writable per-user data dir.
# ---------------------------------------------------------------------------
def _resource_dir():
    """Directory holding READ-ONLY bundled assets (shapefiles, pre-shipped data)."""
    if getattr(sys, 'frozen', False):
        # PyInstaller one-file extracts to _MEIPASS; one-dir uses the exe folder.
        return getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(sys.executable)))
    return _fb_sources.ROOT

def resource_path(*parts):
    """Absolute path to a bundled asset, working both in dev and when frozen."""
    return os.path.join(_resource_dir(), *parts)

# Natural Earth is configured for EVERY process in cartopy_userconfig.py, not
# here: a 'cartopy_data' folder shipped beside the app is used before any
# download, and downloads land whole even with several lanes fetching the same
# set on a first launch. This used to be a sat.py-only block that ran only in
# a PyInstaller build, which the micromamba installers are not. cartopy's own
# data_dir (~/.local/share/cartopy) is per-user and writable everywhere.

# Archived plots go to the shared dated per-product folder --
# <OUTPUT_DIR>/sat/<YYYYMMDD>/ -- which is where the GUI already sends animation
# run-folders, so a still and a loop of the same region land side by side instead
# of the still dropping into a flat legacy 'output_sat' next to the code.
# Resolved per call, not at import, so a long-lived process rolls over at midnight.
def archive_dir():
    return fb_paths.output_dir("sat")

# --- Setup logging
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

# --- Shape / annotation references for CONUS roads / cities ---
# Resolve relative to this file/bundle, not the (unknown) working directory.
INTERSTATES_SHP = resource_path('shapefiles', 'tl_2023_us_primaryroads.shp')

# --- Road shapefiles, read WHEN A ROAD IS FIRST DRAWN ---
# These two lists used to be filled here, at import: 17,000 interstate
# segments and the 56,000 records of Natural Earth's world roads, 1.5 s in
# every process that imports this module. weather_maps imports it for the city
# list, so that was 1.5 s of every analysis chart and of the first frame of
# every block of a forecast fan -- and the Charts page renders all of them
# with --no-roads (measured 2026-09-20: a 9.4 s forecast frame, 1.6 s of it
# here). They are still lists and still these names; they fill themselves the
# first time anything asks what is in them.
class _LazyGeoms(list):
    """A list that reads its shapefile the first time it is looked at."""

    def __init__(self, loader, what):
        super().__init__()
        self._loader, self._what, self._loaded = loader, what, False

    def _load(self):
        if not self._loaded:
            self._loaded = True
            try:
                super().extend(self._loader())
            except Exception as e:
                logging.warning(f"Could not load {self._what}: {e}")

    def __bool__(self):
        self._load()
        return super().__len__() > 0

    def __len__(self):
        self._load()
        return super().__len__()

    def __iter__(self):
        self._load()
        return super().__iter__()

    def __getitem__(self, i):
        self._load()
        return super().__getitem__(i)


GLOBAL_ROAD_GEOMS = _LazyGeoms(
    lambda: list(shpreader.Reader(INTERSTATES_SHP).geometries()),
    "interstate shapefile")

# --- International major-road overlay (Natural Earth 10m) -------------------
# The TIGER file above is US-only, so on the international satellite sectors
# (Europe, Himawari/WPac, Meteosat, Caribbean/Central America, storm floaters)
# it falls off-screen or is simply absent and no roads draw. Natural Earth's
# worldwide 10m roads fill that in: keep just the major classes (Major Highway /
# Beltway / expressway) -- the interstate equivalent -- cached once as
# (geometry, bounds) tuples so each view is a cheap bbox filter, not a re-read.
INTL_ROADS_SHP = resource_path('shapefiles', 'ne_10m_roads.shp')
GLOBAL_MAJOR_ROAD_GEOMS = _LazyGeoms(
    lambda: [
        (r.geometry, r.geometry.bounds)
        for r in shpreader.Reader(INTL_ROADS_SHP).records()
        if r.geometry is not None
        and (r.attributes.get('type') in ('Major Highway', 'Beltway')
             or r.attributes.get('expressway') == 1)
    ],
    "international roads shapefile")


def draw_major_roads_intl(ax, bounds=None, white_lw=0.5, black_lw=1.0, max_span=120.0):
    """Overlay Natural Earth major highways (the international interstate
    equivalent), clipped to the view. Drawn a hair BELOW the TIGER US roads
    (zorder ~9.4/9.5 vs 10/11) so on US sectors the denser TIGER net stays on
    top, while the international sectors -- where TIGER is off-screen -- still get
    their major roads. Same black-under / white-over look as the US roads.

    bounds    (lon0, lon1, lat0, lat1); read from the axis when None.
    max_span  skip if the view is wider/taller than this (deg): callers already
              exclude full-disk/hemisphere crops, this is a backstop."""
    if not GLOBAL_MAJOR_ROAD_GEOMS:
        return
    if bounds is None:
        try:
            bounds = ax.get_extent(ccrs.PlateCarree())
        except Exception:
            return
    W, E, S, N = bounds
    if (E - W) > max_span or (N - S) > max_span:
        return
    pad = 0.5
    vis = [g for (g, b) in GLOBAL_MAJOR_ROAD_GEOMS
           if not (b[2] < W - pad or b[0] > E + pad or b[3] < S - pad or b[1] > N + pad)]
    if not vis:
        return
    ax.add_geometries(vis, ccrs.PlateCarree(), edgecolor='black', facecolor='none',
                      linewidth=black_lw, zorder=9.4)
    ax.add_geometries(vis, ccrs.PlateCarree(), edgecolor='white', facecolor='none',
                      linewidth=white_lw, zorder=9.5)

# --- Expanded Cities List ---
# Each city carries an approximate metro-area population ('pop'). It is NOT a
# census figure -- it is only a PRIORITY key: select_visible_cities() sorts by it
# so that, when a view is too crowded to label everyone, the biggest cities win
# and smaller ones drop out. Coarse tiers are all that matters:
#   >= 5_000_000  global megacity   >= 1_000_000  large metro
#   >= 2_000_000  major metro       >=   250_000  smaller city / regional hub
# Small "lone hub" towns (Billings, Cheyenne, ...) carry deliberately low pops so
# they surface only on zoomed-in views where they're the only label around.
cities = [
    # --- United States: major metros ---
    {'name': 'New York',    'lat': 40.7128,  'lon': -74.0060,  'pop': 18_900_000, 'st': 'NY'},
    {'name': 'Los Angeles', 'lat': 34.0522,  'lon': -118.2437, 'pop': 12_500_000, 'st': 'CA'},
    {'name': 'Chicago',     'lat': 41.8781,  'lon': -87.6298,  'pop': 9_400_000, 'st': 'IL'},
    {'name': 'Dallas',      'lat': 32.7767,  'lon': -96.7970,  'pop': 7_600_000, 'st': 'TX'},
    {'name': 'Houston',     'lat': 29.7604,  'lon': -95.3698,  'pop': 7_100_000, 'st': 'TX'},
    {'name': 'DC',          'lat': 38.9072,  'lon': -77.0369,  'pop': 6_300_000, 'st': 'DC'},
    {'name': 'Philadelphia','lat': 39.9526,  'lon': -75.1652,  'pop': 6_200_000, 'st': 'PA'},
    {'name': 'Atlanta',     'lat': 33.7490,  'lon': -84.3880,  'pop': 6_100_000, 'st': 'GA'},
    {'name': 'Miami',       'lat': 25.7617,  'lon': -80.1918,  'pop': 6_100_000, 'st': 'FL'},
    {'name': 'Phoenix',     'lat': 33.4484,  'lon': -112.0740, 'pop': 4_900_000, 'st': 'AZ'},
    {'name': 'Boston',      'lat': 42.3601,  'lon': -71.0589,  'pop': 4_900_000, 'st': 'MA'},
    {'name': 'San Francisco','lat': 37.7749, 'lon': -122.4194, 'pop': 4_700_000, 'st': 'CA'},
    {'name': 'Detroit',     'lat': 42.3314,  'lon': -83.0458,  'pop': 4_300_000, 'st': 'MI'},
    {'name': 'Seattle',     'lat': 47.6062,  'lon': -122.3321, 'pop': 4_000_000, 'st': 'WA'},
    {'name': 'Minneapolis', 'lat': 44.9778,  'lon': -93.2650,  'pop': 3_700_000, 'st': 'MN'},
    {'name': 'San Diego',   'lat': 32.7157,  'lon': -117.1611, 'pop': 3_300_000, 'st': 'CA'},
    {'name': 'Tampa',       'lat': 27.9506,  'lon': -82.4572,  'pop': 3_200_000, 'st': 'FL'},
    {'name': 'Denver',      'lat': 39.7392,  'lon': -104.9903, 'pop': 3_000_000, 'st': 'CO'},
    {'name': 'Baltimore',   'lat': 39.2904,  'lon': -76.6122,  'pop': 2_800_000, 'st': 'MD'},
    {'name': 'St. Louis',   'lat': 38.6270,  'lon': -90.1994,  'pop': 2_800_000, 'st': 'MO'},
    {'name': 'Orlando',     'lat': 28.5383,  'lon': -81.3792,  'pop': 2_700_000, 'st': 'FL'},
    {'name': 'Charlotte',   'lat': 35.2271,  'lon': -80.8431,  'pop': 2_700_000, 'st': 'NC'},
    {'name': 'San Antonio', 'lat': 29.4241,  'lon': -98.4936,  'pop': 2_600_000, 'st': 'TX'},
    {'name': 'Portland',    'lat': 45.5051,  'lon': -122.6750, 'pop': 2_500_000, 'st': 'OR'},
    {'name': 'Sacramento',  'lat': 38.5816,  'lon': -121.4944, 'pop': 2_400_000, 'st': 'CA'},
    {'name': 'Pittsburgh',  'lat': 40.4406,  'lon': -79.9959,  'pop': 2_300_000, 'st': 'PA'},
    {'name': 'Las Vegas',   'lat': 36.1699,  'lon': -115.1398, 'pop': 2_300_000, 'st': 'NV'},
    {'name': 'Austin',      'lat': 30.2672,  'lon': -97.7431,  'pop': 2_300_000, 'st': 'TX'},
    {'name': 'Cincinnati',  'lat': 39.1031,  'lon': -84.5120,  'pop': 2_270_000, 'st': 'OH'},
    {'name': 'Kansas City', 'lat': 39.0997,  'lon': -94.5786,  'pop': 2_200_000, 'st': 'MO'},
    {'name': 'Columbus',    'lat': 39.9612,  'lon': -82.9988,  'pop': 2_150_000, 'st': 'OH'},
    {'name': 'Indianapolis','lat': 39.7684,  'lon': -86.1580,  'pop': 2_100_000, 'st': 'IN'},
    {'name': 'Cleveland',   'lat': 41.4993,  'lon': -81.6944,  'pop': 2_050_000, 'st': 'OH'},
    {'name': 'San Jose',    'lat': 37.3382,  'lon': -121.8863, 'pop': 2_000_000, 'st': 'CA'},
    {'name': 'Nashville',   'lat': 36.1627,  'lon': -86.7816,  'pop': 2_000_000, 'st': 'TN'},
    {'name': 'Virginia Beach','lat': 36.8529,'lon': -75.9780,  'pop': 1_800_000, 'st': 'VA'},
    {'name': 'Providence',  'lat': 41.8240,  'lon': -71.4128,  'pop': 1_680_000, 'st': 'RI'},
    {'name': 'Jacksonville','lat': 30.3322,  'lon': -81.6556,  'pop': 1_600_000, 'st': 'FL'},
    {'name': 'Milwaukee',   'lat': 43.0389,  'lon': -87.9065,  'pop': 1_570_000, 'st': 'WI'},
    {'name': 'Oklahoma City','lat': 35.4676, 'lon': -97.5164,  'pop': 1_470_000, 'st': 'OK'},
    {'name': 'Raleigh',     'lat': 35.7796,  'lon': -78.6382,  'pop': 1_450_000, 'st': 'NC'},
    {'name': 'Memphis',     'lat': 35.1495,  'lon': -90.0490,  'pop': 1_340_000, 'st': 'TN'},
    {'name': 'Richmond',    'lat': 37.5407,  'lon': -77.4360,  'pop': 1_320_000, 'st': 'VA'},
    {'name': 'Louisville',  'lat': 38.2527,  'lon': -85.7585,  'pop': 1_300_000, 'st': 'KY'},
    {'name': 'New Orleans', 'lat': 29.9511,  'lon': -90.0715,  'pop': 1_270_000, 'st': 'LA'},
    {'name': 'Salt Lake',   'lat': 40.7608,  'lon': -111.8910, 'pop': 1_260_000, 'st': 'UT'},
    {'name': 'Hartford',    'lat': 41.7658,  'lon': -72.6734,  'pop': 1_210_000, 'st': 'CT'},
    {'name': 'Buffalo',     'lat': 42.8864,  'lon': -78.8784,  'pop': 1_160_000, 'st': 'NY'},
    {'name': 'Birmingham',  'lat': 33.5186,  'lon': -86.8104,  'pop': 1_120_000, 'st': 'AL'},
    {'name': 'Grand Rapids','lat': 42.9634,  'lon': -85.6681,  'pop': 1_090_000, 'st': 'MI'},
    {'name': 'Rochester',   'lat': 43.1566,  'lon': -77.6088,  'pop': 1_080_000, 'st': 'NY'},
    {'name': 'Tucson',      'lat': 32.2226,  'lon': -110.9747, 'pop': 1_050_000, 'st': 'AZ'},
    {'name': 'Tulsa',       'lat': 36.1540,  'lon': -95.9928,  'pop': 1_020_000, 'st': 'OK'},
    {'name': 'Fresno',      'lat': 36.7378,  'lon': -119.7871, 'pop': 1_010_000, 'st': 'CA'},
    {'name': 'Honolulu',    'lat': 21.3069,  'lon': -157.8583, 'pop': 1_000_000, 'st': 'HI'},
    # --- United States: secondary metros / regional hubs ---
    {'name': 'Omaha',       'lat': 41.2565,  'lon': -95.9345,  'pop': 970_000, 'st': 'NE'},
    {'name': 'Albuquerque', 'lat': 35.0844,  'lon': -106.6504, 'pop': 920_000, 'st': 'NM'},
    {'name': 'Greenville',  'lat': 34.8526,  'lon': -82.3940,  'pop': 920_000, 'st': 'SC'},
    {'name': 'Bakersfield', 'lat': 35.3733,  'lon': -119.0187, 'pop': 910_000, 'st': 'CA'},
    {'name': 'McAllen',     'lat': 26.2034,  'lon': -98.2300,  'pop': 900_000, 'st': 'TX'},
    {'name': 'Albany',      'lat': 42.6526,  'lon': -73.7562,  'pop': 900_000, 'st': 'NY'},
    {'name': 'Knoxville',   'lat': 35.9606,  'lon': -83.9207,  'pop': 880_000, 'st': 'TN'},
    {'name': 'El Paso',     'lat': 31.7619,  'lon': -106.4850, 'pop': 870_000, 'st': 'TX'},
    {'name': 'Baton Rouge', 'lat': 30.4515,  'lon': -91.1871,  'pop': 860_000, 'st': 'LA'},
    {'name': 'Sarasota',    'lat': 27.3364,  'lon': -82.5307,  'pop': 850_000, 'st': 'FL'},
    {'name': 'Columbia',    'lat': 34.0007,  'lon': -81.0348,  'pop': 840_000, 'st': 'SC'},
    {'name': 'Dayton',      'lat': 39.7589,  'lon': -84.1916,  'pop': 810_000, 'st': 'OH'},
    {'name': 'Charleston',  'lat': 32.7765,  'lon': -79.9311,  'pop': 800_000, 'st': 'SC'},
    {'name': 'Fort Myers',  'lat': 26.5629,  'lon': -81.9495,  'pop': 790_000, 'st': 'FL'},
    {'name': 'Stockton',    'lat': 37.9577,  'lon': -121.2908, 'pop': 770_000, 'st': 'CA'},
    {'name': 'Boise',       'lat': 43.6150,  'lon': -116.2023, 'pop': 770_000, 'st': 'ID'},
    {'name': 'Colorado Springs','lat': 38.8339,'lon': -104.8214,'pop': 760_000, 'st': 'CO'},
    {'name': 'Little Rock', 'lat': 34.7465,  'lon': -92.2896,  'pop': 750_000, 'st': 'AR'},
    {'name': 'Des Moines',  'lat': 41.5868,  'lon': -93.6250,  'pop': 710_000, 'st': 'IA'},
    {'name': 'Madison',     'lat': 43.0731,  'lon': -89.4012,  'pop': 680_000, 'st': 'WI'},
    {'name': 'Portland ME', 'lat': 43.6591,  'lon': -70.2568,  'pop': 640_000, 'st': 'ME'},
    {'name': 'Toledo',      'lat': 41.6528,  'lon': -83.5379,  'pop': 640_000, 'st': 'OH'},
    {'name': 'Wichita',     'lat': 37.6872,  'lon': -97.3301,  'pop': 650_000, 'st': 'KS'},
    {'name': 'Syracuse',    'lat': 43.0481,  'lon': -76.1474,  'pop': 650_000, 'st': 'NY'},
    {'name': 'Augusta',     'lat': 33.4735,  'lon': -82.0105,  'pop': 610_000, 'st': 'GA'},
    {'name': 'Spokane',     'lat': 47.6588,  'lon': -117.4260, 'pop': 600_000, 'st': 'WA'},
    {'name': 'Jackson',     'lat': 32.2988,  'lon': -90.1848,  'pop': 590_000, 'st': 'MS'},
    {'name': 'Chattanooga', 'lat': 35.0456,  'lon': -85.3097,  'pop': 570_000, 'st': 'TN'},
    {'name': 'Lexington',   'lat': 38.0406,  'lon': -84.5037,  'pop': 520_000, 'st': 'KY'},
    {'name': 'Pensacola',   'lat': 30.4213,  'lon': -87.2169,  'pop': 510_000, 'st': 'FL'},
    {'name': 'Reno',        'lat': 39.5296,  'lon': -119.8138, 'pop': 500_000, 'st': 'NV'},
    {'name': 'Huntsville',  'lat': 34.7304,  'lon': -86.5861,  'pop': 500_000, 'st': 'AL'},
    {'name': 'Myrtle Beach','lat': 33.6891,  'lon': -78.8867,  'pop': 500_000, 'st': 'SC'},
    {'name': 'Springfield', 'lat': 37.2090,  'lon': -93.2923,  'pop': 480_000, 'st': 'MO'},
    {'name': 'Asheville',   'lat': 35.5951,  'lon': -82.5515,  'pop': 470_000, 'st': 'NC'},
    {'name': 'Palm Springs','lat': 33.8303,  'lon': -116.5453, 'pop': 470_000, 'st': 'CA'},
    {'name': 'Santa Barbara','lat': 34.4208, 'lon': -119.6982, 'pop': 450_000, 'st': 'CA'},
    {'name': 'Salinas',     'lat': 36.6777,  'lon': -121.6555, 'pop': 435_000, 'st': 'CA'},
    {'name': 'Mobile',      'lat': 30.6954,  'lon': -88.0399,  'pop': 430_000, 'st': 'AL'},
    {'name': 'Corpus Christi','lat': 27.8006,'lon': -97.3964,  'pop': 420_000, 'st': 'TX'},
    {'name': 'Brownsville', 'lat': 25.9017,  'lon': -97.4975,  'pop': 420_000, 'st': 'TX'},
    {'name': 'Fort Wayne',  'lat': 41.0793,  'lon': -85.1394,  'pop': 420_000, 'st': 'IN'},
    {'name': 'Savannah',    'lat': 32.0809,  'lon': -81.0912,  'pop': 405_000, 'st': 'GA'},
    {'name': 'Peoria',      'lat': 40.6936,  'lon': -89.5890,  'pop': 400_000, 'st': 'IL'},
    {'name': 'Shreveport',  'lat': 32.5252,  'lon': -93.7502,  'pop': 390_000, 'st': 'LA'},
    {'name': 'Tallahassee', 'lat': 30.4383,  'lon': -84.2807,  'pop': 390_000, 'st': 'FL'},
    {'name': 'Eugene',      'lat': 44.0521,  'lon': -123.0868, 'pop': 380_000, 'st': 'OR'},
    {'name': 'Montgomery',  'lat': 32.3668,  'lon': -86.3000,  'pop': 380_000, 'st': 'AL'},
    {'name': 'Lincoln',     'lat': 40.8136,  'lon': -96.7026,  'pop': 350_000, 'st': 'NE'},
    {'name': 'Columbus GA', 'lat': 32.4610,  'lon': -84.9877,  'pop': 330_000, 'st': 'GA'},
    {'name': 'Lubbock',     'lat': 33.5779,  'lon': -101.8552, 'pop': 320_000, 'st': 'TX'},
    {'name': 'Evansville',  'lat': 37.9716,  'lon': -87.5711,  'pop': 315_000, 'st': 'IN'},
    {'name': 'Roanoke',     'lat': 37.2710,  'lon': -79.9414,  'pop': 315_000, 'st': 'VA'},
    {'name': 'Duluth',      'lat': 46.7867,  'lon': -92.1005,  'pop': 290_000, 'st': 'MN'},
    {'name': 'Sioux Falls', 'lat': 43.5460,  'lon': -96.7313,  'pop': 280_000, 'st': 'SD'},
    {'name': 'Amarillo',    'lat': 35.2220,  'lon': -101.8313, 'pop': 270_000, 'st': 'TX'},
    {'name': 'Laredo',      'lat': 27.5306,  'lon': -99.4803,  'pop': 270_000, 'st': 'TX'},
    # --- United States: "lone hub" towns (surface only on zoomed-in views) ---
    {'name': 'Fargo',       'lat': 46.8772,  'lon': -96.7898,  'pop': 250_000, 'st': 'ND'},
    {'name': 'Bend',        'lat': 44.0582,  'lon': -121.3153, 'pop': 200_000, 'st': 'OR'},
    {'name': 'Billings',    'lat': 45.7833,  'lon': -108.5007, 'pop': 190_000, 'st': 'MT'},
    {'name': 'Redding',     'lat': 40.5865,  'lon': -122.3917, 'pop': 180_000, 'st': 'CA'},
    {'name': 'Midland',     'lat': 31.9974,  'lon': -102.0779, 'pop': 170_000, 'st': 'TX'},
    {'name': 'Santa Fe',    'lat': 35.6870,  'lon': -105.9378, 'pop': 155_000, 'st': 'NM'},
    {'name': 'Grand Junction','lat': 39.0639,'lon': -108.5506, 'pop': 155_000, 'st': 'CO'},
    {'name': 'Idaho Falls', 'lat': 43.4917,  'lon': -112.0340, 'pop': 150_000, 'st': 'ID'},
    {'name': 'Rapid City',  'lat': 44.0805,  'lon': -103.2310, 'pop': 150_000, 'st': 'SD'},
    {'name': 'Flagstaff',   'lat': 35.1983,  'lon': -111.6513, 'pop': 145_000, 'st': 'AZ'},
    {'name': 'Bismarck',    'lat': 46.8083,  'lon': -100.7837, 'pop': 135_000, 'st': 'ND'},
    {'name': 'Missoula',    'lat': 46.8721,  'lon': -113.9940, 'pop': 120_000, 'st': 'MT'},
    {'name': 'Twin Falls',  'lat': 42.5558,  'lon': -114.4701, 'pop': 110_000, 'st': 'ID'},
    {'name': 'Cheyenne',    'lat': 41.1400,  'lon': -104.8202, 'pop': 100_000, 'st': 'WY'},
    {'name': 'Great Falls', 'lat': 47.5053,  'lon': -111.3008, 'pop': 85_000, 'st': 'MT'},
    {'name': 'Elko',        'lat': 40.8324,  'lon': -115.7631, 'pop': 55_000, 'st': 'NV'},
    # --- Alaska ---
    {'name': 'Anchorage',      'lat': 61.2181, 'lon': -149.9003, 'pop': 400_000, 'st': 'AK'},
    # --- Canada (for the composite's continental sectors; self-filter to view) ---
    {'name': 'Toronto',        'lat': 43.6532, 'lon': -79.3832, 'pop': 6_200_000},
    {'name': 'Montreal',       'lat': 45.5019, 'lon': -73.5674, 'pop': 4_300_000},
    {'name': 'Vancouver',      'lat': 49.2827, 'lon': -123.1207,'pop': 2_600_000},
    {'name': 'Calgary',        'lat': 51.0447, 'lon': -114.0719,'pop': 1_500_000},
    {'name': 'Edmonton',       'lat': 53.5461, 'lon': -113.4938,'pop': 1_450_000},
    {'name': 'Ottawa',         'lat': 45.4215, 'lon': -75.6972, 'pop': 1_400_000},
    {'name': 'Winnipeg',       'lat': 49.8951, 'lon': -97.1384, 'pop': 830_000},
    {'name': 'Quebec City',    'lat': 46.8139, 'lon': -71.2080, 'pop': 800_000},
    {'name': 'Hamilton',       'lat': 43.2557, 'lon': -79.8711, 'pop': 780_000},
    {'name': 'Halifax',        'lat': 44.6488, 'lon': -63.5752, 'pop': 450_000},
    {'name': 'Victoria',       'lat': 48.4284, 'lon': -123.3656,'pop': 400_000},
    {'name': 'Saskatoon',      'lat': 52.1332, 'lon': -106.6700,'pop': 320_000},
    {'name': 'Regina',         'lat': 50.4452, 'lon': -104.6189,'pop': 260_000},
    {'name': "St. John's",     'lat': 47.5615, 'lon': -52.7126, 'pop': 220_000},
    {'name': 'Whitehorse',     'lat': 60.7212, 'lon': -135.0568,'pop': 30_000},
    {'name': 'Yellowknife',    'lat': 62.4540, 'lon': -114.3718,'pop': 20_000},
    # --- Mexico ---
    {'name': 'Mexico City',    'lat': 19.4326, 'lon': -99.1332, 'pop': 21_800_000},
    {'name': 'Guadalajara',    'lat': 20.6597, 'lon': -103.3496,'pop': 5_300_000},
    {'name': 'Monterrey',      'lat': 25.6866, 'lon': -100.3161,'pop': 5_300_000},
    {'name': 'Puebla',         'lat': 19.0414, 'lon': -98.2063, 'pop': 3_200_000},
    {'name': 'Tijuana',        'lat': 32.5149, 'lon': -117.0382,'pop': 2_200_000},
    {'name': 'León',           'lat': 21.1250, 'lon': -101.6860,'pop': 1_800_000},
    {'name': 'Querétaro',      'lat': 20.5888, 'lon': -100.3899,'pop': 1_600_000},
    {'name': 'Torreón',        'lat': 25.5428, 'lon': -103.4068,'pop': 1_500_000},
    {'name': 'Ciudad Juárez',  'lat': 31.6904, 'lon': -106.4245,'pop': 1_500_000},
    {'name': 'Mérida',         'lat': 20.9674, 'lon': -89.5926, 'pop': 1_200_000},
    {'name': 'Culiacán',       'lat': 24.8091, 'lon': -107.3940,'pop': 1_000_000},
    {'name': 'Cancún',         'lat': 21.1619, 'lon': -86.8515, 'pop': 950_000},
    {'name': 'Tampico',        'lat': 22.2553, 'lon': -97.8686, 'pop': 950_000},
    {'name': 'Chihuahua',      'lat': 28.6320, 'lon': -106.0691,'pop': 940_000},
    {'name': 'Hermosillo',     'lat': 29.0729, 'lon': -110.9559,'pop': 940_000},
    {'name': 'Veracruz',       'lat': 19.1738, 'lon': -96.1342, 'pop': 930_000},
    {'name': 'Acapulco',       'lat': 16.8531, 'lon': -99.8237, 'pop': 890_000},
    {'name': 'Reynosa',        'lat': 26.0806, 'lon': -98.2880, 'pop': 900_000},
    {'name': 'Matamoros',      'lat': 25.8690, 'lon': -97.5027, 'pop': 540_000},
    # --- Central America & Caribbean ---
    {'name': 'Santo Domingo',  'lat': 18.4861, 'lon': -69.9312, 'pop': 3_500_000},
    {'name': 'Guatemala City', 'lat': 14.6349, 'lon': -90.5069, 'pop': 3_000_000},
    {'name': 'Port-au-Prince', 'lat': 18.5944, 'lon': -72.3074, 'pop': 2_800_000},
    {'name': 'San Juan',       'lat': 18.4655, 'lon': -66.1057, 'pop': 2_300_000},
    {'name': 'San José',       'lat': 9.9281,  'lon': -84.0907, 'pop': 2_200_000},
    {'name': 'Havana',         'lat': 23.1136, 'lon': -82.3666, 'pop': 2_100_000},
    {'name': 'Panama City',    'lat': 8.9824,  'lon': -79.5199, 'pop': 1_900_000},
    {'name': 'San Salvador',   'lat': 13.6929, 'lon': -89.2182, 'pop': 1_800_000},
    {'name': 'Tegucigalpa',    'lat': 14.0723, 'lon': -87.1921, 'pop': 1_400_000},
    {'name': 'Kingston',       'lat': 17.9714, 'lon': -76.7936, 'pop': 1_200_000},
    {'name': 'Managua',        'lat': 12.1149, 'lon': -86.2362, 'pop': 1_100_000},
    {'name': 'Nassau',         'lat': 25.0443, 'lon': -77.3504, 'pop': 280_000},
    {'name': 'Belize City',    'lat': 17.5046, 'lon': -88.1962, 'pop': 60_000},
    # --- Atlantic basin / W. Europe / W. Africa (for the Atlantic composite) ---
    {'name': 'Paris',         'lat': 48.8566, 'lon': 2.3522,   'pop': 11_100_000},
    {'name': 'London',        'lat': 51.5074, 'lon': -0.1278,  'pop': 9_500_000},
    {'name': 'Madrid',        'lat': 40.4168, 'lon': -3.7038,  'pop': 6_700_000},
    {'name': 'Casablanca',    'lat': 33.5731, 'lon': -7.5898,  'pop': 3_700_000},
    {'name': 'Dakar',         'lat': 14.7167, 'lon': -17.4677, 'pop': 3_100_000},
    {'name': 'Lisbon',        'lat': 38.7223, 'lon': -9.1393,  'pop': 2_900_000},
    {'name': 'Rabat',         'lat': 34.0209, 'lon': -6.8417,  'pop': 2_000_000},
    {'name': 'Dublin',        'lat': 53.3498, 'lon': -6.2603,  'pop': 1_900_000},
    {'name': 'Conakry',       'lat': 9.6412,  'lon': -13.5784, 'pop': 1_700_000},
    {'name': 'Seville',       'lat': 37.3891, 'lon': -5.9845,  'pop': 1_500_000},
    {'name': 'Porto',         'lat': 41.1579, 'lon': -8.6291,  'pop': 1_300_000},
    {'name': 'Marrakech',     'lat': 31.6295, 'lon': -7.9811,  'pop': 1_300_000},
    {'name': 'Nouakchott',    'lat': 18.0790, 'lon': -15.9785, 'pop': 1_300_000},
    {'name': 'Freetown',      'lat': 8.4657,  'lon': -13.2317, 'pop': 1_200_000},
    {'name': 'Bordeaux',      'lat': 44.8378, 'lon': -0.5792,  'pop': 1_200_000},
    {'name': 'Las Palmas',    'lat': 28.1235, 'lon': -15.4363, 'pop': 830_000},
    {'name': 'Bermuda',       'lat': 32.2949, 'lon': -64.7814, 'pop': 65_000},
    {'name': 'Ponta Delgada', 'lat': 37.7412, 'lon': -25.6756, 'pop': 68_000},
    # --- Europe (east of the Atlantic set; worldwide radar + full-disk views) ---
    {'name': 'Istanbul',      'lat': 41.0082, 'lon': 28.9784,  'pop': 15_800_000},
    {'name': 'Moscow',        'lat': 55.7558, 'lon': 37.6173,  'pop': 12_700_000},
    {'name': 'St Petersburg', 'lat': 59.9311, 'lon': 30.3609,  'pop': 5_600_000},
    {'name': 'Barcelona',     'lat': 41.3874, 'lon': 2.1686,   'pop': 5_600_000},
    {'name': 'Berlin',        'lat': 52.5200, 'lon': 13.4050,  'pop': 4_700_000},
    {'name': 'Rome',          'lat': 41.9028, 'lon': 12.4964,  'pop': 4_300_000},
    {'name': 'Milan',         'lat': 45.4642, 'lon': 9.1900,   'pop': 4_300_000},
    {'name': 'Athens',        'lat': 37.9838, 'lon': 23.7275,  'pop': 3_600_000},
    {'name': 'Kyiv',          'lat': 50.4501, 'lon': 30.5234,  'pop': 3_000_000},
    {'name': 'Warsaw',        'lat': 52.2297, 'lon': 21.0122,  'pop': 3_100_000},
    {'name': 'Naples',        'lat': 40.8518, 'lon': 14.2681,  'pop': 3_000_000},
    {'name': 'Manchester',    'lat': 53.4808, 'lon': -2.2426,  'pop': 2_900_000},
    {'name': 'Vienna',        'lat': 48.2082, 'lon': 16.3738,  'pop': 2_900_000},
    {'name': 'Munich',        'lat': 48.1351, 'lon': 11.5820,  'pop': 2_900_000},
    {'name': 'Amsterdam',     'lat': 52.3676, 'lon': 4.9041,   'pop': 2_900_000},
    {'name': 'Frankfurt',     'lat': 50.1109, 'lon': 8.6821,   'pop': 2_700_000},
    {'name': 'Hamburg',       'lat': 53.5511, 'lon': 9.9937,   'pop': 2_700_000},
    {'name': 'Prague',        'lat': 50.0755, 'lon': 14.4378,  'pop': 2_700_000},
    {'name': 'Brussels',      'lat': 50.8503, 'lon': 4.3517,   'pop': 2_500_000},
    {'name': 'Budapest',      'lat': 47.4979, 'lon': 19.0402,  'pop': 2_500_000},
    {'name': 'Stockholm',     'lat': 59.3293, 'lon': 18.0686,  'pop': 2_400_000},
    {'name': 'Lyon',          'lat': 45.7640, 'lon': 4.8357,   'pop': 2_300_000},
    {'name': 'Bucharest',     'lat': 44.4268, 'lon': 26.1025,  'pop': 2_300_000},
    {'name': 'Copenhagen',    'lat': 55.6761, 'lon': 12.5683,  'pop': 2_100_000},
    {'name': 'Marseille',     'lat': 43.2965, 'lon': 5.3698,   'pop': 1_800_000},
    {'name': 'Belgrade',      'lat': 44.7866, 'lon': 20.4489,  'pop': 1_700_000},
    {'name': 'Oslo',          'lat': 59.9139, 'lon': 10.7522,  'pop': 1_600_000},
    {'name': 'Helsinki',      'lat': 60.1699, 'lon': 24.9384,  'pop': 1_500_000},
    {'name': 'Zurich',        'lat': 47.3769, 'lon': 8.5417,   'pop': 1_400_000},
    {'name': 'Sofia',         'lat': 42.6977, 'lon': 23.3219,  'pop': 1_300_000},
    {'name': 'Zagreb',        'lat': 45.8150, 'lon': 15.9819,  'pop': 1_100_000},
    {'name': 'Riga',          'lat': 56.9496, 'lon': 24.1052,  'pop': 990_000},
    {'name': 'Edinburgh',     'lat': 55.9533, 'lon': -3.1883,  'pop': 900_000},
    {'name': 'Vilnius',       'lat': 54.6872, 'lon': 25.2797,  'pop': 700_000},
    {'name': 'Reykjavik',     'lat': 64.1466, 'lon': -21.9426, 'pop': 230_000},
    # --- East & South Asia ---
    {'name': 'Tokyo',         'lat': 35.6762, 'lon': 139.6503, 'pop': 37_000_000},
    {'name': 'Jakarta',       'lat': -6.2088, 'lon': 106.8456, 'pop': 33_000_000},
    {'name': 'Delhi',         'lat': 28.7041, 'lon': 77.1025,  'pop': 32_000_000},
    {'name': 'Shanghai',      'lat': 31.2304, 'lon': 121.4737, 'pop': 28_000_000},
    {'name': 'Seoul',         'lat': 37.5665, 'lon': 126.9780, 'pop': 25_000_000},
    {'name': 'Dhaka',         'lat': 23.8103, 'lon': 90.4125,  'pop': 22_000_000},
    {'name': 'Mumbai',        'lat': 19.0760, 'lon': 72.8777,  'pop': 21_000_000},
    {'name': 'Beijing',       'lat': 39.9042, 'lon': 116.4074, 'pop': 21_000_000},
    {'name': 'Osaka',         'lat': 34.6937, 'lon': 135.5023, 'pop': 19_000_000},
    {'name': 'Bangkok',       'lat': 13.7563, 'lon': 100.5018, 'pop': 17_000_000},
    {'name': 'Karachi',       'lat': 24.8607, 'lon': 67.0011,  'pop': 16_000_000},
    {'name': 'Kolkata',       'lat': 22.5726, 'lon': 88.3639,  'pop': 15_000_000},
    {'name': 'Manila',        'lat': 14.5995, 'lon': 120.9842, 'pop': 14_000_000},
    {'name': 'Guangzhou',     'lat': 23.1291, 'lon': 113.2644, 'pop': 14_000_000},
    {'name': 'Shenzhen',      'lat': 22.5431, 'lon': 114.0579, 'pop': 13_000_000},
    {'name': 'Bangalore',     'lat': 12.9716, 'lon': 77.5946,  'pop': 13_000_000},
    {'name': 'Lahore',        'lat': 31.5204, 'lon': 74.3587,  'pop': 13_000_000},
    {'name': 'Ho Chi Minh',   'lat': 10.8231, 'lon': 106.6297, 'pop': 13_000_000},
    {'name': 'Chennai',       'lat': 13.0827, 'lon': 80.2707,  'pop': 11_000_000},
    {'name': 'Hyderabad',     'lat': 17.3850, 'lon': 78.4867,  'pop': 10_000_000},
    {'name': 'Nagoya',        'lat': 35.1815, 'lon': 136.9066, 'pop': 9_400_000},
    {'name': 'Hanoi',         'lat': 21.0285, 'lon': 105.8542, 'pop': 8_000_000},
    {'name': 'Kuala Lumpur',  'lat': 3.1390,  'lon': 101.6869, 'pop': 8_000_000},
    {'name': 'Hong Kong',     'lat': 22.3193, 'lon': 114.1694, 'pop': 7_500_000},
    {'name': 'Taipei',        'lat': 25.0330, 'lon': 121.5654, 'pop': 7_000_000},
    {'name': 'Singapore',     'lat': 1.3521,  'lon': 103.8198, 'pop': 6_000_000},
    {'name': 'Fukuoka',       'lat': 33.5904, 'lon': 130.4017, 'pop': 5_500_000},
    {'name': 'Yangon',        'lat': 16.8409, 'lon': 96.1735,  'pop': 5_400_000},
    {'name': 'Chittagong',    'lat': 22.3569, 'lon': 91.7832,  'pop': 5_000_000},
    {'name': 'Busan',         'lat': 35.1796, 'lon': 129.0756, 'pop': 3_400_000},
    {'name': 'Cebu',          'lat': 10.3157, 'lon': 123.8854, 'pop': 3_000_000},
    {'name': 'Kaohsiung',     'lat': 22.6273, 'lon': 120.3014, 'pop': 2_700_000},
    {'name': 'Sapporo',       'lat': 43.0618, 'lon': 141.3545, 'pop': 2_600_000},
    {'name': 'Sendai',        'lat': 38.2682, 'lon': 140.8694, 'pop': 2_300_000},
    {'name': 'Colombo',       'lat': 6.9271,  'lon': 79.8612,  'pop': 2_300_000},
    {'name': 'Phnom Penh',    'lat': 11.5564, 'lon': 104.9282, 'pop': 2_300_000},
    {'name': 'Davao',         'lat': 7.1907,  'lon': 125.4553, 'pop': 1_800_000},
    {'name': 'Kathmandu',     'lat': 27.7172, 'lon': 85.3240,  'pop': 1_500_000},
    {'name': 'Hiroshima',     'lat': 34.3853, 'lon': 132.4553, 'pop': 1_400_000},
    {'name': 'Islamabad',     'lat': 33.6844, 'lon': 73.0479,  'pop': 1_200_000},
    # --- Ryukyus: the only labels a radar_world 'okinawa' frame can put on
    #     those islands, so the chain isn't unnamed land over black water.
    #     Pops are the usual priority key -- Naha carries the island's urban
    #     belt so it wins the main-island label, the rest surface only on the
    #     tight Ryukyu/Taiwan crops. ---
    {'name': 'Naha',          'lat': 26.2124, 'lon': 127.6809, 'pop': 800_000},
    {'name': 'Okinawa City',  'lat': 26.3344, 'lon': 127.8056, 'pop': 140_000},
    {'name': 'Nago',          'lat': 26.5917, 'lon': 127.9774, 'pop': 60_000},
    {'name': 'Miyakojima',    'lat': 24.8055, 'lon': 125.2811, 'pop': 55_000},
    {'name': 'Ishigaki',      'lat': 24.3448, 'lon': 124.1572, 'pop': 50_000},
    {'name': 'Amami',         'lat': 28.3775, 'lon': 129.4936, 'pop': 40_000},
    # --- China interior (the coastal megacities are in the block above) ---
    {'name': 'Chongqing',     'lat': 29.5630, 'lon': 106.5516, 'pop': 17_000_000},
    {'name': 'Chengdu',       'lat': 30.5728, 'lon': 104.0668, 'pop': 16_000_000},
    {'name': 'Tianjin',       'lat': 39.3434, 'lon': 117.3616, 'pop': 13_000_000},
    {'name': "Xi'an",         'lat': 34.3416, 'lon': 108.9398, 'pop': 12_000_000},
    {'name': 'Wuhan',         'lat': 30.5928, 'lon': 114.3055, 'pop': 11_000_000},
    {'name': 'Zhengzhou',     'lat': 34.7466, 'lon': 113.6254, 'pop': 10_000_000},
    {'name': 'Hangzhou',      'lat': 30.2741, 'lon': 120.1551, 'pop': 10_000_000},
    {'name': 'Nanjing',       'lat': 32.0603, 'lon': 118.7969, 'pop': 9_000_000},
    {'name': 'Changsha',      'lat': 28.2282, 'lon': 112.9388, 'pop': 8_000_000},
    {'name': 'Hefei',         'lat': 31.8206, 'lon': 117.2272, 'pop': 8_000_000},
    {'name': 'Jinan',         'lat': 36.6512, 'lon': 117.1201, 'pop': 7_000_000},
    {'name': 'Shenyang',      'lat': 41.8057, 'lon': 123.4315, 'pop': 7_000_000},
    {'name': 'Ningbo',        'lat': 29.8683, 'lon': 121.5440, 'pop': 6_500_000},
    {'name': 'Qingdao',       'lat': 36.0671, 'lon': 120.3826, 'pop': 6_000_000},
    {'name': 'Harbin',        'lat': 45.8038, 'lon': 126.5349, 'pop': 6_000_000},
    {'name': 'Kunming',       'lat': 25.0389, 'lon': 102.7183, 'pop': 5_700_000},
    {'name': 'Xiamen',        'lat': 24.4798, 'lon': 118.0894, 'pop': 4_600_000},
    {'name': 'Changchun',     'lat': 43.8171, 'lon': 125.3235, 'pop': 4_500_000},
    {'name': 'Dalian',        'lat': 38.9140, 'lon': 121.6147, 'pop': 4_500_000},
    {'name': 'Nanning',       'lat': 22.8170, 'lon': 108.3665, 'pop': 4_500_000},
    {'name': 'Shijiazhuang',  'lat': 38.0428, 'lon': 114.5149, 'pop': 4_400_000},
    {'name': 'Fuzhou',        'lat': 26.0745, 'lon': 119.2965, 'pop': 4_300_000},
    {'name': 'Guiyang',       'lat': 26.6470, 'lon': 106.6302, 'pop': 4_300_000},
    {'name': 'Taiyuan',       'lat': 37.8706, 'lon': 112.5489, 'pop': 4_000_000},
    {'name': 'Ürümqi',        'lat': 43.8256, 'lon': 87.6168,  'pop': 4_000_000},
    {'name': 'Lanzhou',       'lat': 36.0611, 'lon': 103.8343, 'pop': 3_600_000},
    {'name': 'Hohhot',        'lat': 40.8414, 'lon': 111.7519, 'pop': 3_000_000},
    {'name': 'Lhasa',         'lat': 29.6520, 'lon': 91.1721,  'pop': 500_000},
    # --- Middle East & Central Asia ---
    {'name': 'Cairo',         'lat': 30.0444, 'lon': 31.2357,  'pop': 21_000_000},
    {'name': 'Tehran',        'lat': 35.6892, 'lon': 51.3890,  'pop': 9_500_000},
    {'name': 'Baghdad',       'lat': 33.3152, 'lon': 44.3661,  'pop': 7_500_000},
    {'name': 'Riyadh',        'lat': 24.7136, 'lon': 46.6753,  'pop': 7_500_000},
    {'name': 'Ankara',        'lat': 39.9334, 'lon': 32.8597,  'pop': 5_800_000},
    {'name': 'Jeddah',        'lat': 21.4858, 'lon': 39.1925,  'pop': 4_900_000},
    {'name': 'Tel Aviv',      'lat': 32.0853, 'lon': 34.7818,  'pop': 4_400_000},
    {'name': 'Dubai',         'lat': 25.2048, 'lon': 55.2708,  'pop': 3_600_000},
    {'name': 'Kuwait City',   'lat': 29.3759, 'lon': 47.9774,  'pop': 3_200_000},
    {'name': 'Izmir',         'lat': 38.4237, 'lon': 27.1428,  'pop': 3_100_000},
    {'name': 'Damascus',      'lat': 33.5138, 'lon': 36.2765,  'pop': 2_500_000},
    {'name': 'Doha',          'lat': 25.2854, 'lon': 51.5310,  'pop': 2_400_000},
    {'name': 'Baku',          'lat': 40.4093, 'lon': 49.8671,  'pop': 2_400_000},
    {'name': 'Beirut',        'lat': 33.8938, 'lon': 35.5018,  'pop': 2_400_000},
    {'name': 'Amman',         'lat': 31.9454, 'lon': 35.9284,  'pop': 2_200_000},
    {'name': 'Tashkent',      'lat': 41.2995, 'lon': 69.2401,  'pop': 2_600_000},
    {'name': 'Almaty',        'lat': 43.2220, 'lon': 76.8512,  'pop': 2_100_000},
    # --- Oceania ---
    {'name': 'Sydney',        'lat': -33.8688, 'lon': 151.2093, 'pop': 5_400_000},
    {'name': 'Melbourne',     'lat': -37.8136, 'lon': 144.9631, 'pop': 5_200_000},
    {'name': 'Brisbane',      'lat': -27.4698, 'lon': 153.0251, 'pop': 2_700_000},
    {'name': 'Perth',         'lat': -31.9505, 'lon': 115.8605, 'pop': 2_200_000},
    {'name': 'Auckland',      'lat': -36.8509, 'lon': 174.7645, 'pop': 1_700_000},
    {'name': 'Adelaide',      'lat': -34.9285, 'lon': 138.6007, 'pop': 1_400_000},
    {'name': 'Gold Coast',    'lat': -28.0167, 'lon': 153.4000, 'pop': 720_000},
    {'name': 'Canberra',      'lat': -35.2809, 'lon': 149.1300, 'pop': 470_000},
    {'name': 'Wellington',    'lat': -41.2866, 'lon': 174.7756, 'pop': 420_000},
    {'name': 'Christchurch',  'lat': -43.5321, 'lon': 172.6362, 'pop': 390_000},
    {'name': 'Port Moresby',  'lat': -9.4438,  'lon': 147.1803, 'pop': 400_000},
    {'name': 'Hobart',        'lat': -42.8821, 'lon': 147.3272, 'pop': 250_000},
    {'name': 'Townsville',    'lat': -19.2590, 'lon': 146.8169, 'pop': 180_000},
    {'name': 'Suva',          'lat': -18.1416, 'lon': 178.4419, 'pop': 180_000},
    {'name': 'Cairns',        'lat': -16.9186, 'lon': 145.7781, 'pop': 155_000},
    {'name': 'Darwin',        'lat': -12.4634, 'lon': 130.8456, 'pop': 150_000},
    # --- Africa (beyond the NW set) ---
    {'name': 'Lagos',         'lat': 6.5244,  'lon': 3.3792,   'pop': 16_000_000},
    {'name': 'Kinshasa',      'lat': -4.4419, 'lon': 15.2663,  'pop': 16_000_000},
    {'name': 'Luanda',        'lat': -8.8390, 'lon': 13.2894,  'pop': 8_900_000},
    {'name': 'Dar es Salaam', 'lat': -6.7924, 'lon': 39.2083,  'pop': 7_000_000},
    {'name': 'Khartoum',      'lat': 15.5007, 'lon': 32.5599,  'pop': 6_000_000},
    {'name': 'Johannesburg',  'lat': -26.2041, 'lon': 28.0473, 'pop': 6_000_000},
    {'name': 'Abidjan',       'lat': 5.3600,  'lon': -4.0083,  'pop': 5_500_000},
    {'name': 'Addis Ababa',   'lat': 9.0250,  'lon': 38.7469,  'pop': 5_200_000},
    {'name': 'Nairobi',       'lat': -1.2921, 'lon': 36.8219,  'pop': 5_000_000},
    {'name': 'Cape Town',     'lat': -33.9249, 'lon': 18.4241, 'pop': 4_700_000},
    {'name': 'Accra',         'lat': 5.6037,  'lon': -0.1870,  'pop': 4_200_000},
    {'name': 'Durban',        'lat': -29.8587, 'lon': 31.0218, 'pop': 3_500_000},
    {'name': 'Algiers',       'lat': 36.7538, 'lon': 3.0588,   'pop': 2_800_000},
    {'name': 'Tunis',         'lat': 36.8065, 'lon': 10.1815,  'pop': 2_400_000},
    # --- South America ---
    {'name': 'São Paulo',     'lat': -23.5505, 'lon': -46.6333, 'pop': 22_000_000},
    {'name': 'Buenos Aires',  'lat': -34.6037, 'lon': -58.3816, 'pop': 15_000_000},
    {'name': 'Rio de Janeiro','lat': -22.9068, 'lon': -43.1729, 'pop': 13_000_000},
    {'name': 'Bogotá',        'lat': 4.7110,  'lon': -74.0721, 'pop': 11_000_000},
    {'name': 'Lima',          'lat': -12.0464, 'lon': -77.0428, 'pop': 11_000_000},
    {'name': 'Santiago',      'lat': -33.4489, 'lon': -70.6693, 'pop': 6_900_000},
    {'name': 'Brasília',      'lat': -15.8267, 'lon': -47.9218, 'pop': 4_800_000},
    {'name': 'Recife',        'lat': -8.0476,  'lon': -34.8770, 'pop': 4_200_000},
    {'name': 'Fortaleza',     'lat': -3.7319,  'lon': -38.5267, 'pop': 4_100_000},
    {'name': 'Porto Alegre',  'lat': -30.0346, 'lon': -51.2177, 'pop': 4_100_000},
    {'name': 'Salvador',      'lat': -12.9714, 'lon': -38.5014, 'pop': 3_900_000},
    {'name': 'Curitiba',      'lat': -25.4284, 'lon': -49.2733, 'pop': 3_700_000},
    {'name': 'Guayaquil',     'lat': -2.1710,  'lon': -79.9224, 'pop': 3_000_000},
    {'name': 'Caracas',       'lat': 10.4806, 'lon': -66.9036, 'pop': 2_900_000},
    {'name': 'Manaus',        'lat': -3.1190,  'lon': -60.0217, 'pop': 2_300_000},
    {'name': 'Asunción',      'lat': -25.2637, 'lon': -57.5759, 'pop': 2_300_000},
    {'name': 'Quito',         'lat': -0.1807,  'lon': -78.4678, 'pop': 2_000_000},
    {'name': 'La Paz',        'lat': -16.4897, 'lon': -68.1193, 'pop': 1_900_000},
    {'name': 'Montevideo',    'lat': -34.9011, 'lon': -56.1645, 'pop': 1_800_000},
    {'name': 'Córdoba',       'lat': -31.4201, 'lon': -64.1888, 'pop': 1_600_000},
    {'name': 'Mendoza',       'lat': -32.8895, 'lon': -68.8458, 'pop': 1_200_000},
]

CITY_LABEL_GID = 'fb-city-label'


def draw_city_labels(ax, valid_cities, bounds, text_outline, fontsize=10, z_lift=0.0,
                     color=CITY_LABEL_COLOR, weight='normal', stroke_lw=1.4,
                     stroke_color='black'):
    """City name labels that stay INSIDE the map. The old fixed offset
    (lon+0.5, lat-0.5, ha=left/va=top) let names near an edge spill onto the
    figure margin -- e.g. Havana, 0.1 deg above the CONUS composite's south
    edge, printed on top of the 80W longitude stamp below the axes. Cities in
    the flip zone near the right/bottom edge get the label drawn on their
    inside flank instead, and clip_on backstops anything else."""
    lon_min, lon_max, lat_min, lat_max = bounds
    span_x = max(lon_max - lon_min, 1e-6)
    span_y = max(lat_max - lat_min, 1e-6)
    # Offset the label off its dot by a small FRACTION of the view rather than a
    # fixed 0.5 deg, so the name hugs the dot when zoomed in (0.5 deg would be a
    # huge gap on a state-level crop) and doesn't crowd it when zoomed out. The
    # 0.009/0.011 fractions reproduce the old ~0.5 deg gap at CONUS scale.
    off_x = span_x * 0.009
    off_y = span_y * 0.011
    for c in valid_cities:
        dx, ha = off_x, 'left'
        if lon_max - c['lon'] < 0.12 * span_x:
            dx, ha = -off_x, 'right'
        dy, va = -off_y, 'top'
        if c['lat'] - lat_min < 0.06 * span_y:
            dy, va = off_y, 'bottom'
        # zorder 12 keeps the name (which carries a halo -- black here on the
        # imagery, white when a chart hands weather_maps.CITY_STYLE) ON TOP of the
        # Interstate shields (11.5) so it stays readable in any residual overlap;
        # the shields already try to dodge the labels via draw_us_overlays.
        # `z_lift` raises the whole reference layer as one block (see
        # draw_us_overlays) for callers that paint hazard polygons above 12.
        # `text_outline` (2.5 px, the suite default) is deliberately NOT used
        # here: at normal weight a halo that heavy floods the counters of the
        # glyphs and the name reads as its outline. The city style owns its own
        # thinner stroke -- see weather_maps.place_city_label, which applies the
        # identical treatment to the regional gazetteers.
        t = ax.text(c['lon'] + dx, c['lat'] + dy, c['name'],
                    transform=ccrs.PlateCarree(), color=color, fontsize=fontsize,
                    weight=weight, ha=ha, va=va, zorder=12 + z_lift, clip_on=True,
                    path_effects=[pe.withStroke(linewidth=stroke_lw,
                                                foreground=stroke_color),
                                  pe.Normal()])
        # Tagged, with its dot, so a layer drawn LATER that outranks a place
        # name (boxology_origin's air-mass codes) can swing the name to the
        # dot's other flank instead of printing over it.
        t.set_gid(CITY_LABEL_GID)
        t._fb_city_dot = (float(c['lon']), float(c['lat']))


# --- Population-aware city selection ----------------------------------------
# Label-footprint knobs, all as a FRACTION of the view, so the on-screen spacing
# they reserve is constant at every zoom. A label's width is estimated from its
# character count (long names like "Colorado Springs" reserve more room than
# "DC"), which is what keeps neighboring names from running together. Lower these
# to pack more labels in; raise them to spread labels out.
CITY_CHAR_W_FRAC = 0.0064     # width of one label character / view width
CITY_LABEL_PAD_FRAC = 0.010   # dot->label gap + margin / view width
CITY_LABEL_SEP_Y_FRAC = 0.032  # label line height (vertical reserve) / view height


def _city_label_width(name, span_x):
    """Approximate on-map width (in degrees of lon) of a city's drawn label,
    from its character count. Used both to declutter labels against each other
    and to keep Interstate shields off them."""
    return len(name) * span_x * CITY_CHAR_W_FRAC + span_x * CITY_LABEL_PAD_FRAC


def _city_pop_floor(span_x):
    """Minimum metro population a city needs to even be considered, as a function
    of the view width `span_x` (degrees of longitude). A wide, zoomed-out view
    only wants the big names; a tight sector wants everything. This is the coarse
    first cut -- select_visible_cities() then declutters whatever clears it -- and
    its main job is to keep a small town from popping up alone in an empty stretch
    of a continental map."""
    if span_x >= 100:  return 2_000_000   # hemispheric / full-disk crop
    if span_x >= 50:   return 700_000     # CONUS / continental
    if span_x >= 25:   return 250_000     # multi-state / large regional
    if span_x >= 12:   return 80_000      # one- or two-state
    if span_x >= 6:    return 30_000      # metro-scale sector
    return 0                              # tight zoom: show every city in view


def select_visible_cities(city_list, bounds, max_labels=None):
    """Pick which cities to label for a view, biggest-first with collision
    control -- the population-based thinning the maps use so a zoomed-out frame
    isn't a wall of overlapping names.

    From the cities inside `bounds` (lon_min, lon_max, lat_min, lat_max) that
    clear the zoom's population floor, keep them in descending population order,
    dropping any whose label box would overlap one already kept. The box is sized
    as a fixed fraction of the view (CITY_LABEL_SEP_*_FRAC), so the reserved
    on-screen space per label is the same at every zoom: a wide view holds more
    cities competing for that fixed space, so only the largest survive, while a
    tight view gives each city room and lets the smaller ones through. Returns the
    kept cities, biggest first. `max_labels` optionally hard-caps the count."""
    lon_min, lon_max, lat_min, lat_max = bounds
    span_x = max(lon_max - lon_min, 1e-6)
    span_y = max(lat_max - lat_min, 1e-6)
    floor = _city_pop_floor(span_x)
    in_view = [c for c in city_list
               if lon_min <= c['lon'] <= lon_max and lat_min <= c['lat'] <= lat_max
               and c.get('pop', 0) >= floor]
    # Biggest first, so a collision keeps the more important city and drops its
    # smaller neighbor -- not the other way round.
    in_view.sort(key=lambda c: c.get('pop', 0), reverse=True)
    sep_y = span_y * CITY_LABEL_SEP_Y_FRAC
    kept = []
    for c in in_view:
        w = _city_label_width(c['name'], span_x)
        # Two labels overlap only if their boxes intersect on BOTH axes. The
        # horizontal reserve is the wider of the two labels (each reads rightward
        # off its dot); clearing either axis means no collision.
        if all(abs(c['lon'] - k['lon']) >= max(w, _city_label_width(k['name'], span_x))
               or abs(c['lat'] - k['lat']) >= sep_y
               for k in kept):
            kept.append(c)
            if max_labels and len(kept) >= max_labels:
                break
    return kept


# --- Interstate shield markers (ported from ga_wx_old.py) -------------------
# Same mechanism as the GA state map: a hand-placed dict of route -> shield
# anchor points, a procedurally drawn red/blue shield icon rendered ONCE to a
# PNG array, then stamped at each anchor with the route number on top. The GA
# dict only covered the Southeast; this one spans CONUS. Suffix letters on keys
# ('85SC') just de-dupe routes that need per-state anchors -- only the digits
# are drawn. Anchors sit on the TIGER primary-roads lines the maps already draw.
# 2-digit (major) routes lead the dict: draw_interstate_shields() thins by
# on-screen spacing in dict order, so bypass loops drop out first when crowded.
INTERSTATE_LOCS = {
    # --- Transcontinental / N-S trunks ---
    "5":  [(-122.65, 47.15), (-122.95, 44.80), (-122.35, 40.75), (-121.35, 38.00),
           (-119.05, 35.25), (-117.10, 33.35)],
    "10": [(-116.50, 33.80), (-112.80, 33.40), (-107.75, 32.25), (-104.85, 31.05),
           (-97.95, 29.57), (-93.70, 30.15), (-89.00, 30.40), (-85.20, 30.70),
           (-82.50, 30.28)],
    "15": [(-117.08, 33.90), (-115.50, 35.45), (-113.55, 37.10), (-111.85, 39.60),
           (-112.05, 43.40), (-112.10, 46.30)],
    "20": [(-102.40, 32.30), (-99.75, 32.42), (-96.50, 32.75), (-92.60, 32.50),
           (-88.80, 32.40), (-85.25, 33.65), (-82.55, 33.52), (-79.90, 34.20)],
    "25": [(-104.65, 41.10), (-104.87, 39.20), (-104.45, 36.80), (-106.63, 35.05),
           (-106.75, 32.40)],
    "35": [(-98.80, 28.40), (-97.60, 30.60), (-97.15, 33.50), (-97.50, 35.30),
           (-97.32, 37.60), (-93.75, 41.40), (-93.28, 44.65)],
    "40": [(-116.10, 34.85), (-111.65, 35.20), (-105.90, 35.05), (-101.85, 35.20),
           (-97.60, 35.45), (-94.30, 35.35), (-89.90, 35.15), (-86.60, 36.15),
           (-81.30, 35.73), (-78.40, 35.30)],
    "45": [(-96.10, 31.30)],
    "55": [(-90.45, 31.25), (-90.10, 34.80), (-89.60, 37.30), (-89.60, 39.40)],
    "64": [(-87.75, 38.05), (-85.20, 38.20), (-79.40, 37.80)],
    "65": [(-86.72, 33.50), (-86.72, 31.50), (-86.75, 36.80), (-86.30, 39.40)],
    "70": [(-110.20, 38.95), (-107.30, 39.55), (-102.50, 39.30), (-99.30, 38.88),
           (-93.90, 38.95), (-89.10, 38.97), (-84.25, 39.90), (-80.00, 40.10)],
    "75": [(-84.92, 34.62), (-83.75, 31.85), (-82.30, 28.50), (-84.60, 37.10),
           (-84.55, 40.70), (-83.65, 43.05)],
    "77": [(-81.05, 34.40), (-80.90, 36.55), (-81.40, 40.85)],
    "80": [(-121.05, 38.95), (-119.20, 39.60), (-114.95, 41.10), (-109.25, 41.60),
           (-103.00, 41.10), (-99.10, 40.70), (-93.50, 41.60), (-89.10, 41.35),
           (-80.70, 41.10), (-77.90, 41.05)],
    "81": [(-76.15, 43.10), (-76.90, 40.40), (-78.90, 38.40), (-82.20, 36.60)],
    "84": [(-121.20, 45.65), (-117.85, 44.80), (-114.45, 42.60)],
    "85": [(-84.95, 33.25), (-83.45, 34.15), (-82.50, 34.75), (-81.30, 35.25),
           (-78.90, 36.05)],
    "90": [(-121.75, 47.40), (-117.60, 47.60), (-112.40, 45.95), (-108.40, 45.75),
           (-103.50, 44.40), (-99.80, 43.80), (-96.70, 43.55), (-93.00, 43.67),
           (-89.75, 43.60), (-77.60, 43.05), (-72.50, 42.15)],
    "94": [(-102.80, 46.85), (-100.75, 46.82), (-96.05, 46.30), (-94.15, 45.55),
           (-91.50, 44.80), (-87.95, 42.80), (-84.40, 42.25)],
    "95": [(-80.60, 28.30), (-81.55, 31.45), (-80.85, 32.80), (-78.50, 35.35),
           (-77.45, 38.30), (-74.50, 40.25), (-72.95, 41.30), (-70.30, 43.65)],
    # I-26 (SC/NC) -- kept; the other GA-map spurs (I-16/24/59) and the 3-digit
    # bypass loops (285/475/520) were dropped: on a national map they just pile
    # up on top of each other in Georgia.
    "26": [(-82.05, 34.90), (-81.40, 34.20), (-82.45, 35.35)],
}

# --- Route geometry index: shields placed ON the line, not near it ----------
# The table above is hand-typed, so an anchor is only ever as good as the eye
# that typed it -- at sector zoom the shields visibly float off their highway.
# fb_shields indexes the TIGER primary-roads file the maps ALREADY draw (every
# Interstate segment is RTTYP == 'I' with FULLNAME like 'I- 20') and interpolates
# each shield onto the route's own line, sliding it ALONG the highway when a spot
# is blocked. INTERSTATE_LOCS above stays wired in as the fallback for a bundle
# whose shapefile is missing, keeping the old national even/odd median pick.
# The same module backs the state maps, so all of them place shields identically.
import fb_shields
try:
    import fb_signs                    # FHWA M1-1 / M1-4 sign artwork
except Exception as _e:                                        # noqa: BLE001
    fb_signs = None
    logging.warning(f"FHWA sign artwork unavailable ({_e}); "
                    "shields fall back to the drawn icon.")


_SHIELD_IMG = None   # generated once, cached for every subsequent map


def generate_base_shield_image():
    """Red/blue Interstate shield icon rendered in memory (ga_wx_old.py port).
    Returns an RGBA numpy array."""
    import matplotlib.patches as mpatches
    fig = plt.figure(figsize=(1, 1), dpi=150)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.axis('off'); ax.set_xlim(0, 1); ax.set_ylim(0, 1)
    left_x, right_x, mid_x = 0.1, 0.9, 0.5
    split_y, bottom_y, top_y, shoulder_y = 0.65, 0.05, 0.95, 0.85
    blue_verts = [(left_x, split_y), (right_x, split_y), (right_x, 0.55),
                  (mid_x, bottom_y), (left_x, 0.55), (left_x, split_y)]
    ax.add_patch(mpatches.Polygon(blue_verts, closed=True, color='#003399', ec='none'))
    red_verts = [(left_x, split_y), (left_x, shoulder_y), (0.2, top_y), (0.8, top_y),
                 (right_x, shoulder_y), (right_x, split_y), (left_x, split_y)]
    ax.add_patch(mpatches.Polygon(red_verts, closed=True, color='#CE2029', ec='none'))
    full_perimeter = [(left_x, split_y), (left_x, 0.55), (mid_x, bottom_y),
                      (right_x, 0.55), (right_x, split_y), (right_x, shoulder_y),
                      (0.8, top_y), (0.2, top_y), (left_x, shoulder_y), (left_x, split_y)]
    ax.add_patch(mpatches.Polygon(full_perimeter, closed=True, fill=False,
                                  edgecolor='white', linewidth=4))
    ax.add_patch(mpatches.Ellipse((0.5, 0.85), 0.8, 0.3, color='white', alpha=0.2))
    buf = io.BytesIO()
    plt.savefig(buf, format='png', transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    return img


INTERSTATE_SPLIT_LON = -100.0   # even (E-W) routes: one shield each side of here
INTERSTATE_SPLIT_LAT = 40.0     # odd  (N-S) routes: one shield each side of here
# Single size knob for the shields: the marker icon zoom. The route number, its
# vertical nudge onto the shield, and its outline all scale off this, so bumping
# this one value resizes the whole marker consistently.
INTERSTATE_SHIELD_ZOOM = 0.10   # was 0.14


def _deg_per_inch(ax, extent):
    """Degrees of map per drawn inch. PlateCarree holds a 1:1 aspect, so the
    scale is isotropic and set by whichever axis fills its side of the box first
    (the map is letterboxed in the other) -- hence the max()."""
    lon_min, lon_max, lat_min, lat_max = extent
    fig_w, fig_h = ax.figure.get_size_inches()
    pos = ax.get_position()
    return max((lon_max - lon_min) / max(fig_w * pos.width, 1e-6),
               (lat_max - lat_min) / max(fig_h * pos.height, 1e-6))


def draw_interstate_shields(ax, extent, avoid_boxes=None, z_lift=0.0):
    """Stamp highway route markers (icon + number) on `ax`, filtered to `extent`
    (lon_min, lon_max, lat_min, lat_max). No-op at hemispheric scale.

    Two tiers, both from fb_shields: Interstates (FHWA M1-1) at every scale, and
    U.S. routes (M1-4) once the view is tight enough to want them -- roughly a
    state box or an SPC sub-sector. Interstates are placed first and the two
    share one collision set, so a U.S. marker only takes space the Interstate
    net didn't want.

    Every shield sits ON its highway: the anchors are interpolated along the
    route's own TIGER geometry, the same lines the map draws, so there is no
    eyeballed offset between marker and road. Each route gets at most TWO
    shields -- the middle of its two longest visible runs -- and when a spot is
    blocked the shield slides along the route to the next position rather than
    being nudged off it. Trunk routes are placed first; 3-digit auxiliaries only
    appear once the view is tight enough to read them.

    Falls back to the legacy INTERSTATE_LOCS waypoint table (with the old
    off-road nudge ring) when the shapefile index can't be built.

    `avoid_boxes` is an optional list of (cx, cy, half_w, half_h) rectangles (in
    degrees) that a shield must not land inside -- draw_us_overlays passes the
    city label boxes here so a shield never stamps on top of a city name."""
    from matplotlib.offsetbox import OffsetImage, AnnotationBbox
    lon_min, lon_max, lat_min, lat_max = extent
    if (lon_max - lon_min) > 75:      # hemispheric+ scale: shields would be specks
        return
    # Marker geometry, all driven by INTERSTATE_SHIELD_ZOOM so one knob resizes
    # it. The 150 is the legacy hand-drawn icon's pixel size, kept so the knob
    # still means the same on-map size now that the artwork renders larger.
    pts = 150.0 * INTERSTATE_SHIELD_ZOOM              # shield height, points
    _stroke = 8.0 * INTERSTATE_SHIELD_ZOOM            # number outline width
    dpi_deg = _deg_per_inch(ax, extent)

    # Anti-collision: place greedily; a shield that lands within one shield-width
    # of an already-placed one moves to its route's next candidate spot and, if
    # none clears, is dropped. PlateCarree keeps 1°lon == 1°lat on-screen, so a
    # plain degree radius is isotropic. sep scales with the view so it tracks the
    # shields' on-screen size at any zoom.
    sep = (lon_max - lon_min) * 0.028

    global _SHIELD_IMG
    if fb_signs is None and _SHIELD_IMG is None:   # drawn-shield fallback
        _SHIELD_IMG = generate_base_shield_image()

    for kind, label, clon, clat in fb_shields.place_shields(
            extent, sep, avoid_boxes=avoid_boxes, fallback_locs=INTERSTATE_LOCS,
            fallback_per_side_median=True,
            kinds=('interstate',) if fb_signs is None else ('interstate', 'us')):
        if fb_signs is None:
            img = _SHIELD_IMG
            meta = {'num_dy': -0.17, 'num_frac': 0.32,
                    'num_color': 'white', 'num_outline': '#003399'}
        else:
            img, meta = fb_signs.shield_image(kind)
        # U.S. markers ride a touch smaller than the Interstates they hang off,
        # which is the hierarchy a reader expects between the two classes.
        k_pts = pts * (0.92 if kind == 'us' else 1.0)
        h_deg = (k_pts / 72.0) * dpi_deg              # icon height in degrees
        zoom = (k_pts / 150.0 if fb_signs is None
                else fb_signs.zoom_for_points(k_pts))
        ab = AnnotationBbox(OffsetImage(img, zoom=zoom), (clon, clat),
                            frameon=False, pad=0.0, zorder=11.5 + z_lift,
                            xycoords=ccrs.PlateCarree()._as_mpl_transform(ax))
        ax.add_artist(ab)
        # Number sized to the shield and dropped where the sign puts it; 3-digit
        # routes squeeze so the numerals still fit inside the shield.
        ax.text(clon, clat + meta['num_dy'] * h_deg, label,
                color=meta['num_color'], fontweight='bold',
                fontsize=k_pts * meta['num_frac'] * (0.72 if len(label) > 2 else 1.0),
                ha='center', va='center', transform=ccrs.PlateCarree(),
                zorder=11.6 + z_lift,
                path_effects=[pe.withStroke(linewidth=_stroke,
                                            foreground=meta['num_outline'])])


def draw_us_overlays(ax, bounds, text_outline=None, roads=True, z_lift=0.0,
                     shields=True, city_style=None):
    """Draw the shared US reference layer -- primary roads, population-decluttered
    city dots+labels, and Interstate shields -- onto `ax`, all self-filtered to
    `bounds` (lon_min, lon_max, lat_min, lat_max). This is the one place the
    satellite maps and radar_mrms both call so the two carry an IDENTICAL overlay.
    `roads` gates the (heavy) TIGER primary-roads lines and `shields` the
    Interstate markers; cities always draw, and both already thin themselves by
    zoom. Callers turning the road overlay off want BOTH cleared -- a shield
    floating with no road under it reads as a bug. No-ops cleanly wherever the geometries are missing.

    `z_lift` raises the POINT reference (city dots -> shields -> names, normally
    the 11.2/11.5/12 band) by a constant, for callers that paint hazard polygons
    above z12 -- radar_mrms draws WWA fills/hatches at 12.0/12.02, which would
    otherwise bury the place names that say WHERE the warning is. The road lines
    deliberately stay put: they read fine through a translucent hatch, and
    lifting them would just fight the echoes underneath.

    `city_style` is draw_city_labels' color/weight/stroke_lw for the names.
    The weather charts pass weather_maps.CITY_STYLE (FrostByte cyan, 10 pt
    normal, 1.8 px black casing); the imagery keeps this module's quiet off-white, which sits
    better on grayscale IR and radar than an accent color would."""
    if text_outline is None:
        text_outline = TEXT_OUTLINE
    if roads and GLOBAL_ROAD_GEOMS:
        # Zoomed in far enough to want them, the per-state TIGER secondary
        # routes go UNDER the primary net at a lighter weight -- the tier that
        # carries the old US routes, and the geometry the shield placer indexes
        # at this zoom, so a US marker sits on a line that is actually drawn.
        try:
            detail = fb_shields.detail_road_geoms(bounds)
        except Exception as _de:                               # noqa: BLE001
            detail = []
            logging.debug(f"Detail road net skipped ({_de})")
        if detail:
            ax.add_geometries(detail, ccrs.PlateCarree(), edgecolor='black',
                              facecolor='none', linewidth=0.7, zorder=9.8,
                              alpha=0.9)
            ax.add_geometries(detail, ccrs.PlateCarree(), edgecolor='white',
                              facecolor='none', linewidth=0.35, zorder=9.9,
                              alpha=0.9)
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='black',
                          facecolor='none', linewidth=1.0, zorder=10)
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='white',
                          facecolor='none', linewidth=0.5, zorder=11)
    vis = select_visible_cities(cities, bounds)
    avoid_boxes = []
    if vis:
        # z 11.2: ABOVE the road lines (10/11) that used to paint over the dots,
        # under the shields/station plots/names -- the shared reference band
        # documented at weather_maps.Z_CITY_DOT.
        ax.scatter([c['lon'] for c in vis], [c['lat'] for c in vis],
                   color=CITY_DOT_COLOR, s=25, edgecolors='black', linewidths=0.5,
                   transform=ccrs.PlateCarree(), zorder=11.2 + z_lift)
        draw_city_labels(ax, vis, bounds, text_outline, z_lift=z_lift,
                         **(city_style or {}))
        # The rectangle each label occupies (name reads rightward off its dot),
        # handed to the shield placer so shields dodge the city names. The box is
        # padded by ~one shield half-size (m_x/m_y) because the placer tests the
        # shield's CENTER: without the pad a shield centered just past the name's
        # edge would still overlap it by its own width.
        span_x = max(bounds[1] - bounds[0], 1e-6)
        span_y = max(bounds[3] - bounds[2], 1e-6)
        m_x, m_y = span_x * 0.016, span_y * 0.020
        half_h = 0.9 * span_y * CITY_LABEL_SEP_Y_FRAC + m_y
        for c in vis:
            w = _city_label_width(c['name'], span_x)
            avoid_boxes.append((c['lon'] + 0.45 * w, c['lat'], 0.65 * w + m_x, half_h))
    if shields and GLOBAL_ROAD_GEOMS:
        try:
            draw_interstate_shields(ax, bounds, avoid_boxes=avoid_boxes, z_lift=z_lift)
        except Exception as _se:
            logging.warning(f"Interstate shields skipped ({_se})")


# --- Custom Regional Zoom Definitions ---
# Bounds: [lon_min, lon_max, lat_min, lat_max]
CUSTOM_REGIONS = {
    'southeast': [-100, -70, 25, 40],
    # GOES-West CONUS (the "PACUS" scan) is a rectangle in the satellite's fixed
    # grid, so its eastern edge is a limb that curves WEST as latitude drops
    # (valid to ~-105 at 40N, ~-108 at 34N, ~-110 at 30N). The old box reached
    # -105 at 30N -- east of the limb -- so the SE/interior showed as a black
    # no-data wedge. Held to -108 with the south edge at 32N so the whole box
    # stays inside coverage (no wedge) while still reaching Salt Lake / Phoenix.
    'westcoast': [-129, -108, 32, 50],
    'northeast': [-85, -65, 35, 50],
    'gulfcoast': [-100, -80, 20, 35],

    # --- GOES-West (GOES-18) regional crops -------------------------------------
    # Ride the GOES-West CONUS/PACUS scan at full native res (0.5 km VIS) with the
    # MRMS radar blend, index-cropped like the GOES-East crops. Eastern edges are
    # kept WEST of the tilted PACUS limb (see westcoast note) so none show a wedge.
    'west_pacnw':      [-125, -113, 41, 49.5],  # WA / OR / N. Idaho
    'west_california': [-125, -114, 32, 42.5],  # California + coastal waters
    'west_greatbasin': [-121, -111, 36, 43.5],  # Nevada / Utah / Great Basin
    'west_desertsw':   [-121, -108, 31.5, 38],  # SoCal / Arizona / S. Nevada

    # GOES-East CONUS crops (all inside the CMIPC grid: ~14.6-56.8N, 152-53W)
    'midwest':         [-104, -82, 36, 49],
    'southwest':       [-125, -102, 30, 42],
    'northwest':       [-127, -108, 40, 51],
    'florida':         [-88, -78, 23, 32],
    'texas':           [-107, -93, 25, 37],
    # Northern half of Georgia + northern half of Alabama (roughly I-20 north to
    # the TN border): Atlanta / Athens / Augusta / Macon / Columbus and
    # Birmingham / Huntsville / Tuscaloosa, with Chattanooga on the north edge.
    'north_ga_al':     [-89, -81.5, 32.2, 35.6],
    'great_lakes':     [-93, -74, 40, 50],
    'rocky_mountains': [-117, -101, 35, 49],

    # --- SPC mesoanalysis sectors, GOES-East single-bird ------------------------
    # Same boxes as weather_maps.py SPC_SECTORS / radar_mrms.py REGIONS (keys are
    # 'east_' + the --sector key). These are the 8 central/eastern SPC sectors that
    # GOES-East images cleanly on its CONUS (CMIPC) scan -- all lie east of -110.5,
    # well inside East's good view -- and get the full-native-res + MRMS radar
    # treatment via US_REGIONAL_CROPS below. The 3 WESTERN SPC sectors (nw/sw/gb)
    # go to GOES-West instead (see WEST_HEMI_REGIONS).
    #
    # CLI ONLY since 2026-09-20. The Satellite page used to list these beside the
    # COD regions above, which meant two overlapping sets of the same places under
    # names a menu could not tell apart ("Midwest" and "SPC: Midwest", half a state
    # apart). The page kept the COD set; --region still takes these, and they are
    # what to reach for when a crop has to line up pixel-for-pixel with a
    # mesoanalysis chart.
    'east_nplains': [-110.50, -83.50, 38.00, 51.00],
    'east_cplains': [-108.50, -86.00, 31.75, 44.00],
    'east_splains': [-110.00, -85.00, 25.25, 39.50],
    'east_mw':      [-102.50, -79.50, 32.75, 46.00],
    'east_gl':      [ -96.75, -74.00, 38.25, 50.50],
    'east_ne':      [ -89.75, -64.00, 36.50, 51.75],
    'east_ec':      [ -92.75, -71.00, 30.00, 44.00],
    'east_se':      [ -97.25, -76.50, 24.25, 38.50],

    # EUMETSAT 0-Degree Sub-Regions
    'europe': [-15, 45, 35, 65],
    'africa_zoom': [-20, 45, -15, 25],
    'capeverde': [-30, -15, 10, 25],
    'uk_ireland':        [-12, 4, 48, 61],
    'scandinavia':       [2, 32, 54, 71],
    'north_sea':         [-5, 13, 50, 62],
    'iberian_peninsula': [-11, 5, 35, 45],
    'mediterranean':     [-6, 37, 29, 47],
    'north_africa':      [-13, 36, 18, 38],
    'west_africa':       [-20, 6, 3, 21],
    'sahel':             [-18, 26, 8, 22],
    'central_africa':    [5, 33, -12, 8],
    'southern_africa':   [8, 42, -36, -8],

    # EUMETSAT IODC (41.5-Degree) Sub-Regions
    'middle_east': [30, 65, 10, 45],
    'madagascar': [40, 55, -27, -10],
    'arabian_peninsula': [33, 62, 11, 33],
    'persian_gulf':      [44, 60, 22, 33],
    'iran':              [43, 64, 24, 40],
    'horn_of_africa':    [32, 55, -5, 19],
    'east_africa_iodc':  [25, 52, -13, 13]
}

# US regional crops served from the native GOES CONUS product (ABI-L2-CMIPC),
# NOT the full disk. These get the full-resolution treatment: sat() index-crops
# CMIPC to the sector box and reads it at skip=1 (full 2 km IR/WV, 0.5-1 km VIS)
# instead of decimating the whole CONUS grid, and plot_goes blends MRMS radar on
# them. Kept as an explicit tuple (not "all CUSTOM_REGIONS") so it never catches
# the EUMETSAT or Himawari sector keys that also live in CUSTOM_REGIONS.
US_REGIONAL_CROPS = (
    'southeast', 'westcoast', 'northeast', 'gulfcoast',
    'midwest', 'southwest', 'northwest', 'florida',
    'texas', 'great_lakes', 'rocky_mountains', 'north_ga_al',
    # GOES-East SPC mesoanalysis sectors (East CONUS/CMIPC scan, full res + MRMS radar)
    'east_nplains', 'east_cplains', 'east_splains', 'east_mw',
    'east_gl', 'east_ne', 'east_ec', 'east_se',
    # GOES-West PACUS crops (routed to goes/west below; same full-res+radar path)
    'west_pacnw', 'west_california', 'west_greatbasin', 'west_desertsw',
)

# GOES-West PACUS crops -- the subset of US_REGIONAL_CROPS that must pull from the
# GOES-West (GOES-18) CONUS feed instead of GOES-East. Kept as its own tuple so the
# satellite-selection and routing logic below can switch to goes/west for exactly
# these (plus westcoast and the west meso/full-disk regions).
WEST_REGIONAL_CROPS = (
    'westcoast', 'west_pacnw', 'west_california', 'west_greatbasin', 'west_desertsw',
)

# --- GOES-East Hemisphere Views ---
# These pull the GOES-East FULL DISK feed (ABI-L2-CMIPF) and then crop to a
# lat/lon box in the satellite's NATIVE Geostationary projection -- exactly the
# way CONUS is cut (curved native look), NOT a flat PlateCarree reprojection.
#
# Bounds: [lon_min, lon_max, lat_min, lat_max]. They are kept comfortably inside
# the GOES-East visible disk (sub-point ~75.2°W / 0°); pushing a corner past the
# limb (~81° great-circle from the sub-point) would transform to NaN and break
# set_extent, so don't widen these much without checking the limb.
HEMISPHERE_REGIONS = {
    'northern_hemisphere': [-135, -20, 2, 58],   # N. America + Caribbean + N. S.America
    'southern_hemisphere': [-100, -20, -58, 4],  # S. America + S. Atlantic / Pacific
    'south_america':     [-85, -33, -56, 13],    # South America Continent
    'north_atlantic':    [-80, -15, 20, 62],    # North Atlantic Ocean
    'south_atlantic':    [-70, -10, -58, 4],    # South Atlantic Ocean
    'tropical_atlantic': [-85, -15, 2, 32],     # Tropical Atlantic / MDR
    'se_pacific':        [-125, -68, -56, 10],   # SE Pacific Ocean (GOES-East)
    # These two sit below the CONUS grid's ~14.6N southern edge, so they ride the
    # GOES-East FULL DISK feed and get cropped natively, same as the hemispheres.
    'caribbean':       [-90, -58, 8, 28],
    'central_america': [-100, -75, 4, 24],
}

# --- GOES-West Full-Disk crops (Hawaii / E. Pacific / Alaska) ---
# These lie OUTSIDE the GOES-West CONUS/PACUS scan, so they ride the GOES-West
# FULL DISK feed (ABI-L2-CMIPF, noaa-goes18) and get index-cropped to a lat/lon
# box in the satellite's NATIVE geostationary projection -- exactly the way the
# GOES-East hemispheres are cut. Full disk covers the whole visible earth, so a
# box anywhere inside the disk fills completely (no PACUS-scan wedge). Sub-point
# is 137.2°W / 0°; keep boxes inside the ~81° great-circle limb (Alaska's north
# edge is the closest to it, so it stays modest).
WEST_HEMI_REGIONS = {
    'west_hawaii': [-161.5, -153.5, 18, 23.5],   # Hawaiian Islands
    'west_epac':   [-140, -95, 5, 33],           # E. Pacific tropical / subtropical
    'west_spac':   [-175, -85, -60, 5],          # South Pacific Ocean (GOES-West)
    'west_alaska': [-170, -134, 51, 71],         # Alaska + Aleutians (limb-distorted N.)

    # SPC mesoanalysis sectors, GOES-West single-bird: the 3 WESTERN SPC sectors
    # (same boxes as weather_maps.py SPC_SECTORS nw/sw/gb). CLI only since
    # 2026-09-20, for the reason above the east_ block. They extend east PAST
    # the GOES-West PACUS scan's tilted limb (~-105/-108), so rather than a no-data
    # wedge they ride the GOES-West FULL DISK feed and index-crop to the exact SPC
    # box in native geostationary projection -- same mechanism as Hawaii/E.Pac/
    # Alaska above. The western US sits near West's 137.2W nadir, so the crop stays
    # sharp. (No MRMS blend on the full-disk path; the composite_* twins carry it.)
    'west_nw': [-129.00, -100.75, 36.75, 52.00],
    'west_sw': [-126.75, -100.50, 27.75, 43.75],
    'west_gb': [-121.75,  -99.50, 33.75, 47.50],

    # --- Canada, GOES-West single-bird (native-res full-disk crops). GOES-West
    # (137°W nadir) images WESTERN Canada far better than East does -- BC and the
    # western Prairies sit only ~15-25° off West's nadir, vs ~55-65° from East, so
    # these are the sharp option for the west. (Eastern Canada is past West's limb,
    # so Ontario-east/Quebec/Atlantic live under the GOES-East EAST_HEMI set.) All
    # reach past the ~53.5N CONUS-scan top, so they ride the full disk index-cropped
    # to the box at skip=1 -> full native res. Keys 'ca_w_*'. ---
    'ca_w_bc':       [-139.0, -113.5, 48.0, 60.5],   # British Columbia
    'ca_w_prairies': [-120.5,  -94.5, 48.5, 60.5],   # Alberta / Saskatchewan / Manitoba
    'ca_w_yukon':    [-141.0, -102.0, 58.0, 71.0],   # Yukon + western NWT
    'ca_w_swbc':     [-125.5, -120.0, 48.0, 51.0],   # SW BC / Vancouver / Lower Mainland
    'ca_w_alberta':  [-116.0, -110.0, 49.0, 54.5],   # Calgary–Edmonton corridor
}
# So plot_goes' set_extent finds their lon/lat box (they route through FullDisk).
CUSTOM_REGIONS.update(WEST_HEMI_REGIONS)

# --- Canada, GOES-East single-bird (native-res full-disk crops) ------------------
# GOES-East (75.2°W nadir) is the only bird that sees ALL of Canada (BC sits ~65°
# off nadir -- oblique but inside the ~81° limb; Newfoundland ~52° off), so the
# NATIONAL view and every central/eastern region live here. Same mechanism as the
# GOES-West WEST_HEMI crops but on the East bird: ride the full disk (ABI-L2-CMIPF,
# noaa-goes19), index-crop to the box in native geostationary projection, skip=1 ->
# full native res (2 km IR/WV, 0.5-1 km VIS). Keys 'ca_e_*'. Wired exactly like
# WEST_HEMI_REGIONS EXCEPT the satellite stays GOES-East (never switched to west).
EAST_HEMI_REGIONS = {
    'ca_e_national':  [-141.0, -52.0, 41.0, 72.0],   # whole country (coast to coast)
    'ca_e_prairies':  [-115.0,  -88.0, 48.5, 60.0],  # SK / MB + eastern Alberta
    'ca_e_ontario':   [ -96.0,  -73.5, 41.5, 57.0],  # Ontario
    'ca_e_quebec':    [ -80.0,  -56.5, 44.5, 63.0],  # Quebec
    'ca_e_atlantic':  [ -70.0,  -51.5, 43.0, 52.5],  # Maritimes + Newfoundland
    'ca_e_sont':      [ -84.0,  -74.0, 42.0, 47.0],  # Southern Ontario (Windsor–Ottawa–GTA)
    'ca_e_maritimes': [ -69.0,  -59.0, 43.0, 49.0],  # Nova Scotia / New Brunswick / PEI
}
# Merge so plot_goes' set_extent + the CUSTOM_REGIONS routing gate find their box.
CUSTOM_REGIONS.update(EAST_HEMI_REGIONS)

# --- Himawari-9 raw-band (ISatSS) regional sectors: lat/lon crop boxes -----------------
# plot_goes crops the full disk to these extents. Heard & McDonald Is. (73E,53S) is
# OFF Himawari's disk and intentionally excluded.
HIMAWARI_SECTORS = {
    'himawari_wpac': [105, 175, 0, 45],
    'himawari_japan': [125, 150, 28, 48],
    'himawari_philippines': [115, 132, 4, 22],
    'himawari_seasia': [88, 112, 5, 25],
    'himawari_indonesia': [95, 142, -12, 8],
    'himawari_china': [95, 140, 30, 55],
    'himawari_australia': [110, 156, -45, -8],
    'himawari_nz': [163, 180, -48, -33],
    'himawari_au_wa': [112, 129, -36, -13],
    'himawari_au_nt': [128, 138, -26, -10],
    'himawari_au_sa': [128, 141, -39, -25],
    'himawari_au_qld': [137, 155, -30, -9],
    'himawari_au_nsw': [140, 154, -38, -27],
    'himawari_au_vic': [140, 150, -40, -33],
    'himawari_au_tas': [143, 149, -44, -39],
    'himawari_christmas_i': [103, 108, -11.5, -8.5],
    'himawari_cocos': [94, 99, -13.5, -10.5],
    'himawari_ashmore': [121, 125, -13, -11],
    'himawari_norfolk': [166, 170, -30, -27],
    'himawari_coral_sea': [147, 157, -24, -15],
    'himawari_nh': [80, 200, 0, 60],
    'himawari_sh': [80, 200, -60, 0],
}
CUSTOM_REGIONS.update(HIMAWARI_SECTORS)   # so plot_goes can crop to Himawari sectors

# --- High-latitude crops render on PlateCarree ------------------------------
# A geostationary bird sees high latitudes at a steep slant, so a northern crop
# arrives FORESHORTENED and curved -- Alaska comes out a squashed band with its
# north edge smeared toward the limb, which is hard to read and hard to place
# features on. Cartopy's imshow inverse-warps the raster into whatever CRS the
# AXES carry, so the fix is just to build the axes in PlateCarree for those
# regions: the imagery is reprojected on the way in and the coast / county /
# road overlays land where a reader expects them. (This is the same imshow warp
# the WPac 500 mb WV product relies on -- pcolormesh would streak instead.)
#
# Picked by the CENTER latitude of the region's lon/lat box, so a crop that
# merely reaches north (ca_e_national, 41-72) is judged on where its weight
# actually sits. Full disks and the hemisphere crops are excluded by design --
# those are MEANT to look like the disk.
PLATECARREE_MIN_CENTER_LAT = 50.0
_NATIVE_DISK_REGIONS = ('west_fulldisk', 'goes_east_fd', 'himawari')


def _region_lonlat_box(region):
    """The (W, E, S, N) box a region crops to, or None for the native-scan
    sectors (conus / mesoscale) and the full disks, which have no box."""
    if not region:
        return None
    for table in (CUSTOM_REGIONS, HEMISPHERE_REGIONS):
        box = table.get(region)
        if box:
            return box
    return None


def _prefers_platecarree(region, extent=None):
    """True when a crop sits far enough north/south that the native
    geostationary view would foreshorten it (see PLATECARREE_MIN_CENTER_LAT).
    `extent` supplies the box directly for the paths that carry their own
    (SEVIRI custom crops, storm floaters)."""
    if region in HEMISPHERE_REGIONS or region in _NATIVE_DISK_REGIONS:
        return False
    box = extent or _region_lonlat_box(region)
    if not box:
        return False
    return abs(box[2] + box[3]) / 2.0 >= PLATECARREE_MIN_CENTER_LAT

# ---------------------------------------------------------------------------
# HIMAWARI-9 GeoColor (CIRA SLIDER) — matches the tropical WPAC scripts.
# Instead of raw single-band L1b/L2 netCDF + a colormap, this grabs the
# pre-rendered GeoColor RGB (vis day / IR-night "white clouds") full disk as a
# grid of PNG tiles, stitches them, and blits the image in Himawari's native
# geostationary projection (sub-satellite point 140.7E, AHI sweeps in 'y').
# ---------------------------------------------------------------------------
HIMAWARI_LON = 140.7
HIMAWARI_SAT_HEIGHT = 35786023.0
_HIM_HALF_ANGLE = 0.151872                       # full-disk limb half-angle (~ABI)
HIM_X_MAX = HIMAWARI_SAT_HEIGHT * math.tan(_HIM_HALF_ANGLE)
HIM_X_MIN = HIM_Y_MIN = -HIM_X_MAX
HIM_Y_MAX = HIM_X_MAX
SLIDER_BASE = "https://slider.cira.colostate.edu/data"
SLIDER_SAT = "himawari"                          # Himawari-9 full disk

# Default framing for the GeoColor products (lon_min, lon_max, lat_min, lat_max).
# 'himawari' shows the whole visible disk; a floater crops to ±FLOATER_HALF_DEG
# around a storm. East edge kept inside the ~60-220E visible disk.
HIMAWARI_DISK_EXTENT = [95, 190, -12, 52]
FLOATER_HALF_DEG = 7.5


def _square_axes_extent(ax):
    """Shrink the longer of the two projected axis spans so a storm floater renders
    as a true square. The floater box is defined as +/-box_deg in lon/lat, but the
    map is drawn in the satellite's geostationary projection where meridians
    converge with latitude and foreshorten toward the limb -- so an equal-degree
    box comes out as a portrait rectangle (worse the farther the storm sits from
    the sub-satellite point). We square by SHRINKING the long side (not growing the
    short one): the short side already spans real imagery, so a square built from it
    is fully data-covered -- growing instead would push the frame into longitude the
    upstream crop already discarded, leaving empty margins. Symmetric about centre,
    so the storm stays centred. Cartopy holds aspect='equal', so a square in metres
    is a square on screen."""
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    if not (dx > 0 and dy > 0) or abs(dx - dy) < 1e-6 * max(dx, dy):
        return
    side = min(dx, dy)
    xc, yc = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    ax.set_xlim(xc - side / 2, xc + side / 2)
    ax.set_ylim(yc - side / 2, yc + side / 2)


# Storm floaters rendered through plot_goes (GOES ABI + Himawari ISatSS radiance).
# Their CUSTOM_REGIONS box is squared in projected space so the map isn't portrait.
_SQUARE_FLOATER_REGIONS = frozenset({
    'goes_east_floater', 'goes_west_floater',
    'himawari_floater', 'himawari_raw_floater',
})

# SLIDER (CIRA pre-rendered) versions of the Himawari geographic sectors. Same
# extents as the raw ISatSS sectors, but rendered from SLIDER's stitched product
# tiles (GeoColor / IR band_13 / WV band_08/09/10) cropped to the sector box.
# Keyed 'hs_<rawkey>' so they never collide with the raw-band routing. The GUI's
# SLIDER bird points its sector menu at these keys and passes --slider-product.
HIMAWARI_SLIDER_SECTORS = {"hs_" + _k: _v for _k, _v in HIMAWARI_SECTORS.items()}
HIMAWARI_SLIDER_SECTORS["hs_fulldisk"] = list(HIMAWARI_DISK_EXTENT)

# SLIDER product id -> human label (for the title header on SLIDER sector maps).
SLIDER_PRODUCT_LABELS = {
    "geocolor": "GeoColor (True Color)",
    "band_13": "IR Window (10.4 µm)",
    "band_08": "Upper-Level WV (6.2 µm)",
    "band_09": "Mid-Level WV (6.9 µm)",
    "band_10": "Lower-Level WV (7.3 µm)",
}

# --- RAMMB TC Real-Time storm-centered floater ------------------------------
# Fallback (and default for floaters) when we want storm-centered imagery without
# depending on SLIDER's full-disk tile server. These are pre-rendered presentation
# frames (coastlines/grid/colorbar baked in), so we present them framed rather than
# warping onto a cartopy map. The product dir isn't listable, so the newest frame is
# found by timestamp-walking backward on the 10-min Himawari cadence.
TC_RT_BASE = "https://rammb-data.cira.colostate.edu/tc_realtime/products/storms"
TC_RT_PRODUCT = "geocolorimg"  # GeoColor storm-centered floater (the sector is GeoColor;
                               # RAMMB IR is available separately via himawari_raw_floater)
TC_RT_STEP_MIN = 10            # Himawari full-disk cadence
TC_RT_LOOKBACK_MIN = 720       # search back up to 12 h for the newest existing frame

# --- GeoColor satellite registry (CIRA SLIDER) --------------------------------
# A storm floater picks the geostationary satellite whose sub-point is nearest the
# storm, so an Atlantic storm gets GOES-East, an E-Pac storm GOES-West, a W-Pac
# storm Himawari, and so on. All are 35,786 km GEO; GOES (ABI) sweeps 'x',
# Himawari (AHI) and Meteosat (SEVIRI) sweep 'y'. `slider` keys are the exact
# SLIDER data-path ids (they match the site's ?sat= value, which is how the
# existing 'himawari' path already works). `half` is the full-disk limb half-angle
# used to place the image in the geostationary plane.
GEO_SATS = {
    # sub-lon = ABI fixed-grid longitude_of_projection_origin (read from L1b), NOT
    # the satellite's actual station (75.2W): -75.0 is what the SLIDER imagery is
    # geolocated to, so blitting at -75.2 slid coastlines at the western limb.
    'goes-19':       {'lon': -75.0,  'sweep': 'x', 'half': 0.151844, 'label': 'GOES-19 (East)'},
    'goes-18':       {'lon': -137.0, 'sweep': 'x', 'half': 0.151844, 'label': 'GOES-18 (West)'},
    'himawari':      {'lon': 140.7,  'sweep': 'y', 'half': _HIM_HALF_ANGLE, 'label': 'Himawari-9'},
    # Meteosat prime (0deg) fills the Atlantic/Africa/Europe gap so a Cape Verde,
    # eastern-MDR, Mediterranean or West-African storm floats from a near-nadir
    # view instead of a GOES-East limb; IODC (45.5E) covers the Indian Ocean.
    # SLIDER data-path ids are 'meteosat-0deg' and 'meteosat-9' (verified live).
    'meteosat-0deg': {'lon': 0.0,    'sweep': 'y', 'half': 0.151844, 'label': 'Meteosat-0° (Prime)'},
    'meteosat-9':    {'lon': 45.5,   'sweep': 'y', 'half': 0.151844, 'label': 'Meteosat-9 (IODC)'},
}


def _norm_lon180(lon):
    """Wrap any longitude to -180..180."""
    return ((float(lon) + 180.0) % 360.0) - 180.0


def _sat_disk_extent(half_angle):
    """(x_min, x_max, y_min, y_max) full-disk blit extent for a limb half-angle.

    cartopy's Geostationary projection measures its plane in metres = scan-angle
    (radians) * satellite_height -- a LINEAR mapping (the same convention the ABI
    fixed-grid crop `_crop_goes_to_box` relies on), NOT height*tan(angle). Using
    tan over-sized the blit disk by ~0.77% and slid the coastlines radially outward
    from nadir; the error grows with off-nadir distance, so it was subtle on the
    near-nadir Meteosat/Himawari floaters but plainly wrong on the GOES-East
    Gulf/Florida floaters. Verified against cartopy's own limb (max finite x on the
    equator == H*half, not H*tan(half))."""
    x = HIMAWARI_SAT_HEIGHT * half_angle
    return -x, x, -x, x


def pick_geocolor_sat(lon_deg):
    """SLIDER satellite whose sub-point is nearest `lon_deg`, so the storm sits
    well inside its visible disk. Accepts 0-360 or -180..180 longitudes."""
    lon = _norm_lon180(lon_deg)
    best, best_d = SLIDER_SAT, 1e9
    for name, m in GEO_SATS.items():
        d = abs(_norm_lon180(lon - m['lon']))
        if d < best_d:
            best, best_d = name, d
    return best


# GOES tropical floaters are the same storm-centered GeoColor/RAMMB floater engine
# as 'himawari_floater'; they just force the geostationary satellite (GOES-East /
# GOES-West) instead of auto-picking it from the storm longitude. The GUI exposes
# them under the GOES-East / GOES-West birds so an Atlantic / E-Pacific storm can
# be floated from its "home" satellite.
# Tropical floaters that FORCE a specific geostationary satellite (rather than the
# himawari_floater longitude auto-pick). Two families, same two-engine split:
#   * GOES  (goes-19 / goes-18): GeoColor via SLIDER; raw IR/WV/Dvorak from ABI.
#   * Meteosat (0deg / IODC):    GeoColor via SLIDER; raw IR/WV/Dvorak from SEVIRI
#     (EUMETSAT Data Tailor) with the SAME custom colorbars -- so an Indian-Ocean
#     or eastern-Atlantic storm floats from its home Meteosat with full parity.
_GOES_FLOATER_SAT = {"goes_east_floater": "goes-19", "goes_west_floater": "goes-18"}
_METEOSAT_FLOATER_SAT = {"meteosat_0_floater": "meteosat-0deg",
                         "meteosat_iodc_floater": "meteosat-9"}
_FORCED_FLOATER_SAT = {**_GOES_FLOATER_SAT, **_METEOSAT_FLOATER_SAT}


def _remap_forced_floater(region, sat_override, product_code):
    """A satellite-forcing floater carries two engines behind one sector. The
    GeoColor product (code 2) reuses the shared SLIDER/RAMMB GeoColor floater
    engine ('himawari_floater') with the satellite forced. The raw-band products
    (IR/WV/Dvorak = 14/9/114, plus RGB composites) keep their own region and render
    from that bird's radiance with the custom colorbars -- GOES via ABI (the GOES
    branch in sat()), Meteosat via SEVIRI/Data Tailor (the EUMETSAT branch). Returns
    (region, sat_override)."""
    if region in _FORCED_FLOATER_SAT:
        try:
            is_geocolor = int(product_code) == 2
        except (TypeError, ValueError):
            is_geocolor = True
        if is_geocolor:
            return "himawari_floater", (sat_override or _FORCED_FLOATER_SAT[region])
    return region, sat_override


# Reverse of the floater-satellite maps (plus Himawari's auto-pick region) so the
# off-disk guard can name the floater region that WOULD see an off-disk storm.
_SAT_FLOATER_REGION = {
    "goes-19": "goes_east_floater",
    "goes-18": "goes_west_floater",
    "himawari": "himawari_floater",
    "meteosat-0deg": "meteosat_0_floater",
    "meteosat-9": "meteosat_iodc_floater",
}


def _storm_projects_on_disk(sat_id, lon_c, lat_c):
    """True if (lon_c, lat_c) falls on the visible geostationary disk of the bird
    `sat_id` (a GEO_SATS key). Points beyond the limb transform to NaN in the
    satellite's Geostationary projection -- that's exactly what later makes
    set_extent raise 'Axis limits cannot be NaN or Inf'."""
    meta = GEO_SATS.get(sat_id)
    if meta is None:
        return True  # unknown bird: don't block on a guess
    proj = ccrs.Geostationary(central_longitude=meta['lon'],
                              satellite_height=35785863.0,
                              sweep_axis=meta.get('sweep', 'x'))
    p = proj.transform_points(ccrs.PlateCarree(),
                              np.asarray([float(lon_c)]), np.asarray([float(lat_c)]))
    return bool(np.isfinite(p[0, 0]) and np.isfinite(p[0, 1]))


def _fmt_lonlat(lon, lat):
    """'128.4E/19.0N'-style label for a storm fix (handles both hemispheres)."""
    return (f"{abs(float(lon)):.1f}°{'E' if lon >= 0 else 'W'}/"
            f"{abs(float(lat)):.1f}°{'N' if lat >= 0 else 'S'}")


def _assert_floater_on_disk(region, sat_override, storm_obj):
    """Fail fast when a satellite-forcing floater targets a storm off that bird's
    visible disk. Without this every frame projects the storm center to NaN and
    dies at set_extent with the opaque 'Axis limits cannot be NaN or Inf' -- after
    fetching all the imagery, so an animation churns through the whole fan-out
    before reporting '0 frames rendered'. Here we catch it once, up front, and name
    the floater region(s) that CAN see the storm. Only forced-satellite floaters
    are gated; himawari_floater auto-picks its longitude, so it's never off-disk."""
    if region not in _FORCED_FLOATER_SAT or not storm_obj:
        return
    lat_c = storm_obj.get('lat'); lon_c = storm_obj.get('lon')
    if lat_c is None or lon_c is None:
        return
    sat_id = sat_override or _FORCED_FLOATER_SAT[region]
    if _storm_projects_on_disk(sat_id, lon_c, lat_c):
        return
    alt = sorted({rgn for sid, rgn in _SAT_FLOATER_REGION.items()
                  if sid != sat_id and _storm_projects_on_disk(sid, lon_c, lat_c)})
    label = GEO_SATS.get(sat_id, {}).get('label', sat_id)
    name = storm_obj.get('name') or storm_obj.get('id') or 'storm'
    msg = (f"{name} at {_fmt_lonlat(lon_c, lat_c)} is off the {label} visible disk "
           f"-- {region} cannot image it.")
    if alt:
        msg += " Use " + " or ".join(alt) + " instead."
    raise RuntimeError(msg)


def _crop_goes_to_box(ds, lon_c, lat_c, half_deg, pad=1.15):
    """Slice an ABI full-disk dataset (x/y are scan angles in radians) down to the
    geostationary bounding box around (lon_c, lat_c) ± half_deg, so a storm floater
    reads/renders only the storm neighbourhood instead of the whole hemisphere.
    Returns the (possibly) sliced dataset; a storm off the visible disk is left
    untouched (the crop then simply frames empty space)."""
    gip = None
    for _k in ("goes_imager_projection", "geostationary"):
        if _k in ds:
            gip = ds[_k]; break
    if gip is None or 'x' not in ds.dims or 'y' not in ds.dims:
        return ds
    try:
        H = float(gip.perspective_point_height)
        lon0 = float(gip.longitude_of_projection_origin)
        sweep = str(getattr(gip, 'sweep_angle_axis', 'x'))
        proj = ccrs.Geostationary(central_longitude=lon0, satellite_height=H, sweep_axis=sweep)
        h = half_deg * pad
        lons = np.array([lon_c - h, lon_c + h, lon_c - h, lon_c + h, lon_c])
        lats = np.array([lat_c - h, lat_c - h, lat_c + h, lat_c + h, lat_c])
        pts = proj.transform_points(ccrs.PlateCarree(), lons, lats)
        xm, ym = pts[:, 0], pts[:, 1]
        good = np.isfinite(xm) & np.isfinite(ym)
        if int(good.sum()) < 2:
            return ds
        # cartopy returns metres. After metpy.parse_cf() the ABI x/y coords may
        # already be metres (units 'meter') or still scan-angle radians (units
        # 'rad', older metpy). Scale to metres only when they're radians so the
        # comparison below is apples-to-apples.
        x_units = str(ds['x'].attrs.get('units', '')).lower()
        scale = 1.0 if x_units.startswith('m') else H
        xr_m = ds['x'].values * scale
        yr_m = ds['y'].values * scale
        x0, x1 = float(np.nanmin(xm[good])), float(np.nanmax(xm[good]))
        y0, y1 = float(np.nanmin(ym[good])), float(np.nanmax(ym[good]))
        ix = np.where((xr_m >= x0) & (xr_m <= x1))[0]
        iy = np.where((yr_m >= y0) & (yr_m <= y1))[0]
        if ix.size >= 2 and iy.size >= 2:
            ds = ds.isel(x=slice(int(ix.min()), int(ix.max()) + 1),
                         y=slice(int(iy.min()), int(iy.max()) + 1))
    except Exception as e:
        logging.warning(f"GOES floater box-crop failed ({e}); using full frame.")
    return ds

def _crop_goes_to_extent(ds, extent, pad_deg=1.0):
    """Index-crop an ABI dataset (x/y are scan angles in radians) to a lon/lat
    rectangle [lon_min, lon_max, lat_min, lat_max] in the satellite's NATIVE
    geostationary space. Used for US regional crops (southeast, florida, ...) so
    the read/decode covers only the sector box and it can render at full native
    resolution instead of decimating the whole CONUS grid. `pad_deg` widens the
    slice a touch so set_extent doesn't leave curved corners unfilled. Returns the
    sliced dataset (or the original if projection metadata is missing / off-disk)."""
    gip = None
    for _k in ("goes_imager_projection", "geostationary"):
        if _k in ds:
            gip = ds[_k]; break
    if gip is None or 'x' not in ds.dims or 'y' not in ds.dims:
        return ds
    try:
        H = float(gip.perspective_point_height)
        lon0 = float(gip.longitude_of_projection_origin)
        sweep = str(getattr(gip, 'sweep_angle_axis', 'x'))
        proj = ccrs.Geostationary(central_longitude=lon0, satellite_height=H, sweep_axis=sweep)
        lon_min, lon_max, lat_min, lat_max = extent
        lon_min -= pad_deg; lon_max += pad_deg
        lat_min -= pad_deg; lat_max += pad_deg
        # Sample the whole box perimeter (not just corners) so the geostationary
        # curvature of the edges is captured before taking the metre bounding box.
        n = 40
        edge_lon = np.concatenate([np.linspace(lon_min, lon_max, n),
                                   np.linspace(lon_min, lon_max, n),
                                   np.full(n, lon_min), np.full(n, lon_max)])
        edge_lat = np.concatenate([np.full(n, lat_min), np.full(n, lat_max),
                                   np.linspace(lat_min, lat_max, n),
                                   np.linspace(lat_min, lat_max, n)])
        pts = proj.transform_points(ccrs.PlateCarree(), edge_lon, edge_lat)
        xm, ym = pts[:, 0], pts[:, 1]
        good = np.isfinite(xm) & np.isfinite(ym)
        if int(good.sum()) < 2:
            return ds
        # cartopy returns metres. After metpy.parse_cf() the ABI x/y coords may
        # already be metres (units 'meter') or still scan-angle radians (units
        # 'rad', older metpy). Scale to metres only when they're radians so the
        # comparison below is apples-to-apples.
        x_units = str(ds['x'].attrs.get('units', '')).lower()
        scale = 1.0 if x_units.startswith('m') else H
        xr_m = ds['x'].values * scale
        yr_m = ds['y'].values * scale
        x0, x1 = float(np.nanmin(xm[good])), float(np.nanmax(xm[good]))
        y0, y1 = float(np.nanmin(ym[good])), float(np.nanmax(ym[good]))
        ix = np.where((xr_m >= x0) & (xr_m <= x1))[0]
        iy = np.where((yr_m >= y0) & (yr_m <= y1))[0]
        if ix.size >= 2 and iy.size >= 2:
            ds = ds.isel(x=slice(int(ix.min()), int(ix.max()) + 1),
                         y=slice(int(iy.min()), int(iy.max()) + 1))
    except Exception as e:
        logging.warning(f"GOES extent box-crop failed ({e}); using full grid.")
    return ds


# --- OPeNDAP (Unidata THREDDS) server-side subsetting -----------------------
# For US regional crops we can pull ONLY the sector box at full 0.5 km res via
# OPeNDAP instead of range-reading the whole CONUS file off S3 (verified ~9 s vs
# ~6 min for a 1/6 crop). THREDDS re-serves GOES with a different schema, so we
# normalize it back to the AWS/S3 shape and the rest of the pipeline is unchanged.
# S3 stays the automatic fallback if THREDDS is unreachable/stale/missing a scan.
# s3fs default cache is 'readahead' (over-reads for scattered HDF5 chunk access);
# 'blockcache' is a better fit for the S3 fallback's random reads.
GOES_S3_CACHE_TYPE = 'blockcache'

# Ceiling on SELF-WARMING the on-disk cache (see _goes_open_local_first). A
# cropped read off a full-disk object streams only the HDF5 chunks the crop
# touches, so mirroring the whole object to warm the cache can cost several
# hundred MB the first frame never needed. Anything at or under this streams
# AND stores; anything over it streams only and is left to goes_prefetch.py,
# whose cron already carries the full-disk sectors. CONUS CMIPC (~20 MB) and
# MCMIPC (~70 MB) sit far under; FD band 2 (~500 MB) sits over.
GOES_CACHE_MAX_STORE_MB = float(os.environ.get("FROSTBYTE_GOES_CACHE_MAX_MB", "192"))

THREDDS_BASE = "https://thredds.ucar.edu/thredds"
_THREDDS_SECTOR = {"CONUS": "CONUS", "FullDisk": "FullDisk",
                   "Mesoscale-1": "Mesoscale1", "Mesoscale-2": "Mesoscale2"}


def _goes_open_local_first(url, fs=None, what="GOES"):
    """Open a GOES S3 object preferring the on-disk mirror, and WARM that mirror
    on a miss so the next run reads it off disk. Returns a file object the caller
    uses exactly as it used the raw s3fs handle before.

    Three outcomes:
      * hit                       -> plain disk read, no network.
      * miss, object small enough -> download once into the cache (atomically,
                                     via fb_goes_cache.store) and read the copy.
      * miss and too big, or ANY cache failure -> unchanged live S3 stream.

    The store-on-miss is the point. goes_prefetch.py only mirrors the sectors its
    cron names, so a render of anything else could HIT the cache but never FILL
    it -- re-running the same loop at a different fps re-downloaded every frame.
    Storing here makes the second run free for whatever the cron doesn't cover.
    See GOES_CACHE_MAX_STORE_MB for why full-disk objects are left to the cron.
    """
    if _goes_cache is not None:
        try:
            p = _goes_cache.lookup(url)
            if p:
                logging.info(f"{what} from cache: {p}")
                return open(p, 'rb')
        except Exception as e:
            logging.warning(f"{what}: cache lookup failed ({type(e).__name__}: {e})")
    if fs is None:
        fs = s3fs.S3FileSystem(anon=True)
    if _goes_cache is not None:
        try:
            nbytes = int(fs.info(url)['size'])
            if nbytes <= GOES_CACHE_MAX_STORE_MB * 1048576:
                # min_bytes against the object's OWN size, so a short read is
                # rejected outright instead of publishing a truncated mirror.
                p = _goes_cache.store(url, fs=fs, min_bytes=max(2048, int(nbytes * 0.99)))
                if p:
                    logging.info(f"{what}: cached {nbytes / 1048576:.0f} MB -> {p}")
                    return open(p, 'rb')
            else:
                logging.info(f"{what}: {nbytes / 1048576:.0f} MB is over the "
                             f"{GOES_CACHE_MAX_STORE_MB:.0f} MB self-warm cap; streaming.")
        except Exception as e:
            logging.warning(f"{what}: cache warm skipped ({type(e).__name__}: {e})")
    logging.info(f"{what} S3: {url}")
    return fs.open(url, 'rb', cache_type=GOES_S3_CACHE_TYPE)


def _goes_side(sat_id):
    """GOES sat number -> THREDDS hemisphere folder. East: 16 (old)/19. West: 17/18."""
    return 'east' if str(sat_id) in ('16', '19') else 'west'


def _thredds_goes_dataset(sat_side, sector, channel_str, offset=0, timeout=20):
    """(opendap_url, filename) for the offset-th most-recent GOES scan on Unidata
    THREDDS, or None. offset=0 = newest. Filenames sort chronologically by scan
    start time, matching the S3 naming, so offsets line up across both sources."""
    import re
    sec = _THREDDS_SECTOR.get(sector)
    if sec is None:
        return None
    cat = (f"{THREDDS_BASE}/catalog/satellite/goes/{sat_side}/products/"
           f"CloudAndMoistureImagery/{sec}/Channel{channel_str}/current/catalog.xml")
    try:
        with urllib.request.urlopen(cat, timeout=timeout) as r:
            xml = r.read().decode('utf-8', 'replace')
    except Exception as e:
        logging.info(f"THREDDS catalog unavailable ({e}); using S3.")
        return None
    paths = sorted(set(re.findall(r'urlPath="([^"]+\.nc)"', xml)))
    if not paths or offset >= len(paths):
        return None
    url_path = paths[-1 - offset]
    return f"{THREDDS_BASE}/dodsC/{url_path}", url_path.rsplit('/', 1)[-1]


def _normalize_thredds_goes(ds):
    """Reshape a Unidata THREDDS GOES dataset to the AWS/S3 schema so the existing
    crop + plot path works unchanged: Sectorized_CMI -> CMI, fixedgrid_projection
    -> goes_imager_projection, and x/y microradian -> radian (S3 uses 'rad'; note
    _crop_goes_to_extent keys on units.startswith('m'), so 'microradian' MUST be
    converted or it'd be mistaken for metres)."""
    ren = {}
    if 'Sectorized_CMI' in ds.variables:
        ren['Sectorized_CMI'] = 'CMI'
    if 'fixedgrid_projection' in ds.variables:
        ren['fixedgrid_projection'] = 'goes_imager_projection'
    if ren:
        ds = ds.rename(ren)
    for c in ('x', 'y'):
        if c in ds.coords or c in ds.variables:
            u = str(ds[c].attrs.get('units', '')).lower()
            if u.startswith('micro'):
                ds[c] = ds[c] * 1e-6
                ds[c].attrs['units'] = 'rad'
    if 'CMI' in ds.variables:
        ds['CMI'].attrs['grid_mapping'] = 'goes_imager_projection'
    return ds


def open_goes_opendap(sat_id, sector, channel_str, offset=0):
    """Open a GOES scan via Unidata THREDDS OPeNDAP (lazy, server-side subsettable)
    and normalize it to the S3 schema. Returns (ds, filename) or (None, None) so
    the caller can fall back to S3 on any miss."""
    hit = _thredds_goes_dataset(_goes_side(sat_id), sector, channel_str, offset)
    if not hit:
        return None, None
    url, fname = hit
    try:
        return _normalize_thredds_goes(xr.open_dataset(url)), fname
    except Exception as e:
        logging.info(f"THREDDS OPeNDAP open failed ({e}); using S3.")
        return None, None


import urllib.request
import tempfile
import os
import time
from datetime import timedelta, timezone
import xarray as xr
import logging
import shutil

try:
    import eumdac
except ImportError:
    logging.warning("eumdac library not found. Run 'pip install eumdac' to enable EUMETSAT plots.")

# helper functions

# --- Progress emitter (parsed by the FrostByte GUI) ---
# Prints a machine-readable milestone line to STDOUT (flushed) so the GUI can
# advance a *real* progress bar and show the current step. Harmless on the CLI.
def progress(frac, msg):
    if not _PROGRESS_ENABLED:
        return
    try:
        frac = max(0.0, min(1.0, float(frac)))
        print(f"PROGRESS {frac:.3f} {msg}", flush=True)
    except Exception:
        pass
    logging.info(msg)

# Progress toggle: sat_animate() silences the per-frame chatter from the inner
# sat() calls so the GUI bar tracks the *animation* (frame k of N), not each
# frame's internal 0..1 sweep. _emit_progress always prints (used by the animator).
_PROGRESS_ENABLED = True

def _emit_progress(frac, msg):
    try:
        frac = max(0.0, min(1.0, float(frac)))
        print(f"PROGRESS {frac:.3f} {msg}", flush=True)
    except Exception:
        pass
    logging.info(msg)

def _solar_zenith_cos(lat_deg, lon_deg, when_utc):
    """cos(solar zenith angle) over arrays of lat/lon at a UTC datetime (NOAA approx)."""
    lat_deg = np.asarray(lat_deg, float); lon_deg = np.asarray(lon_deg, float)
    doy = when_utc.timetuple().tm_yday
    hour = when_utc.hour + when_utc.minute / 60 + when_utc.second / 3600
    gamma = 2 * np.pi / 365 * (doy - 1 + (hour - 12) / 24)
    decl = (0.006918 - 0.399912 * np.cos(gamma) + 0.070257 * np.sin(gamma)
            - 0.006758 * np.cos(2 * gamma) + 0.000907 * np.sin(2 * gamma)
            - 0.002697 * np.cos(3 * gamma) + 0.00148 * np.sin(3 * gamma))
    eqtime = 229.18 * (0.000075 + 0.001868 * np.cos(gamma) - 0.032077 * np.sin(gamma)
                       - 0.014615 * np.cos(2 * gamma) - 0.040849 * np.sin(2 * gamma))
    lat = np.radians(lat_deg)
    tst = hour * 60 + eqtime + 4 * lon_deg          # true solar time, minutes (lon E +)
    ha = np.radians(tst / 4 - 180)                  # hour angle
    return np.sin(lat) * np.sin(decl) + np.cos(lat) * np.cos(decl) * np.cos(ha)

# --- Decimation factor per region ---
# Striding the data BEFORE it is loaded cuts download + memory by ~1/skip**2.
# Full-disk grids are huge, so they get a heavier stride than CONUS/meso.
def goes_decimate_skip(region):
    if region in ("goes_east_floater", "goes_west_floater"):
        return 1   # already index-cropped to the storm box; keep full detail
    if region in US_REGIONAL_CROPS:
        return 1   # sat() index-crops CMIPC to the sector box -> full native res
    if region in WEST_HEMI_REGIONS or region in EAST_HEMI_REGIONS:
        return 1   # ride the full disk but index-cropped to the box -> full native res
    if region in ("east_meso1", "east_meso2", "west_meso1", "west_meso2"):
        return 1   # meso is a small 1000-km box -> keep full native res (the whole
                   # point of the meso scan). Also avoids the old OPeNDAP double
                   # stride (isel here + plot_goes again) that made it skip=4/blocky.
    if region in ("west_fulldisk", "goes_east_fd", "himawari") or region in HEMISPHERE_REGIONS:
        return 3
    return 2

# Single-bird EUMETSAT/SEVIRI map regions (Meteosat-0 prime service or IODC
# full-disk crops), all routed through fetch_seviri. Lifted to module scope so
# sat() AND the animation SEVIRI pre-fetch agree on which regions need EUMETSAT
# Data Tailor. IODC_REGIONS is the subset served by Meteosat over the Indian
# Ocean (sub-satellite ~41.5E) rather than the 0 prime disk.
EUMETSAT_REGIONS = ["europe", "africa", "eatlantic", "iodc", "eumetsat_fd", "iodc_fd",
                    "africa_zoom", "middle_east", "madagascar", "capeverde",
                    "uk_ireland", "scandinavia", "north_sea", "iberian_peninsula",
                    "mediterranean", "north_africa", "west_africa", "sahel",
                    "central_africa", "southern_africa",
                    "arabian_peninsula", "persian_gulf", "iran",
                    "horn_of_africa", "east_africa_iodc",
                    # Storm floaters (non-GeoColor codes only; code 2 is remapped to
                    # the SLIDER GeoColor engine before this branch is reached).
                    "meteosat_0_floater", "meteosat_iodc_floater"]
IODC_REGIONS = ['iodc', 'iodc_fd', 'madagascar', 'middle_east',
                'arabian_peninsula', 'persian_gulf', 'iran',
                'horn_of_africa', 'east_africa_iodc', 'meteosat_iodc_floater']


# --- EUMETSAT download ledger -------------------------------------------------
# Usage gauge plus 403 history. NOTE (diagnosed 2026-07-15): download 403s are
# NOT usage throttling -- they're the near-real-time license gate on <1 h-old
# imagery (EUMETSAT's documented rate throttle answers 429 at 30 req/s /
# 5 TB/day, unreachable here). See _NRT_403_MSG in fetch_seviri. The ledger
# still earns its keep: every Data Tailor download, cache hit, 403, and NRT
# fallback appends one JSON line, and any fetch about to SPEND logs a summary
# first, so both volume and license-gate weather stay visible. Persistent
# (~/.config, not /tmp); shared by every process automatically -- all SEVIRI
# traffic funnels through fetch_seviri, including the composite subprocesses.
# Entries flagged "backfill": true were reconstructed after the fact and are
# unreliable (duplicated rows, guessed timestamps) -- the /tmp fb_seviri_*.nc
# cache is ground truth for what actually downloaded.
# Inspect any time with:  python3 sat.py --ledger
LEDGER_PATH = os.path.join(os.path.expanduser("~"), ".config", "frostbyte",
                           "eumetsat_ledger.jsonl")


def _ledger_append(event, **fields):
    """Append one ledger event; never raises (the gauge must not break fetches)."""
    try:
        import json as _json
        os.makedirs(os.path.dirname(LEDGER_PATH), exist_ok=True)
        # Size guard: past ~5 MB keep the newest ~1 MB (years of normal use fit).
        try:
            if os.path.exists(LEDGER_PATH) and os.path.getsize(LEDGER_PATH) > 5_000_000:
                with open(LEDGER_PATH, 'rb') as _lf:
                    _lf.seek(-1_000_000, 2)
                    _tail = _lf.read()
                with open(LEDGER_PATH, 'wb') as _lf:
                    _lf.write(_tail[_tail.find(b'\n') + 1:])
        except OSError:
            pass
        rec = {"t": dt.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event}
        rec.update(fields)
        with open(LEDGER_PATH, 'a') as _lf:
            _lf.write(_json.dumps(rec) + "\n")
    except Exception:
        pass


def _ledger_stats(now=None):
    """Roll the ledger up into the numbers that matter: download counts over
    1 h / 24 h / 7 d, MB over 24 h / 7 d (local converted size -- the server-side
    native pull EUMETSAT actually meters is ~3-5x this, but proportional),
    cache hits in 24 h, and minutes since the most recent 403 (None = never)."""
    import json as _json
    now = now or dt.now(timezone.utc)
    s = {"dl_1h": 0, "dl_24h": 0, "dl_7d": 0, "mb_24h": 0.0, "mb_7d": 0.0,
         "hits_24h": 0, "last_403_min": None, "events": 0}
    try:
        with open(LEDGER_PATH) as _lf:
            for line in _lf:
                try:
                    rec = _json.loads(line)
                    ts = dt.strptime(rec["t"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                except Exception:
                    continue
                age = (now - ts).total_seconds()
                s["events"] += 1
                ev = rec.get("event")
                if ev == "download":
                    mb = float(rec.get("bytes", 0)) / 1e6
                    if age <= 3600:
                        s["dl_1h"] += 1
                    if age <= 86400:
                        s["dl_24h"] += 1; s["mb_24h"] += mb
                    if age <= 7 * 86400:
                        s["dl_7d"] += 1; s["mb_7d"] += mb
                elif ev in ("nrt_403", "throttled_403"):   # current + legacy event name
                    m = max(0.0, age / 60.0)   # clock-skewed/backfilled entries clamp to "now"
                    if s["last_403_min"] is None or m < s["last_403_min"]:
                        s["last_403_min"] = m
                elif ev == "cache_hit" and age <= 86400:
                    s["hits_24h"] += 1
    except OSError:
        pass
    return s


def _ledger_gauge_line():
    """One-line bank statement, logged before each spend and by --ledger."""
    s = _ledger_stats()
    if s["last_403_min"] is None:
        l403 = "never"
    elif s["last_403_min"] < 120:
        l403 = f"{s['last_403_min']:.0f} min ago"
    else:
        l403 = f"{s['last_403_min'] / 60:.1f} h ago"
    return (f"EUMETSAT ledger: {s['dl_1h']} downloads last hour, "
            f"{s['dl_24h']} last 24 h ({s['mb_24h']:.0f} MB), "
            f"{s['dl_7d']} last 7 d ({s['mb_7d']:.0f} MB); last 403 {l403}; "
            f"{s['hits_24h']} cache hits saved in 24 h")


# EUMETSAT's near-real-time license gate: imagery younger than about an hour is
# only served to accounts whose 'Meteosat < 1 hr latency' entitlement checks out
# (see _NRT_403_MSG in fetch_seviri). Every SEVIRI request FrostByte makes is
# aged past this, so the gate is never tripped in normal operation.
_SEVIRI_NRT_LAG_MIN = 65
SEVIRI_SLOT_MIN = 15                     # full-disk repeat cycle


def _seviri_slot_time(offset=0, anchor=None):
    """The SEVIRI repeat-cycle slot that frame `offset` should ask for: the newest
    slot EUMETSAT will serve without the NRT license gate, stepped back one whole
    15-min cycle per frame and snapped to the :00/:15/:30/:45 grid.

    `anchor` is the loop's SHARED time origin (tz-aware UTC). Pass it for every
    frame of an animation: a 48-frame render can span longer than one repeat
    cycle, so letting each frame call dt.now() for itself walks the whole loop
    forward mid-render -- neighbouring frames then land on the same slot (a dead
    stop in the loop) or skip one (a jump), and the frames drift off the slots
    the pre-fetch warmed, pushing workers into live Data Tailor jobs that hit the
    3-customisation ceiling. Defaults to 'now' for single-frame callers."""
    base = (anchor or dt.now(timezone.utc)) - timedelta(minutes=_SEVIRI_NRT_LAG_MIN)
    base = base.replace(minute=(base.minute // SEVIRI_SLOT_MIN) * SEVIRI_SLOT_MIN,
                        second=0, microsecond=0)
    return base - timedelta(minutes=SEVIRI_SLOT_MIN * offset)


# netCDF4's bundled HDF5 is NOT built thread-safe, so two threads inside it at
# once scribble on HDF5's H5FL free lists. Verified 2026-08-11 against 49 cached
# SEVIRI slots: opening them one at a time is clean, two threads SIGSEGV in
# H5FL_reg_malloc immediately, and the same corruption survived a whole 48-frame
# Atlantic loop only to abort the process at exit ("double free or corruption
# (fasttop)", SIGABRT in H5FL_garbage_coll under HDF5's atexit teardown) -- after
# every frame and the MP4 had already been written, so the run looked like a
# failure the launcher couldn't explain. Every netCDF open in this module that a
# thread can reach takes this lock. Processes are unaffected (separate heaps);
# this is threads only.
_NETCDF_OPEN_LOCK = threading.Lock()


def _slot_is_readable(path):
    """True if `path` is a netCDF that actually opens.

    Size is not proof. A download cut short leaves a valid HDF5 superblock with
    the payload missing, so it sails past any "bigger than a stub" check and only
    fails ~50 MB later, inside whichever render reaches for the data. Opening it
    is the only honest test, and it costs milliseconds next to the Data Tailor
    job it guards."""
    try:
        if os.path.getsize(path) < 1_000_000:
            return False
    except OSError:
        return False
    try:
        with _NETCDF_OPEN_LOCK:
            xr.open_dataset(path, engine='netcdf4').close()
        return True
    except Exception:
        return False


def fetch_seviri(date, channel, is_iodc=False, max_attempts=5, step_minutes=15, manage_workspace=True,
                 nrt_fallback=True, parse=True):
    """
    Fetch SEVIRI Level1.5 data via EUMETSAT Data Store and Data Tailor API.
    Replaces the permanently deprecated THREDDS server.

    nrt_fallback: when EUMETSAT's near-real-time license gate 403s a <1 h-old
    slot (see _NRT_403_MSG below), retry once with the newest unrestricted
    (>=65 min old) slot; the returned valid date is then THAT product's sensing
    time, so map headers and solar-geometry corrections stay honest.

    parse=False stops after the slot is on disk and returns (None, None, valid),
    for callers that only want the cache warmed (the animation pre-fetch). It
    keeps the netCDF entirely unopened, which matters because that caller is
    threaded -- see _NETCDF_OPEN_LOCK above.
    """
    # Credentials come from the environment ONLY -- never hardcode the secret in source
    # (it ends up in git / backups / screenshares). Set them once in your shell profile:
    #   export EUMETSAT_KEY=...   export EUMETSAT_SECRET=...
    # Get/rotate them at https://api.eumetsat.int/api-key/ (User Credentials -> show hidden keys).
    consumer_key = os.environ.get('EUMETSAT_KEY')
    consumer_secret = os.environ.get('EUMETSAT_SECRET')
    if not consumer_key or not consumer_secret:
        raise RuntimeError(
            "EUMETSAT credentials not set. Export EUMETSAT_KEY and EUMETSAT_SECRET "
            "(get them at https://api.eumetsat.int/api-key/). SEVIRI/EUMETSAT products "
            "are unavailable until these are set.")
    
    if consumer_key == 'YOUR_CONSUMER_KEY':
        raise RuntimeError("Missing EUMETSAT API keys. Register at https://eoportal.eumetsat.int/ for free keys.")

    logging.info("Authenticating with EUMETSAT Data Store API...")
    credentials = (consumer_key, consumer_secret)
    token = eumdac.AccessToken(credentials)
    datastore = eumdac.DataStore(token)
    
    # Route to the correct EUMETSAT Satellite Collection
    collection_id = 'EO:EUM:DAT:MSG:HRSEVIRI-IODC' if is_iodc else 'EO:EUM:DAT:MSG:HRSEVIRI'
    collection = datastore.get_collection(collection_id)
    
    start_time = date - timedelta(minutes=25)
    end_time = date + timedelta(minutes=5)
    
    logging.info(f"Searching catalog for {channel} between {start_time:%H:%M} and {end_time:%H:%M} UTC...")
    products = collection.search(dtstart=start_time, dtend=end_time)
    
    product = products.first()
    if not product:
         raise RuntimeError(f"No EUMETSAT SEVIRI products found near {date}")

    import re as _re
    temp_dir = tempfile.gettempdir()

    class _NrtRefused(Exception):
        """The Data Store 403'd a product download (near-real-time license gate)."""

    # A download 403 here is EUMETSAT's near-real-time license gate, NOT rate
    # throttling (the documented throttle answers 429 and allows 30 req/s /
    # 5 TB/day): products under ~1 h old are only served while the account's
    # 'Meteosat < 1 hr latency' license entitlement checks out, and that check
    # can fail on EUMETSAT's side even with the license active on the portal.
    # Diagnosed 2026-07-15: <1 h-old products 403'd while the same collection
    # at >=61 min old downloaded fine on the same token, in the same minute.
    _NRT_403_MSG = (
        "EUMETSAT Data Store refused the download (HTTP 403). This is the "
        "near-real-time license gate, not rate throttling: imagery under ~1 h old "
        "is only served while the account's 'Meteosat < 1 hr latency' license "
        "entitlement checks out, and that check can fail on EUMETSAT's side even "
        "while the license shows active under My Data Licenses on "
        "user.eumetsat.int. Log out and back in to the user portal (entitlement "
        "sync can take up to 1 h) or mail ops@eumetsat.int if it persists. "
        "Imagery older than 1 h is unrestricted and unaffected.")

    def _sensing_time(p):
        """Best-effort sensing start of a catalog product, tz-aware UTC."""
        for _attr in ('sensing_start', 'sensing_end'):
            _t = getattr(p, _attr, None)
            if _t is not None:
                return _t if _t.tzinfo else _t.replace(tzinfo=timezone.utc)
        _m = _re.search(r'(\d{14})', str(p))
        if _m:
            return dt.strptime(_m.group(1), '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc)
        return None

    def _tailor_to_disk(prod):
        """Convert one catalog product to a local netCDF via the slot cache or a
        Data Tailor job and return its path. Raises _NrtRefused on the 403."""
        # --- Local slot cache ---------------------------------------------------
        # The SAME 15-min repeat cycle gets requested repeatedly (GUI re-renders,
        # the Atlantic composite + single-bird maps, animation frames), and every
        # Data Tailor job triggers a server-side Data Store download. Reuse the
        # converted netCDF whenever this exact product+channel is already on disk.
        _stamp = _re.sub(r'[^A-Za-z0-9]', '', str(prod))[-24:]   # unique per repeat cycle
        local_path = os.path.join(temp_dir, f"fb_seviri_{channel}_{_stamp}.nc")

        if os.path.exists(local_path):
            if _slot_is_readable(local_path):
                logging.info(f"SEVIRI slot cache hit: {os.path.basename(local_path)} "
                             "(skipping Data Tailor job).")
                _ledger_append("cache_hit", channel=channel)
                return local_path
            # A short or otherwise unreadable slot is worse than no slot: it used
            # to be waved through on size alone and then blow up in whichever
            # frame drew it (frame 43 of the 2026-08-11 Atlantic loop died on a
            # 51,249,152-byte file where every good slot was 55,201,923), and it
            # stayed poisonous for the cache's whole 6 h life. Drop it and
            # re-convert.
            logging.warning(f"SEVIRI slot cache entry {os.path.basename(local_path)} "
                            "is unreadable (short or corrupt download); discarding "
                            "and re-converting.")
            _ledger_append("cache_discard", channel=channel)
            try:
                os.remove(local_path)
            except OSError:
                pass

        logging.info(f"Found product: {prod}. Dispatching to Data Tailor for NetCDF conversion...")
        logging.info(_ledger_gauge_line())

        tailor = eumdac.DataTailor(token)

        # Clean remote workspace to prevent 20GB Quota crashes. Skipped when the
        # caller owns workspace management (manage_workspace=False): the animation
        # pre-fetch sweeps ONCE up front, then converts slots concurrently with
        # this off, so sibling jobs don't race to delete each other's finished
        # customisations -- that race is exactly what produced the "invalid
        # parameter" / "impossible to delete one or more selected customisations"
        # 500s when a dozen frames hit Data Tailor at once. Each call still deletes
        # its OWN job after download (below), so the workspace stays bounded.
        if manage_workspace:
            logging.info("Checking EUMETSAT Data Tailor workspace quota...")
            try:
                for old_job in tailor.customisations:
                    if old_job.status in ["DONE", "FAILED", "KILLED", "INACTIVE"]:
                        old_job.delete()
            except Exception as e:
                pass # Ignore minor API cleanup errors

        # Map FrostByte channel strings to internal band IDs
        # Full HRSEVIRI lineup (standard SEVIRI channel numbering; the first three
        # are the long-standing entries). A miss must FAIL, not silently fetch
        # IR_108 -- an RGB composed from the wrong band looks plausible but lies.
        dt_band_map = {
            'VIS006': 'channel_1',
            'VIS008': 'channel_2',
            'IR_016': 'channel_3',
            'IR_039': 'channel_4',
            'WV_062': 'channel_5',
            'WV_073': 'channel_6',
            'IR_087': 'channel_7',
            'IR_097': 'channel_8',
            'IR_108': 'channel_9',
            'IR_120': 'channel_10',
            'IR_134': 'channel_11',
            'HRV':    'channel_12',
        }
        band_id = dt_band_map.get(channel)
        if band_id is None:
            raise ValueError(f"No Data Tailor band id for SEVIRI channel {channel!r}.")

        # THE FIX: Removed 'projection'. Regridding a full disk without an ROI/resolution causes backend crashes.
        chain = eumdac.tailor_models.Chain(
            product='HRSEVIRI',
            format='netcdf4',
            filter=eumdac.tailor_models.Filter(bands=[band_id])
        )

        job = tailor.new_customisation(prod, chain)

        while job.status in ["QUEUED", "RUNNING"]:
            logging.info(f"Data Tailor converting... Status: {job.status} (Waiting 10s...)")
            time.sleep(10)

        if job.status != "DONE":
            # THE FIX: Corrected log extraction using '.logfile' instead of '.log'
            try:
                log_text = job.logfile
            except Exception as e:
                log_text = f"Could not retrieve log: {e}"
            # A 403 on the WORKER's Data Store download = the NRT license gate
            # (catalog search stays authorized while product downloads 403).
            _lt = str(log_text)
            if '403' in _lt and 'download' in _lt.lower():
                _ledger_append("nrt_403", channel=channel)
                raise _NrtRefused()
            _ledger_append("dt_failed", channel=channel, status=str(job.status))
            raise RuntimeError(f"EUMETSAT Data Tailor failed. Status: {job.status}\n--- SERVER LOG ---\n{log_text}\n------------------")

        logging.info(f"Conversion complete. Downloading NetCDF payload to {local_path}...")

        # Stream to a private .part file and rename only once it opens. os.replace
        # is atomic, so no reader ever sees a half-written slot and a download that
        # dies mid-stream leaves nothing behind to be mistaken for a cache hit. The
        # pid keeps two processes converting the same slot out of each other's way.
        part_path = f"{local_path}.{os.getpid()}.part"
        output_file = list(job.outputs)[0]
        with job.stream_output(output_file) as stream, open(part_path, mode='wb') as fdst:
            shutil.copyfileobj(stream, fdst)

        try:
            job.delete()
        except Exception:
            pass

        if not _slot_is_readable(part_path):
            try:
                _bad_sz = os.path.getsize(part_path)
            except OSError:
                _bad_sz = 0
            try:
                os.remove(part_path)
            except OSError:
                pass
            _ledger_append("short_download", channel=channel, bytes=_bad_sz)
            raise RuntimeError(
                f"EUMETSAT Data Tailor download for {channel} came back unreadable "
                f"({_bad_sz} bytes; the netCDF won't open). Nothing was cached. "
                "Usually a truncated stream -- retry, and check free space on "
                f"{temp_dir} if it repeats.")
        os.replace(part_path, local_path)

        try:
            _sz = os.path.getsize(local_path)
        except OSError:
            _sz = 0
        _ledger_append("download", channel=channel, bytes=_sz, product=str(prod)[-44:])
        logging.info("Download recorded -- " + _ledger_gauge_line())

        # Prune cached slots older than 6 h so /tmp doesn't accumulate disks.
        # .part files are swept on the same clock: they only outlive their download
        # if the process died mid-stream, and then they're dead weight.
        try:
            for _fn in os.listdir(temp_dir):
                if _fn.startswith("fb_seviri_") and (_fn.endswith(".nc")
                                                     or _fn.endswith(".part")):
                    _p = os.path.join(temp_dir, _fn)
                    if time.time() - os.path.getmtime(_p) > 6 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        return local_path

    try:
        local_filename = _tailor_to_disk(product)
    except _NrtRefused:
        if not nrt_fallback:
            raise RuntimeError(_NRT_403_MSG) from None
        # A slightly stale image beats no image: retry once with the newest
        # product safely past the 1 h gate, anchored on THIS REQUEST'S OWN target
        # rather than on 'now'. The old version ignored `date` entirely, so every
        # frame of a loop that tripped the gate collapsed onto the one same aged
        # scene -- the newest frames of a composite animation rendered bit-
        # identical (verified 2026-08-11: the last 4 frames of a 48-frame Atlantic
        # loop were pixel-for-pixel equal on BOTH panes, since the GOES side is
        # time-matched to whatever slot Meteosat lands on). Anchoring per request
        # keeps each frame stepping to its own neighbouring slot.
        _req = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
        aged_end = min(_req, dt.now(timezone.utc) - timedelta(minutes=_SEVIRI_NRT_LAG_MIN))
        aged = collection.search(dtstart=aged_end - timedelta(hours=2),
                                 dtend=aged_end).first()
        if aged is not None and str(aged) == str(product):
            # This frame's own slot is the one that was refused; step one whole
            # repeat cycle further back instead of handing back the same refusal.
            aged = collection.search(
                dtstart=aged_end - timedelta(hours=2),
                dtend=aged_end - timedelta(minutes=SEVIRI_SLOT_MIN)).first()
        if aged is None or str(aged) == str(product):
            raise RuntimeError(_NRT_403_MSG) from None
        logging.warning(f"EUMETSAT won't serve the {date:%H:%M} image to this "
                        f"account (the newest images need a paid near-real-"
                        f"time license); using the newest one it will "
                        f"serve instead: {aged}")
        _ledger_append("nrt_fallback", channel=channel, product=str(aged)[-44:])
        try:
            local_filename = _tailor_to_disk(aged)
        except _NrtRefused:
            raise RuntimeError(
                "EUMETSAT Data Store refused BOTH the requested slot and an aged "
                "(>1 h old) fallback slot with HTTP 403. Aged data is normally "
                "unrestricted, so this looks like an account- or service-level "
                "problem rather than the NRT license gate -- check My Data Licenses "
                "on user.eumetsat.int and the EUMETSAT service status, or mail "
                "ops@eumetsat.int.") from None
        # Honest valid time downstream (map header + solar-zenith correction).
        date = _sensing_time(aged) or date

    if not parse:
        # Cache-warming caller: the slot is on disk and validated, which is all it
        # wanted. Opening it here would put netCDF4's HDF5 on a worker thread for
        # no gain (see _NETCDF_OPEN_LOCK).
        return None, None, date

    logging.info("Parsing into Xarray.")
    with _NETCDF_OPEN_LOCK:
        ds = xr.open_dataset(local_filename, engine='netcdf4')

    # Dynamically locate spatial variable based on standard or projected dimensions
    var = None
    for v_name in ds.data_vars:
        dims = ds[v_name].dims
        if ds[v_name].ndim >= 2 and (('y' in dims and 'x' in dims) or ('lat' in dims and 'lon' in dims) or ('latitude' in dims and 'longitude' in dims)):
            if v_name not in ['x', 'y', 'lat', 'lon', 'latitude', 'longitude']:
                var = ds[v_name]
                break
            
    if var is None:
        raise ValueError(f"Converted dataset missing spatial variables. Vars found: {list(ds.data_vars)}")
    
    if not hasattr(var, 'units'):
        if 'IR' in channel.upper() or 'WV' in channel.upper():
            var = var.assign_attrs(units='K')
        else:
            var = var.assign_attrs(units='W / (m^2 sr micron)')

    return ds, var, date

# --- SEVIRI channel physics ---------------------------------------------------
# The Data Tailor netCDFs carry RADIANCE (mW m-2 sr-1 (cm-1)-1) even though the
# units attribute says 'K'. Emissive channels convert to brightness temperature
# with the analytic Planck fit Tb = (c2*nu / ln(c1*nu^3/L + 1) - b) / a; solar
# channels convert to reflectance with the band solar irradiance / cos(SZA).
# Coefficients are MSG-3 nominal -- MSG-2 (IODC) differs by <0.5 K, display-grade.
# (IR_108/WV_062 keep the values plot_seviri has always used, so the existing
# IR/WV products render identically.)
SEVIRI_PLANCK = {
    'IR_039': (2547.771, 0.9915, 2.9002),
    'WV_062': (1598.566, 0.9991, 1.3210),
    'WV_073': (1360.377, 0.9991, 0.4340),
    'IR_087': (1148.130, 0.9996, 0.1714),
    'IR_097': (1034.715, 0.9999, 0.0821),
    'IR_108': (930.659, 0.9983, 0.6270),
    'IR_120': (836.445, 0.9988, 0.4002),
    'IR_134': (751.792, 0.9981, 0.5619),
}
# Band solar irradiance in radiance units (I_lambda / pi already folded OUT --
# refl = pi * L / (I * mu0)), MSG-3 typical values.
SEVIRI_SOLAR_IRR = {'VIS006': 65.5148, 'VIS008': 73.1807, 'IR_016': 62.0208, 'HRV': 78.7599}
SEVIRI_SOLAR_CHANNELS = tuple(SEVIRI_SOLAR_IRR)
_SEVIRI_EXT_M = 5568748.2757     # full-disk half width, projection metres


def _seviri_planck_bt_k(arr, channel):
    """SEVIRI radiance -> brightness temperature (KELVIN). If the array already
    looks like Kelvin (max > 200), it's passed through unchanged."""
    a = np.asarray(arr, dtype='float64')
    if np.nanmax(a) >= 200:
        return a
    nu, ca, cb = SEVIRI_PLANCK.get(channel, SEVIRI_PLANCK['IR_108'])
    c1, c2 = 1.19104e-5, 1.43877
    safe = np.where(a <= 0.01, np.nan, a)
    return ((c2 * nu) / np.log((c1 * nu ** 3) / safe + 1.0) - cb) / ca


def _seviri_mu0_grid(shape, obs_time, central_lon=0.0, row0_south=True, ext=_SEVIRI_EXT_M):
    """cos(solar zenith) on the SEVIRI full-disk grid, computed coarse (SZA is
    smooth) and upsampled. row0_south matches the Data Tailor netCDF scan order
    (ascending y); pass False for a north-up array. Returns None on failure."""
    if obs_time is None:
        return None
    try:
        ny, nx = shape
        cs = 64
        gx = np.linspace(-ext, ext, cs)
        gy = np.linspace(-ext, ext, cs) if row0_south else np.linspace(ext, -ext, cs)
        XX, YY = np.meshgrid(gx, gy)
        proj = ccrs.Geostationary(satellite_height=35785831.0,
                                  central_longitude=central_lon, sweep_axis='y')
        ll = ccrs.PlateCarree().transform_points(proj, XX, YY)
        mu_c = _solar_zenith_cos(ll[..., 1], ll[..., 0], obs_time)
        mu_c = np.clip(np.nan_to_num(mu_c, nan=1.0), 0.05, None)
        try:
            from scipy.ndimage import zoom
            return zoom(mu_c, (ny / cs, nx / cs), order=1)
        except Exception:
            ri = np.clip((np.arange(ny) * cs / ny).astype(int), 0, cs - 1)
            ci = np.clip((np.arange(nx) * cs / nx).astype(int), 0, cs - 1)
            return mu_c[np.ix_(ri, ci)]
    except Exception as e:
        logging.warning(f"SEVIRI mu0 grid unavailable ({e}).")
        return None


def _seviri_refl(arr, channel, mu0):
    """SEVIRI solar-channel radiance -> approximate TOA reflectance (0-1)."""
    L = np.asarray(arr, dtype='float64')
    irr = SEVIRI_SOLAR_IRR.get(channel, 65.0)
    if mu0 is None:
        mu0 = 0.7        # flat fallback: mid-morning sun; keeps the RGB usable
    return np.clip(np.pi * L / (irr * np.clip(mu0, 0.10, None)), 0.0, 1.5)


def _compose_seviri_rgb(recipe, data, obs_time=None, central_lon=0.0, row0_south=True):
    """Recipe channels arrive as raw Data Tailor radiance ({name: 2D array});
    calibrate each (solar -> reflectance, emissive -> BT Kelvin) and compose."""
    fields = {}
    mu0 = None
    for ch, arr in data.items():
        if ch in SEVIRI_SOLAR_CHANNELS:
            if mu0 is None:
                mu0 = _seviri_mu0_grid(np.asarray(arr).shape, obs_time,
                                       central_lon=central_lon, row0_south=row0_south)
            fields[ch] = _seviri_refl(arr, ch, mu0)
        else:
            fields[ch] = _seviri_planck_bt_k(arr, ch)
    if 'sandwich' in recipe:
        vt, it = recipe['sandwich']
        # mu0 was already built for the reflectance calibration above (VIS006 is
        # a solar channel); its 0.05 floor sits below SANDWICH_NIGHT_MU, so the
        # night side still reaches the pure-IR end of the blend.
        return _sandwich_rgb(fields[vt], fields[it], mu0=mu0)
    return _compose_rgb(recipe, fields)


def plot_seviri(ds, var, output_path_preview, central_lon=0, custom_extent=None, output_path_archive=None, channel=None, timestamp_str=None, region=None, obs_time=None, rgb=None, rgb_label=None, rgb_caption=None, rgb_recipe=None, storm=None, title_region=None, bd=False):
    proj = ccrs.Geostationary(satellite_height=35785831.0, central_longitude=central_lon, sweep_axis='y')
    
    fig = plt.figure(figsize=(15, 10))
    fig.set_facecolor(FIG_BG_COLOR)
    # Same high-latitude rule as the GOES path: Meteosat sits at 0 deg, so the
    # northern European crops (scandinavia, north_sea, uk_ireland) are the most
    # slanted views in the whole suite.
    ax = fig.add_subplot(1, 1, 1,
                         projection=(ccrs.PlateCarree()
                                     if _prefers_platecarree(region, custom_extent)
                                     else proj))
    ax.set_facecolor(AXES_BG_COLOR)

    arr = var.values
    units_str = str(var.units) if hasattr(var, 'units') else 'UNKNOWN'

    ext = 5568748.2757
    img_extent = (-ext, ext, -ext, ext)
    text_outline = TEXT_OUTLINE
    
    # IR_016 (1.6 µm) is a SOLAR channel despite the 'IR' name -- it renders as
    # reflectance with the visible pipeline, never through the Planck IR path.
    is_solar_channel = channel in SEVIRI_SOLAR_CHANNELS if channel else False
    is_ir_channel = ('IR' in channel.upper()) and not is_solar_channel if channel else False
    is_wv_channel = 'WV' in channel.upper() if channel else False
    is_vis_channel = ('VIS' in channel.upper() if channel else False) or is_solar_channel
    if rgb is not None:
        is_ir_channel = is_wv_channel = is_vis_channel = False

    if rgb is not None:
        # Pre-composed multi-band RGB: imshow the RGBA cube directly; the
        # colorbar strip becomes the interpretation caption further down.
        arr_plot = _rgb_to_rgba_plot(rgb)
        cmap = None
        norm = None
        cbar_ticks = None
        cbar_ticklabels = None
        colorbar_label = None
    elif is_vis_channel:
        # arr is RADIANCE from the Data Tailor, NOT reflectance — do not clip to [0,1].
        L = np.asarray(arr, dtype='float64')

        # --- divide out cos(solar zenith): removes time-of-day brightening + limb
        #     darkening, so 05:45 and 06:30 look the same and a loop doesn't pulse ---
        mu0 = None
        if obs_time is not None:
            try:
                ny, nx = L.shape
                cs = 64                                  # SZA is smooth -> coarse then upsample
                gx = np.linspace(-ext, ext, cs)
                # Match the DATA's row order (Data Tailor scan order is row 0 =
                # SOUTH / ascending y): a fixed north-up SZA grid silently applied
                # the correction N-S mirrored.
                _yc = ds['y'].values if 'y' in getattr(ds, 'coords', {}) else None
                _row0_south = bool(_yc is not None and len(_yc) > 1 and _yc[0] < _yc[-1])
                gy = np.linspace(-ext, ext, cs) if _row0_south else np.linspace(ext, -ext, cs)
                XX, YY = np.meshgrid(gx, gy)
                ll = ccrs.PlateCarree().transform_points(proj, XX, YY)
                lon_c, lat_c = ll[..., 0], ll[..., 1]
                mu_c = _solar_zenith_cos(lat_c, lon_c, obs_time)
                mu_c = np.nan_to_num(mu_c, nan=1.0)      # off-disk corners -> harmless
                mu_c = np.clip(mu_c, 0.05, None)
                # Upsample coarse SZA grid to full res WITHOUT scipy (a missing scipy was
                # silently killing the whole correction -> raw radiance -> too-dark image).
                try:
                    from scipy.ndimage import zoom
                    mu0 = zoom(mu_c, (ny / cs, nx / cs), order=1)
                except Exception:
                    ri = np.clip((np.arange(ny) * cs / ny).astype(int), 0, cs - 1)
                    ci = np.clip((np.arange(nx) * cs / nx).astype(int), 0, cs - 1)
                    mu0 = mu_c[np.ix_(ri, ci)]
            except Exception as e:
                logging.warning(f"Solar-zenith correction unavailable ({e}); skipping.")
                mu0 = None

        if mu0 is not None:
            refl = L / np.clip(mu0, 0.10, None)
        else:
            # No SZA correction available: robustly rescale raw radiance so the scene
            # isn't crushed dark (min-max on the 2nd/98th percentile).
            logging.warning("SEVIRI visible: no solar-zenith correction; using percentile stretch.")
            finite0 = np.isfinite(L)
            lo = np.nanpercentile(L[finite0], 2) if finite0.any() else 0.0
            hi = np.nanpercentile(L[finite0], 98) if finite0.any() else 1.0
            refl = (L - lo) / (hi - lo + 1e-8)
        try:
            _f = np.isfinite(L); _rf = np.isfinite(refl)
            logging.info(f"VIS DEBUG: L range [{np.nanmin(L[_f]):.4g},{np.nanmax(L[_f]):.4g}] "
                         f"p50={np.nanpercentile(L[_f],50):.4g} p99={np.nanpercentile(L[_f],99):.4g} | "
                         f"refl p50={np.nanpercentile(refl[_rf],50):.4g} "
                         f"p95={np.nanpercentile(refl[_rf],95):.4g} p99={np.nanpercentile(refl[_rf],99):.4g} | "
                         f"mu0={'set' if mu0 is not None else 'NONE'}")
        except Exception as _e:
            logging.info(f"VIS DEBUG failed: {_e}")

        # --- FIXED white point => identical brightness across every frame ---
        # Run one bright midday frame, read the logged p99 below, paste it into
        # VIS_WHITE. Until you do, it falls back to per-frame p99 (works, mild flicker).
        VIS_WHITE = None        # e.g. 0.85  <-- set me once from the log line below
        finite = np.isfinite(refl)
        # Use p95 of the LIT scene (not p99 of everything) so night/dark pixels don't
        # drag the white point down and darken the whole frame; stronger gamma (0.45).
        lit = refl[finite & (refl > 0.02)]
        p95 = np.nanpercentile(lit, 95) if lit.size > 100 else (
              np.nanpercentile(refl[finite], 99) if finite.any() else 1.0)
        logging.info(f"VIS white point (paste into VIS_WHITE): {p95:.4f}")
        white = VIS_WHITE if VIS_WHITE is not None else max(0.15, p95)

        arr_plot = np.clip(refl / (white + 1e-8), 0.0, 1.0) ** 0.45   # brighter stretch

        cmap = 'gray'
        norm = Normalize(vmin=0.0, vmax=1.0)
        cbar_ticks = np.linspace(0.0, 1.0, 6)
        cbar_ticklabels = [f'{t:.1f}' for t in cbar_ticks]
        colorbar_label = "Reflectance (normalized)"
    elif is_ir_channel or is_wv_channel:
        
        # --- THE FIX: PLANCK CALIBRATION ---
        # Data Tailor outputs Radiance (0 to ~150). FrostByte needs Celsius.
        # Per-channel coefficients live in SEVIRI_PLANCK (IR_108/WV_062 unchanged).
        if np.nanmax(arr) < 200:
            logging.info(f"Converting raw SEVIRI Radiance to Celsius via Planck function ({channel})...")
            arr_plot = _seviri_planck_bt_k(arr, channel) - 273.15
        else:
            arr_plot = arr - 273.15 if units_str.lower().startswith('k') else arr
        # -----------------------------------

        if bd and is_ir_channel:
            # Dvorak "BD" enhanced-IR curve on IR_108: a stepped GRAYSCALE with the
            # classic recurring gray rings (incl. the black -64..-70 C and white
            # -70..-76 C bands) so eyewall cold-top structure reads as concentric
            # rings. Same discrete curve the GOES/AHI floaters use (plot_goes) so a
            # Meteosat Dvorak floater matches its GOES sibling exactly.
            from matplotlib.colors import ListedColormap
            bd_bounds = np.array([-110, -84, -80, -76, -70, -64, -54, -42, -31, 9, 30, 40],
                                 dtype=float)                      # cold -> warm
            bd_grays = [0.00, 0.30, 0.55, 1.00, 0.00, 0.80, 0.55, 0.30, 0.62, 0.30, 0.00]
            cmap = ListedColormap([(g, g, g) for g in bd_grays])
            norm = BoundaryNorm(bd_bounds, cmap.N)
            levels = bd_bounds
            colorbar_label = "Dvorak BD  Temp (°C)"
            cbar_ticks = np.array([-84, -80, -76, -70, -64, -54, -42, -31, 9, 30])
            cbar_ticklabels = [str(int(t)) for t in cbar_ticks]
        elif channel == 'IR_097':
            # Ozone 9.7um: fixed range so dynamics (lows/jet streaks = warm
            # anomalies in total-ozone-rich air) pop; matches the GOES Ch12 look.
            levels = np.linspace(-85, 5, 19)
            norm = BoundaryNorm(levels, 256, extend='both')
            cmap = 'turbo_r'
            colorbar_label = "9.7µm Temp (°C)"
            cbar_ticks = None
            cbar_ticklabels = None
        elif is_ir_channel:
            levels = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 26, 56])
            C_WHITE = (1.0, 1.0, 1.0)
            C_BLACK = (0.0, 0.0, 0.0)
            C_RED = (1.0, 0.0, 0.0)
            C_ORANGE = (1.0, 0.5, 0.0)
            C_GREEN = (0.0, 1.0, 0.0)
            C_BLUE = (0.0, 0.0, 1.0)
            C_PURPLE = (0.5, 0.0, 0.5)
            C_LGRAY = (0.7, 0.7, 0.7)
            node_levels_stable = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 25.999, 26, 56])
            node_colors_stable = [
                C_WHITE, C_BLACK, C_RED, C_ORANGE, C_GREEN, C_BLUE, C_PURPLE, C_WHITE, C_BLACK, C_LGRAY, C_BLACK
            ]
            vmin_data = node_levels_stable.min()
            vmax_data = node_levels_stable.max()
            span = vmax_data - vmin_data
            normalized_nodes = (node_levels_stable - vmin_data) / span
            normalized_nodes[0] = 0.0
            normalized_nodes[-1] = 1.0
            cmap_data = list(zip(normalized_nodes, node_colors_stable))
            cmap = LinearSegmentedColormap.from_list('custom_ir_cmap', cmap_data)
            norm = Normalize(vmin=levels.min(), vmax=levels.max())
            colorbar_label = "Temp (°C)"
            
            cbar_ticks = np.array([-110, -75, -65, -55, -45, -28, -15, 26, 56])
            cbar_ticklabels = [str(int(l)) for l in cbar_ticks]
        elif is_wv_channel:
            # WV_073 wears the lower band's enhancement; WV_062 keeps the one
            # this map has always drawn it in (fb_wv)
            levels, cmap, norm = fb_wv.palette(10 if channel == 'WV_073' else 9)
            colorbar_label = "Temp (°C)"
            cbar_ticks = np.sort(levels)
            cbar_ticklabels = fb_wv.tick_labels(cbar_ticks)
    else:
        arr_plot = arr - 273.15 if units_str.lower().startswith('k') else arr
        levels = np.linspace(-70, 10, 17)
        norm = BoundaryNorm(levels, 256, extend='both')
        cmap = 'magma_r'
        colorbar_label = "Temp (°C)" if units_str.lower().startswith('k') else units_str
        cbar_ticks = None
        cbar_ticklabels = None
    
    # Honor the file's row order: the Data Tailor netCDF is SEVIRI native scan
    # order (row 0 = SOUTH, ascending y coords), so it needs origin='lower' --
    # a hardcoded 'upper' renders the whole disk N-S MIRRORED (which slips by
    # visually: mirrored ocean cloud fields look plausible over a small crop).
    # Fall back to 'upper' only when there's no y coord to consult.
    _y_coord = ds['y'].values if 'y' in getattr(ds, 'coords', {}) else None
    _origin = 'lower' if (_y_coord is not None and len(_y_coord) > 1
                          and _y_coord[0] < _y_coord[-1]) else 'upper'
    mesh = ax.imshow(arr_plot, origin=_origin, extent=img_extent,
                     transform=proj, cmap=cmap, norm=norm, interpolation='none')
    # What the strip will say this is sampled at -- read off the blit, so a
    # Data Tailor crop that came back coarser than SEVIRI's 3 km says so.
    _res = res_note(grid_res_km(img_extent[1] - img_extent[0],
                                np.asarray(arr_plot).shape[1]))

    _add_frost_map_features(ax, res='50m', wv=is_wv_channel)
    
    if custom_extent:
        ax.set_extent(custom_extent, crs=ccrs.PlateCarree())
        # title_region is set only for storm floaters (fixed sectors leave it None);
        # square their box in projected space so an off-nadir Meteosat floater isn't
        # a portrait rectangle, matching the GOES/Himawari floaters.
        if title_region:
            _square_axes_extent(ax)
        # Extent is final -- counties self-gate, so a Europe/Africa Meteosat
        # crop is a no-op and only a westward floater reaching PR draws them.
        _add_counties(ax)
    else:
        ax.set_global()

    gl = ax.gridlines(draw_labels=True,
                      color=GRIDLINE_COLOR, linestyle='--', alpha=0.4, zorder=10, linewidth=1.0,
                      xlocs=range(-180, 181, 10), ylocs=range(-90, 91, 10))
    gl.top_labels = False
    gl.right_labels = False
    _dedupe_gridliner_labels(gl)   # kill the doubled lat labels on the geostationary crop

    gl.xlabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}
    gl.ylabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}

    # Storm floater marker + label (invest = cyan ring, cyclone = red star), same
    # style/layer as the GeoColor floater so a Meteosat IR/WV floater matches its
    # GOES/Himawari siblings. Only drawn when the caller passes a storm fix.
    if storm is not None:
        try:
            slon = storm['lon'] if storm['lon'] <= 180 else storm['lon'] - 360
            color = '#00E5FF' if storm.get('kind') == 'invest' else '#FF4D2A'
            marker = 'o' if storm.get('kind') == 'invest' else '*'
            ax.scatter(slon, storm['lat'], s=(160 if storm.get('kind') == 'invest' else 300),
                       facecolors='none' if storm.get('kind') == 'invest' else color,
                       edgecolors=color, linewidths=2.2, marker=marker,
                       transform=ccrs.PlateCarree(), zorder=11)
            ax.text(slon, storm['lat'] - 1.4, _him_storm_label(storm), color='white',
                    fontsize=12, fontweight='bold', ha='center', va='top',
                    path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=12)
        except Exception as e:
            logging.warning(f"SEVIRI floater storm marker draw failed: {e}")

    # --- Dynamic Professional Titles ---
    # Honest sub-satellite longitude (IODC is Meteosat-9 at 45.5E since 2022; a
    # floater passes that, older regional maps still pass 41.5 -- show what's used).
    sat_name = f"Meteosat IODC ({central_lon:g}°E)" if central_lon > 10 else "Meteosat 0°"

    if title_region:                 # storm floater: "<name> floater"
        region_display = title_region
    else:
        region_display = region.replace('_', ' ').title()
        if region in ('eumetsat_fd', 'africa', 'iodc', 'iodc_fd'):
            region_display = "Full Disk"

    channel_display_map = {
        'VIS006': 'Visible (0.64µm)',
        'VIS008': 'Visible (0.81µm)',
        'IR_016': 'Snow/Ice (1.6µm)',
        'WV_062': 'Water Vapor (6.2µm)',
        'WV_073': 'Water Vapor (7.3µm)',
        'IR_039': 'Shortwave IR (3.9µm)',
        'IR_097': 'Ozone (9.7µm)',
        'IR_108': 'Infrared (10.8µm)',
        'IR_120': 'Infrared (12.0µm)',
    }
    if rgb is not None and rgb_label:
        nice_channel = rgb_label
    elif bd:
        nice_channel = 'Dvorak BD-Enhanced IR (10.8µm)'
    else:
        nice_channel = channel_display_map.get(channel, channel)

    title_top = f"{sat_name} {region_display} | {nice_channel}"
    title_bottom = timestamp_str if timestamp_str else ""

    _style_map_frame(ax)
    # Every plot_seviri frame IS EUMETSAT imagery -> license para. 6 attribution.
    _frost_title_header(ax, title_top, title_bottom, box=frost_image_box(ax),
                        attribution=eumetsat_credit(), databar=False)
    
    fig.canvas.draw()
    pos = ax.get_position()
    cax = fig.add_axes([pos.x0, pos.y0 - 0.06, pos.width, 0.025])

    if rgb is not None:
        # RGB composites: dual colorbars for the Sandwich, scene-color swatch
        # key otherwise (see _draw_rgb_scale). A two-row swatch key reports the
        # extra depth it hung below the strip; the bbox grows to keep it.
        _rgb_extra = _draw_rgb_scale(fig, cax, rgb_recipe, text_outline,
                                     caption=rgb_caption) or 0.0
    else:
        _rgb_extra = 0.0
        cbar = fig.colorbar(mesh, cax=cax, orientation='horizontal', extend='both')

        if cbar_ticks is not None:
            cbar.set_ticks(cbar_ticks)
            cbar.set_ticklabels(cbar_ticklabels)

        cbar.set_label(colorbar_label, color=GLASS_ACCENT, path_effects=text_outline, weight='bold', fontsize=12)
        cbar.ax.tick_params(labelcolor='white', labelsize=10)
        cbar.outline.set_edgecolor(GLASS_ACCENT)
        cbar.outline.set_linewidth(1.8)
        for t in cbar.ax.get_xticklabels():
            t.set_path_effects(text_outline)
            t.set_fontweight('bold')

    from matplotlib.transforms import Bbox
    fw, fh = fig.get_size_inches()
    custom_bbox = Bbox.from_extents(
        (pos.x0 * fw) - FROST_PAD_L_IN,
        ((pos.y0 - 0.06 - _rgb_extra * 0.025) * fh) - 0.5,
        (pos.x1 * fw) + FROST_PAD_R_IN,
        (pos.y1 * fh) + frost_header_top_in(fig)
    )

    save_product(fig, ax, title_top, title_bottom, output_path_preview,
                 archive=output_path_archive, bbox=custom_bbox, res=_res)
    plt.close(fig)

# --- GOES/Himawari Utility Functions ---

# --- GOES operational -> on-orbit-standby fallback chains --------------------
# Each side tries its operational bird first, then the parked standby. The
# standbys are COLD today (GOES-16 last published 2025-04-07, GOES-17
# 2023-01-10 -- checked 2026-07-16), so the fallback is a no-op until NOAA
# actually reactivates one (the GOES-19 outage playbook): the moment data
# starts flowing into the standby's own bucket, every S3 fetch here heals
# automatically. Pin/override with FROSTBYTE_GOES_EAST / FROSTBYTE_GOES_WEST
# (e.g. =16 to force GOES-16 first during a messy mid-swap).
GOES_BUCKET_CHAIN = {
    'east': [('noaa-goes19', '19'), ('noaa-goes16', '16')],
    'west': [('noaa-goes18', '18'), ('noaa-goes17', '17')],
}


def _goes_bucket_chain(satellite_name):
    """Ordered [(bucket, sat_id), ...] to try for this side ('goes/east'-style
    names, 'east'/'west', or a COMPOSITE_BIRDS key all work)."""
    side = 'east' if 'east' in str(satellite_name).lower() else 'west'
    chain = list(GOES_BUCKET_CHAIN[side])
    # Accept '16', 'G16', 'goes-16', 'noaa-goes16', ... -- digits identify the bird.
    pin = ''.join(ch for ch in os.environ.get(f"FROSTBYTE_GOES_{side.upper()}", "")
                  if ch.isdigit())
    if pin:
        chain.sort(key=lambda bs: bs[1] != pin)   # pinned sat_id first, rest keep order
    return chain


def _goes_s3_latest(satellite_name, dirname, prefix_fmt, frame_offset=0, min_lookback=18):
    """Locate the offset-th newest ABI file on S3, trying the operational bird
    then its standby. dirname is the product directory (e.g. 'ABI-L2-MCMIPC');
    prefix_fmt is the filename prefix with a '{sat}' placeholder (e.g.
    'OR_ABI-L2-CMIPC-M6C13_G{sat}_'). Returns (url, bucket, sat_id, is_backup).
    Raises RuntimeError naming every bucket tried when nothing is found."""
    if not S3FS_AVAILABLE:
        raise ImportError("s3fs required for S3 data. Run 'pip install s3fs'")
    fs = s3fs.S3FileSystem(anon=True)
    now_utc = dt.now(timezone.utc)
    lookback = max(min_lookback, (frame_offset + 2) * 2)
    chain = _goes_bucket_chain(satellite_name)
    tried = []
    for k, (bucket, sat_id) in enumerate(chain):
        base_path = f"{bucket}/{dirname}"
        prefix = prefix_fmt.format(sat=sat_id)
        seen = set(); recent_dirs = []
        for attempt in range(lookback):
            current_time = now_utc - timedelta(minutes=attempt * 10)
            s3_dir = (f"{base_path}/{current_time.year}/"
                      f"{current_time.timetuple().tm_yday:03d}/{current_time.hour:02d}/")
            if s3_dir not in seen:
                seen.add(s3_dir); recent_dirs.append(s3_dir)
        all_files = []
        for s3_dir in recent_dirs:
            try:
                # s3fs.S3FileSystem(anon=True) is a process-wide SINGLETON and its
                # directory listing cache is keyed by directory and never expires,
                # which bites two ways here: (1) a prior prefix-scoped glob caches a
                # PARTIAL listing for this dir -- e.g. the meso-1 CMIPM1 files -- so a
                # sibling prefix in the SAME dir (meso-2 CMIPM2, or a different
                # channel) then reads back empty; (2) in a long-lived process (the
                # GUI) the cached listing goes stale so we keep serving the same
                # "newest" frame forever. Drop this dir's cache first so every lookup
                # re-lists against the true current S3 contents.
                fs.invalidate_cache(s3_dir)
                hits = fs.glob(f"{s3_dir}{prefix}*.nc")
                if hits:
                    all_files.extend(hits)
            except Exception:
                pass
        all_files = sorted(set(all_files), reverse=True)  # newest first
        if frame_offset < len(all_files):
            url = f"s3://{all_files[frame_offset]}"
            if k > 0:
                logging.warning(f"GOES fallback: {tried[0]} had no {dirname} data in the "
                                f"lookback window; serving from STANDBY {bucket} (G{sat_id}).")
            logging.info(f"Found GOES S3 file (offset {frame_offset}): {url}")
            return url, bucket, sat_id, k > 0
        tried.append(bucket)
        if k + 1 < len(chain):
            logging.warning(f"No {dirname} files in {bucket} (last {lookback * 10} min); "
                            f"trying standby bucket {chain[k + 1][0]}...")
    raise RuntimeError(
        f"Failed to find GOES {dirname} file at offset {frame_offset} -- tried "
        f"{' then '.join(tried)} (operational + on-orbit standby). If this is an "
        f"outage, check https://www.ospo.noaa.gov/operations/messages.html")


def live_meso_sectors(satellite_name, offset=0):
    """Resolve where a GOES side's two mesoscale sectors are RIGHT NOW.

    Meso-1/Meso-2 are 1000-km fixed-grid boxes NOAA repositions to chase active
    weather, so their location changes hour to hour -- this reads the newest
    ABI-L2-CMIPM C13 header off S3 for each and reconstructs the actual (tilted,
    off-nadir) footprint from the fixed-grid projection, NOT the stretched
    lat/lon bounding box in the file attrs.

    Returns {'meso1': info, 'meso2': info}; each info is
        {'available': bool, 'center': (lat, lon), 'corners': [(lon, lat) x4],
         'box': [W, E, S, N], 'valid': 'HH:MMZ', 'sat_id': '19'}.
    'available' is False for a sector with no file in the lookback window (a side
    sometimes runs a single meso, or parks both on one target)."""
    import re
    import pyproj
    out = {}
    for m in (1, 2):
        key = f"meso{m}"
        try:
            url, _bucket, sat_id, _bk = _goes_s3_latest(
                satellite_name, "ABI-L2-CMIPM",
                f"OR_ABI-L2-CMIPM{m}-M6C13_G{{sat}}_", frame_offset=offset)
        except RuntimeError:
            out[key] = {"available": False}
            continue
        fs = s3fs.S3FileSystem(anon=True)
        # The dataset closes INSIDE the file's with-block: left open, its
        # h5py handle outlived the S3 file object it reads through, and
        # whichever teardown reached it last -- GC, or HDF5's own atexit
        # after the interpreter was gone -- closed it through a dead Python.
        with fs.open(url, "rb", cache_type=GOES_S3_CACHE_TYPE) as f, \
                xr.open_dataset(f, engine="h5netcdf") as ds:
            gip = ds["goes_imager_projection"]
            H = float(gip.perspective_point_height)
            lon0 = float(gip.longitude_of_projection_origin)
            sweep = str(getattr(gip, "sweep_angle_axis", "x"))
            a = float(gip.semi_major_axis); b = float(gip.semi_minor_axis)
            x0, x1 = float(ds.x.min()) * H, float(ds.x.max()) * H
            y0, y1 = float(ds.y.min()) * H, float(ds.y.max()) * H
            att = ds["geospatial_lat_lon_extent"].attrs
            clat = float(att["geospatial_lat_center"])
            clon = float(att["geospatial_lon_center"])
        proj = pyproj.Proj(proj="geos", h=H, lon_0=lon0, sweep=sweep, a=a, b=b)
        ring_xy = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]   # SW, SE, NE, NW
        corners = []
        for xm, ym in ring_xy:
            lo, la = proj(xm, ym, inverse=True)
            if not (np.isfinite(lo) and np.isfinite(la)):
                lo, la = clon, clat        # limb-clipped corner -> fall back to center
            corners.append((lo, la))
        los = [c[0] for c in corners]; las = [c[1] for c in corners]
        mm = re.search(r"_s\d{7}(\d{2})(\d{2})", url.split("/")[-1])
        out[key] = {
            "available": True,
            "center": (clat, clon),
            "corners": corners,
            "box": [min(los), max(los), min(las), max(las)],
            "valid": f"{mm.group(1)}:{mm.group(2)}Z" if mm else "",
            "sat_id": sat_id,
        }
    return out


def get_latest_goes_file(satellite_name, scan_area, product_name, channel, offset=0):
    """
    Finds an available file for a GOES product from the Unidata THREDDS catalog.
    offset=0 -> newest; offset=k -> k-th most recent (used for animation frames).
    """
    base_url = "https://thredds.ucar.edu/thredds/catalog/satellite/"
    channel_catalog_url = f"{base_url}{satellite_name}/products/{product_name}/{scan_area}/Channel{channel}/catalog.xml"
    current_catalog_url = channel_catalog_url.replace('/catalog.xml', '/current/catalog.xml')
    logging.info(f"Checking current catalog: {current_catalog_url}")
    
    max_attempts = 3
    for attempt in range(max_attempts):
        try:
            date_cat = TDSCatalog(current_catalog_url)
            if not date_cat.datasets:
                raise ValueError("No datasets found in current catalog")
            datasets = sorted(list(date_cat.datasets.values()), key=lambda ds: ds.name)
            if offset >= len(datasets):
                raise RuntimeError(f"Requested frame offset {offset} but only {len(datasets)} datasets in catalog.")
            latest_file_ds = datasets[-1 - offset]
            return latest_file_ds.access_urls['OPeNDAP']
        except Exception as e:
            logging.warning(f"Couldn't reach the image server "
                            f"(try {attempt + 1} of {max_attempts}): {e}")
            if attempt < max_attempts - 1:
                time.sleep(5) 
            else:
                logging.error(f"Couldn't reach the image server or find "
                              f"the latest image: {e}")
                raise RuntimeError(f"Failed to find latest file in current catalog at {current_catalog_url}: {e}")

def get_latest_goes_fd_file(satellite_name, channel_str, max_attempts=18, offset=0):
    """Newest full-disk CMIP file for a side, with the operational->standby
    fallback chain (see _goes_s3_latest)."""
    url, _bucket, _sid, _backup = _goes_s3_latest(
        satellite_name, 'ABI-L2-CMIPF',
        f"OR_ABI-L2-CMIPF-M6C{channel_str}_G{{sat}}_",
        frame_offset=offset, min_lookback=max_attempts)
    return url

def get_latest_glm_file(satellite_name, region_type, max_attempts=18):
    """
    Finds the latest available GLM L2 LCFA file from NOAA AWS S3 bucket.
    """
    if "goes" not in satellite_name:
        logging.warning(f"GLM is only available for GOES satellites, not {satellite_name}")
        return None
    if not S3FS_AVAILABLE:
        logging.warning("The s3fs package is missing from this install, so "
                        "lightning data is unavailable (pip install s3fs).")
        return None
    if 'east' in satellite_name.lower():
        bucket = 'noaa-goes19'
        sat_id = '19'
    else:
        bucket = 'noaa-goes18'
        sat_id = '18'

    fs = s3fs.S3FileSystem(anon=True)
    base_path = f"{bucket}/GLM-L2-LCFA"
    now_utc = dt.now(timezone.utc)
    prefix = f"OR_GLM-L2-LCFA_G{sat_id}_"

    recent_dirs = []
    for attempt in range(max_attempts):
        current_time = now_utc - timedelta(seconds=attempt * 20)
        year = current_time.year
        doy = current_time.timetuple().tm_yday
        hh = current_time.strftime('%H')
        s3_dir = f"{base_path}/{year}/{doy:03d}/{hh}/"
        recent_dirs.append(s3_dir)
    
    for s3_dir in recent_dirs:
        logging.info(f"Checking GLM S3 path: {s3_dir}")
        try:
            files = fs.glob(f"{s3_dir}{prefix}*.nc")
            if files:
                files.sort(reverse=True)
                latest_file = files[0]
                logging.info(f"Found GLM file: s3://{latest_file}")
                return f"s3://{latest_file}"
        except Exception as e:
            logging.warning(f"Error accessing GLM S3 path: {e}")

    logging.error(f"Failed to find GLM file after checking {max_attempts} paths.")
    return None

# --- Time-windowed GLM (animation-safe) --------------------------------------
# Instead of "latest granule" (which stamps identical lightning on every
# animation frame), fetch every ~20 s LCFA granule inside a window ENDING at the
# frame's ABI scan time. Flashes are then age-binned (GLM_AGE_BIN_SEC) and
# colored purple (earliest) -> red (mid) -> yellow (latest) in plot_goes.
GLM_WINDOW_SEC = 300   # accumulate 5 min of flashes leading up to each scan
GLM_AGE_BIN_SEC = 5    # flash-age color quantization (seconds)

def _glm_bucket(satellite_name):
    if 'east' in satellite_name.lower():
        return 'noaa-goes19', '19'
    return 'noaa-goes18', '18'

def get_glm_files_window(satellite_name, end_dt, window_seconds=GLM_WINDOW_SEC):
    """
    Return s3:// URLs of every GLM L2 LCFA granule whose start time falls in
    [end_dt - window_seconds - 20s, end_dt], sorted oldest -> newest.
    end_dt must be a timezone-aware UTC datetime (the frame's ABI scan time).
    """
    if "goes" not in satellite_name:
        logging.warning(f"GLM is only available for GOES satellites, not {satellite_name}")
        return []
    if not S3FS_AVAILABLE:
        logging.warning("The s3fs package is missing from this install, so "
                        "lightning data is unavailable (pip install s3fs).")
        return []

    fs = s3fs.S3FileSystem(anon=True)
    import re
    stamp_re = re.compile(r"_s(\d{13})\d?_")   # _sYYYYDDDHHMMSSt_

    # 20 s of slop at the front so the granule straddling the window start is kept.
    win_start = end_dt - timedelta(seconds=window_seconds + 20)

    # Operational bird first, then the standby -- so lightning follows the same
    # fallback the ABI imagery takes during an outage/swap.
    for k, (bucket, sat_id) in enumerate(_goes_bucket_chain(satellite_name)):
        base_path = f"{bucket}/GLM-L2-LCFA"
        prefix = f"OR_GLM-L2-LCFA_G{sat_id}_"

        # Hour directories covering the window (usually 1, sometimes 2).
        hour_dirs, cursor = [], win_start.replace(minute=0, second=0, microsecond=0)
        while cursor <= end_dt:
            hour_dirs.append(f"{base_path}/{cursor.year}/{cursor.timetuple().tm_yday:03d}/{cursor:%H}/")
            cursor += timedelta(hours=1)

        hits = []
        for s3_dir in hour_dirs:
            try:
                for f in fs.glob(f"{s3_dir}{prefix}*.nc"):
                    m = stamp_re.search(os.path.basename(f))
                    if not m:
                        continue
                    g_start = dt.strptime(m.group(1), "%Y%j%H%M%S").replace(tzinfo=timezone.utc)
                    if win_start <= g_start <= end_dt:
                        hits.append((g_start, f))
            except Exception as e:
                logging.warning(f"Error accessing GLM S3 path {s3_dir}: {e}")

        if hits:
            if k > 0:
                logging.warning(f"GLM fallback: serving flashes from STANDBY {bucket} (G{sat_id}).")
            hits.sort(key=lambda t: t[0])
            urls = [f"s3://{f}" for _, f in hits]
            logging.info(f"GLM window {window_seconds}s ending {end_dt:%H:%M:%S}Z -> {len(urls)} granule(s).")
            return urls

    logging.info(f"GLM window {window_seconds}s ending {end_dt:%H:%M:%S}Z -> 0 granules on any bird.")
    return []

def load_glm_flashes(glm_urls, end_dt, window_seconds=GLM_WINDOW_SEC):
    """
    Open the windowed granules and return a dict:
        {'lon','lat','time' (datetime64[ns]), 'end' (np.datetime64), 'window' (s)}
    Flashes outside [end - window, end] are dropped; quality-flagged flashes are
    dropped when the flag variable is present. Returns None if nothing usable.
    """
    if not glm_urls:
        return None
    fs = s3fs.S3FileSystem(anon=True)
    lons, lats, times = [], [], []
    for url in glm_urls:
        try:
            # Closed by the with, error path included: a granule that raised
            # mid-read used to skip g.close() and leave its h5py handle for
            # HDF5's atexit, which closes it through a finalized interpreter.
            with fs.open(url[5:], 'rb') as f, \
                    xr.open_dataset(f, engine='h5netcdf') as g:
                lo = np.asarray(g['flash_lon'].values, dtype=float)
                la = np.asarray(g['flash_lat'].values, dtype=float)
                tt = np.asarray(g['flash_time_offset_of_first_event'].values)
                if 'flash_quality_flag' in g:
                    try:
                        good = np.asarray(g['flash_quality_flag'].values) == 0
                        lo, la, tt = lo[good], la[good], tt[good]
                    except Exception:
                        pass
            lons.append(lo); lats.append(la); times.append(tt)
        except Exception as e:
            logging.warning(f"Failed to open GLM granule {url}: {e}")
    if not lons:
        return None

    lon = np.concatenate(lons); lat = np.concatenate(lats)
    t = np.concatenate(times).astype('datetime64[ns]')
    end_np = np.datetime64(end_dt.replace(tzinfo=None), 'ns')
    win_np = np.timedelta64(int(window_seconds), 's')
    keep = (t <= end_np) & (t >= end_np - win_np) & np.isfinite(lon) & np.isfinite(lat)
    if not np.any(keep):
        return None
    logging.info(f"GLM flashes in window: {int(keep.sum())}")
    return {'lon': lon[keep], 'lat': lat[keep], 'time': t[keep],
            'end': end_np, 'window': float(window_seconds)}

# ---------------------------------------------------------------------------
# Himawari-9 L2 ISatSS (GOES-format netCDF) loader. The AWS L1b path serves raw
# HSD .DAT.bz2 (needs satpy) -- unusable here. The ISatSS product is tiled netCDF
# with 'Sectorized_CMI' brightness temperature, standard geostationary projection
# (140.7E, sweep y), channels in ABI numbering (M1C09=6.94um WV, M1C14=11.24um IR).
# We glob the newest slot's tiles for the requested channel and mosaic them into
# one full-disk array + geostationary extent that plot_goes can color.
# ---------------------------------------------------------------------------
HIMAWARI_ISATSS_BUCKET = "noaa-himawari9/AHI-L2-FLDK-ISatSS"
# The upper and lower water-vapor bands (product codes 8 and 10, ABI and AHI
# numbering alike): title words plot_goes keys its enhancement on (fb_wv).
_WV_BAND_TAGS = {8: "Upper-Level WV (6.2\u00b5m)", 10: "Lower-Level WV (7.3\u00b5m)"}
# product_code -> (ISatSS channel token, human wavelength). Tokens follow NATIVE
# AHI band numbering (M1C03=0.64um vis, M1C09=6.9um WV, M1C13=10.4, M1C14=11.2).
HIMAWARI_ISATSS_CHAN = {2: ("M1C03", "0.64\u00b5m"), 9: ("M1C09", "6.9\u00b5m"), 14: ("M1C14", "11.2\u00b5m"),
                        # the upper and lower WV bands, for weather_maps' 500wvup / 500wvlo
                        8: ("M1C08", "6.2\u00b5m"), 10: ("M1C10", "7.3\u00b5m"),
                        13: ("M1C13", "10.4\u00b5m"), 114: ("M1C14", "11.2\u00b5m"),  # 114 = Dvorak BD IR
                        5: ("M1C05", "1.6\u00b5m"),   # Snow/Ice (reflective)
                        6: ("M1C06", "2.3\u00b5m"),   # Cloud Particle Size (reflective)
                        12: ("M1C12", "9.6\u00b5m")}  # Ozone
# ISatSS product codes whose values are TOA reflectance (0-1), not brightness temp.
HIMAWARI_ISATSS_REFLECTIVE = (2, 5, 6)
# ISatSS reflective channel TOKENS (for the RGB loader): native AHI B01-B06.
_ISATSS_REFL_TOKENS = ('M1C01', 'M1C02', 'M1C03', 'M1C04', 'M1C05', 'M1C06')
# Native tile resolution per channel (scene token HFD-005/010/020 = 0.5/1/2 km):
# used to stride fine-channel tiles down toward the common 2 km RGB grid at parse
# time, so the 0.5 km visible mosaic never materializes at full size.
_ISATSS_TILE_STRIDE = {'M1C03': 4, 'M1C01': 2, 'M1C02': 2, 'M1C04': 2}

def get_latest_himawari_isatss_tiles(product_code, max_retries=18, offset=0):
    """Return (list_of_tile_s3_urls, timeslot_dt) for the requested channel at the
    newest *fully-posted* 10-min slot.

    ISatSS uploads a slot's ~88 full-disk tiles progressively over ~2-3 min, so the
    freshest slot's directory can already exist (stamping a valid timestamp) while
    only a partial tile set has landed. A partial mosaic can miss the requested
    sector entirely -- which renders a blank map while the run still reports success.
    We therefore self-calibrate the full-disk tile count from the older (always
    complete) slots and skip any newest slot that hasn't reached it. Walks back for
    offset (animation frames)."""
    if not S3FS_AVAILABLE:
        raise ImportError("s3fs required for Himawari ISatSS data (pip install s3fs).")
    if product_code not in HIMAWARI_ISATSS_CHAN:
        raise ValueError(f"No ISatSS channel for product_code {product_code} "
                         f"(have {sorted(HIMAWARI_ISATSS_CHAN)}).")
    chan = HIMAWARI_ISATSS_CHAN[product_code][0]
    fs = s3fs.S3FileSystem(anon=True)
    now_utc = dt.now(timezone.utc)
    lookback = max(max_retries, offset + 6)
    # Collect existing slots (newest first). Stop once we have the requested frame
    # plus one older slot as a completeness reference -- older slots are always fully
    # posted, so offset=0 costs ~2 listings in the common case.
    slots = []
    for i in range(lookback):
        t = now_utc - timedelta(minutes=i * 10)
        t = t.replace(minute=(t.minute // 10) * 10, second=0, microsecond=0)
        slot = f"{HIMAWARI_ISATSS_BUCKET}/{t:%Y/%m/%d/%H%M}"
        try:
            fs.invalidate_cache(slot)   # a fresh slot may be partially cached from a prior glob
            tiles = fs.glob(f"{slot}/*{chan}*.nc")
        except Exception as e:
            logging.error(f"ISatSS S3 access error at {slot}: {e}")
            continue
        if tiles:
            slots.append((t, [f"s3://{u}" for u in tiles]))
            if len(slots) >= offset + 2:
                break
    if not slots:
        raise RuntimeError(f"No Himawari ISatSS {chan} tiles found (looked back {lookback*10} min).")
    full = max(len(u) for _, u in slots)          # complete full-disk count (older slots hit this)
    complete = [(t, u) for (t, u) in slots if len(u) >= full]
    if len(complete) <= offset:                   # not enough complete slots: degrade gracefully
        complete = slots
    t, urls = complete[min(offset, len(complete) - 1)]
    if slots[0][0] != t:
        logging.info(f"Himawari ISatSS {chan}: newest slot {slots[0][0]:%H%M}Z partial "
                     f"({len(slots[0][1])}/{full} tiles) -- using {t:%Y-%m-%d %H%M}Z "
                     f"({len(urls)} tiles).")
    else:
        logging.info(f"Himawari ISatSS {chan}: {len(urls)} tiles @ {t:%Y-%m-%d %H%M}Z")
    return urls, t


# --- ISatSS tile geometry ------------------------------------------------------
# The full-disk tile grid is fixed: 1100 km tiles on a 10x10 layout with the 12
# off-disk corners never published -> 88 tiles, spanning the whole disk limb to
# limb (~11,000 km, +/-8.8 deg sweep). It is identical GEOGRAPHICALLY for every
# band; only pixel density differs, so a 0.5 km B03 tile carries 16x the pixels of
# the 2 km tile covering the same ground. That means a floater spanning a handful
# of tiles never needs the other ~80: for 48 frames of a 2-channel RGB it is the
# difference between ~15.5 GB and ~1.6 GB, and the output is pixel-identical
# because these are the same tiles that used to be mosaicked then cropped away.
#
# Extents are LEARNED from tiles as the mosaic opens them (free -- it opens them
# anyway) and persisted. A tile whose extent isn't known yet is always kept, so an
# empty or partial map degrades to the old fetch-everything behaviour instead of
# silently dropping data.
_ISATSS_PPH = 35785831.0          # perspective_point_height (m); rad*PPH -> metres
_ISATSS_TILE_MAP_PATH = _os.path.join(fb_paths.CACHE_DIR, "isatss_tile_extents.json")
_ISATSS_TILE_MAP = None           # {"HFD-020/T001": [xmin, xmax, ymin, ymax], ...}
_ISATSS_TILE_MAP_DIRTY = False


def _isatss_tile_key(url):
    """'..._HFD-020-B12-M1C13-T001_GH9_s...nc' -> 'HFD-020/T001', else None."""
    import re as _re
    m = _re.search(r'(HFD-\d+)-\w+-M1C\d+-T(\d+)_', url)
    return f"{m.group(1)}/T{m.group(2)}" if m else None


def _isatss_tile_map():
    global _ISATSS_TILE_MAP
    if _ISATSS_TILE_MAP is None:
        import json as _json
        try:
            with open(_ISATSS_TILE_MAP_PATH) as f:
                _ISATSS_TILE_MAP = _json.load(f)
        except Exception:
            _ISATSS_TILE_MAP = {}
    return _ISATSS_TILE_MAP


def _isatss_tile_map_note(url, xmin, xmax, ymin, ymax):
    """Record one tile's projection-metre extent (in memory; _flush persists)."""
    global _ISATSS_TILE_MAP_DIRTY
    k = _isatss_tile_key(url)
    if not k:
        return
    m = _isatss_tile_map()
    if k not in m:
        m[k] = [float(xmin), float(xmax), float(ymin), float(ymax)]
        _ISATSS_TILE_MAP_DIRTY = True


def _isatss_tile_map_flush():
    """Persist newly learned extents. Best-effort: a failure just means the map is
    relearned next run. Atomic publish so concurrent workers can't read a partial."""
    global _ISATSS_TILE_MAP_DIRTY
    if not _ISATSS_TILE_MAP_DIRTY:
        return
    import json as _json
    tmp = f"{_ISATSS_TILE_MAP_PATH}.part-{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(_ISATSS_TILE_MAP_PATH), exist_ok=True)
        with open(tmp, 'w') as f:
            _json.dump(_isatss_tile_map(), f)
        os.replace(tmp, _ISATSS_TILE_MAP_PATH)
        _ISATSS_TILE_MAP_DIRTY = False
    except Exception as e:
        logging.debug(f"ISatSS tile map not persisted: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass


def _lonlat_box_to_geos_xy(extent_deg, samples=41):
    """[lon_min, lon_max, lat_min, lat_max] deg -> (xmin, xmax, ymin, ymax) in AHI
    geostationary projection metres, or None if the box misses the disk entirely.
    A lat/lon box maps to a CURVED region in this projection, so sample the whole
    perimeter instead of transforming four corners (corners alone under-cover)."""
    try:
        import pyproj
    except ImportError:
        return None
    lo0, lo1, la0, la1 = [float(v) for v in extent_deg]
    try:
        tr = pyproj.Transformer.from_crs(
            "EPSG:4326",
            f"+proj=geos +lon_0={HIMAWARI_LON} +h={_ISATSS_PPH} +sweep=y "
            f"+ellps=GRS80 +units=m +no_defs", always_xy=True)
        lons = np.linspace(lo0, lo1, samples)
        lats = np.linspace(la0, la1, samples)
        px = np.concatenate([lons, lons, np.full(samples, lo0), np.full(samples, lo1)])
        py = np.concatenate([np.full(samples, la0), np.full(samples, la1), lats, lats])
        xs, ys = tr.transform(px, py)
        xs = np.asarray(xs, dtype='float64')
        ys = np.asarray(ys, dtype='float64')
        ok = np.isfinite(xs) & np.isfinite(ys)
        if not ok.any():
            return None
        return (float(xs[ok].min()), float(xs[ok].max()),
                float(ys[ok].min()), float(ys[ok].max()))
    except Exception as e:
        logging.debug(f"ISatSS extent transform failed: {e}")
        return None


def _isatss_select_tiles(urls, extent_deg, margin_km=300.0):
    """Keep only the tiles overlapping `extent_deg`, plus a margin. The perimeter
    sampling in _lonlat_box_to_geos_xy makes the projected bbox accurate even where
    a lat/lon box bows toward the limb, so margin 0 already covers the crop; 300 km
    (150 px at 2 km) is slack for regrid/interpolation at the mosaic edge. Verified
    against every margin from 0 to 1200 km: the tile union always contains the box.
    Returns (urls, note). Falls back to ALL urls whenever anything is uncertain, so
    this can only ever fetch a superset of what the render needs."""
    if not urls or not extent_deg:
        return urls, None
    box = _lonlat_box_to_geos_xy(extent_deg)
    if box is None:
        return urls, "extent off disk -- keeping all tiles"
    pad = float(margin_km) * 1000.0
    bx0, bx1, by0, by1 = box[0] - pad, box[1] + pad, box[2] - pad, box[3] + pad
    m = _isatss_tile_map()
    keep, unknown = [], 0
    for u in urls:
        k = _isatss_tile_key(u)
        e = m.get(k) if k else None
        if e is None:                      # never seen -> keep (learn it this run)
            keep.append(u)
            unknown += 1
        elif e[0] <= bx1 and e[1] >= bx0 and e[2] <= by1 and e[3] >= by0:
            keep.append(u)
    if not keep:                           # nothing matched: trust the old path
        return urls, "no tile overlap -- keeping all tiles"
    note = f"{len(keep)}/{len(urls)} tiles overlap the crop"
    if unknown:
        note += f" ({unknown} extent unknown, kept)"
    return keep, note


def _isatss_mosaic_from_urls(urls, tile_stride=1, crop_extent=None):
    """Download + mosaic ONE ISatSS channel's tiles -> (raw_mosaic, x_m, y_m).
    Values keep the file's native units (TOA reflectance 0-1 for B01-B06, BT
    Kelvin otherwise); fill/space is left untouched -- callers mask. x_m/y_m are
    geostationary PROJECTION METRES (140.7E, sweep y), y descending (north-up).
    tile_stride > 1 decimates each tile at parse time, so a fine channel (e.g.
    the 0.5 km visible feeding a 2 km RGB) never materializes at full size.

    Tiles download CONCURRENTLY (S3 GETs are I/O-bound) but parse on the main
    thread as they arrive -- h5netcdf isn't reliably thread-safe for concurrent
    opens, and freeing each tile's bytes right away keeps peak RAM low. Tiles also
    go through fb_goes_cache, so a slot fetched once is read off disk thereafter.

    `crop_extent` [lon_min, lon_max, lat_min, lat_max] restricts the fetch to the
    tiles that actually overlap it (see _isatss_select_tiles) -- the returned mosaic
    then covers only those tiles, which is all a cropped render ever reads."""
    fs = s3fs.S3FileSystem(anon=True)
    H = 35785831.0                       # perspective_point_height (m); rad*H -> metres

    # Fetch only the tiles the crop needs. Conservative by construction: anything
    # uncertain (no extent given, box off-disk, unlearned tile) keeps the tile.
    urls, _sel_note = _isatss_select_tiles(urls, crop_extent)
    if _sel_note:
        logging.info(f"ISatSS tile select: {_sel_note}")

    # Tile-level progress. 88 tiles x 2 channels per frame used to run silent for
    # minutes, which on a slow link is indistinguishable from a hang. Throttled to
    # roughly one line per 15s per channel so 12 workers don't flood the terminal,
    # and cache hits are counted separately -- a warm re-run should look obviously
    # different from a cold one. Never allowed to raise: progress must not be able
    # to break a render.
    import re as _re
    import threading as _threading
    _m = _re.search(r'(M1C\d+)', urls[0]) if urls else None
    _lbl = _m.group(1) if _m else 'ISatSS'
    _tot = len(urls)
    _prog = {'hit': 0, 'net': 0, 'mb': 0.0, 't0': time.monotonic(), 'last': 0.0}
    _plock = _threading.Lock()

    def _note(payload, was_cached):
        try:
            with _plock:
                _prog['hit' if was_cached else 'net'] += 1
                try:
                    _prog['mb'] += (os.path.getsize(payload) if isinstance(payload, str)
                                    else len(payload)) / 1048576.0
                except OSError:
                    pass
                n = _prog['hit'] + _prog['net']
                now = time.monotonic()
                if n >= _tot or now - _prog['last'] >= 15.0:
                    _prog['last'] = now
                    logging.info(
                        f"ISatSS {_lbl}: {n}/{_tot} tiles ({_prog['hit']} cached, "
                        f"{_prog['net']} fetched, {_prog['mb']:.0f} MB, "
                        f"{now - _prog['t0']:.0f}s)")
        except Exception:
            pass

    def _fetch(u):
        """Cached local path when fb_goes_cache can supply one, else raw bytes off
        S3. That module keys on the S3 object path and is satellite-agnostic, so
        ISatSS tiles ride the same on-disk mirror GOES frames use -- and an N-frame
        animation walking back through the same 10-min slots stops re-downloading
        the same ~88 tiles per channel every run. Degrades to the live read on any
        miss or failure, so a broken cache costs speed and never a render."""
        if _goes_cache is not None:
            try:
                was_cached = _goes_cache.lookup(u) is not None
                p = _goes_cache.store(u, fs=fs, min_bytes=1024)
                if p:
                    _note(p, was_cached)
                    return p
            except Exception:
                pass
        b = fs.cat_file(u)
        _note(b, False)
        return b

    s = max(1, int(tile_stride))
    tiles = []
    xs_all, ys_all = [], []              # collect coord vectors per tile
    with ThreadPoolExecutor(max_workers=min(12, len(urls) or 1)) as _ex:
        # zip against urls so each tile's own extent can be learned for the tile map
        # (_ex.map yields in URL order, so the pairing holds).
        for u, b in zip(urls, _ex.map(_fetch, urls)):
            # str -> cached file (h5netcdf reads it in place, no RAM copy of the
            # whole tile); bytes -> live S3 read, exactly as before.
            ds = xr.open_dataset(b if isinstance(b, str) else io.BytesIO(b),
                                 engine='h5netcdf')
            try:                     # closed even when a tile fails mid-read
                cmi = ds['Sectorized_CMI']
                # x/y are in microradian; NO scale/offset (confirmed). -> radians -> metres.
                _xf = ds['x'].values.astype('float64') * 1e-6 * H
                _yf = ds['y'].values.astype('float64') * 1e-6 * H
                # Learn the FULL (unstrided) extent so the map is stride-independent.
                _isatss_tile_map_note(u, _xf.min(), _xf.max(), _yf.min(), _yf.max())
                xr_ = _xf[::s]
                yr_ = _yf[::s]
                data = cmi.values[::s, ::s].astype('float32')
                tiles.append((xr_, yr_, data))
                xs_all.append(xr_); ys_all.append(yr_)
            finally:
                ds.close()
            del b
    _isatss_tile_map_flush()

    # Build the union grid from the tiles' own coordinate vectors (they're on a common
    # fixed grid, so unique-sorting the coords reconstructs the full mosaic axes).
    x_full = np.unique(np.concatenate(xs_all))
    y_full = np.unique(np.concatenate(ys_all))
    # y in these files decreases downward (north-up); keep descending for origin='upper'
    if y_full[0] < y_full[-1]:
        y_full = y_full[::-1]
    xi = {v: k for k, v in enumerate(x_full)}
    yi = {v: k for k, v in enumerate(y_full)}
    mosaic = np.full((y_full.size, x_full.size), np.nan, dtype='float32')
    for xr_, yr_, data in tiles:
        cols = [xi[v] for v in xr_]
        rows = [yi[v] for v in yr_]
        mosaic[np.ix_(rows, cols)] = data

    if s > 1:
        # Strided tiles whose widths aren't stride-multiples interleave phases in
        # the union grid, leaving coordinate lines NO tile filled. Drop any line
        # that is entirely unfilled so the downstream nearest-regrid never lands
        # on a synthetic all-NaN row/column (visible as stripes in an RGB).
        good_c = ~np.all(np.isnan(mosaic), axis=0)
        good_r = ~np.all(np.isnan(mosaic), axis=1)
        if not (good_c.all() and good_r.all()):
            mosaic = mosaic[np.ix_(good_r, good_c)]
            x_full = x_full[good_c]
            y_full = y_full[good_r]
    return mosaic, x_full, y_full


def load_himawari_isatss(product_code, offset=0, crop_extent=None):
    """Mosaic the tiled ISatSS channel into (arr_degC[y,x], extent_xy_m, timeslot_dt).
    extent_xy_m is the geostationary [xmin,xmax,ymin,ymax] in PROJECTION METRES for a
    ccrs.Geostationary(central_longitude=140.7, sweep_axis='y'). arr is deg C (NaN space)
    for emissive bands, TOA reflectance for the reflective ones (2/5/6).
    crop_extent [lon_min, lon_max, lat_min, lat_max] limits the fetch to the tiles
    overlapping that box; the returned mosaic then spans only those tiles."""
    urls, tslot = get_latest_himawari_isatss_tiles(product_code, offset=offset)
    mosaic, x_full, y_full = _isatss_mosaic_from_urls(urls, crop_extent=crop_extent)

    if product_code in HIMAWARI_ISATSS_REFLECTIVE:
        # Reflective band: TOA reflectance (0-1), not brightness temp: mask fill, keep as-is.
        mosaic[mosaic < -0.01] = np.nan
        arr = np.clip(mosaic, 0.0, 1.2)
    else:
        mosaic[mosaic < 150.0] = np.nan   # mask space/fill (valid BT ~180-320 K)
        arr = mosaic - 273.15             # K -> deg C for the IR/WV colorbars
    extent = [float(x_full.min()), float(x_full.max()),
              float(y_full.min()), float(y_full.max())]
    return arr, extent, tslot


def _nearest_index_1d(src, tgt):
    """Index of the nearest src value for each tgt value (src 1D, sorted asc or desc)."""
    src = np.asarray(src, dtype='float64'); tgt = np.asarray(tgt, dtype='float64')
    flip = src.size > 1 and src[0] > src[-1]
    s = src[::-1] if flip else src
    idx = np.clip(np.searchsorted(s, tgt), 1, s.size - 1)
    idx = idx - (np.abs(tgt - s[idx - 1]) < np.abs(tgt - s[idx]))
    if flip:
        idx = s.size - 1 - idx
    return idx.astype(np.intp)


def _isatss_rgb_slot_tiles(chan_tokens, max_retries=18, offset=0):
    """Newest 10-min ISatSS slot that is *fully posted* for EVERY requested channel.

    ISatSS uploads a slot's tiles progressively, so a slot can already list some
    tiles per channel while still incomplete; compositing a partial mosaic renders
    blank/striped output. We self-calibrate each channel's full-disk tile count from
    the older (complete) slots and skip any newest slot short of it. Returns
    ({token: [tile_urls]}, timeslot_dt); walks back for offset (animation frames)."""
    if not S3FS_AVAILABLE:
        raise ImportError("s3fs required for Himawari ISatSS data (pip install s3fs).")
    fs = s3fs.S3FileSystem(anon=True)
    now_utc = dt.now(timezone.utc)
    lookback = max(max_retries, offset + 6)
    slots = []
    for i in range(lookback):
        t = now_utc - timedelta(minutes=i * 10)
        t = t.replace(minute=(t.minute // 10) * 10, second=0, microsecond=0)
        slot = f"{HIMAWARI_ISATSS_BUCKET}/{t:%Y/%m/%d/%H%M}"
        try:
            fs.invalidate_cache(slot)   # a fresh slot may be partially cached from a prior glob
            per = {}
            for ch in chan_tokens:
                tiles = fs.glob(f"{slot}/*{ch}-*.nc")
                if not tiles:
                    per = None
                    break
                per[ch] = [f"s3://{u}" for u in tiles]
        except Exception as e:
            logging.error(f"ISatSS S3 access error at {slot}: {e}")
            continue
        if per:
            slots.append((t, per))
            if len(slots) >= offset + 2:
                break
    if not slots:
        raise RuntimeError(f"No Himawari ISatSS slot with all of {chan_tokens} "
                           f"(looked back {lookback * 10} min).")
    full = {ch: max(len(s[1][ch]) for s in slots) for ch in chan_tokens}   # complete count per channel
    def _is_complete(per):
        return all(len(per[ch]) >= full[ch] for ch in chan_tokens)
    complete = [(t, per) for (t, per) in slots if _is_complete(per)]
    if len(complete) <= offset:                   # not enough complete slots: degrade gracefully
        complete = slots
    t, per = complete[min(offset, len(complete) - 1)]
    if slots[0][0] != t:
        logging.info(f"Himawari ISatSS RGB: newest slot {slots[0][0]:%H%M}Z partial -- using "
                     f"{t:%Y-%m-%d %H%M}Z (" + ", ".join(f"{c}:{len(u)}t" for c, u in per.items()) + ")")
    else:
        logging.info(f"Himawari ISatSS RGB slot {t:%Y-%m-%d %H%M}Z: "
                     + ", ".join(f"{c}:{len(u)}t" for c, u in per.items()))
    return per, t


def load_himawari_isatss_rgb(product_code, offset=0, progress=lambda f, m: None,
                             crop_extent=None):
    """Build a multi-band RGB composite from ISatSS tiles: mosaic each recipe
    channel (fine channels tile-strided toward 2 km), nearest-regrid everything
    onto the coarsest channel's grid, then apply the AHI recipe. Returns
    (rgb[y,x,3] float, extent_xy_m, timeslot_dt) -- same frame contract as
    load_himawari_isatss so the caller wraps it identically."""
    recipe = AHI_RGB_RECIPES[int(product_code)]
    chans = list(recipe['channels'])
    per_chan_urls, tslot = _isatss_rgb_slot_tiles(chans, offset=offset)

    fields = {}
    grids = {}
    for k, ch in enumerate(chans):
        progress(0.25 + 0.35 * k / len(chans), f"Mosaicking {ch} ({k + 1}/{len(chans)})...")
        stride = _ISATSS_TILE_STRIDE.get(ch, 1)
        mosaic, x_full, y_full = _isatss_mosaic_from_urls(per_chan_urls[ch], tile_stride=stride,
                                                          crop_extent=crop_extent)
        if ch in _ISATSS_REFL_TOKENS:
            mosaic[mosaic < -0.01] = np.nan          # fill -> NaN, keep reflectance 0-1
        else:
            mosaic[mosaic < 150.0] = np.nan          # space/fill; keep BT in KELVIN
        fields[ch] = mosaic
        grids[ch] = (x_full, y_full)

    # Common grid = the coarsest channel's (2 km for every recipe here). The other
    # channels land on it by nearest-index lookup -- cheap, and exact whenever the
    # strided fine grid already coincides with the 2 km one.
    tgt_ch = min(chans, key=lambda c: grids[c][0].size)
    tgt_x, tgt_y = grids[tgt_ch]
    for ch in chans:
        if ch == tgt_ch:
            continue
        sx, sy = grids[ch]
        if sx.size == tgt_x.size and sy.size == tgt_y.size \
                and np.allclose(sx, tgt_x, rtol=0, atol=1.0) \
                and np.allclose(sy, tgt_y, rtol=0, atol=1.0):
            continue
        ix = _nearest_index_1d(sx, tgt_x)
        iy = _nearest_index_1d(sy, tgt_y)
        fields[ch] = fields[ch][np.ix_(iy, ix)]

    progress(0.62, "Compositing RGB...")
    if 'sandwich' in recipe:
        vt, it = recipe['sandwich']
        # AHI navigation per isatss_to_dataarray's projection attrs.
        mu0 = _geos_mu0_grid(tgt_x, tgt_y, 140.7, tslot,
                             satellite_height=_ISATSS_PPH, sweep='y')
        rgb = _sandwich_rgb(fields[vt], fields[it], mu0=mu0)
    else:
        rgb = _compose_rgb(recipe, fields)
    extent = [float(tgt_x.min()), float(tgt_x.max()),
              float(tgt_y.min()), float(tgt_y.max())]
    return rgb, extent, tslot



def isatss_to_dataarray(arr_degC, extent_m, tslot=None):
    """Wrap the ISatSS mosaic (deg C numpy + geostationary metre extent) as a CF-tagged
    xarray DataArray so plot_goes can consume it exactly like a GOES CMIP array."""
    ny, nx = arr_degC.shape
    x = np.linspace(extent_m[0], extent_m[1], nx)
    y = np.linspace(extent_m[3], extent_m[2], ny)     # descending (north-up, origin upper)
    da = xr.DataArray(arr_degC, dims=('y', 'x'), coords={'y': y, 'x': x}, name='CMI')
    da.attrs['units'] = 'degC'
    da.attrs['grid_mapping'] = 'goes_imager_projection'
    da['x'].attrs.update(units='m', standard_name='projection_x_coordinate')
    da['y'].attrs.update(units='m', standard_name='projection_y_coordinate')
    proj = xr.DataArray(0).astype('int32')
    proj.attrs.update(grid_mapping_name='geostationary',
                      longitude_of_projection_origin=140.7,
                      latitude_of_projection_origin=0.0,
                      semi_major_axis=6378137.0, semi_minor_axis=6356752.31414,
                      perspective_point_height=35785831.0, sweep_angle_axis='y')
    ds = xr.Dataset({'CMI': da, 'goes_imager_projection': proj})
    if tslot is not None:
        # match the attr the shared dispatch timestamp logic looks for
        ds.attrs['time_coverage_start'] = tslot.strftime('%Y-%m-%dT%H:%M:%S')
    ds = ds.metpy.parse_cf()
    return ds, ds['CMI'].metpy.quantify()


def get_latest_himawari_file(product_code, max_retries=6, offset=0):
    """
    Finds a Himawari-9 file from the NOAA S3 bucket.
    offset=0 -> newest 10-min timeslot; offset=k -> k-th most recent timeslot.
    """
    if not S3FS_AVAILABLE:
        raise ImportError("The 's3fs' library is required for Himawari data. Please install it: pip install s3fs")

    if product_code == 9:
        # Water Vapor uses full L1b data (has all AHI bands including 6.9µm)
        folder = "AHI-L1b-FLDK"
        prefix = "AHI-H09-FLDK-"
    else:
        # Cloud Albedo (2) and Cloud Top Temp (14) use the simplified ISatSS product
        folder = "AHI-L2-FLDK-ISatSS"
        prefix = "AHI-ISATSS_"

    fs = s3fs.S3FileSystem(anon=True)
    base_path = f"noaa-himawari9/{folder}"
    now_utc = dt.now(timezone.utc)
    
    # Each 10-min timeslot dir == one frame. Look back far enough to reach offset.
    lookback = max(max_retries, offset + 6)
    recent_paths = []
    for i in range(lookback):
        current_time = now_utc - timedelta(minutes=i * 10)
        rounded_minute = (current_time.minute // 10) * 10
        current_time = current_time.replace(minute=rounded_minute, second=0, microsecond=0)
        recent_paths.append(f"{base_path}/{current_time:%Y/%m/%d/%H%M}/")
    
    found = 0
    for s3_path in recent_paths:
        try:
            if fs.exists(s3_path):
                files = fs.glob(f"{s3_path}{prefix}*.nc")
                if files:
                    if found == offset:
                        logging.info(f"Found Himawari file (offset {offset}): {files[0]}")
                        return f"s3://{files[0]}"
                    found += 1
        except Exception as e:
            logging.error(f"Error accessing Himawari S3 bucket: {e}")
    
    raise RuntimeError(f"Could not find Himawari data at offset {offset} (looked back {lookback*10} minutes).")

def _parse_ts_dt(timestamp_str):
    """Best-effort parse of plot_goes's display timestamp ('YYYY-MM-DD HH:MM[:SS] UTC')
    back to a tz-aware UTC datetime, for time-matching the radar overlay per frame.
    Returns None if unparseable (overlay then falls back to the latest scan)."""
    if not timestamp_str:
        return None
    s = timestamp_str.replace(" UTC", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _draw_glm_overlay(ax, ds_glm):
    """Draw GLM flashes on `ax` -- the age-binned dict path (time-windowed,
    purple->red->yellow by recency, with the 3-row corner timestamp column) or
    the legacy single-granule Dataset path -- and return the subtitle tag, or
    None on failure. Shared by plot_goes and plot_goes_composite so lightning
    renders identically on single-bird maps and the East+West mosaic."""
    try:
        if isinstance(ds_glm, dict):
            # --- Time-windowed flashes, colored by age (5 s bins) --------
            # purple = earliest in window, red = mid, yellow = latest.
            lons = np.asarray(ds_glm['lon'], dtype=float)
            lats = np.asarray(ds_glm['lat'], dtype=float)
            ftimes = ds_glm['time']
            end_np = ds_glm['end']
            window = float(ds_glm['window'])

            age = (end_np - ftimes) / np.timedelta64(1, 's')   # 0 = newest
            age = np.clip(age, 0.0, window)
            binned = np.floor(age / GLM_AGE_BIN_SEC) * GLM_AGE_BIN_SEC
            recency = 1.0 - (binned / window)                  # 0 old .. 1 new

            # A violent core (e.g. a major hurricane's eyewall) can pile up
            # hundreds of flashes on the same few square km over the 5-minute
            # window, which paints the eye solid and hides the storm structure
            # underneath. Thin to at most one mark per grid cell, keeping the
            # most recent strike in each -- the recency coloring still reads
            # correctly, it's just no longer opaque.
            GLM_THIN_CELL_DEG = 0.12   # ~13 km, above GLM's own flash footprint
            if lons.size > 1:
                gx = np.round(lons / GLM_THIN_CELL_DEG).astype(np.int64)
                gy = np.round(lats / GLM_THIN_CELL_DEG).astype(np.int64)
                cell_id = gx * np.int64(1_000_003) + gy
                newest_first = np.argsort(-recency)
                _, first_pos = np.unique(cell_id[newest_first], return_index=True)
                keep = newest_first[first_pos]
                lons, lats, recency = lons[keep], lats[keep], recency[keep]

            glm_cmap = LinearSegmentedColormap.from_list(
                'glm_age', ['#8B00FF', '#FF2020', '#FFE600'])  # purple->red->yellow
            order = np.argsort(recency)                        # newest drawn on top
            # A single real strike right at the eye was still enough to blot
            # it out even after thinning -- the eye pinhole on a strong
            # cyclone is a handful of pixels, and the old "+" (s=12) was
            # nearly that big on its own. Shrunk to a fine tick mark instead
            # of a bold crosshair, so it flags the strike without covering
            # the feature it's sitting next to.
            ax.scatter(lons[order], lats[order],
                       c=recency[order], cmap=glm_cmap, vmin=0.0, vmax=1.0,
                       marker='+', s=2, linewidths=0.3, alpha=0.75,
                       transform=ccrs.PlateCarree(), zorder=10)

            # --- Bottom-left corner: 3-row timestamp column --------------
            # Clean/transparent (no box), thin monospace text.
            # Row 1 (top, purple) = earliest strike in window
            # Row 2 (mid,  red)   = mid-window strike time
            # Row 3 (bot, yellow) = latest strike (frame scan time side)
            def _fmt_ts(t64):
                d = t64.astype('datetime64[ms]').item()        # -> datetime w/ ms
                return f"{d:%Y%m%d}: {d:%H:%M:%S}:{d.microsecond // 1000:03d}"

            if ftimes.size:
                t_first = ftimes.min()
                t_last  = ftimes.max()
                t_mid   = t_first + (t_last - t_first) / 2
            else:   # window bounds fallback (shouldn't happen: dict implies flashes)
                t_last  = end_np
                t_first = end_np - np.timedelta64(int(window), 's')
                t_mid   = end_np - np.timedelta64(int(window // 2), 's')

            corner_rows = [(_fmt_ts(t_first), '#8B00FF'),
                           (_fmt_ts(t_mid),   '#FF2020'),
                           (_fmt_ts(t_last),  '#FFE600')]
            for i, (txt, col) in enumerate(corner_rows):
                ax.text(0.012, 0.072 - i * 0.030, txt,
                        transform=ax.transAxes, ha='left', va='bottom',
                        color=col, fontsize=8, fontweight='normal',
                        family='DejaVu Sans Mono', zorder=12,
                        path_effects=[pe.withStroke(linewidth=1.1,
                                                    foreground='black', alpha=0.75)])

            return f"GLM Flashes ({int(window)}s window, {GLM_AGE_BIN_SEC}s age bins)"
        else:
            # Legacy xarray-Dataset path (single "latest" granule).
            lons = ds_glm.variables['flash_lon'][:]
            lats = ds_glm.variables['flash_lat'][:]
            ax.scatter(lons, lats,
                       color='magenta', marker='+', s=2, linewidths=0.3, alpha=0.75,
                       transform=ccrs.PlateCarree(), zorder=10)
            return "GLM Flashes"
    except Exception as e:
        logging.warning(f"Failed to plot GLM data: {e}")
        return None


def plot_goes(ds, arr, var_name, units_str, region, output_path_preview, ds_glm=None, output_path_archive=None, timestamp_str=None, data_skip=None, radar_overlay=False, rgb=None, rgb_caption=None, rgb_recipe=None):
    text_outline = TEXT_OUTLINE

    full_disk = region in ("west_fulldisk", "goes_east_fd", "himawari",
                           "northern_hemisphere", "southern_hemisphere")

    # data_skip controls in-memory striding here. If sat() already decimated the
    # array before .load() (the fast path), it passes data_skip=1 so we don't
    # stride twice. render_skip only drives cosmetic choices (coastline res).
    render_skip = goes_decimate_skip(region)
    if data_skip is None:
        data_skip = render_skip

    # Radar blend over the 0.5 km visible (Ch2): soften the satellite BACKDROP to
    # ~1.0 km so the heavy Visible+Radar combo stays practical -- especially as a
    # multi-frame animation. Only the backdrop is decimated; the radar layer is
    # drawn separately at full MRMS resolution. Regional crops render Ch2 at native
    # 0.5 km (skip 1) -> bumped to 2; CONUS is already skip 2 (~1.0 km); IR/WV
    # (2 km) and any non-radar render are untouched.
    # Visible/Ch2 is "reflectance"; IR/WV are "brightness temperature" -- so keying
    # on 'reflectance' (or 'visible') reliably catches the 0.5 km band under both
    # var_name spellings ("Visible (0.64µm Reflectance)" and "Ch 2 Reflectance").
    _vn = (var_name or '').lower()
    if radar_overlay and ('reflectance' in _vn or 'visible' in _vn) and data_skip < 2:
        logging.info("Radar blend: decimating visible backdrop to ~1.0 km (skip=2).")
        data_skip = 2

    # Bypass MetPy CF parser if the grid_mapping is missing
    try:
        if 'geostationary' in ds:
             proj = ds['geostationary'].metpy.cartopy_crs
        elif 'geospatial_lat_lon_ids' in ds:
            proj = ds['geospatial_lat_lon_ids'].metpy.cartopy_crs
        else:
            proj = arr.metpy.cartopy_crs
    except AttributeError:
        logging.warning("CF metadata missing. Falling back to manual Himawari projection.")
        proj = ccrs.Geostationary(central_longitude=140.7, satellite_height=35785863.0)

    fig = plt.figure(figsize=(15, 10))
    fig.set_facecolor(FIG_BG_COLOR)
    # Native geostationary axes, EXCEPT for the high-latitude crops, which get
    # PlateCarree so they aren't foreshortened (see _prefers_platecarree). The
    # imagery is drawn with transform=proj either way -- imshow warps it.
    ax = fig.add_subplot(1, 1, 1,
                         projection=(ccrs.PlateCarree()
                                     if _prefers_platecarree(region) else proj))
    ax.set_facecolor(AXES_BG_COLOR)

    if 'x' in ds and 'y' in ds:
        x = ds['x']
        y = ds['y']
        coords_are_lonlat = False
    elif 'longitude' in ds and 'latitude' in ds:
        x = ds['longitude']
        y = ds['latitude']
        coords_are_lonlat = True
    else:
        raise ValueError("Could not find coordinate variables (x/y or longitude/latitude) in dataset.")

    grid_mapping = arr.attrs.get('grid_mapping')
    if grid_mapping:
        proj_var = ds[grid_mapping]
        if proj_var.grid_mapping_name == 'geostationary' and ds.x.units == 'rad':
            height = proj_var.perspective_point_height
            x = x * height
            y = y * height

    # --- Stride (only if not already decimated upstream) ---
    if data_skip and data_skip > 1:
        arr_sliced = arr[::data_skip, ::data_skip]
        x_sliced = x[::data_skip]
        y_sliced = y[::data_skip]
        if rgb is not None:
            rgb = rgb[::data_skip, ::data_skip]
    else:
        arr_sliced = arr
        x_sliced = x
        y_sliced = y

    # Extract raw numpy values to prevent Cartopy/Xarray index alignment bugs
    x_vals = x_sliced.values if hasattr(x_sliced, 'values') else x_sliced
    y_vals = y_sliced.values if hasattr(y_sliced, 'values') else y_sliced

    is_ir_channel = False
    is_wv_channel = False
    if rgb is not None:
        # Pre-composed multi-band RGB (Day Cloud Phase / NT Micro / Fire /
        # Sandwich / Airmass): imshow the RGBA directly -- no cmap, no norm, and
        # the colorbar strip becomes an interpretation caption further down.
        arr_plot = _rgb_to_rgba_plot(rgb)
        cmap = None
        norm = None
        colorbar_label = None
        cbar_ticks = None
        cbar_ticklabels = None
    elif 'temp' in var_name.lower() or 'brightness' in var_name.lower():
        if arr_sliced.metpy.units == units.kelvin:
            arr_plot = arr_sliced.metpy.convert_units('degC').metpy.magnitude
        else:
            arr_plot = arr_sliced.metpy.magnitude

        _vn = var_name.lower()
        is_ir_channel = ('ch 14' in _vn or 'cloud top temperature' in _vn
                         or 'ir 11.2' in _vn or 'ir 10.4' in _vn or 'ir (' in _vn)
        _wv_band = fb_wv.band_of_name(_vn)     # 8 / 9 / 10, or None
        is_wv_channel = _wv_band is not None
        is_bd = ('dvorak' in _vn or 'bd-enh' in _vn)
        if is_bd:
            # Dvorak "BD" enhanced-IR curve: a stepped GRAYSCALE with the classic
            # recurring gray rings, incl. the black (-64…-70 °C) and white (-70…-76 °C)
            # bands, so eyewall cold-top structure reads as concentric rings. Discrete
            # (ListedColormap + BoundaryNorm), unlike the color IR product.
            from matplotlib.colors import ListedColormap
            bd_bounds = np.array([-110, -84, -80, -76, -70, -64, -54, -42, -31, 9, 30, 40],
                                 dtype=float)                      # cold -> warm
            bd_grays = [0.00, 0.30, 0.55, 1.00, 0.00, 0.80, 0.55, 0.30, 0.62, 0.30, 0.00]
            cmap = ListedColormap([(g, g, g) for g in bd_grays])
            norm = BoundaryNorm(bd_bounds, cmap.N)
            levels = bd_bounds
            colorbar_label = "Dvorak BD  Temp (°C)"
            cbar_ticks = np.array([-84, -80, -76, -70, -64, -54, -42, -31, 9, 30])
            cbar_ticklabels = [str(int(t)) for t in cbar_ticks]
        elif is_ir_channel:
            levels = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 26, 56])
            C_WHITE = (1.0, 1.0, 1.0)
            C_BLACK = (0.0, 0.0, 0.0)
            C_RED = (1.0, 0.0, 0.0)
            C_ORANGE = (1.0, 0.5, 0.0)
            C_GREEN = (0.0, 1.0, 0.0)
            C_BLUE = (0.0, 0.0, 1.0)
            C_PURPLE = (0.5, 0.0, 0.5)
            C_LGRAY = (0.7, 0.7, 0.7)
            node_levels_stable = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 25.999, 26, 56])
            node_colors_stable = [
                C_WHITE, C_BLACK, C_RED, C_ORANGE, C_GREEN, C_BLUE, C_PURPLE, C_WHITE, C_BLACK, C_LGRAY, C_BLACK
            ]
            vmin_data = node_levels_stable.min()
            vmax_data = node_levels_stable.max()
            span = vmax_data - vmin_data
            normalized_nodes = (node_levels_stable - vmin_data) / span
            normalized_nodes[0] = 0.0
            normalized_nodes[-1] = 1.0
            cmap_data = list(zip(normalized_nodes, node_colors_stable))
            cmap = LinearSegmentedColormap.from_list('custom_ir_cmap', cmap_data)
            norm = Normalize(vmin=levels.min(), vmax=levels.max())
            colorbar_label = "Temp (°C)"

            cbar_ticks = np.array([-110, -75, -65, -55, -45, -28, -15, 26, 56])
            cbar_ticklabels = [str(int(l)) for l in cbar_ticks]
        elif is_wv_channel:
            levels, cmap, norm = fb_wv.palette(_wv_band)
            colorbar_label = "Temp (°C)"
            cbar_ticks = np.sort(levels)
            cbar_ticklabels = fb_wv.tick_labels(cbar_ticks)
        elif 'ozone' in _vn:
            # Ch12 9.6um: senses stratospheric ozone + upper-trop temperature.
            # Fixed range so dynamics (lows/jet streaks = warm anomalies) pop.
            levels = np.linspace(-85, 5, 19)
            norm = BoundaryNorm(levels, 256, extend='both')
            cmap = 'turbo_r'
            colorbar_label = "9.6µm Temp (°C)"
            cbar_ticks = None
            cbar_ticklabels = None
        else:
            levels = np.linspace(-90, 20, 16)
            norm = BoundaryNorm(levels, 256, extend='both')
            cmap = 'turbo_r'
            colorbar_label = "Temp (°C)"
            cbar_ticks = None
            cbar_ticklabels = None
    elif 'albedo' in var_name.lower() or 'reflectance' in var_name.lower():
        _refl = np.asarray(arr_sliced.metpy.magnitude, dtype='float64')
        if 'cirrus' in var_name.lower():
            # Ch4 1.37um sees almost nothing but high-altitude ice: keep a FIXED
            # stretch (0 -> 0.5, sqrt boost) so faint cirrus reads and a clear
            # scene stays black instead of amplifying noise via the adaptive
            # white point below.
            arr_plot = np.sqrt(np.clip(_refl / 0.5, 0.0, 1.0))
            cmap = 'gray'
            norm = Normalize(vmin=0.0, vmax=1.0)
            cbar_ticks = np.linspace(0.0, 1.0, 6)
            cbar_ticklabels = [f'{t * t * 0.5:.2f}' for t in cbar_ticks]
            colorbar_label = "1.37µm Reflectance"
        else:
            # Robust white point from the lit part of the scene (95th pct of >0.02 pixels),
            # then a gamma stretch so daylight reads bright and low-sun stays visible instead
            # of crushing to black. Raw reflectance at dusk is ~0.05-0.15 -> unusable un-stretched.
            _lit = _refl[np.isfinite(_refl) & (_refl > 0.02)]
            _white = np.nanpercentile(_lit, 95) if _lit.size > 100 else 1.0
            _white = float(np.clip(_white, 0.15, 1.0))
            arr_plot = np.clip(_refl / (_white + 1e-6), 0.0, 1.0) ** 0.55
            cmap = 'gray'
            norm = Normalize(vmin=0.0, vmax=1.0)
            cbar_ticks = np.linspace(0.0, 1.0, 6)
            cbar_ticklabels = [f'{t:.1f}' for t in cbar_ticks]
            colorbar_label = "Reflectance (normalized)"
    else:
        arr_plot = arr_sliced.metpy.magnitude
        cmap = 'viridis'
        levels = np.linspace(np.nanmin(arr_plot), np.nanmax(arr_plot), 20)
        colorbar_label = units_str
        norm = BoundaryNorm(levels, 256, extend="both")
        cbar_ticks = None
        cbar_ticklabels = None

    progress(0.70, f"Rendering {region.upper()} map...")

    # --- THE BIG SPEEDUP: imshow instead of pcolormesh ---
    # GOES/Himawari fixed grids are regular in projection space, so a single
    # raster blit replaces millions of per-cell quads (often 10-50x faster).
    # pcolormesh is kept only as a fallback for irregular (lon/lat) grids.
    x_arr = np.asarray(x_vals)
    y_arr = np.asarray(y_vals)
    regular = (
        not coords_are_lonlat
        and x_arr.ndim == 1 and y_arr.ndim == 1
        and x_arr.size > 1 and y_arr.size > 1
        and np.all(np.isfinite(x_arr)) and np.all(np.isfinite(y_arr))
        and np.allclose(np.diff(x_arr), x_arr[1] - x_arr[0], rtol=1e-3, atol=0)
        and np.allclose(np.diff(y_arr), y_arr[1] - y_arr[0], rtol=1e-3, atol=0)
    )

    if regular or rgb is not None:
        # RGB composites always take the raster path: pcolormesh can't draw an
        # RGBA cube, and every geostationary fixed grid here is regular anyway.
        if not regular:
            logging.warning("RGB on a non-regular grid; imshow may distort slightly.")
        origin = 'upper' if y_arr[0] > y_arr[-1] else 'lower'
        img_extent = (float(x_arr.min()), float(x_arr.max()),
                      float(y_arr.min()), float(y_arr.max()))
        # When the axes CRS differs from the data CRS (the high-latitude
        # PlateCarree crops), imshow REPROJECTS -- and cartopy's default
        # regrid_shape=750 resamples to 750 px across, which turns 2 km imagery
        # into visible blocks on a 15 in figure. Regrid near the source's own
        # column count instead (capped so a full-res VIS crop can't blow up
        # memory); same-CRS draws are a straight blit and take neither branch.
        warp_kw = {}
        if ax.projection != proj:
            warp_kw['regrid_shape'] = int(np.clip(x_arr.size, 750, 3000))
        mesh = ax.imshow(arr_plot, origin=origin, extent=img_extent,
                         transform=proj, cmap=cmap, norm=norm,
                         interpolation='nearest', **warp_kw)
        _res_span = img_extent[1] - img_extent[0]
    else:
        mesh = ax.pcolormesh(x_vals, y_vals, arr_plot,
                             cmap=cmap, norm=norm, transform=proj, rasterized=True)
        _res_span = float(np.asarray(x_vals)[-1] - np.asarray(x_vals)[0])
    # The sampling the strip reports: measured after the stride, so a decimated
    # regional crop says 4 km rather than the fixed grid's 2.
    _res = res_note(grid_res_km(_res_span, np.asarray(arr_plot).shape[1],
                                degrees=coords_are_lonlat))

    # Coastline / border resolution. 110m on a full disk, 50m for a regional
    # view -- but 10m on a TIGHT crop: the 50m Natural Earth coast drops small
    # islands outright (Kahoolawe is simply absent from it) and renders the rest
    # as blobs once a box is only a few degrees across, which is most of what a
    # Hawaii-sized view contains. Cartopy clips to the extent, so the finer set
    # costs little on a box this small.
    _box = _region_lonlat_box(region)
    _tight = bool(_box) and (_box[1] - _box[0]) <= 15 and (_box[3] - _box[2]) <= 15
    res = '110m' if full_disk else ('10m' if _tight else '50m')
    _add_frost_map_features(ax, res=res, wv=is_wv_channel)

    # Skip the (heavy) interstate overlay at hemispheric scale where it's invisible.
    if GLOBAL_ROAD_GEOMS and not full_disk:
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='black', facecolor='none', linewidth=1.0, zorder=10)
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='white', facecolor='none', linewidth=0.5, zorder=11)

    current_extent_lonlat = None
    if region in CUSTOM_REGIONS:
        logging.info(f"Applying custom extent for region: {region}")
        current_extent_lonlat = CUSTOM_REGIONS[region]
        ax.set_extent(current_extent_lonlat, crs=ccrs.PlateCarree())
        if region in _SQUARE_FLOATER_REGIONS:
            _square_axes_extent(ax)
    elif region in HEMISPHERE_REGIONS:
        # Crop the GOES-East full disk to a hemisphere in the NATIVE geostationary
        # projection (curved, "cut like CONUS"), not a flat PlateCarree reproject.
        logging.info(f"Applying hemisphere extent for region: {region}")
        current_extent_lonlat = HEMISPHERE_REGIONS[region]
        ax.set_extent(current_extent_lonlat, crs=ccrs.PlateCarree())
    elif region in ('conus', 'east_meso1', 'east_meso2', 'west_meso1', 'west_meso2'):
        logging.info(f"Setting extent to data (sector) bounds for region: {region}")
        ax.set_extent([float(x.min()), float(x.max()), float(y.min()), float(y.max())], crs=proj)
    elif region in ('west_fulldisk', 'goes_east_fd', 'himawari'):
        logging.info(f"Setting extent to global (full disk) for region: {region}")
        ax.set_global()

    # International major roads -- fills the non-US sat sectors (Europe, Himawari,
    # Meteosat, Caribbean/Central America, floaters) where the US TIGER net above
    # is off-screen or absent. Extent is final here; skip full-disk/hemisphere
    # crops where a worldwide road net would just be clutter.
    if not full_disk and region not in HEMISPHERE_REGIONS:
        draw_major_roads_intl(ax)
        # Same gate, same reason. Hand counties the region's OWN lon/lat box when
        # we have one: these axes are geostationary, so set_extent stores a
        # PROJECTED box whose corners bulge when read back as lon/lat -- an
        # off-nadir, high-latitude crop like Alaska reports a span far wider than
        # the box actually is, and the layer would gate itself off. Falls back to
        # the axes for the native-scan sectors, which have no box to quote.
        _add_counties(ax, bounds=current_extent_lonlat)

    # --- Optional MRMS radar blend (US GOES regions only) ------------------
    # Drawn after the extent is final so we crop MRMS to the actual view, and at
    # zorder 2.0 (above the satellite raster, below the cyan coastlines/gridlines).
    # Time-matched to this frame's scan so it moves correctly in animations.
    radar_applied = False
    if radar_overlay and (region in ('conus', 'east_meso1', 'east_meso2',
                                     'west_meso1', 'west_meso2')
                          or region in US_REGIONAL_CROPS):
        try:
            import radar_mrms
            pc_ext = ax.get_extent(crs=ccrs.PlateCarree())
            # alpha here is the PEAK core opacity; radar_mrms ramps lighter echoes
            # down from it (COD-style) so precip pops over the IR cloud colors.
            rvalid = radar_mrms.overlay_reflectivity(
                ax, pc_ext, when=_parse_ts_dt(timestamp_str), alpha=0.9, zorder=2.0)
            if rvalid is not None:
                radar_applied = True
                logging.info(f"MRMS radar overlay applied (valid {rvalid}).")
        except Exception as e:
            logging.warning(f"Radar overlay failed ({e}); continuing without it.")

    gl = ax.gridlines(draw_labels=True,
                      color=GRIDLINE_COLOR, linestyle='--', alpha=0.4, zorder=10, linewidth=1.0,
                      xlocs=range(-180, 181, 10), ylocs=range(-90, 91, 10))
    gl.top_labels = False
    gl.right_labels = False
    _dedupe_gridliner_labels(gl)   # kill the doubled lat labels on the geostationary crop

    gl.xlabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}
    gl.ylabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}

    if (region in ("conus", "west_fulldisk", "east_meso1", "east_meso2", "west_meso1", "west_meso2",
                  "southeast", "westcoast", "northeast", "gulfcoast", "goes_east_fd",
                  "northern_hemisphere", "southern_hemisphere", "midwest", "southwest", "northwest",
                  "florida", "texas", "great_lakes", "rocky_mountains", "caribbean", "central_america")
            or region in US_REGIONAL_CROPS or region in WEST_REGIONAL_CROPS
            or region in WEST_HEMI_REGIONS or region in EAST_HEMI_REGIONS
            or region in _GOES_FLOATER_SAT):
        logging.info("Adding filtered CONUS features with text effects...")

        if current_extent_lonlat is None:
             lon_min, lon_max, lat_min, lat_max = -130, -60, 20, 50
             if region == 'west_fulldisk' or region == 'goes_east_fd':
                 lon_min, lon_max, lat_min, lat_max = -170, -30, -20, 60
             elif region in ('east_meso1', 'east_meso2', 'west_meso1', 'west_meso2'):
                 min_lon, min_lat = ccrs.PlateCarree().transform_point(float(x.min()), float(y.min()), proj)
                 max_lon, max_lat = ccrs.PlateCarree().transform_point(float(x.max()), float(y.max()), proj)
                 lon_min, lon_max, lat_min, lat_max = min_lon, max_lon, min_lat, max_lat
        else:
             lon_min, lon_max, lat_min, lat_max = current_extent_lonlat

        # Population-decluttered city dots+labels + Interstate shields (shields
        # dodge the labels), the shared overlay. Roads are already drawn above
        # under the `not full_disk` gate, so roads=False here. The pop floor
        # scales with the view, so a full-disk/hemisphere crop collapses to just
        # the megacities on its own -- no hand-picked hub list -- and the shields
        # self-skip at that scale.
        draw_us_overlays(ax, (lon_min, lon_max, lat_min, lat_max), text_outline, roads=False)

    # WPac gazetteer (gold cities + cyan island/region labels) for the Himawari sectors,
    # matching tropical_wpac. The US 'cities' overlay above only covers GOES/CONUS regions,
    # so without this the Himawari maps carry no place names. It self-filters to the axes'
    # final extent, so it's a harmless no-op on CONUS/EUMETSAT views.
    if isinstance(region, str) and region.startswith('himawari'):
        _geo = _geo_labels()
        if _geo is not None:
            try:
                _geo(ax)
            except Exception as _ge:
                logging.debug(f"Himawari geo labels skipped ({_ge})")

    region_title_map = {
        'conus': 'GOES-East CONUS',
        'east_meso1': 'GOES-East Mesoscale 1',
        'east_meso2': 'GOES-East Mesoscale 2',
        'west_meso1': 'GOES-West Mesoscale 1',
        'west_meso2': 'GOES-West Mesoscale 2',
        'southeast': 'Southeast U.S.',
        'gulfcoast': 'Gulf Coast U.S.',
        'northeast': 'Northeast U.S.',
        'westcoast': 'West Coast U.S.',
        'west_pacnw': 'Pacific Northwest',
        'west_california': 'California',
        'west_greatbasin': 'Great Basin',
        'west_desertsw': 'Desert Southwest',
        'west_hawaii': 'Hawaii',
        'west_epac': 'Eastern Pacific',
        'west_alaska': 'Alaska',
        'goes_composite': 'GOES East + West — North America',
        'midwest': 'Midwest U.S.',
        'southwest': 'Southwest U.S.',
        'northwest': 'Northwest U.S.',
        'florida': 'Florida',
        'texas': 'Texas',
        'great_lakes': 'Great Lakes',
        'rocky_mountains': 'Rocky Mountains',
        'north_ga_al': 'North Georgia & North Alabama',
        'caribbean': 'Caribbean',
        'central_america': 'Central America',
        # SPC mesoanalysis sectors (GOES-East single-bird, CMIPC + radar)
        'east_nplains': 'Northern Plains (GOES-East)',
        'east_cplains': 'Central Plains (GOES-East)',
        'east_splains': 'Southern Plains (GOES-East)',
        'east_mw': 'Midwest (GOES-East)',
        'east_gl': 'Great Lakes (GOES-East)',
        'east_ne': 'Northeast (GOES-East)',
        'east_ec': 'East Central (GOES-East)',
        'east_se': 'Southeast (GOES-East)',
        # SPC mesoanalysis sectors (GOES-West single-bird, full disk)
        'west_nw': 'Pacific Northwest (GOES-West)',
        'west_sw': 'Southwest (GOES-West)',
        'west_gb': 'Great Basin (GOES-West)',
        'northern_hemisphere': 'GOES-East Northern Hemisphere',
        'southern_hemisphere': 'GOES-East Southern Hemisphere',
        'south_america': 'GOES-East South America',
        'north_atlantic': 'GOES-East North Atlantic Ocean',
        'south_atlantic': 'GOES-East South Atlantic Ocean',
        'tropical_atlantic': 'GOES-East Tropical Atlantic',
        'se_pacific': 'GOES-East SE Pacific Ocean',
        'west_spac': 'GOES-West South Pacific Ocean',
        # Canada, GOES-East single-bird (native full-disk crops)
        'ca_e_national':  'Canada (GOES-East)',
        'ca_e_prairies':  'Canada — Prairies (GOES-East)',
        'ca_e_ontario':   'Canada — Ontario (GOES-East)',
        'ca_e_quebec':    'Canada — Quebec (GOES-East)',
        'ca_e_atlantic':  'Canada — Atlantic (GOES-East)',
        'ca_e_sont':      'Canada — Southern Ontario (GOES-East)',
        'ca_e_maritimes': 'Canada — Maritimes (GOES-East)',
        # Canada, GOES-West single-bird (native full-disk crops)
        'ca_w_bc':        'Canada — British Columbia (GOES-West)',
        'ca_w_prairies':  'Canada — Prairies (GOES-West)',
        'ca_w_yukon':     'Canada — Yukon & NWT (GOES-West)',
        'ca_w_swbc':      'Canada — SW BC / Vancouver (GOES-West)',
        'ca_w_alberta':   'Canada — Alberta Corridor (GOES-West)',
        'himawari_raw': 'Himawari-9',
        'himawari_raw_floater': 'Himawari-9 Floater',
        'himawari_floater': 'Himawari-9 Floater',
        'goes_east_floater': 'GOES-East Floater',
        'goes_west_floater': 'GOES-West Floater',
        'himawari_wpac': 'Himawari-9 W. Pacific',
        'himawari_japan': 'Himawari-9 Japan',
        'himawari_philippines': 'Himawari-9 Philippines',
        'himawari_seasia': 'Himawari-9 SE Asia',
        'himawari_indonesia': 'Himawari-9 Indonesia',
        'himawari_china': 'Himawari-9 China/Mongolia',
        'himawari_australia': 'Himawari-9 Australia',
        'himawari_nz': 'Himawari-9 New Zealand',
        'himawari_au_wa': 'Himawari-9 Western Australia',
        'himawari_au_nt': 'Himawari-9 Northern Territory',
        'himawari_au_sa': 'Himawari-9 South Australia',
        'himawari_au_qld': 'Himawari-9 Queensland',
        'himawari_au_nsw': 'Himawari-9 New South Wales',
        'himawari_au_vic': 'Himawari-9 Victoria',
        'himawari_au_tas': 'Himawari-9 Tasmania',
        'himawari_christmas_i': 'Himawari-9 Christmas Island',
        'himawari_cocos': 'Himawari-9 Cocos (Keeling) Is.',
        'himawari_ashmore': 'Himawari-9 Ashmore & Cartier',
        'himawari_norfolk': 'Himawari-9 Norfolk Island',
        'himawari_coral_sea': 'Himawari-9 Coral Sea Is.',
        'himawari_nh': 'Himawari-9 Northern Hemisphere',
        'himawari_sh': 'Himawari-9 Southern Hemisphere',
    }
    title_top = f"{region_title_map.get(region, region.replace('_', ' ').title())} - {var_name}"
    title_bottom = timestamp_str if timestamp_str else ""

    if ds_glm is not None:
        logging.info("Overlaying GLM flash data...")
        _gtag = _draw_glm_overlay(ax, ds_glm)   # shared with plot_goes_composite
        if _gtag:
            title_bottom = f"{title_bottom} | {_gtag}" if title_bottom else _gtag

    # Flag a live radar blend in the subtitle (e.g. "... | GLM Flashes | MRMS Radar").
    if radar_applied:
        _rtag = "MRMS Radar"
        title_bottom = f"{title_bottom} | {_rtag}" if title_bottom else _rtag

    _style_map_frame(ax)
    _frost_title_header(ax, title_top, title_bottom, box=frost_image_box(ax), databar=False)

    fig.canvas.draw()
    pos = ax.get_position()
    # When radar is overlaid on a single-channel product, the satellite scale
    # shares the bottom strip with an MRMS dBZ scale (side by side) so viewers can
    # read the echo colors. RGB scales keep full width (their sandwich/swatch key
    # needs it) and the radar bar stacks just below them instead.
    _side_by_side = radar_applied and rgb is None
    if _side_by_side:
        cax = fig.add_axes([pos.x0, pos.y0 - 0.06, pos.width * 0.46, 0.025])
    else:
        cax = fig.add_axes([pos.x0, pos.y0 - 0.06, pos.width, 0.025])

    if rgb is not None:
        # RGB composites: the colorbar strip carries the product's scale -- dual
        # colorbars for the Sandwich, a scene-color swatch key otherwise. A
        # two-row key reports extra hang-down depth; the stacked radar bar and
        # the save bbox below both shift by it.
        _rgb_extra = _draw_rgb_scale(fig, cax, rgb_recipe, text_outline,
                                     caption=rgb_caption) or 0.0
    else:
        _rgb_extra = 0.0
        cbar = fig.colorbar(mesh, cax=cax, orientation='horizontal', extend='both')

        if (is_ir_channel or is_wv_channel or 'albedo' in var_name.lower()
                or 'reflectance' in var_name.lower()) and cbar_ticks is not None:
            cbar.set_ticks(cbar_ticks)
            cbar.set_ticklabels(cbar_ticklabels)

        cbar.set_label(colorbar_label, color=GLASS_ACCENT, path_effects=text_outline, weight='bold', fontsize=12)
        cbar.ax.tick_params(labelcolor='white', labelsize=10)
        cbar.outline.set_edgecolor(GLASS_ACCENT)
        cbar.outline.set_linewidth(1.8)
        for t in cbar.ax.get_xticklabels():
            t.set_path_effects(text_outline)
            t.set_fontweight('bold')

    # Second colorbar for the MRMS radar overlay (same dBZ scale radar_mrms uses).
    _radar_stacked = False
    if radar_applied:
        try:
            import radar_mrms
            if _side_by_side:
                rcax = fig.add_axes([pos.x0 + pos.width * 0.54, pos.y0 - 0.06,
                                     pos.width * 0.46, 0.025])
            else:
                # RGB: stack below the scale, leaving the gap between the two
                # bars clear for the channel-lineup caption _draw_rgb_scale
                # hangs under the swatch key (at -0.115 the dBZ bar sat on it).
                # A two-row key hangs _rgb_extra band-heights deeper -> shift.
                rcax = fig.add_axes([pos.x0, pos.y0 - 0.145 - _rgb_extra * 0.025,
                                     pos.width, 0.025])
                _radar_stacked = True
            radar_mrms.add_reflectivity_colorbar(
                fig, rcax, accent=GLASS_ACCENT, text_outline=text_outline, fontsize=11)
        except Exception as _rce:
            logging.warning(f"Radar colorbar skipped: {_rce}")

    from matplotlib.transforms import Bbox
    fw, fh = fig.get_size_inches()
    _cbar_y = pos.y0 - (0.145 if _radar_stacked else 0.06) - _rgb_extra * 0.025
    custom_bbox = Bbox.from_extents(
        (pos.x0 * fw) - FROST_PAD_L_IN,
        (_cbar_y * fh) - 0.5,
        (pos.x1 * fw) + FROST_PAD_R_IN,
        (pos.y1 * fh) + frost_header_top_in(fig)
    )

    progress(0.90, "Saving image...")
    save_product(fig, ax, title_top, title_bottom, output_path_preview,
                 archive=output_path_archive, bbox=custom_bbox, res=_res)
    plt.close(fig)


# ---------------------------------------------------------------------------
# GOES East + West CONUS composite (single seamless North-America mosaic)
# ---------------------------------------------------------------------------
# GOES-East (GOES-19, 75.2°W) and GOES-West (GOES-18, 137.2°W) each image CONUS,
# but from opposite sides -- East is crisp in the east and limb-stretched in the
# far west, West is the reverse. Blending them on ONE map gives a nadir-quality
# view coast to coast with no single-satellite limb smear. Both CONUS scans
# overlap across the interior, so we hand the western third to GOES-West and the
# eastern two-thirds to GOES-East, feathered across a seam near 100°W where both
# are still well-resolved and the ABI IR/WV bands are cross-calibrated.
# WHICH BIRD OWNS A PIXEL IS GEOMETRY. It used to be a longitude per sector --
# a hand-set `seam` with a four-degree feather either side of it -- and that was
# wrong twice over. The lines were east of the meridian where the two views
# actually cross (100 W against 106 W for East+West), so a strip the eastern
# bird saw better was being handed to the western one; and eight degrees of
# crossfade is eight degrees of ground where the same cloud is drawn TWICE,
# because at these view angles a 10 km top is thrown some 15 km off its ground
# position, in opposite directions by the two birds. That is what read as double
# vision on the map the same blend feeds (2026-09-19, see sector_map's
# _VIEW_FEATHER, which this now matches).
#
# So each cell goes to whichever bird is looking closer to straight down on it,
# and the crossfade is only as long as the eye needs to read a handoff rather
# than an edge -- which at the crossover is short, because that is by definition
# where the two are equally good and there is no step left to hide.
COMPOSITE_FEATHER = 0.0085                 # half-width, in fractions of the disk
                                           # radius: about 1.5 deg at 40 N
# The per-sector `seam` longitude survives for the two things it is still the
# right answer to: the band the birds are gain-matched and offset-matched over
# (a wide strip both of them resolve well, which is the opposite of what the
# crossfade wants), and the meridian the GLM flashes are split on.
COMPOSITE_MATCH_DEG = 4.0                  # half-width of the calibration band

# --- how finely a composite is blended ---------------------------------------
# Two knobs used to be set by hand, per sector, and they fought each other: a
# 0.02 deg grid was being fed from a source strided to 4 km, so half the detail
# the sector asked for could not arrive. They are one decision, so they are made
# in one place now, off the extent actually being rendered -- which is also what
# makes a drilled-in box sharper than the basin it came out of, without a table
# entry per zoom.
#
# THE FLOOR is the data: ABI samples 2 km at nadir (0.5 km on C02, 1 km on C05)
# and coarser off it, so a grid finer than that interpolates rather than
# resolves. THE CEILING is the picture: the saved plate carries about 2325 px of
# map, so a grid much past ~2600 columns spends seconds on detail that no viewer
# will ever be shown. Between the two, the grid follows the span.
COMPOSITE_NATIVE_KM = {2: 0.5, 5: 1.0}     # ABI channel -> km at nadir
COMPOSITE_NATIVE_KM_DEFAULT = 2.0          # every other channel, and MCMIP
COMPOSITE_TARGET_COLS = 2600


def composite_native_deg(product_code=None):
    """The source's own spacing in degrees, at nadir."""
    km = COMPOSITE_NATIVE_KM.get(product_code, COMPOSITE_NATIVE_KM_DEFAULT)
    return km / KM_PER_DEG


def composite_res_for(extent, product_code=None):
    """Grid spacing (degrees) for blending `extent`. Finer for a smaller box,
    never finer than the data underneath it."""
    try:
        span = abs(float(extent[1]) - float(extent[0]))
    except Exception:
        span = 60.0
    if not (span > 0):
        span = 60.0
    return max(composite_native_deg(product_code), span / COMPOSITE_TARGET_COLS)


def composite_skip_for(res, product_code=None):
    """How far to stride the source rows/columns for a grid of `res`.

    The stride is what the grid can actually use: keep the source spacing at or
    below the target and nothing is thrown away that the blend would have kept,
    while a coarse continental grid still gets to skip most of the disk. This
    replaced a pair of constants (2 on the CONUS scan, 3 or 8 on the full disk)
    that had no relationship to the grid they were feeding."""
    native = composite_native_deg(product_code)
    return max(1, int(res / native)) if native > 0 else 1

# Per-sector composite framing. `scan` picks which ABI product feeds the mosaic:
#   CONUS    -- ABI-L2-CMIPC (~14.5-53.5N only, 5-min cadence, small files).
#   FullDisk -- ABI-L2-CMIPF, index-cropped to the sector box in geostationary
#               space BEFORE load so only that slice crosses the wire. Needed for
#               the continental sectors that reach past the CONUS scan (Canada to
#               70N+, Central America below 14.5N).
# `seam` is the E/W handoff meridian (both birds well-resolved there); `res` is
# the output lon/lat grid step (coarser for the wider views).
COMPOSITE_SECTORS = {
    'composite_conus':  {'label': 'CONUS',         'extent': [-125, -66, 23, 50.5],
                         'scan': 'CONUS',    'seam': -100.0},
    'composite_mexico': {'label': 'Mexico',        'extent': [-118, -85, 13, 33.5],
                         'scan': 'FullDisk', 'seam': -103.0},
    'composite_canada': {'label': 'Canada',        'extent': [-141, -52, 41, 71],
                         'scan': 'FullDisk', 'seam': -95.0},
    'composite_na':     {'label': 'North America', 'extent': [-170, -52, 7, 75],
                         'scan': 'FullDisk', 'seam': -100.0},

    # --- Canada regional sub-sectors (national view = composite_canada above).
    # Environment-Canada-style groupings. All ride the FULL DISK (they reach past
    # the CONUS scan's ~53.5N top) and blend East+West so they stay sharp coast to
    # coast: BC sits under GOES-West's 137°W nadir while Atlantic Canada sits under
    # GOES-East's 75°W, so no single bird images the whole country well. `seam` is
    # placed to hand each region to its better-resolved bird -- west of the seam
    # (minus the 4° feather) renders pure GOES-West, east of it pure GOES-East;
    # the two straddling boxes (Prairies, North) blend across it. ---
    'composite_ca_bc':       {'label': 'British Columbia',    'extent': [-139.0, -113.5, 48.0, 60.5],
                              'scan': 'FullDisk', 'seam': -108.0},
    'composite_ca_prairies': {'label': 'Prairies',            'extent': [-120.5,  -94.5, 48.5, 60.5],
                              'scan': 'FullDisk', 'seam': -105.0},
    'composite_ca_on':       {'label': 'Ontario',             'extent': [ -96.0,  -73.5, 41.5, 57.0],
                              'scan': 'FullDisk', 'seam': -100.0},
    'composite_ca_qc':       {'label': 'Quebec',              'extent': [ -80.0,  -56.5, 44.5, 63.0],
                              'scan': 'FullDisk', 'seam':  -86.0},
    'composite_ca_atl':      {'label': 'Atlantic Canada',     'extent': [ -70.0,  -51.5, 43.0, 52.5],
                              'scan': 'FullDisk', 'seam':  -78.0},
    'composite_ca_north':    {'label': 'Northern Canada / Territories', 'extent': [-141.0, -61.0, 59.5, 74.0],
                              'scan': 'FullDisk', 'seam': -100.0},

    # NHC's Pacific Tropical Weather Outlook domain -- "the eastern and central
    # North Pacific east of 180 longitude" -- so the box spans the dateline to the
    # Americas. Neither bird images it alone: GOES-West's 137.2°W nadir sits mid-
    # basin but degrades to ~67° off-nadir at the Central American coast (where
    # EPac genesis actually happens), while GOES-East is at nadir there but drops
    # past its limb west of ~-156. Seam at the sub-lon midpoint (-106.2) hands each
    # half to its better-resolved bird; west of GOES-East's limb its side is all-NaN
    # and _composite_blend_pair falls through to pure GOES-West (same graceful
    # degradation the SPC sectors rely on). No bt_match: both are ABI Ch14 and are
    # cross-calibrated bird-to-bird, unlike the ABI/SEVIRI pairs below.
    'composite_epac':   {'label': 'E. Pacific',    'extent': [-180, -75, 0, 35],
                         'scan': 'FullDisk', 'seam': -106.0},

    # Cross-agency: GOES-East (75.2°W) + Meteosat-0° (SEVIRI). Seam at the sub-lon
    # midpoint (-37.6°) = mid-Atlantic, where both birds are ~equally off-nadir --
    # kept the same across all three Atlantic sectors since it's set by the fixed
    # satellite geometry, not the crop. bt_match: ABI 10.3/6.9 µm vs SEVIRI
    # 10.8/6.25 µm aren't the same bands, so BTs differ systematically -- offset-
    # matched at the seam before blending.
    'composite_atlantic': {'label': 'Atlantic', 'extent': [-95, 20, 0, 60],
                           'scan': 'FullDisk', 'seam': -37.5, 'birds': ('goes_east', 'meteosat_0'), 'bt_match': True},
    'composite_tropatl':  {'label': 'Tropical Atlantic', 'extent': [-100, 5, 0, 32],
                           'scan': 'FullDisk', 'seam': -37.5, 'birds': ('goes_east', 'meteosat_0'), 'bt_match': True},
    'composite_natl':     {'label': 'North Atlantic', 'extent': [-82, 12, 33, 66],
                           'scan': 'FullDisk', 'seam': -37.5, 'birds': ('goes_east', 'meteosat_0'), 'bt_match': True},

    # --- SPC mesoanalysis sectors (match weather_maps.py SPC_SECTORS; keys are
    # 'composite_' + the --sector key). OFF THE SATELLITE PAGE'S MENU since
    # 2026-09-20 -- it offers the COD regions above instead -- but kept here,
    # like the east_/west_ SPC crops in CUSTOM_REGIONS, because --region is a
    # CLI too and these are the boxes the mesoanalysis charts use. All ride
    # the East+West CONUS-scan blend:
    # the boxes reach ~-100E, past the GOES-West PACUS limb, and the western ones
    # sit in GOES-East's far limb, so neither single bird covers any of them
    # cleanly. Sectors wholly east of PACUS coverage just get an all-NaN West
    # side from _resample_geos_to_lonlat and blend to pure GOES-East (same as
    # composite_conus's eastern third). res 0.02: ~half the CONUS box span at
    # the same output pixel count. ---
    # --- US regional sectors, the COD-menu boxes (same extents as the
    # single-bird crops in CUSTOM_REGIONS, so a region means the same place
    # whichever bird is picked). These are the tier the Satellite page offers
    # on the composite since 2026-09-20, in place of the SPC sectors below --
    # one set of regions across all three birds rather than two overlapping
    # ones. Same mechanism as those: East+West CONUS-scan blend, seam at
    # -100, a box wholly east of the PACUS limb getting an all-NaN West side
    # and blending to pure GOES-East.
    #
    # The tight drill-downs (Florida, North GA + North AL) are NOT here on
    # purpose: they sit deep inside GOES-East's good view, where a blend
    # costs a second fetch and buys nothing. They stay single-bird.
    'composite_northwest':  {'label': 'Northwest US',    'extent': [-127, -108, 40, 51],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_westcoast':  {'label': 'West Coast US',   'extent': [-129, -108, 32, 50],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_southwest':  {'label': 'Southwest US',    'extent': [-125, -102, 30, 42],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_rockies':    {'label': 'Rocky Mountains', 'extent': [-117, -101, 35, 49],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_texas':      {'label': 'Texas',           'extent': [-107,  -93, 25, 37],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_midwest':    {'label': 'Midwest',         'extent': [-104,  -82, 36, 49],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_greatlakes': {'label': 'Great Lakes',     'extent': [ -93,  -74, 40, 50],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_northeast':  {'label': 'Northeast US',    'extent': [ -85,  -65, 35, 50],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_gulfcoast':  {'label': 'Gulf Coast',      'extent': [-100,  -80, 20, 35],
                             'scan': 'CONUS', 'seam': -100.0},
    'composite_southeast':  {'label': 'Southeast US',    'extent': [-100,  -70, 25, 40],
                             'scan': 'CONUS', 'seam': -100.0},

    'composite_nw':      {'label': 'Pacific Northwest', 'extent': [-129.00, -100.75, 36.75, 52.00],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_sw':      {'label': 'Southwest',         'extent': [-126.75, -100.50, 27.75, 43.75],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_gb':      {'label': 'Great Basin',       'extent': [-121.75,  -99.50, 33.75, 47.50],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_nplains': {'label': 'Northern Plains',   'extent': [-110.50,  -83.50, 38.00, 51.00],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_cplains': {'label': 'Central Plains',    'extent': [-108.50,  -86.00, 31.75, 44.00],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_splains': {'label': 'Southern Plains',   'extent': [-110.00,  -85.00, 25.25, 39.50],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_mw':      {'label': 'Midwest',           'extent': [-102.50,  -79.50, 32.75, 46.00],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_gl':      {'label': 'Great Lakes',       'extent': [ -96.75,  -74.00, 38.25, 50.50],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_ne':      {'label': 'Northeast',         'extent': [ -89.75,  -64.00, 36.50, 51.75],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_ec':      {'label': 'East Central',      'extent': [ -92.75,  -71.00, 30.00, 44.00],
                          'scan': 'CONUS', 'seam': -100.0},
    'composite_se':      {'label': 'Southeast',         'extent': [ -97.25,  -76.50, 24.25, 38.50],
                          'scan': 'CONUS', 'seam': -100.0},
}

# Bird registry for the composite. Each entry's fetcher must return the SAME
# tuple: (x_m, y_m, pyproj_geos_proj, values2d, timestamp_str, channel_num) with
# values in °C (IR/WV) or ~0-1 reflectance (VIS). A sector picks its pair via
# 'birds': (west_side, east_side); default is the original GOES East+West pair.
# `lon`/`sweep` are the ABI/SEVIRI FIXED GRID's projection origin, not where the
# spacecraft happens to be parked this month -- the imagery is resampled onto
# that grid before it is published, so it is the right sub-point to reason about
# a view angle from. They are what decides which bird owns a pixel (see
# _composite_view_radius).
COMPOSITE_BIRDS = {
    'goes_west':  {'kind': 'goes',   'sat_id': '18', 'bucket': 'noaa-goes18',
                   'short': 'West', 'name': 'GOES-West',
                   'lon': -137.0, 'sweep': 'x'},
    'goes_east':  {'kind': 'goes',   'sat_id': '19', 'bucket': 'noaa-goes19',
                   'short': 'East', 'name': 'GOES-East',
                   'lon': -75.0, 'sweep': 'x'},
    'meteosat_0': {'kind': 'seviri', 'short': 'Meteosat-0°', 'name': 'Meteosat-0°',
                   'lon': 0.0, 'sweep': 'y'},
}


def _goes_ir_wv_cmap(var_name):
    """(cmap, norm, colorbar_label, cbar_ticks, cbar_ticklabels) for the IR (Ch14)
    and WV (Ch9) products, mirroring plot_goes' inline palettes so the composite
    matches the single-satellite maps exactly. Data-independent (fixed °C levels)."""
    _vn = (var_name or '').lower()
    band = fb_wv.band_of_name(_vn)
    if band is not None:
        levels, cmap, norm = fb_wv.palette(band)
        ticks = np.sort(levels)
        return cmap, norm, "Temp (°C)", ticks, fb_wv.tick_labels(ticks), False, True
    # default: IR (Ch14)
    levels = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 26, 56])
    C_WHITE, C_BLACK, C_RED, C_ORANGE = (1., 1., 1.), (0., 0., 0.), (1., 0., 0.), (1., .5, 0.)
    C_GREEN, C_BLUE, C_PURPLE, C_LGRAY = (0., 1., 0.), (0., 0., 1.), (.5, 0., .5), (.7, .7, .7)
    node_levels = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 25.999, 26, 56])
    node_colors = [C_WHITE, C_BLACK, C_RED, C_ORANGE, C_GREEN, C_BLUE, C_PURPLE,
                   C_WHITE, C_BLACK, C_LGRAY, C_BLACK]
    vmin_data, vmax_data = node_levels.min(), node_levels.max()
    nn = (node_levels - vmin_data) / (vmax_data - vmin_data)
    nn[0], nn[-1] = 0.0, 1.0
    cmap = LinearSegmentedColormap.from_list('custom_ir_cmap', list(zip(nn, node_colors)))
    norm = Normalize(vmin=levels.min(), vmax=levels.max())
    ticks = np.array([-110, -75, -65, -55, -45, -28, -15, 26, 56])
    labels = [str(int(l)) for l in ticks]
    return cmap, norm, "Temp (°C)", ticks, labels, True, False


# ---------------------------------------------------------------------------
# Multi-band RGB composite products (product codes 201-205)
# ---------------------------------------------------------------------------
# 201 Day Cloud Phase Distinction, 202 Nighttime Microphysics, 203 Fire
# (ABI/AHI "Day Land Cloud Fire", SEVIRI "Natural Colour"), 204 Vis/IR
# Sandwich, 205 Airmass. One recipe table per imager because the band lineups
# (and the operational stretch ranges) differ: ABI uses 2 km MCMIP channel
# numbers, AHI uses the ISatSS channel tokens (native AHI numbering), SEVIRI
# uses Data Store channel names. Component spec: (expr, lo, hi, gamma) where
# expr is a channel token or 'A-B' difference; reflective inputs are 0-1
# reflectance, emissive inputs are brightness temperature in KELVIN (ranges
# below are the published NOAA/EUMETSAT quick-guide values, which are in K).
RGB_SANDWICH = 204   # special-cased: multiplicative Vis x IR blend, not a linear recipe

# Scene-color swatch keys drawn in the colorbar strip (quick-guide style): the
# chip colors are representative of what each recipe actually produces, so the
# legend doubles as an interpretation scale. The Sandwich instead gets two REAL
# colorbars (visible reflectance + the house IR tint) via _draw_rgb_scale.
_LEGEND_DCP = [("thick ice", (1.00, 0.72, 0.12)), ("thin cirrus", (0.82, 0.16, 0.22)),
               ("water cloud", (0.25, 0.90, 0.85)), ("fog / low stratus", (0.02, 0.78, 0.66)),
               ("snow on sfc", (0.22, 0.75, 0.28)),
               ("clear land", (0.07, 0.16, 0.35)), ("ocean", (0.03, 0.05, 0.10))]
# NT-Micro chips are computed from the ABI recipe itself (synthetic scene BTs
# through the R/G/B stretches) so the key matches what the map really shows.
# The convection entry is a GRADIENT chip: developing cell -> cold Cb core ->
# overshooting top; deeper/colder convection reads darker, more saturated red.
_LEGEND_NTM = [("fog / low stratus", (0.81, 0.98, 0.82)),
               ("clear · moist", (0.57, 0.55, 1.00)),
               ("clear · dry", (0.42, 0.55, 0.88)),
               ("cold sfc / snow", (0.53, 0.61, 0.44)),
               ("thin cirrus", (0.34, 0.00, 0.44)),
               ("thick mid cloud", (0.81, 0.61, 0.13)),
               ("convection: developing → deep cold core",
                [(0.85, 0.37, 0.00), (0.87, 0.07, 0.00), (0.62, 0.00, 0.02)])]
_LEGEND_FIRE = [("active fire", (1.00, 0.28, 0.10)), ("smoke", (0.66, 0.70, 0.78)),
                ("vegetation", (0.22, 0.55, 0.20)), ("burn scar", (0.42, 0.16, 0.10)),
                ("bare ground", (0.56, 0.46, 0.32)), ("water cloud", (0.60, 0.95, 0.95)),
                ("water", (0.04, 0.07, 0.13))]
_LEGEND_AIRMASS = [("moist tropical", (0.28, 0.65, 0.25)), ("dry / stratospheric", (0.86, 0.42, 0.12)),
                   ("cold polar air", (0.32, 0.32, 0.75)), ("cold cloud tops", (0.92, 0.92, 0.95))]
_LEGEND_DUST = [("dust / SAL", (0.88, 0.42, 0.80)), ("thick ice cloud", (0.58, 0.22, 0.20)),
                ("thin cirrus", (0.10, 0.09, 0.18)), ("low water cloud", (0.74, 0.68, 0.36)),
                ("clear / desert", (0.42, 0.55, 0.80))]
_LEGEND_DAYCONV = [("strong updraft", (0.96, 0.92, 0.22)), ("overshooting top", (0.98, 0.72, 0.14)),
                   ("thick cold cloud", (0.90, 0.92, 0.96)), ("thin cirrus", (0.22, 0.28, 0.60)),
                   ("warm low cloud", (0.32, 0.72, 0.60))]

ABI_RGB_RECIPES = {
    201: dict(label="Day Cloud Phase RGB",
              channels=('13', '02', '05'),
              comps=[('13', 280.65, 219.65, 1.0), ('02', 0.0, 0.78, 1.0), ('05', 0.01, 0.59, 1.0)],
              caption="R 10.3µm (cold=bright) · G 0.64µm · B 1.6µm  —  ice cloud orange/red · water cloud cyan/white · fog/stratus teal · snow green",
              legend=_LEGEND_DCP),
    202: dict(label="Nighttime Microphysics RGB",
              channels=('07', '13', '15'),
              comps=[('15-13', -6.7, 2.6, 1.0), ('13-07', -3.1, 5.2, 1.0), ('13', 243.55, 292.65, 1.0)],
              caption="R 12.3−10.3 · G 10.3−3.9 · B 10.3µm  —  fog/stratus mint · convection red (darker = colder/deeper) · thin cirrus dark purple",
              legend=_LEGEND_NTM),
    203: dict(label="Fire RGB (Day Land Cloud Fire)",
              channels=('02', '03', '06'),
              comps=[('06', 0.0, 1.0, 1.0), ('03', 0.0, 1.0, 1.0), ('02', 0.0, 1.0, 1.0)],
              caption="R 2.2µm · G 0.86µm · B 0.64µm  —  active fires glow red · smoke hazy blue-gray · vegetation green · burn scars maroon · water/ice blue",
              legend=_LEGEND_FIRE),
    204: dict(label="Sandwich (Vis + IR)",
              channels=('02', '13'), sandwich=('02', '13'),
              caption="0.64µm visible luminance (IR-gray luminance at night) × IR enhancement on cloud tops colder than −20 °C  —  day & night"),
    205: dict(label="Airmass RGB",
              channels=('08', '10', '12', '13'),
              comps=[('08-10', -26.2, 0.6, 1.0), ('12-13', -43.2, 6.7, 1.0), ('08', 243.9, 208.5, 1.0)],
              caption="R WV6.2−7.3 · G O₃9.6−IR10.3 · B WV6.2  —  stratospheric/dry intrusion red-orange · polar airmass blue · moist tropics green",
              legend=_LEGEND_AIRMASS),
    # Dust: all-longwave-IR, so it works DAY AND NIGHT (unlike the reflective
    # RGBs). Saharan Air Layer / dust plumes read magenta-pink. Green gamma 2.5
    # is the standard dust stretch -- it's what separates dust from thin cloud.
    206: dict(label="Dust RGB",
              channels=('11', '13', '15'),
              comps=[('15-13', -4.0, 2.0, 1.0), ('13-11', 0.0, 15.0, 2.5), ('13', 261.0, 289.0, 1.0)],
              caption="R 12.3−10.3 · G 10.3−8.4 · B 10.3µm  —  dust/SAL magenta-pink · thick ice cloud red-brown · thin cirrus black · low cloud ochre (day & night)",
              legend=_LEGEND_DUST),
    # Day Convection (a.k.a. Severe Storms RGB): strong updrafts / overshooting
    # tops glow yellow. Uses reflective bands -> daytime product.
    207: dict(label="Day Convection RGB",
              channels=('02', '05', '07', '08', '10', '13'),
              comps=[('08-10', -35.0, 5.0, 1.0), ('07-13', -5.0, 60.0, 1.0), ('05-02', -0.75, 0.25, 1.0)],
              caption="R 6.2−7.3 · G 3.9−10.3 · B 1.6−0.64µm  —  strong updrafts/severe yellow · overshooting tops · thick cloud white · thin cirrus blue (day)",
              legend=_LEGEND_DAYCONV),
}

# AHI via ISatSS tiles (native AHI band numbering: B03=0.64, B05=1.6, B06=2.3,
# B07=3.9, B08=6.2, B10=7.3, B12=9.6, B13=10.4, B15=12.4). No 1.37 µm cirrus
# band exists on AHI. Same quick-guide stretches as ABI.
AHI_RGB_RECIPES = {
    201: dict(label="Day Cloud Phase RGB",
              channels=('M1C13', 'M1C03', 'M1C05'),
              comps=[('M1C13', 280.65, 219.65, 1.0), ('M1C03', 0.0, 0.78, 1.0), ('M1C05', 0.01, 0.59, 1.0)],
              caption=ABI_RGB_RECIPES[201]['caption'].replace('10.3', '10.4'),
              legend=_LEGEND_DCP),
    202: dict(label="Nighttime Microphysics RGB",
              channels=('M1C07', 'M1C13', 'M1C15'),
              comps=[('M1C15-M1C13', -6.7, 2.6, 1.0), ('M1C13-M1C07', -3.1, 5.2, 1.0), ('M1C13', 243.55, 292.65, 1.0)],
              caption="R 12.4−10.4 · G 10.4−3.9 · B 10.4µm  —  fog/stratus mint · convection red (darker = colder/deeper) · thin cirrus dark purple",
              legend=_LEGEND_NTM),
    203: dict(label="Fire RGB (Day Land Cloud Fire)",
              channels=('M1C03', 'M1C04', 'M1C06'),
              comps=[('M1C06', 0.0, 1.0, 1.0), ('M1C04', 0.0, 1.0, 1.0), ('M1C03', 0.0, 1.0, 1.0)],
              caption="R 2.3µm · G 0.86µm · B 0.64µm  —  active fires glow red · smoke hazy blue-gray · vegetation green · burn scars maroon · water/ice blue",
              legend=_LEGEND_FIRE),
    204: dict(label="Sandwich (Vis + IR)",
              channels=('M1C03', 'M1C13'), sandwich=('M1C03', 'M1C13'),
              caption="0.64µm visible luminance (IR-gray luminance at night) × IR enhancement on cloud tops colder than −20 °C  —  day & night"),
    205: dict(label="Airmass RGB",
              channels=('M1C08', 'M1C10', 'M1C12', 'M1C13'),
              comps=[('M1C08-M1C10', -26.2, 0.6, 1.0), ('M1C12-M1C13', -43.2, 6.7, 1.0), ('M1C08', 243.9, 208.5, 1.0)],
              caption=ABI_RGB_RECIPES[205]['caption'].replace('10.3', '10.4'),
              legend=_LEGEND_AIRMASS),
    206: dict(label="Dust RGB",
              channels=('M1C11', 'M1C13', 'M1C15'),
              comps=[('M1C15-M1C13', -4.0, 2.0, 1.0), ('M1C13-M1C11', 0.0, 15.0, 2.5), ('M1C13', 261.0, 289.0, 1.0)],
              caption="R 12.4−10.4 · G 10.4−8.6 · B 10.4µm  —  dust/SAL magenta-pink · thick ice cloud red-brown · thin cirrus black · low cloud ochre (day & night)",
              legend=_LEGEND_DUST),
    207: dict(label="Day Convection RGB",
              channels=('M1C03', 'M1C05', 'M1C07', 'M1C08', 'M1C10', 'M1C13'),
              comps=[('M1C08-M1C10', -35.0, 5.0, 1.0), ('M1C07-M1C13', -5.0, 60.0, 1.0), ('M1C05-M1C03', -0.75, 0.25, 1.0)],
              caption="R 6.2−7.3 · G 3.9−10.4 · B 1.6−0.64µm  —  strong updrafts/severe yellow · overshooting tops · thick cloud white · thin cirrus blue (day)",
              legend=_LEGEND_DAYCONV),
}

# SEVIRI (Meteosat 0°/IODC via Data Tailor). No 2.2 µm channel, so 203 is the
# EUMETSAT Natural Colour RGB (its fire/burn-scar workhorse) instead of Day
# Land Cloud Fire, and there is no Cirrus/Particle-Size product at all.
# Stretch ranges are the EUMETSAT standard ones (they differ from the GOES
# quick-guide values for NT microphysics / airmass).
SEVIRI_RGB_RECIPES = {
    201: dict(label="Day Cloud Phase RGB",
              channels=('IR_108', 'VIS006', 'IR_016'),
              comps=[('IR_108', 280.65, 219.65, 1.0), ('VIS006', 0.0, 0.78, 1.0), ('IR_016', 0.01, 0.59, 1.0)],
              caption="R 10.8µm (cold=bright) · G 0.6µm · B 1.6µm  —  ice cloud orange/red · water cloud cyan/white · fog/stratus teal · snow green",
              legend=_LEGEND_DCP),
    202: dict(label="Nighttime Microphysics RGB",
              channels=('IR_039', 'IR_108', 'IR_120'),
              comps=[('IR_120-IR_108', -4.0, 2.0, 1.0), ('IR_108-IR_039', 0.0, 10.0, 1.0), ('IR_108', 243.0, 293.0, 1.0)],
              caption="R 12.0−10.8 · G 10.8−3.9 · B 10.8µm  —  fog/stratus mint · convection red (darker = colder/deeper) · thin cirrus dark purple",
              legend=_LEGEND_NTM),
    203: dict(label="Natural Color RGB",
              channels=('VIS006', 'VIS008', 'IR_016'),
              comps=[('IR_016', 0.0, 1.0, 1.0), ('VIS008', 0.0, 1.0, 1.0), ('VIS006', 0.0, 1.0, 1.0)],
              caption="R 1.6µm · G 0.8µm · B 0.6µm  —  vegetation green · snow/ice cyan · water cloud white · burn scars dark red",
              legend=[("vegetation", (0.25, 0.60, 0.20)), ("snow / ice", (0.30, 0.90, 0.95)),
                      ("water cloud", (0.90, 0.93, 0.95)), ("bare ground", (0.65, 0.50, 0.40)),
                      ("burn scar", (0.45, 0.20, 0.15)), ("water", (0.04, 0.07, 0.13))]),
    204: dict(label="Sandwich (Vis + IR)",
              channels=('VIS006', 'IR_108'), sandwich=('VIS006', 'IR_108'),
              caption="0.6µm visible luminance (IR-gray luminance at night) × IR enhancement on cloud tops colder than −20 °C  —  day & night"),
    205: dict(label="Airmass RGB",
              channels=('WV_062', 'WV_073', 'IR_097', 'IR_108'),
              comps=[('WV_062-WV_073', -25.0, 0.0, 1.0), ('IR_097-IR_108', -40.0, 5.0, 1.0), ('WV_062', 243.0, 208.0, 1.0)],
              caption="R WV6.2−7.3 · G O₃9.7−IR10.8 · B WV6.2  —  stratospheric/dry intrusion red-orange · polar airmass blue · moist tropics green",
              legend=_LEGEND_AIRMASS),
    # SEVIRI's original Dust RGB (the EUMETSAT product these all descend from):
    # 3 channels, all IR -> day & night. IR_087 is the 8.7µm split-window band.
    206: dict(label="Dust RGB",
              channels=('IR_087', 'IR_108', 'IR_120'),
              comps=[('IR_120-IR_108', -4.0, 2.0, 1.0), ('IR_108-IR_087', 0.0, 15.0, 2.5), ('IR_108', 261.0, 289.0, 1.0)],
              caption="R 12.0−10.8 · G 10.8−8.7 · B 10.8µm  —  dust/SAL magenta-pink · thick ice cloud red-brown · thin cirrus black · low cloud ochre (day & night)",
              legend=_LEGEND_DUST),
    # 6-channel day product -> SIX Data Tailor jobs per frame (watch the ledger).
    207: dict(label="Day Convection RGB",
              channels=('VIS006', 'IR_016', 'IR_039', 'WV_062', 'WV_073', 'IR_108'),
              comps=[('WV_062-WV_073', -35.0, 5.0, 1.0), ('IR_039-IR_108', -5.0, 60.0, 1.0), ('IR_016-VIS006', -0.75, 0.25, 1.0)],
              caption="R 6.2−7.3 · G 3.9−10.8 · B 1.6−0.6µm  —  strong updrafts/severe yellow · overshooting tops · thick cloud white · thin cirrus blue (day)",
              legend=_LEGEND_DAYCONV),
}


def _stretch_rgb_component(vals, lo, hi, gamma=1.0):
    """Linear (lo->0, hi->1) stretch with optional gamma; hi < lo inverts. NaN stays NaN."""
    a = (np.asarray(vals, dtype='float64') - lo) / (hi - lo)
    a = np.clip(a, 0.0, 1.0)
    if gamma and gamma != 1.0:
        a = a ** (1.0 / gamma)
    return a


def _compose_rgb(recipe, data):
    """Build the (ny, nx, 3) float RGB from a recipe and {channel_token: 2D array}.
    Inputs must already be reflectance 0-1 / BT Kelvin (see recipe tables)."""
    comps = []
    for expr, lo, hi, gamma in recipe['comps']:
        parts = expr.split('-')
        vals = data[parts[0]] - data[parts[1]] if len(parts) == 2 else data[expr]
        comps.append(_stretch_rgb_component(vals, lo, hi, gamma))
    return np.dstack(comps)


# Where the Sandwich's IR tint starts feathering in over the visible, and how
# far below that it takes to reach full strength. Module constants because the
# blend is rendered in two places now -- here, from radiance, and in
# sector_map's live map preview, from SLIDER's 8-bit counts -- and a tint that
# starts at a different temperature in the preview than in the product is a map
# that lies about which tops are cold.
SANDWICH_COLD_START_C = -20.0
SANDWICH_FEATHER_C = 15.0

# Day/night luminance handover. The visible term carries the Sandwich by day
# but is noise after sunset -- a meso loop parked on a Pacific storm used to
# render twelve black hours out of every day. Below a few degrees of sun the
# luminance crossfades (per pixel, across the terminator) to an IR-derived
# gray, cold tops bright, so night frames keep their structure under the very
# same tint. mu0 = cos(solar zenith).
SANDWICH_DAY_MU = 0.156        # cos(81 deg): full visible luminance sunward of this
SANDWICH_NIGHT_MU = 0.052      # cos(87 deg): pure IR luminance darkward of this
SANDWICH_NIGHT_WARM_C = 30.0   # night gray anchor: this BT and warmer sit at the floor
SANDWICH_NIGHT_SPAN_C = 100.0  # ...brightening linearly to 1.0 at warm-span (-70 C)
SANDWICH_NIGHT_FLOOR = 0.04    # never quite black: night surface reads as scene, not space


def _geos_mu0_grid(x_m, y_m, central_lon, when_utc, satellite_height=35785831.0,
                   sweep='y', coarse=64):
    """cos(solar zenith) over a geostationary grid (1-D x/y in metres, passed in
    DATA order so the result stays row-aligned), computed coarse and
    nearest-upsampled -- SZA is smooth at these scales. Off-disk pixels come
    back NaN; None when time/navigation is missing (-> day-only blend)."""
    if when_utc is None:
        return None
    try:
        gx = np.linspace(float(x_m[0]), float(x_m[-1]), coarse)
        gy = np.linspace(float(y_m[0]), float(y_m[-1]), coarse)
        XX, YY = np.meshgrid(gx, gy)
        proj = ccrs.Geostationary(satellite_height=satellite_height,
                                  central_longitude=central_lon, sweep_axis=sweep)
        ll = ccrs.PlateCarree().transform_points(proj, XX, YY)
        lon, lat = ll[..., 0], ll[..., 1]
        bad = ~np.isfinite(lon) | (np.abs(lon) > 1e9)
        mu_c = _solar_zenith_cos(np.where(bad, 0.0, lat), np.where(bad, 0.0, lon),
                                 when_utc)
        mu_c = np.where(bad, np.nan, mu_c)
        ny, nx = len(y_m), len(x_m)
        ri = np.clip(np.arange(ny) * coarse // ny, 0, coarse - 1)
        ci = np.clip(np.arange(nx) * coarse // nx, 0, coarse - 1)
        return mu_c[np.ix_(ri, ci)]
    except Exception as e:
        logging.warning(f"Sandwich mu0 grid unavailable ({e}); day-only blend.")
        return None


def _goes_ds_mu0(ds):
    """Sandwich day/night mask for a parsed ABI dataset: cos(solar zenith) on
    its y/x grid at the scan time. None -> callers render the day-only blend."""
    try:
        gip = None
        for _k in ("goes_imager_projection", "geostationary"):
            if _k in ds:
                gip = ds[_k]; break
        if gip is None or 'x' not in ds.dims or 'y' not in ds.dims:
            return None
        H = float(gip.perspective_point_height)
        lon0 = float(gip.longitude_of_projection_origin)
        sweep = str(getattr(gip, 'sweep_angle_axis', 'x'))
        # Same units dance as _crop_goes_to_box: post-parse_cf coords may be
        # metres already, or still scan-angle radians.
        x_units = str(ds['x'].attrs.get('units', '')).lower()
        scale = 1.0 if x_units.startswith('m') else H
        x_m = np.asarray(ds['x'].values, dtype='float64') * scale
        y_m = np.asarray(ds['y'].values, dtype='float64') * scale
        when = None
        if 't' in ds:
            tv = np.asarray(ds['t'].values).ravel()[0]
            when = dt.fromtimestamp(int(np.datetime64(tv, 's').astype('int64')),
                                    tz=timezone.utc)
        else:
            iso = str(ds.attrs.get('time_coverage_end',
                                   ds.attrs.get('time_coverage_start', '')))
            if iso:
                when = dt.fromisoformat(iso.rstrip('Z')).replace(tzinfo=timezone.utc)
        return _geos_mu0_grid(x_m, y_m, lon0, when, satellite_height=H, sweep=sweep)
    except Exception as e:
        logging.warning(f"Sandwich day/night mask unavailable ({e}); day-only blend.")
        return None


def _sandwich_rgb(vis_refl, bt_k, cold_start_c=SANDWICH_COLD_START_C,
                  feather_c=SANDWICH_FEATHER_C, mu0=None):
    """Vis/IR 'sandwich': scene luminance multiplied by the house IR enhancement
    (the plot_goes Ch14 palette) over cold cloud tops. Warm/clear scene stays pure
    grayscale; the tint feathers in from cold_start_c down over feather_c degrees
    so there's no hard seam. By day the luminance is the visible band (adaptive
    white point + gamma, same as the single-band product); where `mu0` (cos solar
    zenith, array broadcastable to the fields) says the sun is down it crossfades
    to an IR-derived gray -- cold tops bright -- so night frames keep their
    structure instead of rendering black. mu0=None keeps the historical day-only
    blend (sector_map's preview contract depends on it)."""
    v = np.asarray(vis_refl, dtype='float64')
    bt_c = np.asarray(bt_k, dtype='float64') - 273.15
    space = ~np.isfinite(v) & ~np.isfinite(bt_c)
    # Same adaptive white point + gamma as the single-band visible product.
    lit = v[np.isfinite(v) & (v > 0.02)]
    white = np.nanpercentile(lit, 95) if lit.size > 100 else 1.0
    white = float(np.clip(white, 0.15, 1.0))
    v = np.clip(np.nan_to_num(v, nan=0.0) / (white + 1e-6), 0.0, 1.0) ** 0.55
    if mu0 is not None:
        night = np.clip((SANDWICH_NIGHT_WARM_C - bt_c) / SANDWICH_NIGHT_SPAN_C,
                        SANDWICH_NIGHT_FLOOR, 1.0)
        night = np.where(np.isfinite(bt_c), night, 0.0)
        dayw = np.clip((np.asarray(mu0, dtype='float64') - SANDWICH_NIGHT_MU)
                       / (SANDWICH_DAY_MU - SANDWICH_NIGHT_MU), 0.0, 1.0)
        dayw = np.nan_to_num(dayw, nan=1.0)   # off-disk/unknown -> historical day path
        v = dayw * v + (1.0 - dayw) * night
    cmap, norm = _goes_ir_wv_cmap('ch 14')[:2]
    col = cmap(norm(np.nan_to_num(bt_c, nan=56.0)))[..., :3]
    w = np.clip((cold_start_c - bt_c) / max(feather_c, 1e-6), 0.0, 1.0)
    w = np.nan_to_num(w, nan=0.0)[..., None]
    rgb = v[..., None] * ((1.0 - w) + w * col)
    rgb[space] = np.nan          # keep true space/fill transparent, not black
    return rgb


def _wrap_rgb_caption(caption):
    """Captions are 'channels  —  interpretation'; break at the em dash so the
    strip under the map never overruns the figure width."""
    if caption and '—' in caption and len(caption) > 70:
        head, _, tail = caption.partition('—')
        return f"{head.strip()}\n{tail.strip()}"
    return caption


def _sandwich_tint_cmap(cold_start_c=SANDWICH_COLD_START_C,
                        feather_c=SANDWICH_FEATHER_C,
                        bt_min=-110.0, bt_max=-5.0):
    """(cmap, norm) reproducing the Sandwich IR tint exactly as blended over a
    white (vis=1) pixel: full house-IR color for cold tops, feathering to pure
    gray as BT warms through cold_start_c."""
    from matplotlib.colors import ListedColormap
    ircmap, irnorm = _goes_ir_wv_cmap('ch 14')[:2]
    bts = np.linspace(bt_min, bt_max, 256)
    w = np.clip((cold_start_c - bts) / max(feather_c, 1e-6), 0.0, 1.0)[:, None]
    cols = (1.0 - w) + w * ircmap(irnorm(bts))[:, :3]
    return ListedColormap(cols), Normalize(vmin=bt_min, vmax=bt_max)


def rgb_chip_row(axes, row_chips, y0, y1, fs, text_outline, gap=0.012,
                 x0=0.0, x1=1.0, clip=False, lw=1.4, zorder=2):
    """One row of RGB interpretation swatches, in `axes` fractions.

    Shared by the plate's colorbar strip (_draw_rgb_scale) and the plain
    picture's key over the imagery (_bare_rgb_key) so the two can never end up
    describing the same composite differently. Rows below a band pass negative
    y and clip=False; a key drawn inside a map passes clip=True, since there the
    axes edge is the edge of the picture.

    A chip whose color is a LIST renders as a smooth gradient (e.g. the NT-Micro
    convection ramp) and gets extra width for its longer label."""
    from matplotlib.patches import Rectangle
    h = y1 - y0
    weights = [1.9 if isinstance(col, (list,)) else 1.0 for _, col in row_chips]
    wsum = sum(weights) or 1.0
    avail = (x1 - x0) - gap * (len(row_chips) - 1)
    x = x0
    for (label, col), wt in zip(row_chips, weights):
        w = avail * (wt / wsum)
        if isinstance(col, list):
            # Interpolate the color stops into thin slivers, then outline the
            # whole chip so it reads as ONE swatch with a ramp inside it.
            steps = 48
            for si in range(steps):
                f = si / (steps - 1.0) * (len(col) - 1)
                i0 = min(int(f), len(col) - 2)
                t = f - i0
                c = tuple((1 - t) * a + t * b for a, b in zip(col[i0], col[i0 + 1]))
                axes.add_patch(Rectangle((x + w * si / steps, y0),
                                         w / steps * 1.06, h,
                                         transform=axes.transAxes, facecolor=c,
                                         edgecolor='none', clip_on=clip,
                                         zorder=zorder))
            axes.add_patch(Rectangle((x, y0), w, h, transform=axes.transAxes,
                                     facecolor='none', edgecolor=GLASS_ACCENT,
                                     linewidth=lw, clip_on=clip,
                                     zorder=zorder + 0.5))
        else:
            axes.add_patch(Rectangle((x, y0), w, h, transform=axes.transAxes,
                                     facecolor=col, edgecolor=GLASS_ACCENT,
                                     linewidth=lw, clip_on=clip, zorder=zorder))
        axes.text(x + w / 2.0, (y0 + y1) / 2.0, label,
                  transform=axes.transAxes, ha='center', va='center',
                  color='white', fontsize=fs, weight='bold',
                  path_effects=text_outline, zorder=zorder + 1, clip_on=clip)
        x += w + gap


def _draw_rgb_scale(fig, cax, recipe, text_outline, caption=None):
    """Fill the colorbar strip for an RGB product.

    Sandwich -> two REAL colorbars: visible reflectance (the luminance term) and
    the IR tint ramp (colors only engage below -20 C, exactly like the blend).
    Every other recipe -> a quick-guide swatch key of the scene colors the
    composite actually produces, with the channel lineup underneath. Crowded
    keys (>= 6 chips: NT-Micro / Day Cloud Phase / Fire) split into TWO rows,
    the second hanging below the cax band and the channel caption below both.
    Falls back to the plain text caption when no recipe/legend is available.

    Returns the EXTRA depth used below the single-row envelope, in cax-height
    units (0.0 for one row / sandwich / caption-only). Callers must extend
    their save bbox bottom by `extra * <cax fig-height>` — and shift anything
    they stack under the strip (the RGB+radar dBZ bar) down by the same —
    or the second row lands on the channel caption / stacked bar."""
    import matplotlib.cm as _mcm
    from matplotlib.patches import Rectangle

    def _style_cbar(cb, label):
        cb.set_label(label, color=GLASS_ACCENT, path_effects=text_outline,
                     weight='bold', fontsize=10)
        cb.ax.tick_params(labelcolor='white', labelsize=9)
        cb.outline.set_edgecolor(GLASS_ACCENT)
        cb.outline.set_linewidth(1.8)
        for t in cb.ax.get_xticklabels():
            t.set_path_effects(text_outline)
            t.set_fontweight('bold')

    recipe = recipe or {}
    pos = cax.get_position()
    cax.set_axis_off()

    if 'sandwich' in recipe:
        # Left bar: the visible-luminance term.
        lax = fig.add_axes([pos.x0, pos.y0, pos.width * 0.44, pos.height])
        vis_sm = _mcm.ScalarMappable(norm=Normalize(0.0, 1.0), cmap='gray')
        vis_sm.set_array([])
        cb1 = fig.colorbar(vis_sm, cax=lax, orientation='horizontal')
        cb1.set_ticks([0.0, 0.25, 0.5, 0.75, 1.0])
        _style_cbar(cb1, "Luminance — visible (day) · IR gray (night)")
        # Right bar: the IR tint ramp, feather included.
        rax = fig.add_axes([pos.x0 + pos.width * 0.56, pos.y0,
                            pos.width * 0.44, pos.height])
        tcmap, tnorm = _sandwich_tint_cmap()
        ir_sm = _mcm.ScalarMappable(norm=tnorm, cmap=tcmap)
        ir_sm.set_array([])
        cb2 = fig.colorbar(ir_sm, cax=rax, orientation='horizontal', extend='both')
        cb2.set_ticks([-110, -90, -70, -50, -35, -20])
        _style_cbar(cb2, "IR-tinted cloud-top temp (°C) — gray above −20")
        return 0.0

    chips = recipe.get('legend')
    # Left on the figure for the plain save, which has the map axes but not the
    # engine's locals -- same route _plate_colorbar takes to the scale. Set even
    # when there are no chips, so a product with a caption-only key is known to
    # have nothing to draw rather than looking un-asked.
    try:
        fig._fb_rgb_key = (recipe, caption) if chips else None
    except Exception:
        pass
    if not chips:
        # No swatch key defined: keep the plain two-line caption behavior.
        if caption:
            cax.text(0.5, 0.5, _wrap_rgb_caption(caption), transform=cax.transAxes,
                     ha='center', va='center', color='white', fontsize=9.5,
                     weight='bold', path_effects=text_outline)
        return 0.0

    n = len(chips)
    gap = 0.012

    def _chip_row(row_chips, y0, y1, fs):
        rgb_chip_row(cax, row_chips, y0, y1, fs, text_outline, gap=gap,
                     clip=False)

    if n >= 6:
        # Crowded key -> two rows (top row keeps the cax band, second row hangs
        # 0.25 band-heights below it). Full-height chips both rows: half-height
        # chips inside the band can't hold 8-9 pt labels. The channel caption
        # moves under the pair with the same 0.85 clearance the single row had.
        split = (n + 1) // 2
        _chip_row(chips[:split], 0.0, 1.0, 9.0)
        _chip_row(chips[split:], -1.25, -0.25, 9.0)
        cap_y, extra = -2.10, 1.25
    else:
        _chip_row(chips, 0.0, 1.0, 9.5)
        cap_y, extra = -0.85, 0.0
    # Channel lineup goes where a colorbar's tick labels would sit.
    head = (caption or recipe.get('caption') or '').split('—')[0].strip()
    if head:
        cax.text(0.5, cap_y, head, transform=cax.transAxes,
                 ha='center', va='top', color='white', fontsize=9,
                 weight='bold', path_effects=text_outline)
    return extra


def _rgb_to_rgba_plot(rgb):
    """(ny,nx,3) float RGB with NaNs -> (ny,nx,4) RGBA for imshow: NaN triples get
    alpha 0 so space/fill shows the axes background instead of black."""
    # float32 throughout: imshow treats any float dtype identically, and a
    # full-disk RGBA at float64 would be ~1 GB on its own.
    f = np.asarray(rgb, dtype='float32')
    alpha = np.isfinite(f).all(axis=-1)
    out = np.concatenate([np.clip(np.nan_to_num(f, nan=0.0), 0.0, 1.0),
                          alpha[..., None].astype('float32')], axis=-1)
    return out


def _fetch_goes_mcmip_rgb(satellite_name, scan_area, region, product_code,
                          frame_offset=0, storm_box=None, progress=lambda f, m: None):
    """Fetch ONE ABI-L2-MCMIP file (all 16 CMI bands, co-registered on the 2 km
    grid — no cross-resolution regridding needed for band math) off AWS S3 and
    build the requested RGB product. Returns (ds, arr, rgb, recipe): ds/arr are
    CF-parsed exactly like the single-channel products (arr = the recipe's first
    band, so plot_goes derives projection/coords the usual way) and rgb is the
    (ny, nx, 3) float composite aligned with arr."""
    if not S3FS_AVAILABLE:
        raise ImportError("s3fs required for S3 data. Run 'pip install s3fs'")
    recipe = ABI_RGB_RECIPES[int(product_code)]

    if scan_area == 'FullDisk':
        dirname, tok = 'ABI-L2-MCMIPF', 'MCMIPF'
    elif scan_area == 'CONUS':
        dirname, tok = 'ABI-L2-MCMIPC', 'MCMIPC'
    elif scan_area == 'Mesoscale-1':
        dirname, tok = 'ABI-L2-MCMIPM', 'MCMIPM1'
    elif scan_area == 'Mesoscale-2':
        dirname, tok = 'ABI-L2-MCMIPM', 'MCMIPM2'
    else:
        raise ValueError(f"RGB products need an S3 MCMIP scan area, not {scan_area!r}")

    # Operational bird first, then its on-orbit standby (same chain as the
    # single-channel CMIP fetch).
    url, bucket, sat_id, is_backup = _goes_s3_latest(
        satellite_name, dirname, f"OR_ABI-L2-{tok}-M6_G{{sat}}_",
        frame_offset=frame_offset)
    fs = s3fs.S3FileSystem(anon=True)
    # Local-first: RGB loops read one whole MCMIP object per frame -- exactly
    # what goes_prefetch mirrors (fd_rgb / conus_rgb / meso*_rgb sectors). Hit
    # -> plain disk read; miss -> stream it AND mirror it, so a re-run of the
    # same loop is a hit even for a sector the cron doesn't cover.
    _fh = _goes_open_local_first(url, fs=fs, what="GOES MCMIP")

    progress(0.30, f"Downloading {scan_area} multi-band data...")
    # The dataset closes with the file. What leaves this block is the bands
    # (materialized below) and a `ds` that plot_goes only asks for attributes
    # and index coordinates -- both in memory once opened, neither a read.
    with _fh as f, xr.open_dataset(f, engine='h5netcdf') as _raw:
        ds = _raw.drop_vars(['x_image', 'y_image'], errors='ignore')
        ds = ds.metpy.parse_cf()

        if storm_box is not None:
            ds = _crop_goes_to_box(ds, storm_box[0], storm_box[1], storm_box[2])
        elif (region in US_REGIONAL_CROPS or region in WEST_HEMI_REGIONS
              or region in EAST_HEMI_REGIONS):
            # same gating as the single-channel S3 path in sat()
            ds = _crop_goes_to_extent(ds, CUSTOM_REGIONS[region])

        skip = goes_decimate_skip(region)
        if skip > 1 and 'x' in ds.dims and 'y' in ds.dims:
            ds = ds.isel(x=slice(None, None, skip), y=slice(None, None, skip))

        progress(0.50, "Reading recipe bands...")
        data = {}
        for ctok in recipe['channels']:
            v = ds[f'CMI_C{ctok}' if not ctok.startswith('CMI') else ctok]
            data[ctok] = np.asarray(v.values, dtype='float64')   # reflectance 0-1 / BT K
        arr = ds[f"CMI_C{recipe['channels'][0]}"].metpy.quantify().load()
        # After any crop/decimation, so the mask lands row-aligned with `data`.
        mu0 = _goes_ds_mu0(ds) if 'sandwich' in recipe else None

    progress(0.60, "Compositing RGB...")
    if 'sandwich' in recipe:
        vt, it = recipe['sandwich']
        rgb = _sandwich_rgb(data[vt], data[it], mu0=mu0)
    else:
        rgb = _compose_rgb(recipe, data)
    return ds, arr, rgb, recipe, sat_id, is_backup


def _resample_geos_indices(x_m, y_m, proj, tgt_lon1d, tgt_lat1d):
    """Precompute the nearest-neighbour index maps from a regular geostationary
    grid onto a regular lon/lat target grid: (ri, ci, valid). Splitting this
    from the sampling lets multi-channel loads (RGB composites) project the
    target ONCE and index every channel with it."""
    TL, TA = np.meshgrid(tgt_lon1d, tgt_lat1d)
    X, Y = proj(TL, TA)                       # lon/lat -> geos metres (off-disk -> inf)
    x0, dx = float(x_m[0]), float(x_m[1] - x_m[0])
    y0, dy = float(y_m[0]), float(y_m[1] - y_m[0])
    with np.errstate(invalid='ignore'):
        ci = np.round((X - x0) / dx)
        ri = np.round((Y - y0) / dy)
    valid = (np.isfinite(X) & np.isfinite(Y) & np.isfinite(ci) & np.isfinite(ri)
             & (ci >= 0) & (ci < len(x_m)) & (ri >= 0) & (ri < len(y_m)))
    ci_i = np.where(valid, ci, 0).astype(np.intp)
    ri_i = np.where(valid, ri, 0).astype(np.intp)
    return ri_i, ci_i, valid


def _resample_geos_apply(values, ri_i, ci_i, valid):
    out = np.full(valid.shape, np.nan, dtype='float64')
    sampled = values[ri_i, ci_i]
    out[valid] = sampled[valid]
    return out


def _resample_geos_to_lonlat(x_m, y_m, values, proj, tgt_lon1d, tgt_lat1d):
    """Nearest-neighbour resample a regular geostationary grid (x_m/y_m metres,
    `values` 2D, `proj` a pyproj geos Proj) onto a regular lon/lat target grid.
    Vectorised (forward-project the target once, index the source), so it's fast.
    Off-disk / off-grid targets come back NaN."""
    return _resample_geos_apply(values,
                                *_resample_geos_indices(x_m, y_m, proj,
                                                        tgt_lon1d, tgt_lat1d))


def _goes_scan_start(path):
    """Scan-start time from an ABI filename's `_sYYYYDDDHHMMSSm` token, as a
    tz-aware UTC datetime. None if the token is missing/unparseable."""
    import re
    m = re.search(r'_s(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})', os.path.basename(str(path)))
    if not m:
        return None
    y, doy, hh, mm, ss = (int(g) for g in m.groups())
    try:
        return (dt(y, 1, 1, tzinfo=timezone.utc)
                + timedelta(days=doy - 1, hours=hh, minutes=mm, seconds=ss))
    except ValueError:
        return None


def _composite_fetch_side(sat_id, bucket, channel_str, scan_area='CONUS',
                          extent=None, offset=0, skip=2, target_time=None):
    """Newest GOES imagery for one satellite side, decimated by `skip`. scan_area
    is 'CONUS' or 'FullDisk' (full disk index-cropped to `extent` in geostationary
    space before load so only that slice is read).

    `target_time` (tz-aware UTC) selects the scan NEAREST that time instead of the
    newest one -- used by the cross-agency composites so the GOES pane is aged to
    match whatever slot the Meteosat pane landed on (see build_composite_grid).

    channel_str a STRING ('14') -> single-channel CMIP file; returns
        (x_m, y_m, proj, values2d, timestamp_str, channel_num)
    with values in °C for IR/WV or raw reflectance for VIS (legacy contract).

    channel_str a LIST/TUPLE of tokens (('07','13','15')) -> ONE multi-band
    MCMIP file (all bands co-registered on the 2 km grid); returns
        (x_m, y_m, proj, {token: values2d}, timestamp_str, None)
    with values in recipe units: raw reflectance 0-1 / brightness temp KELVIN."""
    import pyproj
    multi = not isinstance(channel_str, str)
    if multi:
        product = 'ABI-L2-MCMIPC' if scan_area == 'CONUS' else 'ABI-L2-MCMIPF'
    else:
        product = 'ABI-L2-CMIPC' if scan_area == 'CONUS' else 'ABI-L2-CMIPF'
    fs = s3fs.S3FileSystem(anon=True)
    # Caller's bird first (from COMPOSITE_BIRDS), then that side's on-orbit
    # standby -- same outage behavior as the single-bird maps.
    _side = 'east' if any(sat_id == s for _, s in GOES_BUCKET_CHAIN['east']) else 'west'
    _chain = [(bucket, sat_id)] + [p for p in GOES_BUCKET_CHAIN[_side] if p[1] != sat_id]
    now_utc = dt.now(timezone.utc)
    # Walk hour-directories back from the target slot (+30 min so the nearest scan
    # AFTER it is in reach) rather than from now, or an hour-old target falls off
    # the end of the lookback window.
    anchor = (target_time + timedelta(minutes=30)) if target_time else now_utc
    lookback = max(12, (offset + 2) * 2)
    url = None
    for _k, (_bkt, _sid) in enumerate(_chain):
        base = f"{_bkt}/{product}"
        prefix = (f"OR_{product}-M6_G{_sid}_" if multi
                  else f"OR_{product}-M6C{channel_str}_G{_sid}_")
        seen, files = set(), []
        for attempt in range(lookback):
            t = anchor - timedelta(minutes=attempt * 10)
            d = f"{base}/{t.year}/{t.timetuple().tm_yday:03d}/{t.hour:02d}/"
            if d in seen:
                continue
            seen.add(d)
            try:
                files.extend(fs.glob(f"{d}{prefix}*.nc"))
            except Exception:
                pass
        files = sorted(set(files), reverse=True)
        sel = None
        if target_time is not None:
            dated = [(f, _goes_scan_start(f)) for f in files]
            dated = [(f, s) for f, s in dated if s is not None]
            if dated:
                sel, _sstart = min(dated, key=lambda fs:
                                   abs((fs[1] - target_time).total_seconds()))
                logging.info(f"Composite: G{_sid} {scan_area} time-matched to "
                             f"{target_time:%H:%M}Z -> scan {_sstart:%H:%M}Z "
                             f"({(_sstart - target_time).total_seconds() / 60:+.0f} min).")
        if sel is None and offset < len(files):
            sel = files[offset]
        if sel is not None:
            if _k > 0:
                logging.warning(f"Composite fallback: G{sat_id} had no {scan_area} data; "
                                f"serving side from STANDBY G{_sid} ({_bkt}).")
            url = f"s3://{sel}"
            bucket, sat_id = _bkt, _sid
            break
    if url is None:
        raise RuntimeError(f"No GOES {scan_area} C{channel_str} file for "
                           f"{' or '.join('G' + s for _, s in _chain)} at offset {offset} "
                           f"(operational + on-orbit standby).")
    # Local-first: composite CONUS reads the same per-side CMIPC objects the
    # single-bird path does, so a prefetched frame is a straight cache hit here
    # too, and a miss mirrors the object for the next run. (The glob above still
    # runs to pick the newest url; only the multi-MB download is skipped.)
    _fh = _goes_open_local_first(url, fs=fs, what=f"Composite G{sat_id} {scan_area}")
    # Everything returned below is materialized inside this block (the arrays,
    # the projection, the time string), so the dataset closes with the file.
    with _fh as f, xr.open_dataset(f, engine='h5netcdf') as _raw:
        ds = _raw.drop_vars(['x_image', 'y_image'], errors='ignore').metpy.parse_cf()
        # Full disk: crop to the sector box FIRST so only that slice of the disk
        # is read/decoded (a whole-disk read would be gigabytes for the 0.5 km VIS).
        if scan_area == 'FullDisk' and extent is not None:
            ds = _crop_goes_to_extent(ds, extent, pad_deg=2.0)
        if skip > 1 and 'x' in ds.dims and 'y' in ds.dims:
            ds = ds.isel(x=slice(None, None, skip), y=slice(None, None, skip))
        var = None if multi else ds['CMI'].metpy.quantify().load()
        gip = ds['goes_imager_projection']
        H = float(gip.perspective_point_height)
        lon0 = float(gip.longitude_of_projection_origin)
        sweep = str(getattr(gip, 'sweep_angle_axis', 'x'))
        xu = str(ds['x'].attrs.get('units', '')).lower()
        scale = 1.0 if xu.startswith('m') else H
        x_m = ds['x'].values * scale
        y_m = ds['y'].values * scale
        proj = pyproj.Proj(proj='geos', h=H, lon_0=lon0, sweep=sweep,
                           a=float(gip.attrs['semi_major_axis']),
                           b=float(gip.attrs['semi_minor_axis']))
        if multi:
            # Recipe units straight off MCMIP: reflectance 0-1 / BT KELVIN.
            values = {tok: np.asarray(ds[f'CMI_C{tok}'].values, dtype='float64')
                      for tok in channel_str}
            channel_num = None
        else:
            channel_num = int(channel_str)
            if channel_num <= 6:
                values = np.asarray(var.metpy.magnitude, dtype='float64')  # raw reflectance
            else:
                values = np.asarray(var.metpy.convert_units('degC').metpy.magnitude, dtype='float64')
        try:
            ts = np.datetime64(ds['t'].values).astype('datetime64[s]').item().strftime("%Y-%m-%d %H:%M:%S UTC")
        except Exception:
            ts = now_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    return x_m, y_m, proj, values, ts, channel_num


def _composite_fetch_seviri(product_code, offset=0, anchor_time=None):
    """Meteosat-0° (SEVIRI) side for the multi-bird composite. Wraps fetch_seviri
    (EUMETSAT Data Store + Data Tailor; needs eumdac + EUMETSAT_KEY/SECRET) and
    returns the SAME tuple shape as _composite_fetch_side:
        (x_m, y_m, pyproj_geos, values2d, timestamp_str, channel_num)
    with °C for IR_108/WV_062 (Planck-calibrated, same constants as plot_seviri)
    or ~0-1 cos(SZA)-corrected pseudo-reflectance for VIS006."""
    import pyproj
    try:
        import eumdac as _eumdac_check  # noqa: F401
    except ImportError:
        raise ImportError("eumdac required for the Meteosat composite side. "
                          "Run 'pip install eumdac' (and set EUMETSAT_KEY/SECRET).")
    # SEVIRI has no 6.9 um band: ABI's mid WV (9) has always been matched to
    # WV_062, and the upper (8) takes it too; the lower (10) is WV_073.
    channel = {2: 'VIS006', 5: 'IR_016', 8: 'WV_062', 9: 'WV_062', 10: 'WV_073',
               12: 'IR_097', 14: 'IR_108', 114: 'IR_108'}.get(product_code)   # 114 = Dvorak BD
    if channel is None:
        raise ValueError(f"Meteosat composite side supports products 2/5/8/9/10/12/14/114, "
                         f"not {product_code} (RGB composites are GOES-GOES only).")

    # SEVIRI full disk repeats every 15 min; steer the catalog search back per
    # frame. Same slot math the single-bird EUMETSAT maps use -- aged past the
    # NRT license gate and snapped to the repeat-cycle grid. This branch used to
    # ask for a raw `now - 15*offset`, which put the newest few frames of every
    # loop inside the gate: they 403'd, fell through to the aged-slot fallback,
    # and all landed on one shared scene (a dead stop at the end of the loop).
    when = _seviri_slot_time(offset, anchor_time)
    ds, var, valid = fetch_seviri(when, channel, is_iodc=False)
    arr = np.asarray(var.values, dtype='float64').squeeze()
    if arr.ndim != 2:
        raise ValueError(f"Unexpected SEVIRI array shape {arr.shape}")
    # 3712^2 at 3 km native; halve to ~6 km -- matches the composite's ~0.06° output
    # grid and cuts the Planck/SZA work + memory 4x.
    arr = arr[::2, ::2]
    ny, nx = arr.shape

    SEV_EXT = 5568748.2757          # full-disk half-width in metres
    # Use the file's OWN x/y coords when present -- the Data Tailor netCDF is in
    # SEVIRI native scan order (row 0 = SOUTH, y ascending), and the coords encode
    # that. The resampler handles either axis direction. Only synthesize (north-up
    # assumption is WRONG for DT output; south-up matches verified ITCZ/monsoon
    # placement) if the coords are missing.
    if 'x' in ds.coords and 'y' in ds.coords and ds['x'].values.size >= nx * 2 - 1:
        x_m = np.asarray(ds['x'].values, dtype='float64')[::2][:nx]
        y_m = np.asarray(ds['y'].values, dtype='float64')[::2][:ny]
    else:
        x_m = np.linspace(-SEV_EXT, SEV_EXT, nx)
        y_m = np.linspace(-SEV_EXT, SEV_EXT, ny)   # row 0 = south (native scan order)
    proj = pyproj.Proj(proj='geos', h=35785831.0, lon_0=0.0, sweep='y',
                       a=6378169.0, b=6356583.8)   # MSG navigation constants

    if channel in SEVIRI_PLANCK:
        # Data Tailor serves RADIANCE (0..~150); convert to °C with the shared
        # SEVIRI Planck table (magnitude-triggered inside the helper, because
        # fetch_seviri STAMPS units='K' onto radiance when units are missing —
        # a units check would wrongly skip the calibration -> ~-196°C fields).
        values = _seviri_planck_bt_k(arr, channel) - 273.15
    else:
        # VIS006 radiance -> cos(SZA)-corrected pseudo-reflectance normalized to
        # ~0-1 by its lit p95, landing on ABI's reflectance-factor scale; the
        # composite's seam gain-match then trims the residual difference.
        mu = None
        try:
            cs = 64
            gx = np.linspace(x_m[0], x_m[-1], cs)   # follow the actual axis order
            gy = np.linspace(y_m[0], y_m[-1], cs)
            GX, GY = np.meshgrid(gx, gy)
            glon, glat = proj(GX, GY, inverse=True)
            bad = ~np.isfinite(glon) | (np.abs(glon) > 1e9)
            glon = np.where(bad, 0.0, glon)
            glat = np.where(bad, 0.0, glat)
            mu_c = np.clip(np.nan_to_num(_solar_zenith_cos(glat, glon, valid), nan=1.0),
                           0.05, None)
            ri = np.clip(np.arange(ny) * cs // ny, 0, cs - 1)
            ci = np.clip(np.arange(nx) * cs // nx, 0, cs - 1)
            mu = mu_c[np.ix_(ri, ci)]
        except Exception as e:
            logging.warning(f"SEVIRI composite VIS: SZA correction unavailable ({e}).")
        refl = arr / np.clip(mu, 0.10, None) if mu is not None else arr
        lit = refl[np.isfinite(refl) & (refl > 0)]
        p95 = float(np.nanpercentile(lit, 95)) if lit.size > 100 else 1.0
        values = refl / max(p95, 1e-6)

    ts = valid.strftime("%Y-%m-%d %H:%M UTC")
    return x_m, y_m, proj, values, ts, product_code


def build_composite_grid(product_code, sector='composite_conus', offset=0, *,
                         extent=None, anchor_time=None,
                         progress=lambda *a, **k: None):
    """Fetch GOES-East + GOES-West for one channel over `sector` and return the
    seamless blended grid WITHOUT rendering -- for callers that want the DATA (e.g.
    weather_maps' 500 mb WV background). Returns:
        (tgt_lon, tgt_lat, blended, chn, wts, ets, extent)
    `blended` is a regular lon/lat grid: °C for IR/WV (ch 9/14), gain-matched raw
    reflectance for VIS (ch 2). NaN where neither bird sees a pixel. `extent`
    overrides the sector's default framing (e.g. to match a caller's map extent);
    it must stay within the sector's feed coverage. Returned `extent` is
    [lon_min, lon_max, lat_min, lat_max]."""
    goes_channels = {2: "02", 4: "04", 5: "05", 6: "06", 8: "08", 9: "09",
                     10: "10", 12: "12", 14: "14", 114: "14"}   # 114 = Dvorak BD (ch 14 data)
    channel_str = goes_channels.get(product_code)
    if channel_str is None:
        raise ValueError(f"Composite single-band supports 2/4/5/6/8/9/10/12/14/114, "
                         f"not {product_code} (RGBs go through build_composite_rgb_grid).")
    cfg = COMPOSITE_SECTORS.get(sector, COMPOSITE_SECTORS['composite_conus'])
    scan = cfg['scan']
    ext = list(extent) if extent is not None else list(cfg['extent'])
    lon0, lon1, lat0, lat1 = ext
    res = composite_res_for(ext, product_code)
    seam, fw_ = cfg['seam'], COMPOSITE_MATCH_DEG
    skip = composite_skip_for(res, product_code)
    logging.info(f"Composite grid: {res:.4f}deg (~{res * KM_PER_DEG:.1f} km), "
                 f"source stride {skip}")

    # Fetch the sector's bird pair (default: the original GOES West+East). Bird 1
    # covers the WEST side of the seam, bird 2 the EAST side.
    birds = cfg.get('birds', ('goes_west', 'goes_east'))

    def _fetch_bird(bird_key, target_time=None):
        b = COMPOSITE_BIRDS[bird_key]
        if b['kind'] == 'goes':
            return _composite_fetch_side(b['sat_id'], b['bucket'], channel_str,
                                         scan, ext, offset, skip,
                                         target_time=target_time)
        if b['kind'] == 'seviri':
            return _composite_fetch_seviri(product_code, offset, anchor_time)
        raise ValueError(f"Unknown composite bird kind '{b['kind']}'")

    # Cross-agency pairs: EUMETSAT's NRT license gate 403s anything under an hour
    # old, so fetch_seviri's aged-slot fallback routinely hands back a scene ~65 min
    # in the past. Blending that against a live GOES pane walks convection across
    # the seam. Fetch the Meteosat side FIRST and age the GOES side to whatever slot
    # it landed on -- one coherent scene, an hour old, with an honest timestamp.
    # GOES-GOES sectors are unaffected (both sides stay at `offset`).
    sev_idx = next((i for i, b in enumerate(birds)
                    if COMPOSITE_BIRDS[b]['kind'] == 'seviri'), None)
    sides = [None, None]
    if sev_idx is None:
        progress(0.10, f"Locating {COMPOSITE_BIRDS[birds[0]]['short']} data...")
        sides[0] = _fetch_bird(birds[0])
        _b0_t = _parse_ts_dt(sides[0][4])
        progress(0.35, f"Locating {COMPOSITE_BIRDS[birds[1]]['short']} data...")
        sides[1] = _fetch_bird(birds[1], target_time=_b0_t)
    else:
        other = 1 - sev_idx
        progress(0.10, f"Locating {COMPOSITE_BIRDS[birds[sev_idx]]['short']} data...")
        sides[sev_idx] = _fetch_bird(birds[sev_idx])
        _sev_t = _parse_ts_dt(sides[sev_idx][4])
        if _sev_t is None:
            logging.warning("Composite: Meteosat slot time unparseable; taking the "
                            "latest GOES scan (panes may be up to an hour apart).")
        progress(0.35, f"Locating {COMPOSITE_BIRDS[birds[other]]['short']} data...")
        sides[other] = _fetch_bird(birds[other], target_time=_sev_t)

    wx, wy, wproj, wval, wts, chn = sides[0]
    ex, ey, eproj, eval_, ets, _ = sides[1]

    progress(0.55, "Resampling to common grid...")
    tgt_lon = np.arange(lon0, lon1, res)
    tgt_lat = np.arange(lat0, lat1, res)
    wgrid = _resample_geos_to_lonlat(wx, wy, wval, wproj, tgt_lon, tgt_lat)
    egrid = _resample_geos_to_lonlat(ex, ey, eval_, eproj, tgt_lon, tgt_lat)
    del wval, eval_, wx, wy, ex, ey   # native-grid inputs are dead once resampled

    progress(0.70, "Blending mosaic...")
    # VIS only: the two birds view the same (near-simultaneous) scene from
    # opposite sides, so the sun is identical but the VIEW geometry isn't --
    # ABI reflectance is not BRDF-normalized, and the slant-path/backscatter
    # difference leaves West systematically offset from East. Gain-match West
    # to East over the seam band (where both are well-resolved) before blending
    # so the mosaic brightness is uniform. IR/WV brightness temps are cross-
    # calibrated and need no adjustment (the ch14 seam is already invisible).
    if product_code <= 6:
        cross_agency = any(COMPOSITE_BIRDS[b]['kind'] == 'seviri' for b in birds)
        if cross_agency:
            # CONVENTION MATCH before any gain: _composite_fetch_seviri ships
            # SZA-corrected pseudo-reflectance (the plot_seviri IODC convention:
            # divide by cos(solar zenith) so time-of-day brightening and limb
            # darkening vanish and loops don't pulse), while ABI ships RAW
            # reflectance factor that dims toward the terminator. Blended raw,
            # the GOES half goes dark at low sun while Meteosat stays bright
            # (2026-07-14 11Z Atlantic ch2: near-black west of the seam) -- a
            # step no seam gain can fix without wrecking the rest of the disk.
            # Sun-normalize the GOES side the same way (same 0.10 mu floor).
            _wdt = _parse_ts_dt(wts) or dt.now(timezone.utc)
            LON2, LAT2 = np.meshgrid(tgt_lon, tgt_lat)
            mu = np.clip(np.nan_to_num(_solar_zenith_cos(LAT2, LON2, _wdt), nan=1.0),
                         0.10, None)
            wgrid = wgrid / mu
        band = (np.isfinite(wgrid) & np.isfinite(egrid)
                & (wgrid > 0.02) & (egrid > 0.02)
                & (np.abs(tgt_lon[None, :] - seam) <= fw_))
        if band.sum() > 500:
            if cross_agency:
                # Reference = the GOES side (calibrated ABI reflectance, now
                # sun-normalized); scale Meteosat's arbitrary p95-normalized
                # values toward it -- same bird2->bird1 direction as bt_match.
                # The old West->East direction would drag calibrated GOES onto
                # SEVIRI's scene-dependent scale instead.
                gain = float(np.clip(np.nanmedian(wgrid[band] / egrid[band]), 0.55, 1.8))
                egrid = egrid * gain
                logging.info(f"Composite VIS gain-match: {birds[1]} x{gain:.3f} "
                             f"-> {birds[0]} reference ({int(band.sum())} seam-band px)")
            else:
                gain = float(np.clip(np.nanmedian(egrid[band] / wgrid[band]), 0.55, 1.8))
                wgrid = wgrid * gain
                logging.info(f"Composite VIS gain-match: {birds[0]} x{gain:.3f} "
                             f"({int(band.sum())} seam-band px)")

    # Cross-agency IR/WV: the two instruments don't share bands (ABI 10.3/6.9 µm
    # vs SEVIRI 10.8/6.25 µm), so brightness temps differ systematically. Offset-
    # match bird 2 to bird 1 (GOES reference) over the seam band -- ADDITIVE, not
    # a gain, because °C crosses zero. GOES-GOES sectors skip this (bt_match unset;
    # ABI ch14/ch9 are cross-calibrated between the two birds).
    if cfg.get('bt_match') and product_code > 6:
        band = (np.isfinite(wgrid) & np.isfinite(egrid)
                & (np.abs(tgt_lon[None, :] - seam) <= fw_))
        if band.sum() > 500:
            off = float(np.clip(np.nanmedian(wgrid[band] - egrid[band]), -15.0, 15.0))
            egrid = egrid + off
            logging.info(f"Composite BT offset-match: {birds[1]} {off:+.2f}°C "
                         f"-> {birds[0]} reference ({int(band.sum())} px)")

    w_rad, e_rad = _composite_view_pair(birds, tgt_lon, tgt_lat)
    blended = _composite_blend_pair(wgrid, egrid, w_rad, e_rad)
    return tgt_lon, tgt_lat, blended, chn, wts, ets, ext


GEOS_ORBIT_M = 35786023.0        # geostationary height above the ellipsoid
GEOS_LIMB_RAD = 0.151844         # scan angle to the limb, asin(Re / (Re + h))


def _composite_view_radius(sat_lon, sweep, tgt_lon, tgt_lat):
    """How far off nadir a bird over `sat_lon` is looking, for every cell of the
    target grid: 0 straight down, 1 at the limb, inf past it. Pure geometry --
    no files, no network.

    Normalized DISK RADIUS rather than the ground angle it stands for, because
    it is monotonic in that angle (so it orders the two birds identically) and
    because it is the same measure the sector map's crossfade is tuned in --
    one number, COMPOSITE_FEATHER, means the same thing in both places."""
    from pyproj import Proj
    lons, lats = np.meshgrid(np.asarray(tgt_lon, float),
                             np.asarray(tgt_lat, float))
    p = Proj(proj='geos', h=GEOS_ORBIT_M, lon_0=float(sat_lon),
             sweep=(sweep or 'x'), ellps='WGS84')
    gx, gy = p(lons, lats)
    gx, gy = np.asarray(gx, float), np.asarray(gy, float)
    ok = (np.isfinite(gx) & np.isfinite(gy)
          & (np.abs(gx) < 1e12) & (np.abs(gy) < 1e12))
    rad = np.full(gx.shape, np.inf)
    rad[ok] = np.hypot(gx[ok], gy[ok]) / (GEOS_ORBIT_M * GEOS_LIMB_RAD)
    return rad


def _composite_view_pair(birds, tgt_lon, tgt_lat):
    """(radius of bird 1, radius of bird 2) on the target grid -- the pair
    _composite_blend_pair apportions on."""
    return tuple(_composite_view_radius(COMPOSITE_BIRDS[b].get('lon', 0.0),
                                        COMPOSITE_BIRDS[b].get('sweep', 'x'),
                                        tgt_lon, tgt_lat)
                 for b in birds[:2])


def _composite_blend_pair(wgrid, egrid, w_rad, e_rad):
    """Blend two co-gridded planes BY VIEW GEOMETRY: each cell goes to whichever
    bird is looking closer to straight down on it, crossfaded over
    COMPOSITE_FEATHER so the handoff has no edge. Where only one bird reaches a
    cell, that one is used whatever its angle -- a smeared limb cell still beats
    a hole in the mosaic."""
    w_e = np.clip(0.5 + (w_rad - e_rad) / (2.0 * COMPOSITE_FEATHER), 0.0, 1.0)
    both = np.isfinite(wgrid) & np.isfinite(egrid)
    return np.where(both, (1.0 - w_e) * wgrid + w_e * egrid,
                    np.where(np.isfinite(egrid), egrid, wgrid))


def build_composite_rgb_grid(product_code, sector='composite_conus', offset=0, *,
                             extent=None, progress=lambda *a, **k: None):
    """Dual-bird channel planes for a multi-band RGB product (201-207), blended
    into ONE seamless set on the sector's lon/lat grid. One MCMIP file per bird
    carries every recipe band, each band is seam-matched and feather-blended
    exactly like the single-channel composite, and the ABI recipe is then applied
    ONCE to the blended planes — so the RGB has no seam step. Returns:
        (tgt_lon, tgt_lat, planes, wts, ets, extent)
    `planes` = {channel_token: 2D array} in recipe units (reflectance 0-1 /
    BT KELVIN), ready for _compose_rgb / _sandwich_rgb. GOES+GOES sectors only:
    the Meteosat side has no MCMIP equivalent (one Data Tailor job per channel),
    so Atlantic sectors raise."""
    recipe = ABI_RGB_RECIPES.get(int(product_code))
    if recipe is None:
        raise ValueError(f"Not an RGB product: {product_code}")
    cfg = COMPOSITE_SECTORS.get(sector, COMPOSITE_SECTORS['composite_conus'])
    birds = cfg.get('birds', ('goes_west', 'goes_east'))
    if any(COMPOSITE_BIRDS[b]['kind'] != 'goes' for b in birds):
        raise ValueError("RGB composites need two GOES birds; the Meteosat side "
                         "has no co-registered multi-band feed (Atlantic sectors "
                         "support the single-band products only).")
    scan = cfg['scan']
    ext = list(extent) if extent is not None else list(cfg['extent'])
    # MCMIP carries every band on the one 2 km grid, so the recipe's channels
    # do not change the floor -- ask for the default rather than a band's.
    res = composite_res_for(ext)
    seam, fw_ = cfg['seam'], COMPOSITE_MATCH_DEG
    skip = composite_skip_for(res)
    logging.info(f"Composite RGB grid: {res:.4f}deg "
                 f"(~{res * KM_PER_DEG:.1f} km), source stride {skip}")
    chans = tuple(recipe['channels'])

    progress(0.08, f"Locating {COMPOSITE_BIRDS[birds[0]]['short']} multi-band data...")
    b0 = COMPOSITE_BIRDS[birds[0]]
    wx, wy, wproj, wvals, wts, _ = _composite_fetch_side(
        b0['sat_id'], b0['bucket'], chans, scan, ext, offset, skip)
    progress(0.30, f"Locating {COMPOSITE_BIRDS[birds[1]]['short']} multi-band data...")
    b1 = COMPOSITE_BIRDS[birds[1]]
    _w_t = _parse_ts_dt(wts)
    ex, ey, eproj, evals, ets, _ = _composite_fetch_side(
        b1['sat_id'], b1['bucket'], chans, scan, ext, offset, skip, target_time=_w_t)

    progress(0.52, "Resampling recipe bands to common grid...")
    tgt_lon = np.arange(ext[0], ext[1], res)
    tgt_lat = np.arange(ext[2], ext[3], res)
    widx = _resample_geos_indices(wx, wy, wproj, tgt_lon, tgt_lat)
    eidx = _resample_geos_indices(ex, ey, eproj, tgt_lon, tgt_lat)

    progress(0.68, "Blending mosaic bands...")
    # One geometry for every band of the recipe: the two birds look where they
    # look whatever channel is being read off them.
    w_rad, e_rad = _composite_view_pair(birds, tgt_lon, tgt_lat)
    planes = {}
    for tok in chans:
        wgrid = _resample_geos_apply(wvals[tok], *widx)
        egrid = _resample_geos_apply(evals[tok], *eidx)
        if int(tok) <= 6:
            # Reflective band: same seam-band BRDF gain-match as the single-band
            # VIS composite (view geometry differs between the birds). Emissive
            # bands are cross-calibrated between the GOES pair and need nothing.
            band = (np.isfinite(wgrid) & np.isfinite(egrid)
                    & (wgrid > 0.02) & (egrid > 0.02)
                    & (np.abs(tgt_lon[None, :] - seam) <= fw_))
            if band.sum() > 500:
                gain = float(np.clip(np.nanmedian(egrid[band] / wgrid[band]), 0.55, 1.8))
                wgrid = wgrid * gain
                logging.info(f"Composite RGB gain-match C{tok}: {birds[0]} x{gain:.3f} "
                             f"({int(band.sum())} seam-band px)")
        planes[tok] = _composite_blend_pair(wgrid, egrid, w_rad, e_rad)
    del wvals, evals
    return tgt_lon, tgt_lat, planes, wts, ets, ext


def plot_goes_composite(product_code, output_path_preview, output_path_archive=None,
                        offset=0, radar_overlay=False, glm_overlay=False,
                        sector='composite_conus', anchor_time=None,
                        progress=lambda *a, **k: None):
    """Fetch GOES-East + GOES-West for one channel and blend them into a single
    seamless mosaic over the chosen `sector` (West west of the seam, East east of
    it, feathered). CONUS/Mexico ride the CONUS or full-disk feed per
    COMPOSITE_SECTORS; Canada / North America ride the full disk. glm_overlay
    fetches BOTH birds' GLM and splits the flashes at the seam."""
    text_outline = TEXT_OUTLINE
    cfg = COMPOSITE_SECTORS.get(sector, COMPOSITE_SECTORS['composite_conus'])
    seam = cfg['seam']
    birds = cfg.get('birds', ('goes_west', 'goes_east'))
    pc = int(product_code)
    rgb_recipe = ABI_RGB_RECIPES.get(pc) if pc >= 200 else None

    if rgb_recipe is not None:
        # Multi-band RGB: blended channel planes -> recipe -> RGBA raster.
        tgt_lon, tgt_lat, planes, wts, ets, extent = build_composite_rgb_grid(
            pc, sector, offset, progress=progress)
        lon0, lon1, lat0, lat1 = extent
        if 'sandwich' in rgb_recipe:
            vt, it = rgb_recipe['sandwich']
            # Lon/lat target grid -> mu0 directly; scene time = west bird's stamp.
            _swt = _parse_ts_dt(wts) or _parse_ts_dt(ets) or dt.now(timezone.utc)
            LON2, LAT2 = np.meshgrid(tgt_lon, tgt_lat)
            mu0 = _solar_zenith_cos(LAT2, LON2, _swt)
            del LON2, LAT2
            rgb = _sandwich_rgb(planes[vt], planes[it], mu0=mu0)
        else:
            rgb = _compose_rgb(rgb_recipe, planes)
        del planes
        arr_plot = _rgb_to_rgba_plot(rgb)
        cmap = norm = None
        colorbar_label = cbar_ticks = cbar_ticklabels = None
        is_ir = is_wv = is_vis = False
        chn = None
        var_name = rgb_recipe['label']
    else:
        tgt_lon, tgt_lat, blended, chn, wts, ets, extent = build_composite_grid(
            product_code, sector, offset, anchor_time=anchor_time, progress=progress)
        lon0, lon1, lat0, lat1 = extent
        is_vis = chn <= 6

        if is_vis and chn == 4:
            # Ch4 1.37µm cirrus: FIXED stretch (0 -> 0.5, sqrt boost) like the
            # single-bird product, so clear scenes stay black instead of the
            # adaptive white point amplifying noise.
            arr_plot = np.sqrt(np.clip(blended / 0.5, 0.0, 1.0))
            cmap, norm = 'gray', Normalize(vmin=0.0, vmax=1.0)
            colorbar_label = "1.37µm Reflectance"
            cbar_ticks = np.linspace(0.0, 1.0, 6)
            cbar_ticklabels = [f'{t * t * 0.5:.2f}' for t in cbar_ticks]
            is_ir = is_wv = False
            var_name = "Ch 4 Cirrus (1.37µm) Reflectance"
        elif is_vis:
            # shared white point across the whole mosaic so brightness is uniform
            lit = blended[np.isfinite(blended) & (blended > 0.02)]
            white = float(np.clip(np.nanpercentile(lit, 95) if lit.size > 100 else 1.0, 0.15, 1.0))
            arr_plot = np.clip(blended / (white + 1e-6), 0.0, 1.0) ** 0.55
            cmap, norm = 'gray', Normalize(vmin=0.0, vmax=1.0)
            colorbar_label = "Reflectance (normalized)"
            cbar_ticks = np.linspace(0.0, 1.0, 6)
            cbar_ticklabels = [f'{t:.1f}' for t in cbar_ticks]
            is_ir = is_wv = False
            var_name = {2: "Ch 2 Reflectance",
                        5: "Ch 5 Snow/Ice (1.61µm) Reflectance",
                        6: "Ch 6 Cloud Particle Size (2.24µm) Reflectance"}.get(
                            chn, f"Ch {chn} Reflectance")
        elif pc == 114:
            # Dvorak BD enhanced IR: the classic stepped-grayscale curve, same
            # bounds as the single-bird product.
            from matplotlib.colors import ListedColormap
            arr_plot = blended
            bd_bounds = np.array([-110, -84, -80, -76, -70, -64, -54, -42, -31, 9, 30, 40],
                                 dtype=float)
            bd_grays = [0.00, 0.30, 0.55, 1.00, 0.00, 0.80, 0.55, 0.30, 0.62, 0.30, 0.00]
            cmap = ListedColormap([(g, g, g) for g in bd_grays])
            norm = BoundaryNorm(bd_bounds, cmap.N)
            colorbar_label = "Dvorak BD  Temp (°C)"
            cbar_ticks = np.array([-84, -80, -76, -70, -64, -54, -42, -31, 9, 30])
            cbar_ticklabels = [str(int(t)) for t in cbar_ticks]
            is_ir = is_wv = False
            var_name = "Ch 14 Brightness Temperature (Dvorak BD)"
        elif chn == 12:
            # Ch12 9.6µm ozone: fixed range so dynamics pop (single-bird match).
            arr_plot = blended
            cmap = 'turbo_r'
            norm = BoundaryNorm(np.linspace(-85, 5, 19), 256, extend='both')
            colorbar_label = "9.6µm Temp (°C)"
            cbar_ticks = cbar_ticklabels = None
            is_ir = is_wv = False
            var_name = "Ozone 9.6µm (Brightness Temp)"
        else:
            arr_plot = blended
            var_name = {8: f"Ch 8 {_WV_BAND_TAGS[8]} Brightness Temperature",
                        9: "Ch 9 Brightness Temperature",
                        10: f"Ch 10 {_WV_BAND_TAGS[10]} Brightness Temperature"}.get(
                            chn, "Ch 14 Brightness Temperature")
            cmap, norm, colorbar_label, cbar_ticks, cbar_ticklabels, is_ir, is_wv = _goes_ir_wv_cmap(var_name)

    fig = plt.figure(figsize=(15, 10))
    fig.set_facecolor(FIG_BG_COLOR)
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_facecolor(AXES_BG_COLOR)
    ax.set_extent([lon0, lon1, lat0, lat1], crs=ccrs.PlateCarree())

    # Single pre-blended raster -> no moiré, no seam bleed.
    mesh = ax.imshow(arr_plot, origin='lower', extent=[lon0, lon1, lat0, lat1],
                     transform=ccrs.PlateCarree(), cmap=cmap, norm=norm,
                     interpolation='nearest', zorder=1)
    # The blend grid this sector asked for (composite_res_for), in km.
    _res = res_note(grid_res_km(lon1 - lon0, np.asarray(arr_plot).shape[1],
                                degrees=True))

    _add_frost_map_features(ax, res='50m', wv=is_wv)
    if GLOBAL_ROAD_GEOMS:
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='black',
                          facecolor='none', linewidth=1.0, zorder=10)
        ax.add_geometries(GLOBAL_ROAD_GEOMS, ccrs.PlateCarree(), edgecolor='white',
                          facecolor='none', linewidth=0.5, zorder=11)
    # International major roads for the multi-bird composites that reach beyond the
    # US (e.g. the Atlantic GOES-E + Meteosat blend spanning W.Europe / Africa).
    draw_major_roads_intl(ax, bounds=(lon0, lon1, lat0, lat1))
    _add_counties(ax, bounds=(lon0, lon1, lat0, lat1))

    gl = ax.gridlines(draw_labels=True, color=GRIDLINE_COLOR, linestyle='--', alpha=0.4,
                      zorder=10, linewidth=1.0, xlocs=range(-180, 181, 10), ylocs=range(-90, 91, 10))
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}
    gl.ylabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}

    # Population-decluttered city dots+labels + interstate shields (roads already
    # drawn above). Same shared overlay plot_goes and radar_mrms use.
    draw_us_overlays(ax, (lon0, lon1, lat0, lat1), text_outline, roads=False)

    # Optional MRMS radar blend (CONUS-wide) matched to the GOES-East scan time.
    radar_applied = False
    if radar_overlay:
        try:
            import radar_mrms
            rvalid = radar_mrms.overlay_reflectivity(
                ax, ax.get_extent(crs=ccrs.PlateCarree()), when=_parse_ts_dt(ets),
                alpha=0.9, zorder=2.0)
            radar_applied = rvalid is not None
        except Exception as e:
            logging.warning(f"Composite radar overlay failed ({e}); continuing.")

    # GLM lightning, bird-aware: only GOES birds carry a GLM (Meteosat doesn't).
    # When BOTH birds have one, each sees the whole mosaic, so keep West's flashes
    # west of the seam / East's east of it -- plotting both full sets would
    # double-stamp every storm in the overlap. With a single GOES bird there's
    # nothing to de-duplicate: keep all its flashes (its FOV bounds them anyway).
    _gtag = None
    if glm_overlay:
        glm_birds = [(bk, i == 0) for i, bk in enumerate(birds)
                     if COMPOSITE_BIRDS[bk]['kind'] == 'goes']
        if not glm_birds:
            logging.info("Composite GLM skipped: no GOES bird in this sector.")
        else:
            progress(0.80, "Fetching GLM flashes...")
            # Bird 2's timestamp may be minute-precision (Meteosat) -> fall back
            # to bird 1's, then wall clock, for the GLM window end.
            scan_dt = _parse_ts_dt(ets) or _parse_ts_dt(wts) or dt.now(timezone.utc)
            ds_glm = None
            try:
                parts = []
                for bk, west_side in glm_birds:
                    satname = "goes/west" if bk == 'goes_west' else "goes/east"
                    g = load_glm_flashes(get_glm_files_window(satname, scan_dt),
                                         scan_dt, GLM_WINDOW_SEC)
                    if not g:
                        continue
                    if len(glm_birds) == 2:
                        lon_g = np.asarray(g['lon'], dtype=float)
                        m = (lon_g < seam) if west_side else (lon_g >= seam)
                    else:
                        m = np.ones(np.asarray(g['lon']).shape, dtype=bool)
                    if m.any():
                        parts.append({'lon': g['lon'][m], 'lat': g['lat'][m],
                                      'time': g['time'][m],
                                      'end': g['end'], 'window': g['window']})
                if parts:
                    ds_glm = {'lon': np.concatenate([p['lon'] for p in parts]),
                              'lat': np.concatenate([p['lat'] for p in parts]),
                              'time': np.concatenate([p['time'] for p in parts]),
                              'end': parts[0]['end'], 'window': parts[0]['window']}
            except Exception as e:
                logging.warning(f"Composite GLM fetch failed: {e}")
            if ds_glm:
                logging.info("Overlaying GLM flash data...")
                _gtag = _draw_glm_overlay(ax, ds_glm)

    short1 = COMPOSITE_BIRDS[birds[0]]['short']
    short2 = COMPOSITE_BIRDS[birds[1]]['short']
    if birds == ('goes_west', 'goes_east'):
        title_top = f"GOES East + West Composite ({cfg['label']}) - {var_name}"
    else:
        title_top = (f"{COMPOSITE_BIRDS[birds[0]]['name']} + "
                     f"{COMPOSITE_BIRDS[birds[1]]['name']} Composite "
                     f"({cfg['label']}) - {var_name}")
    title_bottom = f"{short1} {wts}  |  {short2} {ets}"
    if radar_applied:
        title_bottom += "  |  MRMS Radar"
    if _gtag:
        title_bottom += f"  |  {_gtag}"

    _style_map_frame(ax)
    # Cross-agency sectors (Atlantic trio) blend a Meteosat pane -> license para. 6.
    # GOES-GOES sectors carry no EUMETSAT pixels and must not claim the credit.
    _frost_title_header(ax, title_top, title_bottom, box=frost_image_box(ax),
                        attribution=(eumetsat_credit() if any(
                            COMPOSITE_BIRDS[b]['kind'] == 'seviri' for b in birds) else None),
                        databar=False)

    fig.canvas.draw()
    pos = ax.get_position()
    # Radar overlaid -> the composite scale shares the bottom with an MRMS dBZ
    # scale (side by side), same as plot_goes, so echo colors are readable.
    _cbw = pos.width * 0.46 if radar_applied else pos.width
    cax = fig.add_axes([pos.x0, pos.y0 - 0.06, _cbw, 0.025])
    if rgb_recipe is not None:
        # RGB products: interpretation swatch key (dual bars for the Sandwich),
        # exactly like the single-bird maps. Two-row keys report extra depth
        # below the strip; the save bbox grows to match.
        _rgb_extra = _draw_rgb_scale(fig, cax, rgb_recipe, text_outline,
                                     caption=rgb_recipe.get('caption')) or 0.0
    else:
        _rgb_extra = 0.0
        _ext = 'neither' if pc == 114 else 'both'   # BD bins are exact
        cbar = fig.colorbar(mesh, cax=cax, orientation='horizontal', extend=_ext)
        if cbar_ticks is not None:
            cbar.set_ticks(cbar_ticks)
            cbar.set_ticklabels(cbar_ticklabels)
        cbar.set_label(colorbar_label, color=GLASS_ACCENT, path_effects=text_outline, weight='bold', fontsize=12)
        cbar.ax.tick_params(labelcolor='white', labelsize=10)
        cbar.outline.set_edgecolor(GLASS_ACCENT)
        cbar.outline.set_linewidth(1.8)
        for t in cbar.ax.get_xticklabels():
            t.set_path_effects(text_outline)
            t.set_fontweight('bold')

    if radar_applied:
        try:
            import radar_mrms
            rcax = fig.add_axes([pos.x0 + pos.width * 0.54, pos.y0 - 0.06,
                                 pos.width * 0.46, 0.025])
            radar_mrms.add_reflectivity_colorbar(
                fig, rcax, accent=GLASS_ACCENT, text_outline=text_outline, fontsize=11)
        except Exception as _rce:
            logging.warning(f"Radar colorbar skipped: {_rce}")

    from matplotlib.transforms import Bbox
    fw, fh = fig.get_size_inches()
    custom_bbox = Bbox.from_extents((pos.x0 * fw) - FROST_PAD_L_IN,
                                    ((pos.y0 - 0.06 - _rgb_extra * 0.025) * fh) - 0.5,
                                    (pos.x1 * fw) + FROST_PAD_R_IN,
                                    (pos.y1 * fh) + frost_header_top_in(fig))
    progress(0.90, "Saving image...")
    save_product(fig, ax, title_top, title_bottom, output_path_preview,
                 archive=output_path_archive, bbox=custom_bbox, res=_res)
    plt.close(fig)


# --- Main Satellite Plotter Function ---

def _last_finite(seq):
    """Last finite value in a Tropycal track array (realtime feeds carry a NaN
    placeholder at the newest slot, so a bare [-1] can hand back NaN). Same helper
    the WPAC tropical scripts use, so storm positions/intensities agree."""
    if seq is None:
        return None
    if not isinstance(seq, (list, tuple, np.ndarray)):
        try:
            return seq if (isinstance(seq, str) or np.isfinite(seq)) else None
        except TypeError:
            return seq
    for v in reversed(list(seq)):
        if v is None:
            continue
        try:
            if np.isfinite(v):
                return v
        except TypeError:
            return v
    return None


def fetch_himawari_geocolor(zoom=2, timeout=20, offset=0, slider_sat=SLIDER_SAT,
                            product='geocolor'):
    """Latest (or offset-th newest) GeoColor full disk from CIRA SLIDER for
    `slider_sat` (himawari / goes-19 / goes-18 / meteosat-0deg / meteosat-9),
    stitched to one RGB numpy image in that satellite's native geostationary frame.
    Returns
    (array, timestamp_str) or None.
        zoom 0 -> 1 tile (lowest res)   2 -> 4x4 (basin)   3 -> 8x8 (floaters)
    """
    if not _GEOCOLOR_DEPS:
        logging.error("GeoColor needs requests + Pillow (pip install requests pillow).")
        return None

    sess = requests.Session()
    sess.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})

    # 1) newest available timeslots (GeoColor lags the raw bands a few minutes)
    try:
        j = sess.get(f"{SLIDER_BASE}/json/{slider_sat}/full_disk/{product}/latest_times.json",
                     timeout=timeout).json()
        times = sorted({int(t) for t in j.get("timestamps_int", []) if int(t) > 20150000000000},
                       reverse=True)
    except Exception as e:
        logging.error(f"SLIDER latest_times fetch failed: {e}")
        return None
    if not times:
        logging.warning("SLIDER returned no Himawari GeoColor timestamps.")
        return None

    n = 2 ** zoom
    total = n * n
    # 2) starting at the requested offset, try timeslots until one is (nearly) complete
    for ts in times[offset:offset + 4]:
        tsS = str(ts)
        base = (f"{SLIDER_BASE}/imagery/{tsS[0:4]}/{tsS[4:6]}/{tsS[6:8]}/"
                f"{slider_sat}---full_disk/{product}/{tsS}/{zoom:02d}")
        tiles, tile_px, ok = {}, None, 0
        for ty in range(n):
            for tx in range(n):
                url = f"{base}/{ty:03d}_{tx:03d}.png"
                try:
                    r = sess.get(url, timeout=timeout)
                    if r.status_code == 200 and r.headers.get('Content-Type', '').startswith('image'):
                        im = PILImage.open(BytesIO(r.content)).convert('RGB')
                        tiles[(ty, tx)] = im
                        tile_px = im.size[0]
                        ok += 1
                except Exception:
                    pass
        if tile_px and ok >= 0.9 * total:
            canvas = PILImage.new('RGB', (n * tile_px, n * tile_px), (0, 0, 0))
            for (ty, tx), im in tiles.items():
                canvas.paste(im, (tx * tile_px, ty * tile_px))
            logging.info(f"{slider_sat} {product} {tsS} z{zoom}: stitched {ok}/{total} tiles "
                         f"({n * tile_px}px disk).")
            ts_str = f"{tsS[0:4]}-{tsS[4:6]}-{tsS[6:8]} {tsS[8:10]}:{tsS[10:12]} UTC"
            return np.asarray(canvas), ts_str
        logging.info(f"{product} timeslot {tsS}: only {ok}/{total} tiles ready; trying older.")

    logging.warning(f"No complete Himawari {product} tile set found in recent timeslots.")
    return None


# --- Himawari water-vapor products (CIRA SLIDER band ids) ------------------------------
# Same tile machinery as GeoColor; these are the three AHI WV bands. SLIDER serves them
# pre-rendered (its own default grayscale/enhancement) -- for a CIMSS/NRL-style colorized
# WV you'd instead pull the raw band + apply a colormap (see AWS Himawari L1b path).
HIMAWARI_WV_PRODUCTS = {
    'wv_upper': 'band_08',   # 6.2 um  upper-level water vapor
    'wv_mid':   'band_09',   # 6.9 um  mid-level  water vapor  (default TC choice)
    'wv_lower': 'band_10',   # 7.3 um  lower-level water vapor
}


def fetch_himawari_wv(level='wv_mid', zoom=2, timeout=20, offset=0, slider_sat=SLIDER_SAT):
    """Water-vapor full disk from CIRA SLIDER (same stitch path as GeoColor).
    level in {'wv_upper','wv_mid','wv_lower'} -> AHI band_08/09/10. Returns
    (array, timestamp_str) or None. NOTE: SLIDER's default enhancement, not a
    CIMSS/NRL WV color table."""
    product = HIMAWARI_WV_PRODUCTS.get(level, 'band_09')
    return fetch_himawari_geocolor(zoom=zoom, timeout=timeout, offset=offset,
                                   slider_sat=slider_sat, product=product)



# Friendly basin keys (GUI / --basin) -> Tropycal realtime basin names.
# NOTE: Tropycal has NO 'central_pacific' basin -- CP-prefix storms are folded into
# 'east_pacific' (tropycal realtime.py: EP and CP both -> east_pacific). So 'cpac'
# shares the east_pacific fetch and is then narrowed to the CPHC longitude band in
# fetch_active_systems; 'epac' stays the full east_pacific basin (EP+CP) so nothing
# that already used it regresses.
_CPAC_LON_BAND = (180.0, 220.0)   # dateline (180) .. 140W, in 0-360 lon (CPHC AOR)
_BASIN_TROPYCAL = {
    'wpac':     ['west_pacific'],
    'atlantic': ['north_atlantic'],
    'epac':     ['east_pacific'],
    'cpac':     ['east_pacific'],
    'nio':      ['north_indian'],
    'shem':     ['south_indian', 'australia', 'south_pacific'],
    'all':      ['north_atlantic', 'east_pacific', 'west_pacific',
                 'north_indian', 'south_indian', 'australia', 'south_pacific'],
}


# --- Direct b-deck read --------------------------------------------------------
# Tropycal's Realtime drops any system whose newest best-track entry is 12 h old
# (9 h for invests). JTWC works the 6-hourly synoptic cycle and posts several
# hours behind it, so every WPac system falls out of Tropycal for a stretch of
# each cycle: at 18Z on 8 Aug 2026, 12W/DOLPHIN was a warned 75-kt typhoon whose
# newest best track was 06Z, 12.4 h back, and Tropycal reported the whole globe
# quiet. So read the same b-decks Tropycal reads, off UCAR's TCGP mirror, on a
# window wide enough to ride out the gap. Tropycal stays as the fallback.
_BDECK_DIR = "https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/"
_BDECK_MAX_AGE_H = 24.0     # hold a system this long past its newest best track
_BDECK_MTIME_H = 72.0       # listing-mtime prefilter (loose: server-local clock)
_BASIN_ATCF = {
    'wpac':     ('WP',),
    'atlantic': ('AL',),
    'epac':     ('EP', 'CP'),
    'cpac':     ('EP', 'CP'),
    'nio':      ('IO',),
    'shem':     ('SH',),
    'all':      ('WP', 'AL', 'EP', 'CP', 'IO', 'SH'),
}


def _norm_system(atcf, name, lat, lon, vmax, fix_time=None, course=None, speed=None):
    """One {id,name,kind,lat,lon,vmax} item, however the track was sourced. Invests
    (ATCF 90-99) and unnamed cyclones get their JTWC designation as the name.
    `fix_time` (naive UTC) and the `course`/`speed` motion vector (degrees true /
    knots) ride along when the source knows them, so dr_advance can run the fix up
    to the present. Nothing downstream has to care that they're there."""
    import re
    lat = float(lat); lon = float(lon) % 360.0
    m = re.match(r'[A-Za-z]{2}(\d{2})\d{4}', str(atcf))
    num = int(m.group(1)) if m else None
    kind = 'invest' if (num is not None and num >= 90) else 'cyclone'
    name = str(name or '').strip()
    if not name or name.upper() in ('INVEST', 'NONE', 'UNNAMED', 'NAMELESS'):
        tag = {'WP': 'W', 'IO': 'B', 'SH': 'S', 'EP': 'E', 'CP': 'C', 'AL': 'L'}
        name = f"{m.group(1)}{tag.get(str(atcf)[:2].upper(), 'W')}" if m else str(atcf)
    return {'id': str(atcf), 'name': name, 'kind': kind,
            'lat': lat, 'lon': lon, 'vmax': vmax,
            'fix_time': fix_time, 'course': course, 'speed': speed}


# --- Dead reckoning ------------------------------------------------------------
# A best-track fix is a synoptic-hour analysis and lands hours late, so a floater
# centered on the raw fix trails the storm by however far it has run since --
# 6 kt for half a day put DOLPHIN more than a degree west of its 06Z position.
# Advance the fix along its own motion vector to the time we're actually imaging.
# Straight-line DR, so cross-track error grows on a recurving storm: hold it to
# _DR_MAX_LEAD_H and let the crop box absorb the rest.
_DR_MAX_LEAD_H = 12.0       # advance no further than this past the fix
_DR_MAX_SPEED_KT = 60.0     # sanity bound; fast extratropical transitions hit 40+


def _course_speed(lat0, lon0, lat1, lon1, dt_h):
    """(course true, speed kt) for the run from fix 0 to fix 1 over `dt_h` hours.
    Flat-earth over a single 6-h leg — the error against a great circle is far
    under the fix precision (0.1 deg)."""
    dlat = lat1 - lat0
    dlon = (lon1 - lon0 + 180.0) % 360.0 - 180.0        # shortest way, dateline-safe
    ns = dlat * 60.0                                     # nm north
    ew = dlon * 60.0 * math.cos(math.radians((lat0 + lat1) / 2.0))
    dist = math.hypot(ns, ew)
    if dt_h <= 0 or dist <= 0:
        return None, None
    speed = dist / dt_h
    if not (0 < speed <= _DR_MAX_SPEED_KT):
        return None, None
    return math.degrees(math.atan2(ew, ns)) % 360.0, speed


def dr_advance(storm, target_time=None, max_lead_h=_DR_MAX_LEAD_H):
    """`storm` with lat/lon dead reckoned forward to `target_time` (default now).
    Returns the dict unchanged when there's no motion vector, no fix time, or
    nothing to advance; the advanced copy gains 'dr_hours' and keeps the analyzed
    position in 'fix_lat'/'fix_lon' so a caller can still show where JTWC put it."""
    if not storm or storm.get('fix_time') is None or not storm.get('speed'):
        return storm
    if target_time is None:
        target_time = dt.now(timezone.utc).replace(tzinfo=None)
    lead = (target_time - storm['fix_time']).total_seconds() / 3600.0
    if lead <= 0:
        return storm                            # fix is current (or ahead) — leave it
    if lead > max_lead_h:
        logging.info(f"{storm.get('name', 'storm')}: fix is {lead:.1f} h old; "
                     f"dead reckoning capped at {max_lead_h:.0f} h.")
        lead = max_lead_h

    dist = storm['speed'] * lead                          # nm run
    theta = math.radians(storm['course'])
    dlat = dist * math.cos(theta) / 60.0
    lat = max(-89.0, min(89.0, storm['lat'] + dlat))
    # cos correction at the midpoint of the run, not the start
    cos_mid = math.cos(math.radians((storm['lat'] + lat) / 2.0))
    dlon = (dist * math.sin(theta) / (60.0 * cos_mid)) if abs(cos_mid) > 1e-6 else 0.0

    out = dict(storm)
    out['fix_lat'], out['fix_lon'] = storm['lat'], storm['lon']
    out['lat'] = lat
    out['lon'] = (storm['lon'] + dlon) % 360.0
    out['dr_hours'] = lead
    logging.info(
        f"{storm.get('name', 'storm')}: {storm['fix_time']:%d/%H%M}Z fix "
        f"{storm['lat']:.1f}N {_norm_lon180(storm['lon']):.1f}E advanced {lead:.1f} h "
        f"on {storm['course']:03.0f}/{storm['speed']:.0f} kt -> "
        f"{out['lat']:.1f}N {_norm_lon180(out['lon']):.1f}E")
    return out


def _bdeck_coord(tok):
    """26.6 from '266N', -126.5 from '1265W'. None if the token isn't a coordinate."""
    tok = str(tok or '').strip().upper()
    if len(tok) < 2 or tok[-1] not in 'NSEW' or not tok[:-1].isdigit():
        return None
    val = int(tok[:-1]) * 0.1
    return -val if tok[-1] in 'SW' else val


def _read_bdeck(url):
    """(system dict, newest best-track time) from one ATCF b-deck, or (None, None).
    Works off the file's LAST fix time, so a recycled invest number (90-99 come
    back around inside a season) reports its current occupant, not its first.

    Also carries the motion vector out, for dr_advance. Preference is the b-deck's
    own DIR/SPEED (fields 25/26 — the analyst's motion at fix time, already
    smoothed); a finite difference off the previous fix is the backstop for decks
    that leave those blank."""
    try:
        txt = requests.get(url, timeout=25).text
    except Exception as e:
        logging.debug(f"b-deck fetch failed ({url}): {e}")
        return None, None

    # time -> fields. A fix repeats once per wind-radii threshold (34/50/64 kt);
    # they agree on position and motion, so last-one-wins is fine.
    fixes = {}
    for line in txt.splitlines():
        f = [c.strip() for c in line.split(',')]
        if len(f) < 10 or f[4].upper() != 'BEST':
            continue
        try:
            fixes[dt.strptime(f[2], '%Y%m%d%H')] = f
        except ValueError:
            continue
    if not fixes:
        return None, None
    times = sorted(fixes)
    when = times[-1]
    last = fixes[when]

    lat, lon = _bdeck_coord(last[6]), _bdeck_coord(last[7])
    if lat is None or lon is None:
        return None, None
    try:
        vmax = float(last[8])
        vmax = vmax if vmax > 0 else None
    except (ValueError, IndexError):
        vmax = None
    name = last[27] if len(last) > 27 else ''

    course = speed = None
    try:                                        # the deck's own motion vector
        c, s = float(last[25]), float(last[26])
        if 0.0 <= c <= 360.0 and 0.0 < s <= _DR_MAX_SPEED_KT:
            course, speed = c % 360.0, s
    except (ValueError, IndexError):
        pass
    if speed is None and len(times) >= 2:       # backstop: difference the fixes
        prev = fixes[times[-2]]
        plat, plon = _bdeck_coord(prev[6]), _bdeck_coord(prev[7])
        dt_h = (when - times[-2]).total_seconds() / 3600.0
        if plat is not None and plon is not None and 0 < dt_h <= 24.0:
            course, speed = _course_speed(plat, plon, lat, lon, dt_h)

    # ID off the FILENAME, not the ob date: a Southern-Hemisphere season is filed
    # under the year it ends in, so bsh012027.dat carries December-2026 obs that
    # still belong to SH012027.
    import re
    m = re.search(r'b([a-z]{2})(\d{2})(\d{4})\.dat$', url, re.I)
    atcf = (f"{m.group(1).upper()}{m.group(2)}{m.group(3)}" if m
            else f"{last[0].upper()}{int(last[1]):02d}{when.year}")
    return _norm_system(atcf, name, lat, lon, vmax,
                        fix_time=when, course=course, speed=speed), when


def fetch_bdeck_systems(basin='wpac', max_age_h=_BDECK_MAX_AGE_H):
    """Active systems straight off the UCAR b-deck mirror — same shape as
    fetch_active_systems, no Tropycal, and ~10x faster than its Realtime read.
    A system counts as active while its newest BEST entry is under `max_age_h`.
    Returns [] for a basin that really is quiet, None if the mirror couldn't be
    read at all — the caller falls back to Tropycal only on the None, so a quiet
    basin answers in seconds instead of waiting out a whole Realtime read."""
    import re
    if not _GEOCOLOR_DEPS:              # same guard: no requests, no b-deck read
        return None
    prefixes = _BASIN_ATCF.get(str(basin).lower(), ('WP',))
    now = dt.now(timezone.utc).replace(tzinfo=None)   # naive UTC, to match b-decks
    read_ok = False
    # The directory listing carries each file's mtime; use it to shortlist rather
    # than pulling all ~80 b-decks. The clock is the server's, so keep the window
    # loose and let the in-file best-track time (UTC, authoritative) do the real cut.
    row_re = re.compile(r'(b[a-z]{2}\d{6}\.dat)</a>.{0,300}?'
                        r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2})', re.S)
    urls = []
    for year in (now.year, now.year + 1):       # SH files roll into the next year
        base = _BDECK_DIR.format(year=year)
        try:
            listing = requests.get(base, timeout=25).text
        except Exception as e:
            logging.debug(f"b-deck listing failed ({base}): {e}")
            continue
        read_ok = True
        rows = row_re.findall(listing)
        if not rows:                            # listing style changed — take all
            rows = [(f, '') for f in re.findall(r'b[a-z]{2}\d{6}\.dat', listing)]
        for fname, mtime in rows:
            if fname[1:3].upper() not in prefixes:
                continue
            if mtime:
                try:
                    age = abs((now - dt.strptime(mtime, '%Y-%m-%d %H:%M')).total_seconds())
                    if age / 3600.0 > _BDECK_MTIME_H:
                        continue
                except ValueError:
                    pass
            u = base + fname
            if u not in urls:
                urls.append(u)
    if not urls:
        return [] if read_ok else None

    systems, seen = [], set()
    with ThreadPoolExecutor(max_workers=min(12, len(urls))) as ex:
        for sysd, when in ex.map(_read_bdeck, urls):
            if sysd is None:
                continue
            hours = (now - when).total_seconds() / 3600.0
            if hours > max_age_h or hours < -48.0:
                continue
            if sysd['id'].upper() in seen:
                continue
            seen.add(sysd['id'].upper())
            systems.append(sysd)
    return systems


def _tropycal_motion(st, lat, lon):
    """(fix time, course, speed) off a RealtimeStorm's track, so a Tropycal-sourced
    system dead reckons like a b-deck one. Tropycal exposes no motion vector, so
    this is always the finite difference off the previous fix. All-None when the
    track is too short or the times don't parse."""
    try:
        times = list(getattr(st, 'time', None) or [])
        lats = list(getattr(st, 'lat', None) or [])
        lons = list(getattr(st, 'lon', None) or [])
    except TypeError:
        return None, None, None
    if not times:
        return None, None, None
    when = times[-1]
    if getattr(when, 'tzinfo', None) is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    if len(times) < 2 or len(lats) < 2 or len(lons) < 2:
        return when, None, None
    try:
        plat, plon = float(lats[-2]), float(lons[-2]) % 360.0
        dt_h = (times[-1] - times[-2]).total_seconds() / 3600.0
    except (TypeError, ValueError):
        return when, None, None
    if not (np.isfinite(plat) and np.isfinite(plon)) or not (0 < dt_h <= 24.0):
        return when, None, None
    course, speed = _course_speed(plat, plon, lat, lon, dt_h)
    return when, course, speed


def _fetch_active_systems_tropycal(basin='wpac'):
    """Tropycal's take on the active list — the fallback for fetch_bdeck_systems.
    Same item shape; no cpac narrowing or sorting (the caller does both)."""
    trop_basins = _BASIN_TROPYCAL.get(str(basin).lower(), ['west_pacific'])
    systems, seen = [], set()
    try:
        from tropycal import realtime
    except ImportError:
        logging.warning("tropycal not installed; cannot enumerate storms.")
        return systems

    # Default JTWC feed first (fast/proven), ucar mirror as fallback — same order
    # the tropical scripts settled on.
    for kw in (dict(jtwc=True), dict(jtwc=True, jtwc_source='ucar')):
        try:
            rt = realtime.Realtime(**kw)
        except Exception as e:
            logging.warning(f"Tropycal realtime failed ({kw}): {e}")
            continue
        got_any = False
        for tb in trop_basins:
            try:
                ids = rt.list_active_storms(basin=tb)
            except Exception as e:
                logging.warning(f"list_active_storms failed ({kw}, {tb}): {e}")
                continue
            for sid in ids:
                try:
                    st = rt.get_storm(sid)
                except Exception:
                    continue
                lat = _last_finite(getattr(st, 'lat', None))
                lon = _last_finite(getattr(st, 'lon', None))
                if lat is None or lon is None:
                    continue
                lat = float(lat); lon = float(lon)
                if lon < 0:
                    lon += 360.0
                vmax = _last_finite(getattr(st, 'vmax', None))
                vmax = float(vmax) if (vmax is not None and np.isfinite(vmax)) else None
                atcf = str(getattr(st, 'id', sid) or sid)
                if atcf.upper() in seen:            # dedup across sub-basins (shem)
                    continue
                seen.add(atcf.upper())
                _t, _c, _s = _tropycal_motion(st, lat, lon)
                systems.append(_norm_system(atcf, getattr(st, 'name', None) or sid,
                                            lat, lon, vmax,
                                            fix_time=_t, course=_c, speed=_s))
                got_any = True
        if got_any:
            break
    return systems


def fetch_active_systems(basin='wpac'):
    """Active invests AND cyclones for a basin, so the GUI can offer a storm
    selection and a floater can center on one. Each item:
        {id, name, kind ('invest'|'cyclone'), lat, lon, vmax}   (lon in 0-360)
    `basin` is a key of _BASIN_TROPYCAL ('wpac','atlantic','epac','cpac','nio',
    'shem','all'). 'cpac' rides the east_pacific feed (neither the b-decks nor
    Tropycal split out a Central Pacific basin) and keeps only systems inside the
    CPHC band (140W-180). Invests are ATCF numbers 90-99; the rest are warned
    cyclones. Reads the b-decks direct, falling back to Tropycal.
    """
    systems = fetch_bdeck_systems(basin)
    if systems is None:                 # mirror unreachable — not merely quiet
        logging.warning("b-deck mirror unreadable; falling back to Tropycal.")
        systems = _fetch_active_systems_tropycal(basin)

    # 'cpac' rides the east_pacific fetch (no distinct Central Pacific basin);
    # narrow to the CPHC longitude band so the picker shows only central systems.
    if str(basin).lower() == 'cpac':
        lo, hi = _CPAC_LON_BAND
        systems = [s for s in systems if lo <= (float(s['lon']) % 360.0) <= hi]

    # invests first, then cyclones; each newest-numbered first
    systems.sort(key=lambda s: (s['kind'] != 'invest', s['id']))
    return systems


def fetch_wpac_systems():
    """Back-compat wrapper: active Western-Pacific systems only."""
    return fetch_active_systems('wpac')


# ATCF prefix -> the GUI's basin key. EP splits on the CPHC band the same way
# fetch_active_systems('cpac') does, so a pick lands in the basin whose list
# would have offered it.
_ATCF_TO_BASIN_KEY = {'WP': 'wpac', 'AL': 'atlantic', 'EP': 'epac', 'CP': 'cpac',
                      'IO': 'nio', 'SH': 'shem'}


def storm_basin_key(storm):
    """The --basin key ('wpac', 'atlantic', ...) a system's own list lives under."""
    key = _ATCF_TO_BASIN_KEY.get(str(storm.get('id', ''))[:2].upper(), 'all')
    if key == 'epac':
        lo, hi = _CPAC_LON_BAND
        if lo <= float(storm.get('lon', 0.0)) % 360.0 <= hi:
            key = 'cpac'
    return key


def live_storm_sectors(box_deg=FLOATER_HALF_DEG, drop_dead_invests=True):
    """Where every storm floater would point RIGHT NOW, worldwide.

    The storm-floater twin of live_meso_sectors: the sector map draws one
    footprint per system from this, so a floater is aimed by pointing at the
    storm rather than by working a basin list. Each item is a system dict from
    fetch_active_systems('all') -- the same list, dead reckoned the same way,
    that _resolve_floater_storm centers the render on, so the box on the map
    IS the frame Generate makes -- plus:

        'lon180'  center longitude in -180..180
        'box'     [W, E, S, N], center +/- box_deg (signed, may pass +/-180)
        'desig'   JTWC designation ('24W')
        'basin'   the GUI's basin key (storm_basin_key)
        'valid'   'HH:MMZ' of the best-track fix, '' when the source had none
        'dr_h'    hours the fix was dead reckoned forward (0 when it was not)

    NRL keeps an invest on its list until someone takes it down, so invests
    nobody is watching are dropped through fb_storm_globe when it is there to
    ask. If that check fails the raw list stands: a dead invest drawn is a
    smaller fault than a live storm missing.
    """
    systems = [dr_advance(s) for s in fetch_active_systems('all')]
    if drop_dead_invests and any(s['kind'] == 'invest' for s in systems):
        try:
            import fb_storm_globe
            keep = {str(x.get('id') or '').upper()
                    for x in (fb_storm_globe.live_systems() or [])}
            if keep:
                systems = [s for s in systems if s['kind'] != 'invest'
                           or str(s['id']).upper() in keep]
        except Exception as e:                                 # noqa: BLE001
            logging.debug(f"storm sectors: invest filter skipped ({e})")
    out = []
    for s in systems:
        lon = _norm_lon180(s['lon'])
        lat = float(s['lat'])
        ft = s.get('fix_time')
        item = dict(s)
        item.update({
            'lon180': lon,
            'box': [lon - box_deg, lon + box_deg, lat - box_deg, lat + box_deg],
            'desig': _jtwc_designation(s['id']),
            'basin': storm_basin_key(s),
            'valid': ft.strftime('%H:%MZ') if ft is not None else '',
            'dr_h': round(float(s.get('dr_hours') or 0.0), 1),
        })
        out.append(item)
    return out


# --- Storm-designation parsing -------------------------------------------------
# Lets a user type the short JTWC designation they already know ("09W", "96W",
# "WP092026", "wp9", or even a name) and have it resolve to the right active
# system, instead of forcing an exact ATCF id. Used by sat() and --list-storms.
_BASIN_LETTER_TO_ATCF = {'W': 'WP', 'E': 'EP', 'C': 'CP', 'L': 'AL',
                         'A': 'SH', 'S': 'SH', 'P': 'SH', 'B': 'IO'}
_ATCF_TO_BASIN_LETTER = {'WP': 'W', 'EP': 'E', 'CP': 'C', 'AL': 'L',
                         'SH': 'S', 'IO': 'B'}


def _atcf_basin_num(atcf):
    """('WP', 9) from an ATCF id like 'WP092026'; (None, None) if unparseable."""
    import re
    m = re.match(r'([A-Za-z]{2})(\d{2})\d{4}', str(atcf or ''))
    return (m.group(1).upper(), int(m.group(2))) if m else (None, None)


def _jtwc_designation(atcf):
    """'09W' from an ATCF id like 'WP092026' (the label a forecaster expects)."""
    basin, num = _atcf_basin_num(atcf)
    if basin is None:
        return ''
    return f"{num:02d}{_ATCF_TO_BASIN_LETTER.get(basin, 'W')}"


def _parse_storm_designation(q):
    """(basin2, number) for a typed designation, else None. Accepts trailing-letter
    forms ('09W', '9W', '96W') and leading-basin forms ('WP09', 'WP092026', 'wp9')."""
    import re
    q = (q or '').strip().upper()
    m = re.fullmatch(r'(\d{1,2})([WECLSAPB])', q)          # 09W / 9W / 96W
    if m:
        basin = _BASIN_LETTER_TO_ATCF.get(m.group(2))
        if basin:
            return basin, int(m.group(1))
    m = re.fullmatch(r'([A-Z]{2})(\d{1,2})(\d{4})?', q)     # WP09 / WP092026
    if m:
        return m.group(1), int(m.group(2))
    return None


def resolve_wpac_storm(query, systems=None):
    """Best-match an active WPac system for a user-typed `query`. Tries, in order:
    exact ATCF id, exact name, JTWC designation (basin+number), then a prefix on
    id/name. Returns the system dict or None. Pass `systems` to avoid re-fetching."""
    q = (query or '').strip()
    if not q:
        return None
    if systems is None:
        systems = fetch_wpac_systems()
    qu = q.upper()
    for s in systems:                                      # 1) exact id / name
        if s['id'].upper() == qu or str(s['name']).upper() == qu:
            return s
    want = _parse_storm_designation(qu)                    # 2) basin + number
    if want:
        for s in systems:
            if _atcf_basin_num(s['id']) == want:
                return s
    for s in systems:                                      # 3) prefix fallback
        if s['id'].upper().startswith(qu) or str(s['name']).upper().startswith(qu):
            return s
    return None


def _resolve_floater_storm(storm_id=None, storm_lat=None, storm_lon=None, basin='wpac',
                           dead_reckon=True):
    """Resolve a floater target to a storm dict {id,name,kind,lat,lon,vmax}.
    Explicit lat/lon wins; otherwise `storm_id` is matched against the basin's
    active systems (widening to all basins once if it looks like another basin's
    designation). Raises RuntimeError with a helpful message if nothing matches.

    The resolved center is dead reckoned from the best-track fix to now, so the
    crop sits on the storm rather than on where it was at the last synoptic hour;
    `dead_reckon=False` returns the analyzed fix. Explicit --lat/--lon is taken
    as given either way.

    This does the b-deck read, so callers that render many frames should call it
    ONCE and pass the result back in via sat(..., storm_obj=...)."""
    if storm_lat is not None and storm_lon is not None:
        _sid = str(storm_id or '')
        _is_inv = _sid[:2].isdigit() and _sid[:2] >= '90'
        return {'id': storm_id or 'STORM', 'name': storm_id or 'STORM',
                'kind': 'invest' if _is_inv else 'cyclone',
                'lat': float(storm_lat), 'lon': float(storm_lon), 'vmax': None,
                'fix_time': None, 'course': None, 'speed': None}
    if storm_id:
        systems = fetch_active_systems(basin)
        match = resolve_wpac_storm(storm_id, systems=systems)
        if match is None and str(basin).lower() != 'all':
            # Typed a designation from another basin? Widen the search once.
            systems_all = fetch_active_systems('all')
            alt = resolve_wpac_storm(storm_id, systems=systems_all)
            if alt is not None:
                systems, match = systems_all, alt
        if match is None:
            active = ", ".join(f"{_jtwc_designation(s['id']) or s['id']}"
                               f"{'/' + s['name'] if s['name'] and s['name'] != _jtwc_designation(s['id']) else ''}"
                               for s in systems) or "none active"
            raise RuntimeError(f"Storm '{storm_id}' not found among active {basin} systems. "
                               f"Active now: {active}. "
                               f"Run with --list-storms --basin {basin} to see them.")
        return dr_advance(match) if dead_reckon else match
    raise RuntimeError("himawari_floater needs --storm <id> or --lat/--lon.")


def _him_storm_label(sys_item):
    """'96W' for an invest, 'NINE 35 kt' for a cyclone with a wind."""
    if sys_item['kind'] == 'invest':
        return sys_item['name']
    if sys_item.get('vmax') is not None:
        return f"{sys_item['name']} {int(round(sys_item['vmax']))} kt"
    return sys_item['name']


def _geo_labels():
    """tropical_wpac's gazetteer layer (cyan countries/cities/small islands/regions
    with collision fences), reused on the GeoColor floaters so every FrostByte map
    shares one geography. Returns the draw function, or None if it can't be imported."""
    try:
        from tropical_wpac import draw_geo_labels
        return draw_geo_labels
    except Exception as e:
        logging.debug(f"geo labels unavailable ({e})")
        return None


def plot_himawari_geocolor(sat_img, extent, output_path_preview, output_path_archive=None,
                           timestamp_str=None, title_region="Western Pacific",
                           storm=None, sat_name=SLIDER_SAT, product_label="GeoColor",
                           ds_glm=None):
    """Render the stitched GeoColor disk in the satellite's native geostationary
    projection, cropped to `extent` ([lon_min,lon_max,lat_min,lat_max]). `sat_name`
    selects the satellite (himawari / goes-19 / goes-18 / meteosat-0deg / meteosat-9);
    it drives the central longitude, sweep axis, limb extent, and title. Optional
    `storm` dict
    drops a marker + label (used for invest/cyclone floaters). Optional `ds_glm`
    (the time-windowed flash dict from load_glm_flashes) overlays GLM lightning --
    only ever passed for GOES-bird floaters; None for Himawari/Meteosat."""
    text_outline = TEXT_OUTLINE
    meta = GEO_SATS.get(sat_name, GEO_SATS[SLIDER_SAT])
    proj = ccrs.Geostationary(central_longitude=meta['lon'],
                              satellite_height=HIMAWARI_SAT_HEIGHT, sweep_axis=meta['sweep'])
    _dx0, _dx1, _dy0, _dy1 = _sat_disk_extent(meta['half'])

    fig = plt.figure(figsize=(13, 11))
    fig.set_facecolor(FIG_BG_COLOR)
    ax = fig.add_subplot(1, 1, 1, projection=proj)
    ax.set_facecolor(AXES_BG_COLOR)

    if extent is not None:
        ax.set_extent(extent, crs=ccrs.PlateCarree())
    else:
        ax.set_global()

    # GeoColor RGB is a straight blit in the native geostationary frame (no warp).
    ax.imshow(sat_img, origin='upper', extent=(_dx0, _dx1, _dy0, _dy1),
              transform=proj, zorder=1, interpolation='bilinear')
    # SLIDER serves GeoColor as tiles at a zoom level, so the sampling is
    # whatever the mosaic came back at rather than a fixed AHI number.
    _res = res_note(grid_res_km(_dx1 - _dx0, np.asarray(sat_img).shape[1]))

    # Cyan coastlines/borders over GeoColor (matches the meso_wpac / tropical_wpac maps).
    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), edgecolor=GLASS_ACCENT,
                   linewidth=1.2, zorder=3.0)
    # US states + international admin-1 (provinces/states), same subtle dotted cyan
    # as the rest of the FrostByte maps -- thinner/dimmer than country borders so
    # they read as secondary. Natural Earth admin_1 at 10m is worldwide.
    ax.add_feature(cfeature.STATES.with_scale('10m'), edgecolor=GLASS_ACCENT,
                   linestyle=':', linewidth=0.55, alpha=0.55, zorder=3.01)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), edgecolor=GLASS_ACCENT,
                   linewidth=0.9, alpha=0.9, zorder=3.02)

    gl = ax.gridlines(draw_labels=True, color=GRIDLINE_COLOR, linestyle='--', alpha=0.4,
                      zorder=10, linewidth=1.0, xlocs=range(-180, 191, 10), ylocs=range(-90, 91, 10))
    gl.top_labels = False
    gl.right_labels = False
    _dedupe_gridliner_labels(gl)   # kill the doubled lat labels on the geostationary crop
    gl.xlabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}
    gl.ylabel_style = {'color': 'white', 'weight': 'bold', 'path_effects': text_outline}

    if storm is not None:
        try:
            slon = storm['lon'] if storm['lon'] <= 180 else storm['lon'] - 360
            color = '#00E5FF' if storm['kind'] == 'invest' else '#FF4D2A'
            marker = 'o' if storm['kind'] == 'invest' else '*'
            ax.scatter(slon, storm['lat'], s=(160 if storm['kind'] == 'invest' else 300),
                       facecolors='none' if storm['kind'] == 'invest' else color,
                       edgecolors=color, linewidths=2.2, marker=marker,
                       transform=ccrs.PlateCarree(), zorder=11)
            ax.text(slon, storm['lat'] - 1.4, _him_storm_label(storm), color='white',
                    fontsize=12, fontweight='bold', ha='center', va='top',
                    path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=12)
        except Exception as e:
            logging.warning(f"Storm marker draw failed: {e}")

    title_top = f"{meta['label']} {product_label} \u2014 {title_region}"
    title_bottom = timestamp_str if timestamp_str else ""
    # GLM flashes (GOES floaters only -- Himawari/Meteosat carry no GLM, so sat()
    # passes ds_glm=None for them and whenever the toggle is off). Same age-colored
    # scatter + 3-row corner timestamps as the ABI maps, via the shared helper, so
    # lightning reads identically on the FrostByte GeoColor floater.
    if ds_glm is not None:
        logging.info("Overlaying GLM flash data on GeoColor floater...")
        _gtag = _draw_glm_overlay(ax, ds_glm)
        if _gtag:
            title_bottom = f"{title_bottom} | {_gtag}" if title_bottom else _gtag
    from matplotlib.transforms import Bbox
    fig.canvas.draw()

    # Cyan gazetteer (countries/cities/small islands/regions), same layer + style as
    # the meso_wpac charts. Drawn after the canvas settles so its collision fences can
    # measure the storm label already on the map and dodge it -- and BEFORE the
    # header, which reserves the data bar's band by pushing the map's bottom edge
    # down. Placed after it, the gazetteer would read the taller view and hang
    # names in the strip's band, below the picture they belong to.
    _geo = _geo_labels()
    if _geo is not None:
        try:
            _geo(ax)
        except Exception as _ge:
            logging.debug(f"geo labels skipped ({_ge})")
        fig.canvas.draw()

    _style_map_frame(ax)
    _frost_title_header(ax, title_top, title_bottom, box=frost_image_box(ax), databar=False)
    fig.canvas.draw()

    pos = ax.get_position()
    fw, fh = fig.get_size_inches()
    custom_bbox = Bbox.from_extents((pos.x0 * fw) - FROST_PAD_L_IN, (pos.y0 * fh) - 0.4,
                                    (pos.x1 * fw) + FROST_PAD_R_IN,
                                    (pos.y1 * fh) + frost_header_top_in(fig))

    save_product(fig, ax, title_top, title_bottom, output_path_preview,
                 archive=output_path_archive, bbox=custom_bbox, res=_res)
    plt.close(fig)


def _tc_rt_prefix(atcf_id):
    """WP092026 -> 2026wp09  (RAMMB TC Real-Time file/dir prefix)."""
    import re
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', str(atcf_id or ''))
    return f"{m.group(3)}{m.group(1).lower()}{m.group(2)}" if m else None


def fetch_tc_realtime_floater(atcf_id, product=TC_RT_PRODUCT,
                              step_min=TC_RT_STEP_MIN, lookback_min=TC_RT_LOOKBACK_MIN,
                              offset=0, timeout=12):
    """Newest storm-centered frame from RAMMB TC Real-Time for `atcf_id`
    (e.g. WP092026), returned as (PIL.Image RGB, 'YYYY-MM-DD HHMMz', product).

    The product directory has no autoindex, so we timestamp-walk backward from now
    on the `step_min` cadence and take the first frame that exists (HEAD probes).
    `offset` skips that many existing frames further back, for animation. Returns
    None on any failure. (requests speaks HTTP/1.1, so the server's trailing-space
    Content-Length header -- which breaks HTTP/2 curl -- is a non-issue here.)"""
    if not _GEOCOLOR_DEPS:
        logging.error("requests/Pillow missing; TC Real-Time floater unavailable.")
        return None
    prefix = _tc_rt_prefix(atcf_id)
    if not prefix:
        logging.error(f"Can't derive TC Real-Time prefix from '{atcf_id}'.")
        return None
    base = f"{TC_RT_BASE}/{prefix}/{product}"
    sess = requests.Session()
    sess.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})
    now = dt.now(timezone.utc).replace(second=0, microsecond=0)
    now = now - timedelta(minutes=now.minute % step_min)      # floor to cadence
    seen = 0
    for i in range(max(1, lookback_min // step_min) + 1):
        t = now - timedelta(minutes=step_min * i)
        ts = t.strftime('%Y%m%d%H%M')
        url = f"{base}/{prefix}_{product}_{ts}.gif"
        try:
            if sess.head(url, timeout=timeout, allow_redirects=True).status_code != 200:
                continue
        except Exception:
            continue
        if seen < offset:                # walk past `offset` existing frames first
            seen += 1
            continue
        try:
            r = sess.get(url, timeout=timeout); r.raise_for_status()
            img = PILImage.open(BytesIO(r.content)).convert('RGB')
        except Exception as e:
            logging.error(f"TC Real-Time frame fetch failed ({url}): {e}")
            return None
        logging.info(f"TC Real-Time {product} {ts} <- {url}")
        return img, t.strftime('%Y-%m-%d %H%Mz'), product
    logging.warning(f"No TC Real-Time {product} frame for {prefix} in last {lookback_min} min.")
    return None


def plot_tc_realtime_floater(pil_img, ts_str, storm, product, output_path_preview,
                             output_path_archive=None):
    """Framed passthrough: present RAMMB's storm-centered frame inside the FrostByte
    figure (title header + emblem + cyan border), no cartopy. RAMMB frames already
    carry their own coastlines/grid/colorbar, so we deliberately don't overlay ours."""
    arr = np.asarray(pil_img)
    h, w = arr.shape[:2]
    img_w_in = 10.0
    img_h_in = img_w_in * h / w
    side_in, bottom_in, header_in = 0.35, 0.35, 1.20
    fig_w = img_w_in + 2 * side_in
    fig_h = img_h_in + bottom_in + header_in
    fig = plt.figure(figsize=(fig_w, fig_h))
    fig.set_facecolor(FIG_BG_COLOR)
    # Axes box sized to the image aspect exactly, so there's no letterboxing.
    ax = fig.add_axes([side_in / fig_w, bottom_in / fig_h,
                       img_w_in / fig_w, img_h_in / fig_h])
    ax.imshow(arr, interpolation='bilinear', aspect='auto')
    ax.set_xticks([]); ax.set_yticks([])
    ax.set_facecolor(AXES_BG_COLOR)
    for sp in ax.spines.values():
        sp.set_edgecolor(GLASS_ACCENT); sp.set_linewidth(2.0)

    name = (storm.get('name') if storm else None) or 'Storm'
    prod_label = {'4kmirimg': '4 km IR', 'geocolorimg': 'GeoColor'}.get(product, product)
    title_top = f"{name} Floater \u2014 RAMMB {prod_label}"
    _frost_title_header(ax, title_top, ts_str or "", databar=False)
    fig.canvas.draw()

    logging.info(f"Saving preview image to: {output_path_preview}")
    fig.savefig(output_path_preview, facecolor=fig.get_facecolor(), dpi=200)
    if output_path_archive:
        try:
            shutil.copyfile(output_path_preview, output_path_archive)
        except Exception:
            fig.savefig(output_path_archive, facecolor=fig.get_facecolor(), dpi=200)
    plt.close(fig)


def sat(region: str, product_code: int, output_path: str = "sat_preview.jpg", overlay_glm: bool = False,
        frame_offset: int = 0, archive: bool = True,
        storm_id: str = None, storm_lat: float = None, storm_lon: float = None,
        geo_zoom: int = None, box_deg: float = FLOATER_HALF_DEG,
        basin: str = 'wpac', sat_override: str = None, storm_obj: dict = None,
        source: str = 'auto', rt_product: str = TC_RT_PRODUCT,
        slider_product: str = None, mw_product: str = None, mw_platform: str = None,
        radar_overlay: bool = False, announce: bool = True,
        anchor_time=None, style: str = "tv"):
    global _PRODUCT_STYLE
    # Which picture this run writes: the broadcast plate or the plain one (see
    # _PRODUCT_STYLE). Set here rather than threaded through the engines, and
    # normalised loosely -- it arrives from a GUI switch and a CLI flag, and
    # anything that is not the plain style is the plate.
    _PRODUCT_STYLE = "simple" if str(style).strip().lower() in (
        "simple", "plain", "s") else "tv"
    logging.info("=== SAT.PY START ===")
    logging.info(f"Region: {region}, Product: {product_code}, Output: {output_path}, GLM Overlay: {overlay_glm}, Frame offset: {frame_offset}, Style: {_PRODUCT_STYLE}")
    region = region.lower()
    orig_region = region
    region, sat_override = _remap_forced_floater(region, sat_override, product_code)
    output_path_preview = output_path

    progress(0.03, "Starting up...")

    valid_regions = [
        "conus","west_fulldisk","east_meso1","east_meso2","west_meso1","west_meso2","himawari",
        "himawari_floater",
        "himawari_wv_upper", "himawari_wv_mid", "himawari_wv_lower",
        "himawari_raw", "himawari_raw_floater",
        "goes_east_floater", "goes_west_floater",
        "meteosat_0_floater", "meteosat_iodc_floater",
        "tcweb_floater", "fbmw_floater", "goes_composite", *COMPOSITE_SECTORS.keys(),
        *HIMAWARI_SECTORS.keys(),
        *HIMAWARI_SLIDER_SECTORS.keys(),
        "europe","africa","eatlantic","iodc", "goes_east_fd", "eumetsat_fd", "iodc_fd"
    ] + list(CUSTOM_REGIONS.keys()) + list(HEMISPHERE_REGIONS.keys())
    
    if region not in valid_regions:
        raise ValueError(f"Invalid region: {region}")

    product_codes = {
        "conus":      {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_fulldisk": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "east_meso1": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "east_meso2": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_meso1": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_meso2": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "himawari":   {2:"Cloud Albedo", 9:"Water Vapor (6.9µm)", 14:"Cloud Top Temperature"},
        "europe":     {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "africa":     {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "eatlantic":  {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "iodc":       {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "southeast":  {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "westcoast":  {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_pacnw":      {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_california": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_greatbasin": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_desertsw":   {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_hawaii": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_epac":   {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "west_alaska": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "goes_composite": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "northeast":  {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "gulfcoast":  {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "capeverde":  {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "goes_east_fd": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "eumetsat_fd": {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "iodc_fd":    {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "middle_east": {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "madagascar":  {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "africa_zoom": {2:"Red Visible", 9:"Water Vapor", 14:"Infrared"},
        "northern_hemisphere": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"},
        "southern_hemisphere": {2:"Red Visible (0.64µm)", 14:"Clean LW IR Window (10.3µm)", 9:"Mid-level WV (6.9µm)"}
    }
    # Every composite sector shares the goes_composite product menu.
    for _ck in COMPOSITE_SECTORS:
        product_codes.setdefault(_ck, product_codes['goes_composite'])
    # Canada single-bird crops (EAST_HEMI ca_e_* + WEST_HEMI ca_w_*) share the
    # standard GOES 3-product menu; RGBs/extra bands get added by the loop below.
    for _ck in HEMISPHERE_REGIONS:
        product_codes.setdefault(_ck, dict(product_codes['goes_east_fd']))
    for _ck in EAST_HEMI_REGIONS:
        product_codes.setdefault(_ck, dict(product_codes['goes_east_fd']))
    for _ck in WEST_HEMI_REGIONS:
        product_codes.setdefault(_ck, dict(product_codes['west_fulldisk']))

    # New single bands + RGB composites ride every region's menu — including the
    # dual-bird composites (MCMIP per side + per-band seam-match/blend). These
    # labels only feed the Success line / logs; per-platform support is enforced
    # by the fetch paths themselves (e.g. no 1.37µm cirrus band exists on
    # Himawari; Atlantic composites carry singles only, no MCMIP on Meteosat).
    _NEW_PRODUCT_LABELS = {
        4: "Cirrus (1.37µm)", 5: "Snow/Ice (1.6µm)",
        6: "Cloud Particle Size (2.2µm)", 12: "Ozone (9.6µm)",
        114: "Dvorak BD-Enhanced IR",
        201: "Day Cloud Phase RGB", 202: "Nighttime Microphysics RGB",
        203: "Fire RGB", 204: "Sandwich (Vis + IR)", 205: "Airmass RGB",
        206: "Dust RGB", 207: "Day Convection RGB",
    }
    for _pd in product_codes.values():
        _pd.update(_NEW_PRODUCT_LABELS)

    timestamp = dt.now().strftime("%Y%m%d_%H%M%S")
    dynamic_filename = f"sat_{orig_region}_{product_code}_{timestamp}.jpg"
    _archive_dir = archive_dir() if archive else None
    output_path_archive = os.path.join(_archive_dir, dynamic_filename) if archive else None
    # Suffix on the Success line. Empty when the caller opted out of the stamped
    # copy (--no-archive: it writes its own image into the dated folder already).
    _arch_note = f" (Archive: {dynamic_filename})" if archive else ""

    if archive:
        os.makedirs(_archive_dir, exist_ok=True)

    # --- NRL tcweb passive-microwave / scatterometer / rain floater -------------
    # Storm-centered imagery from the NRL Tropical Cyclone Web (SSMIS/AMSR2/GMI/
    # ATMS/MHS/ASCAT...). Delegated wholesale to the companion module sat_tcweb.py
    # so this file doesn't grow; we hand it our frost header + palette so the
    # framing matches every other FrostByte plot. `mw_product` is the NRL product
    # string (color89, 37V, windspeed, ...); `storm_id` is the storm query.
    if region == "tcweb_floater":
        import sat_tcweb
        # render() prints its own precise 'Success:' / 'SCRIPT FAILED:' line and
        # returns a truthy message on success or None on ANY failure (product not
        # available for this storm's passes, no storm match, download error). We
        # MUST turn a None into a non-zero exit. Previously the return value was
        # ignored and the run fell through to sys.exit(0), so a failed pass left
        # the GUI believing the job succeeded -- it then re-displayed the previous
        # sat_preview.jpg, which is why every unavailable microwave pick looked
        # like it 'turned into' an old GOES water-vapor shot. Raising here (rather
        # than sys.exit) keeps animation workers -- which catch Exception -- able
        # to fail one frame gracefully instead of breaking the process pool.
        ok = sat_tcweb.render(
            mw_product, storm_id, basin=basin, output_path=output_path_preview,
            archive=archive, offset=frame_offset, platform=mw_platform,
            archive_dir=_archive_dir or archive_dir(), frost_header=_frost_title_header,
            fig_bg=FIG_BG_COLOR, axes_bg=AXES_BG_COLOR, accent=GLASS_ACCENT,
            progress_cb=progress)
        logging.info("=== SAT.PY END ===")
        if not ok:
            raise RuntimeError(f"no '{mw_product}' microwave pass for storm "
                               f"'{storm_id}' (see the SCRIPT FAILED line above)")
        return

    # --- FrostByte's own microwave floater ---------------------------------------
    # Drawn from the satellites' brightness temperatures by mw_raw.py (ATMS on
    # NOAA's open-data bucket), in the house look this process was asked for
    # (FB_LITE = minimal, otherwise the plate) -- not NRL's finished picture.
    # The newest pass that saw most of the storm's core.
    if region == "fbmw_floater":
        import mw_raw
        sid = mw_raw.resolve_sid(storm_id)
        info = sid and mw_raw.render_latest(sid, mw_product or "89",
                                            output_path_preview)
        logging.info("=== SAT.PY END ===")
        if not info:
            raise RuntimeError(f"no ATMS pass over '{storm_id}' to draw "
                               f"(see the SCRIPT FAILED line above)")
        if archive and output_path_archive:
            import shutil
            shutil.copyfile(output_path_preview, output_path_archive)
        print(f"Success: {sid.upper()} {info['platform_label']} {info['sensor']} "
              f"{mw_product or '89'} @ {info['time']} -> {output_path_preview}"
              f"{_arch_note}")
        return

    # --- GOES East + West CONUS composite ---------------------------------------
    # Blends both birds' CONUS scans into one seamless coast-to-coast mosaic (see
    # plot_goes_composite). Self-contained fetch+render, like the tcweb branch.
    if region == "goes_composite" or region in COMPOSITE_SECTORS:
        # 'goes_composite' is the back-compat alias for the CONUS sector.
        _sector = 'composite_conus' if region == "goes_composite" else region
        plot_goes_composite(product_code, output_path_preview,
                            output_path_archive=output_path_archive,
                            offset=frame_offset, radar_overlay=radar_overlay,
                            glm_overlay=overlay_glm, sector=_sector,
                            anchor_time=anchor_time, progress=progress)
        progress(1.0, "Done")
        if announce:
            _pc = (product_codes.get(region, {}).get(product_code)
                   or _WV_BAND_TAGS.get(product_code, f"Product {product_code}"))
            print(f"Success: {_pc} for {region.upper()} saved to {output_path_preview}"
                  f"{_arch_note}")
        logging.info("=== SAT.PY END ===")
        return

    # --- SLIDER geographic sector (CIRA pre-rendered GeoColor / IR / WV) ---------
    # The GUI's SLIDER bird points fixed sectors at 'hs_*' keys and passes
    # --slider-product (geocolor / band_13 / band_08 / band_09 / band_10). Same
    # fetch+render path as the GeoColor floater, just framed on the sector's extent
    # instead of a storm. Pre-rendered tiles -> fast and light (no raw ISatSS load).
    if region in HIMAWARI_SLIDER_SECTORS:
        prod = (slider_product or "geocolor").strip()
        if prod not in SLIDER_PRODUCT_LABELS:
            logging.warning(f"Unknown SLIDER product '{prod}'; defaulting to geocolor.")
            prod = "geocolor"
        label = SLIDER_PRODUCT_LABELS[prod]
        extent = HIMAWARI_SLIDER_SECTORS[region]
        is_disk = (region == "hs_fulldisk")
        zoom = geo_zoom if geo_zoom is not None else (2 if is_disk else 3)
        _nm = "Full Disk" if is_disk else \
            region.replace("hs_himawari_", "").replace("hs_", "").replace("_", " ").title()
        progress(0.35, f"Downloading Himawari {label} tiles (zoom {zoom})...")
        result = fetch_himawari_geocolor(zoom=zoom, offset=frame_offset,
                                         slider_sat=SLIDER_SAT, product=prod)
        if result is None:
            raise RuntimeError(f"Failed to fetch Himawari {label} tiles from CIRA SLIDER.")
        sat_img, ts_str = result
        progress(0.75, "Rendering SLIDER map...")
        plot_himawari_geocolor(sat_img, extent, output_path_preview,
                               output_path_archive=output_path_archive,
                               timestamp_str=ts_str, title_region=_nm,
                               storm=None, sat_name=SLIDER_SAT, product_label=label)
        progress(1.0, "Done")
        if announce:
            print(f"Success: Himawari {label} ({_nm}) saved to {output_path_preview}"
                  f"{_arch_note}")
        logging.info("=== SAT.PY END ===")
        return

    eumetsat_regions = EUMETSAT_REGIONS
    
    if region in eumetsat_regions:
        logging.info(f"Fetching EUMETSAT SEVIRI data for region: {region}")
        channel_map = { 2: "VIS006", 9: "WV_062", 10: "WV_073", 14:"IR_108", 114: "IR_108",
                        5: "IR_016",   # Snow/Ice (1.6µm, solar)
                        12: "IR_097" } # Ozone (9.7µm)
        _sev_rgb = int(product_code) in SEVIRI_RGB_RECIPES
        _is_bd = int(product_code) == 114          # Dvorak BD-enhanced IR_108
        channel = channel_map.get(product_code)
        if channel is None and not _sev_rgb:
            raise ValueError(f"No channel defined for product code {product_code} in {region}")

        # Newest slot past the NRT license gate, stepped back one whole SEVIRI
        # repeat cycle (15 min) per frame. `anchor_time` pins the whole loop to
        # one time origin so a long render can't walk the slots forward mid-flight.
        date = _seviri_slot_time(frame_offset, anchor_time)

        iodc_regions = IODC_REGIONS
        is_iodc = region in iodc_regions

        # --- Storm floater (meteosat_0_floater / meteosat_iodc_floater) ----------
        # Same custom-colorbar SEVIRI render, but framed on a storm box instead of a
        # fixed sector, with the storm marker + a "<name> floater" title. Code 2
        # (GeoColor) was remapped to the SLIDER engine before this branch, so only
        # the raw IR/WV/Dvorak/RGB products reach here. central_lon comes from
        # GEO_SATS (the authoritative sub-point -- prime 0, IODC 45.5) so the tight
        # crop georeferences; storm_obj lets the animation resolve the fix once.
        _sev_floater = region in _METEOSAT_FLOATER_SAT
        _floater_storm = _floater_extent = _floater_title = None
        if _sev_floater:
            _floater_storm = storm_obj if storm_obj is not None else _resolve_floater_storm(
                storm_id, storm_lat, storm_lon, basin)
            _assert_floater_on_disk(region, sat_override, _floater_storm)
            _slon = _norm_lon180(_floater_storm['lon'])
            _slat = _floater_storm['lat']
            _floater_extent = [_slon - box_deg, _slon + box_deg,
                               _slat - box_deg, _slat + box_deg]
            _floater_title = f"{_floater_storm['name']} floater"
            central_lon = GEO_SATS[_METEOSAT_FLOATER_SAT[region]]['lon']
        else:
            # Authoritative sub-satellite longitude from GEO_SATS -- IODC is
            # Meteosat-9 at 45.5E (it moved from 41.5 in June 2022; the old
            # hardcoded 41.5 offset coastlines vs imagery by ~4deg, worse toward the
            # limb), prime is Meteosat-0deg at 0. One authority, shared with the
            # floater path above and the GeoColor renderer.
            central_lon = GEO_SATS['meteosat-9' if is_iodc else 'meteosat-0deg']['lon']

        if _sev_rgb:
            # --- Multi-channel RGB: one Data Tailor job per channel, all pinned
            # to the FIRST channel's sensing slot so the components co-register.
            # (3-4 downloads per frame -- mind the EUMETSAT ledger.)
            _recipe = SEVIRI_RGB_RECIPES[int(product_code)]
            _chans = list(_recipe['channels'])
            _sev_data = {}
            ds = var = valid_date = None
            for _i, _ch in enumerate(_chans):
                progress(0.10 + 0.55 * _i / len(_chans),
                         f"Fetching SEVIRI {_ch} ({_i + 1}/{len(_chans)}, Data Tailor)...")
                _ds_c, _var_c, _vd = fetch_seviri(date if valid_date is None else valid_date,
                                                  _ch, is_iodc=is_iodc)
                if ds is None:
                    ds, var, valid_date = _ds_c, _var_c, _vd
                _sev_data[_ch] = np.asarray(_var_c.values, dtype='float64')
            timestamp_str = valid_date.strftime("%Y-%m-%d %H:%M UTC")

            progress(0.68, "Compositing RGB...")
            _yc = ds['y'].values if 'y' in getattr(ds, 'coords', {}) else None
            _row0_south = bool(_yc is not None and len(_yc) > 1 and _yc[0] < _yc[-1])
            _sev_rgb_img = _compose_seviri_rgb(_recipe, _sev_data, obs_time=valid_date,
                                               central_lon=central_lon,
                                               row0_south=_row0_south)

            progress(0.78, f"Rendering {_floater_title or region.upper()} map...")
            plot_seviri(ds, var, output_path_preview, central_lon=central_lon,
                        custom_extent=_floater_extent or CUSTOM_REGIONS.get(region),
                        output_path_archive=output_path_archive, channel=_chans[0],
                        timestamp_str=timestamp_str, region=region,
                        obs_time=valid_date, rgb=_sev_rgb_img,
                        rgb_label=_recipe['label'], rgb_caption=_recipe.get('caption'),
                        rgb_recipe=_recipe, storm=_floater_storm, title_region=_floater_title)
        else:
            progress(0.20, "Fetching EUMETSAT SEVIRI (Data Tailor)...")
            ds, var, valid_date = fetch_seviri(date, channel, is_iodc=is_iodc)
            timestamp_str = valid_date.strftime("%Y-%m-%d %H:%M UTC")

            progress(0.70, f"Rendering {_floater_title or region.upper()} map...")
            plot_seviri(ds, var, output_path_preview, central_lon=central_lon,
                        custom_extent=_floater_extent or CUSTOM_REGIONS.get(region),
                        output_path_archive=output_path_archive, channel=channel,
                        timestamp_str=timestamp_str, region=region,
                        obs_time=valid_date, storm=_floater_storm,
                        title_region=_floater_title, bd=_is_bd)

        progress(1.0, "Done")
        if announce:
            _nm = _floater_title or region.upper()
            print(f"Success: {_nm} saved to {output_path_preview}{_arch_note}")
        logging.info("=== SAT.PY END ===")
        return

    # --- Himawari WV standalone products (CIRA SLIDER bands, Option A regions) ----
    # himawari_wv_upper/_mid/_lower -> AHI band_08/09/10. Full-disk framed on WPac
    # (append nothing for floaters yet -- these are standalone disk products). They
    # reuse the entire GeoColor fetch+render path; only the SLIDER product id and the
    # title label change. NOTE: SLIDER's default WV enhancement, not a CIMSS/NRL curve.
    HIM_WV_REGIONS = {
        'himawari_wv_upper': ('band_08', 'Upper-Level WV (6.2 \u00b5m)'),
        'himawari_wv_mid':   ('band_09', 'Mid-Level WV (6.9 \u00b5m)'),
        'himawari_wv_lower': ('band_10', 'Lower-Level WV (7.3 \u00b5m)'),
    }

    # --- GeoColor (CIRA SLIDER) full disk + any-basin invest/cyclone floaters --
    # 'himawari'          -> full-disk Himawari GeoColor, framed on the West Pacific.
    # 'himawari_floater'  -> GeoColor cropped around a storm (needs --storm id, or
    #                        --lat/--lon). Positions come from Tropycal (invests
    #                        90-99 and warned cyclones) in the requested `basin`.
    #                        The satellite is auto-picked from the storm's longitude
    #                        (Atlantic->GOES-East, E-Pac->GOES-West, W-Pac->Himawari,
    #                        E-Atlantic/Africa/Med->Meteosat-0, N-Indian->Meteosat-9),
    #                        or forced with `sat_override`.
    # himawari_floater is a two-engine sector: product 2 = GeoColor (this SLIDER/
    # RAMMB path); the raw-band products (14/9/114) fall through to the ISatSS
    # radiance path below so the storm floater can use the custom IR/WV colorbars.
    _him_floater_geocolor = (region == "himawari_floater" and int(product_code) == 2)
    if region == "himawari" or _him_floater_geocolor or region in HIM_WV_REGIONS:
        _wv = HIM_WV_REGIONS.get(region)
        _slider_product = _wv[0] if _wv else "geocolor"
        _product_label = _wv[1] if _wv else "GeoColor"
        progress(0.10, f"Locating latest {_product_label}...")
        storm = None
        if region == "himawari_floater":
            # storm_obj lets sat_animate resolve the storm ONCE and reuse the fix
            # for every frame (Tropycal is slow); single frames resolve here.
            storm = storm_obj if storm_obj is not None else _resolve_floater_storm(
                storm_id, storm_lat, storm_lon, basin)

        # --- TC Real-Time storm-centered floater (default) -------------------
        # For a floater, prefer RAMMB's storm-centered frame unless the caller
        # forced SLIDER. 'auto' falls back to SLIDER GeoColor if RAMMB has nothing.
        if region == "himawari_floater" and storm is not None and source in ('auto', 'rt'):
            progress(0.35, "Fetching RAMMB TC Real-Time floater...")
            rt = fetch_tc_realtime_floater(storm['id'], product=rt_product, offset=frame_offset)
            if rt is not None:
                rt_img, rt_ts, rt_prod = rt
                progress(0.80, "Rendering floater...")
                plot_tc_realtime_floater(rt_img, rt_ts, storm, rt_prod,
                                         output_path_preview,
                                         output_path_archive=output_path_archive)
                progress(1.0, "Done")
                if announce:
                    print(f"Success: RAMMB {rt_prod} floater ({storm.get('name', 'storm')}) "
                          f"saved to {output_path_preview}{_arch_note}")
                logging.info("=== SAT.PY END ===")
                return
            if source == 'rt':
                raise RuntimeError(f"No TC Real-Time frame found for {storm.get('id')}.")
            logging.warning("TC Real-Time floater unavailable; falling back to SLIDER GeoColor.")

        # Pick the geostationary satellite. Plain 'himawari' disk stays Himawari;
        # a floater auto-picks by storm longitude unless --sat forces one.
        if sat_override and sat_override in GEO_SATS:
            slider_sat = sat_override
        elif region == "himawari_floater" and storm is not None:
            slider_sat = pick_geocolor_sat(storm['lon'])
        else:
            slider_sat = SLIDER_SAT
        sat_label = GEO_SATS[slider_sat]['label']

        zoom = geo_zoom if geo_zoom is not None else (3 if region == "himawari_floater" else 2)
        progress(0.35, f"Downloading {sat_label} GeoColor tiles (zoom {zoom})...")
        result = fetch_himawari_geocolor(zoom=zoom, offset=frame_offset, slider_sat=slider_sat,
                                         product=_slider_product)
        if result is None:
            raise RuntimeError(f"Failed to fetch {sat_label} GeoColor tiles from CIRA SLIDER.")
        sat_img, ts_str = result

        if storm is not None:
            slon = _norm_lon180(storm['lon'])
            extent = [slon - box_deg, slon + box_deg, storm['lat'] - box_deg, storm['lat'] + box_deg]
            title_region = f"{storm['name']} floater"
        else:
            extent = HIMAWARI_DISK_EXTENT
            title_region = "Western Pacific"

        # GLM lightning for the FrostByte GeoColor floater. Only GOES birds fly a
        # GLM, so Himawari/Meteosat GeoColor floaters skip it. Flashes are time-
        # windowed to this frame's GeoColor scan (age-colored), matching plot_goes;
        # in animations each frame's ts_str advances the window on its own.
        ds_glm = None
        if overlay_glm and storm is not None and slider_sat in ("goes-19", "goes-18"):
            glm_satname = "goes/east" if slider_sat == "goes-19" else "goes/west"
            scan_dt = _parse_ts_dt(ts_str) or dt.now(timezone.utc)
            try:
                glm_urls = get_glm_files_window(glm_satname, scan_dt, GLM_WINDOW_SEC)
                ds_glm = load_glm_flashes(glm_urls, scan_dt, GLM_WINDOW_SEC)
            except Exception as e:
                logging.warning(f"GeoColor floater GLM fetch failed: {e}")
                ds_glm = None

        progress(0.75, "Rendering GeoColor map...")
        plot_himawari_geocolor(sat_img, extent, output_path_preview,
                               output_path_archive=output_path_archive,
                               timestamp_str=ts_str, title_region=title_region,
                               storm=storm, sat_name=slider_sat, product_label=_product_label,
                               ds_glm=ds_glm)
        progress(1.0, "Done")
        if announce:
            print(f"Success: {sat_label} GeoColor ({title_region}) saved to {output_path_preview}"
                  f"{_arch_note}")
        logging.info("=== SAT.PY END ===")
        return

    ds_glm = None
    _goes_raw_floater = False   # set True only in the GOES ABI raw-floater branch below
    _rgb_img = None             # multi-band RGB composite (codes 201-205), else None
    _rgb_caption = None
    _rgb_recipe = None
    _bird_backup = False        # True when the on-orbit STANDBY bird served the frame
    _bird_tag = None            # e.g. "GOES-16 backup" -> appended to the title
    plot_data_skip = None       # None -> plot_goes derives its own stride (Himawari path)
    if region in ("conus","west_fulldisk","east_meso1","east_meso2","west_meso1","west_meso2", "goes_east_fd", "himawari", "himawari_raw", "himawari_raw_floater", "himawari_floater", "goes_east_floater", "goes_west_floater") or region in HEMISPHERE_REGIONS or region in HIMAWARI_SECTORS or (region in CUSTOM_REGIONS and region not in eumetsat_regions):

        if region in ("himawari_raw", "himawari_raw_floater", "himawari_floater") or region in HIMAWARI_SECTORS:
            logging.info(f"Fetching Himawari-9 ISatSS (netCDF) for region: {region}, product {product_code}")
            if not S3FS_AVAILABLE:
                raise ImportError("s3fs library not found. Run 'pip install s3fs' to enable Himawari plots.")

            # Raw-band floater: resolve the storm and crop the ISatSS disk to a box around
            # it (your Vis/IR/WV colorbars instead of GeoColor). Himawari-only -> WPac/near
            # storms; a storm outside the disk simply yields empty/space in the crop.
            # himawari_floater reaches here only for the raw-band products (GeoColor
            # returned above); it shares the raw-floater crop path.
            _raw_floater_storm = None
            # None for whole-disk/sector regions -> the loaders fetch all 88 tiles as
            # before. Only a floater box narrows the fetch.
            _floater_extent = None
            if region in ("himawari_raw_floater", "himawari_floater"):
                _raw_floater_storm = storm_obj if storm_obj is not None else _resolve_floater_storm(
                    storm_id, storm_lat, storm_lon, basin)
                _slon = _norm_lon180(_raw_floater_storm['lon'])
                _slat = _raw_floater_storm['lat']
                if not (85.0 <= (_raw_floater_storm['lon'] % 360) <= 205.0):
                    logging.warning("Raw-band floater: storm may be outside Himawari-9 disk; "
                                    "imagery will be limb-distorted or empty.")
                _floater_extent = [_slon - box_deg, _slon + box_deg,
                                   _slat - box_deg, _slat + box_deg]
            try:
                if int(product_code) in AHI_RGB_RECIPES:
                    # Multi-band RGB composite: mosaic each recipe channel from the
                    # same 10-min slot, regrid to 2 km, compose. plot_goes gets the
                    # luminance-anchored dataset for projection/coords + the RGB cube.
                    _recipe = AHI_RGB_RECIPES[int(product_code)]
                    progress(0.15, f"Locating Himawari multi-band slot ({_recipe['label']})...")
                    _rgb_img, _ext_m, _tslot = load_himawari_isatss_rgb(
                        product_code, offset=frame_offset, progress=progress,
                        crop_extent=_floater_extent)
                    _rgb_caption = _recipe.get('caption')
                    _rgb_recipe = _recipe
                    import warnings as _warnings
                    with _warnings.catch_warnings():
                        # all-NaN space pixels -> "Mean of empty slice" spam
                        _warnings.simplefilter('ignore', category=RuntimeWarning)
                        _luma = np.nanmean(_rgb_img, axis=-1)
                    ds, arr = isatss_to_dataarray(_luma, _ext_m, tslot=_tslot)
                    timestamp_str = _tslot.strftime("%Y-%m-%d %H:%M:%S UTC")
                    var_name = _recipe['label']
                    units_str = "RGB"
                else:
                    _arr_c, _ext_m, _tslot = load_himawari_isatss(product_code, offset=frame_offset,
                                                                 crop_extent=_floater_extent)
                    ds, arr = isatss_to_dataarray(_arr_c, _ext_m, tslot=_tslot)
                    timestamp_str = _tslot.strftime("%Y-%m-%d %H:%M:%S UTC")
                    if product_code == 2:
                        var_name = "Visible (0.64\u00b5m Reflectance)"
                        units_str = "reflectance"
                    elif product_code == 5:
                        var_name = "Snow/Ice (1.6\u00b5m Reflectance)"
                        units_str = "reflectance"
                    elif product_code == 6:
                        var_name = "Cloud Particle Size (2.3\u00b5m Reflectance)"
                        units_str = "reflectance"
                    elif product_code == 12:
                        var_name = "Ozone 9.6\u00b5m (Brightness Temp)"
                        units_str = "degC"
                    elif product_code == 9:
                        var_name = "WV 6.9\u00b5m (Brightness Temp)"
                        units_str = "degC"
                    elif product_code in (8, 10):
                        var_name = f"{_WV_BAND_TAGS[product_code]} (Brightness Temp)"
                        units_str = "degC"
                    elif product_code in (13, 14, 114):
                        var_name = "IR 11.2\u00b5m (Brightness Temp)"
                        units_str = "degC"
                    else:
                        raise ValueError(f"Unsupported product_code {product_code} for himawari_raw")
                if region in ("himawari_raw_floater", "himawari_floater"):
                    # hand plot_goes the storm-centered crop + title
                    CUSTOM_REGIONS[region] = _floater_extent
                    _nm = _raw_floater_storm.get('name', 'Storm')
                    var_name = f"{_nm} \u2014 {var_name}"
            except Exception as e:
                raise RuntimeError(f"Failed to load Himawari ISatSS (product {product_code}): {e}")

        else:
            logging.info(f"Fetching GOES-16/18 data for region: {region}")
            satellite_name = "goes/east"
            if (region in ("west_fulldisk", "mesosector2", "west_meso1", "west_meso2",
                           "goes_west_floater")
                    or region in WEST_REGIONAL_CROPS or region in WEST_HEMI_REGIONS):
                # Himawari loads full-res then strides in plot_goes; GOES paths below
                # decimate before .load() and reset this to 1.
                plot_data_skip = goes_decimate_skip(region)
                progress(0.10, f"Locating latest {region.upper()} imagery...")
                satellite_name = "goes/west"

            # GOES raw-band storm floater: resolve the storm once, then crop the full
            # disk to a box around it (custom IR/WV/Dvorak colorbars). GeoColor for
            # these regions was already handled by the SLIDER/RAMMB engine above.
            _goes_raw_floater = region in ("goes_east_floater", "goes_west_floater")
            _raw_floater_storm = None
            if _goes_raw_floater:
                _raw_floater_storm = storm_obj if storm_obj is not None else _resolve_floater_storm(
                    storm_id, storm_lat, storm_lon, basin)
                _assert_floater_on_disk(region, sat_override, _raw_floater_storm)
                _slon = _norm_lon180(_raw_floater_storm['lon'])
                _slat = _raw_floater_storm['lat']
                CUSTOM_REGIONS[region] = [_slon - box_deg, _slon + box_deg,
                                          _slat - box_deg, _slat + box_deg]

            goes_channels = {
                2: {"channel": "02", "product": "CloudAndMoistureImagery"},
                8: {"channel": "08", "product": "CloudAndMoistureImagery"},   # Upper WV 6.2µm
                9: {"channel": "09", "product": "CloudAndMoistureImagery"},
                10: {"channel": "10", "product": "CloudAndMoistureImagery"},  # Lower WV 7.3µm
                14: {"channel": "14", "product": "CloudAndMoistureImagery"},
                114: {"channel": "14", "product": "CloudAndMoistureImagery"},  # Dvorak BD-enhanced IR
                4: {"channel": "04", "product": "CloudAndMoistureImagery"},   # Cirrus 1.37µm
                5: {"channel": "05", "product": "CloudAndMoistureImagery"},   # Snow/Ice 1.61µm
                6: {"channel": "06", "product": "CloudAndMoistureImagery"},   # Particle Size 2.24µm
                12: {"channel": "12", "product": "CloudAndMoistureImagery"},  # Ozone 9.6µm
            }

            # Multi-band RGB composites (201-205) skip the per-channel CMIP paths
            # below entirely and ride one MCMIP (all-band) file instead.
            _is_abi_rgb = int(product_code) in ABI_RGB_RECIPES
            product_info = goes_channels.get(product_code)
            if product_info is None and not _is_abi_rgb:
                raise ValueError(f"No GOES channel defined for product code {product_code} in {region}")

            glm_region = None
            if _goes_raw_floater:
                # A storm can sit anywhere in the basin, so ride the full disk and
                # index-crop to the storm box before load (below). GLM rides the
                # same full-disk feed (like the hemisphere crops); _draw_glm_overlay
                # scatters in PlateCarree, so the axis extent clips flashes to the
                # storm box -- lightning lands only inside the floater crop.
                scan_area = "FullDisk"
                glm_region = "FullDisk"
            elif (region in ("west_fulldisk", "goes_east_fd")
                  or region in HEMISPHERE_REGIONS or region in WEST_HEMI_REGIONS
                  or region in EAST_HEMI_REGIONS):
                # Hemispheres (and the GOES-West Hawaii/E.Pac/Alaska crops + the
                # Canada East/West crops) ride the full disk feed, then get index-
                # cropped to a lat/lon box below / in plot_goes (native geostationary,
                # like CONUS).
                scan_area = "FullDisk"
                glm_region = "FullDisk"
            elif region in CUSTOM_REGIONS or region == "conus":
                scan_area = "CONUS"
                glm_region = "Conus"
            elif region in ("east_meso1", "west_meso1"):
                scan_area = "Mesoscale-1"
                glm_region = "Conus"
            elif region in ("east_meso2", "west_meso2"):
                scan_area = "Mesoscale-2"
                glm_region = "Conus"
                
            goes_product_name = product_info['product'] if product_info else None
            channel_str = product_info['channel'] if product_info else None

            # Route CONUS and FullDisk through AWS S3 (single-channel CMIP only --
            # the RGB composites locate their MCMIP file inside the read branch below)
            if not _is_abi_rgb and scan_area in ("FullDisk", "CONUS"):
                if not S3FS_AVAILABLE:
                    raise ImportError("s3fs required for S3 data. Run 'pip install s3fs'")

                product_map = {"FullDisk": "ABI-L2-CMIPF", "CONUS": "ABI-L2-CMIPC"}
                s3_product = product_map[scan_area]

                # Try the operational bird, then its on-orbit standby (GOES-19
                # -> GOES-16 East, GOES-18 -> GOES-17 West). FD cadence ~10 min,
                # CONUS ~5 min; the helper widens the lookback per frame_offset.
                latest_file_url, bucket, sat_id, _bird_backup = _goes_s3_latest(
                    satellite_name, s3_product,
                    f"OR_{s3_product}-M6C{channel_str}_G{{sat}}_",
                    frame_offset=frame_offset)
                if _bird_backup:
                    _bird_tag = f"GOES-{sat_id} backup"
            elif not _is_abi_rgb:
                latest_file_url = get_latest_goes_file(
                    satellite_name, scan_area, goes_product_name, channel_str, offset=frame_offset
                )
            
            # GLM fetch is deferred until AFTER the ABI dataset is opened, so it
            # can be time-windowed to THIS frame's scan time (see below, just
            # before plot_goes). Fetching "latest" here stamped identical
            # lightning on every animation frame.

            # US regional crops: try OPeNDAP server-side subsetting FIRST -- the
            # THREDDS server slices to the sector box and sends only those bytes at
            # full 0.5 km res (~30x less data than range-reading the whole CONUS
            # file off S3). On ANY miss, _via_opendap stays False and the unchanged
            # S3 path below runs exactly as before.
            _via_opendap = False
            if not _is_abi_rgb and scan_area == "CONUS" and region in US_REGIONAL_CROPS:
                try:
                    _od_ds, _od_fn = open_goes_opendap(sat_id, scan_area, channel_str,
                                                       offset=frame_offset)
                    if _od_ds is not None:
                        progress(0.30, "OPeNDAP server-side subset (Unidata THREDDS)...")
                        ds = _od_ds.drop_vars(['x_image', 'y_image'], errors='ignore').metpy.parse_cf()
                        ds = _crop_goes_to_extent(ds, CUSTOM_REGIONS[region])
                        if 'CMI' not in ds:
                            raise ValueError("no 'CMI' after OPeNDAP normalize")
                        var = ds['CMI']
                        channel_num = int(channel_str)
                        skip = goes_decimate_skip(region)   # ==1 for regional crops
                        if skip > 1 and 'x' in ds.dims and 'y' in ds.dims:
                            ds = ds.isel(x=slice(None, None, skip), y=slice(None, None, skip))
                        plot_data_skip = 1
                        arr = var.metpy.quantify().load()
                        progress(0.55, "Processing & calibrating...")
                        if channel_num <= 6:
                            units_str = "dimensionless"
                            var_name = f"Ch {channel_num} Reflectance"
                        else:
                            units_str = "K"
                            var_name = f"Ch {channel_num} Brightness Temperature"
                        logging.info(f"Using Unidata THREDDS OPeNDAP subset for {region} ({_od_fn}).")
                        _via_opendap = True
                except Exception as e:
                    logging.info(f"OPeNDAP path failed ({e}); falling back to S3.")
                    _via_opendap = False

            # Read the data efficiently based on source
            if _is_abi_rgb:
                # --- Multi-band RGB composite (Day Cloud Phase / NT Micro / Fire /
                # Sandwich / Airmass): one ABI-L2-MCMIP file carries all 16 bands
                # on a common 2 km grid, so the band math needs no regridding.
                _sbox = (_slon, _slat, box_deg) if _goes_raw_floater else None
                ds, arr, _rgb_img, _recipe, _rgb_sat_id, _bird_backup = _fetch_goes_mcmip_rgb(
                    satellite_name, scan_area, region, product_code,
                    frame_offset=frame_offset, storm_box=_sbox, progress=progress)
                if _bird_backup:
                    _bird_tag = f"GOES-{_rgb_sat_id} backup"
                _rgb_caption = _recipe.get('caption')
                _rgb_recipe = _recipe
                var_name = _recipe['label']
                units_str = 'RGB'
                plot_data_skip = 1   # decimated inside the fetch; don't stride again
            elif _via_opendap:
                pass  # arr / ds / var_name already set from the OPeNDAP subset
            elif scan_area in ("FullDisk", "CONUS"):
                # Local-first: if this exact S3 object is already mirrored on
                # disk (by goes_prefetch.py's cron, or by an earlier render),
                # read it straight from disk and skip the per-frame download.
                # Miss -> stream it and mirror it for next time; a
                # missing/partial cache entry simply isn't returned by lookup().
                _fh = _goes_open_local_first(latest_file_url, what="GOES")
                # Closes with the file: after this block the renderer reads
                # `ds` for attributes and index coordinates only (plot_goes's
                # projection, x/y, units; the timestamp below), all in memory.
                with _fh as f, xr.open_dataset(f, engine='h5netcdf') as _raw:
                    ds = _raw
                    
                    # Drop conflicting image center scalars before parsing
                    ds = ds.drop_vars(['x_image', 'y_image'], errors='ignore')
                    
                    ds = ds.metpy.parse_cf()

                    # Storm floater: index-crop the full disk to the storm box now,
                    # so only that neighbourhood is read/rendered at full detail.
                    if _goes_raw_floater:
                        ds = _crop_goes_to_box(ds, _slon, _slat, box_deg)

                    progress(0.30, f"Downloading {scan_area} data...")   # ← put this just before `with fs.open(...)`

                    # US regional crops: slice the native CMIPC grid down to the
                    # sector box in geostationary space FIRST, so only that box is
                    # read/decoded. With goes_decimate_skip()==1 for these regions
                    # (skip stays 1 below, no isel), the sector renders at full
                    # native resolution (2 km IR/WV, 0.5-1 km VIS) instead of a
                    # decimated whole-CONUS grid -- and uses LESS memory, not more.
                    if (region in US_REGIONAL_CROPS or region in WEST_HEMI_REGIONS
                            or region in EAST_HEMI_REGIONS):
                        ds = _crop_goes_to_extent(ds, CUSTOM_REGIONS[region])

                    if 'CMI' in ds:
                        var = ds['CMI']
                    else:
                        raise ValueError(f"Could not find 'CMI' data variable in {scan_area} dataset.")

                    channel_num = int(channel_str)

                    # Decimate every var BEFORE materializing -> h5py reads only
                    # the strided hyperslab; full-res CMI never crosses the wire.
                    # (Regional crops return skip=1 here -> already cropped, full res.)
                    skip = goes_decimate_skip(region)
                    if skip > 1 and 'x' in ds.dims and 'y' in ds.dims:
                        ds = ds.isel(x=slice(None, None, skip), y=slice(None, None, skip))
                    plot_data_skip = 1  # already decimated; don't stride again

                    arr = var.metpy.quantify().load() 
                    progress(0.55, "Processing & calibrating...")

                    if channel_num <= 6:
                        units_str = "dimensionless"
                        var_name = f"Ch {channel_num} Reflectance"
                    else:
                        units_str = "K"
                        var_name = f"Ch {channel_num} Brightness Temperature"
            else:
                logging.info(f"Opening GOES OPeNDAP: {latest_file_url}")
                ds = xr.open_dataset(latest_file_url)
                
                # Drop conflicting image center scalars before parsing
                ds = ds.drop_vars(['x_image', 'y_image'], errors='ignore')
                
                progress(0.30, "Downloading sector data...")   # ← before xr.open_dataset(...)
                ds = ds.metpy.parse_cf()

                # Strided OPeNDAP request -> server sends only 1/skip**2 of the grid.
                skip = goes_decimate_skip(region)
                if skip > 1 and 'x' in ds.dims and 'y' in ds.dims:
                    ds = ds.isel(x=slice(None, None, skip), y=slice(None, None, skip))
                plot_data_skip = 1

                if 'Sectorized_CMI' in ds:
                    var = ds['Sectorized_CMI']
                elif 'CMI' in ds:
                    var = ds['CMI']
                else:
                    raise ValueError(f"Could not find data variable in {scan_area} dataset.")
                
                channel_num = int(product_info['channel'])

                progress(0.55, "Processing & calibrating...")
                arr = var.metpy.quantify().load()
                
                if channel_num <= 6:
                    units_str = "dimensionless"
                    var_name = f"Ch {channel_num} Reflectance"
                else:
                    units_str = "K"
                    var_name = f"Ch {channel_num} Brightness Temperature"

        timestamp_str = "Unknown Time"
        if 'time_coverage_start' in ds.attrs:
            ts_str_raw = ds.attrs['time_coverage_start']
            timestamp_str = ts_str_raw.replace("T", " ").split('.')[0] + " UTC"
        elif 'time' in ds:
            try:
                time_val = ds.time.values[0] if ds.time.ndim > 0 else ds.time.values
                dt_obj = (time_val - np.datetime64('1970-01-01T00:00:00')) / np.timedelta64(1, 's')
                dt_obj = dt.fromtimestamp(dt_obj, timezone.utc)
                timestamp_str = dt_obj.strftime("%Y-%m-%d %H:%M UTC")
            except Exception as e:
                logging.warning(f"Could not parse time from 'time' coordinate: {e}")

        # --- Time-windowed GLM overlay (works per-frame for animations) ------
        if overlay_glm and glm_region is not None:
            scan_dt = None
            try:
                if 'time_coverage_start' in ds.attrs:
                    scan_dt = dt.strptime(str(ds.attrs['time_coverage_start'])[:19],
                                          "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                elif 'time' in ds:
                    tv = ds.time.values[0] if ds.time.ndim > 0 else ds.time.values
                    secs = (tv - np.datetime64('1970-01-01T00:00:00')) / np.timedelta64(1, 's')
                    scan_dt = dt.fromtimestamp(float(secs), timezone.utc)
            except Exception as e:
                logging.warning(f"Could not derive scan time for GLM window: {e}")
            if scan_dt is None:
                scan_dt = dt.now(timezone.utc)
                logging.warning("GLM window falling back to wall-clock 'now'.")
            try:
                glm_urls = get_glm_files_window(satellite_name, scan_dt, GLM_WINDOW_SEC)
                ds_glm = load_glm_flashes(glm_urls, scan_dt, GLM_WINDOW_SEC)
            except Exception as e:
                logging.warning(f"Time-windowed GLM fetch failed: {e}")
                ds_glm = None

        # Product 114 = Dvorak BD-enhanced IR: same Ch14 data, but tag var_name so
        # plot_goes applies the stepped-grayscale BD curve instead of the color IR.
        if product_code == 114:
            var_name = f"{var_name} (Dvorak BD)"

        # Name the new single bands in the title (and key plot_goes' cirrus/ozone
        # enhancements, which match on these words).
        _BAND_TAGS = {4: "Cirrus (1.37µm)", 5: "Snow/Ice (1.61µm)",
                      6: "Cloud Particle Size (2.24µm)", 12: "Ozone (9.6µm)",
                      **_WV_BAND_TAGS}
        if product_code in _BAND_TAGS:
            var_name = var_name.replace(f"Ch {int(product_code)} ",
                                        f"Ch {int(product_code)} {_BAND_TAGS[product_code]} ")

        # A standby bird served this frame -> say so in the title, loudly. Silent
        # wrong-satellite imagery is how outages hide (see the 2026-07-15 GeoColor
        # incident); the tag makes the swap self-documenting on every render.
        if _bird_tag:
            var_name = f"{var_name} [{_bird_tag}]"

        # Storm floater: lead the title with the storm name (keeps the 'ch 14'/'ch 9'
        # substring plot_goes keys the colorbar on).
        if _goes_raw_floater and _raw_floater_storm is not None:
            var_name = f"{_raw_floater_storm.get('name', 'Storm')} — {var_name}"

        plot_goes(ds, arr, var_name, units_str, region, output_path_preview,
                  ds_glm=ds_glm, output_path_archive=output_path_archive,
                  timestamp_str=timestamp_str, data_skip=plot_data_skip,
                  radar_overlay=radar_overlay,
                  rgb=_rgb_img, rgb_caption=_rgb_caption, rgb_recipe=_rgb_recipe)

        logging.info("=== SAT.PY END ===")
        
        pc_dict = product_codes.get(region, {})
        product_desc = pc_dict.get(product_code) or _WV_BAND_TAGS.get(
            product_code, f"Product {product_code}")
        progress(1.0, "Done")
        if announce:
            print(f"Success: {product_desc} for {region.upper()} saved to {output_path_preview}{_arch_note} (GLM: {'On' if ds_glm else 'Off'})")
        return
        
    logging.info("=== SAT.PY END ===")
    print(f"Logic branch missed for {region} (output: {output_path_preview})")
    return

def _find_ffmpeg():
    """Locate an ffmpeg executable without assuming it's on PATH.
    Order: system PATH -> pip 'imageio-ffmpeg' bundled binary -> common install dirs.
    Returns a path string or None."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    candidates = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        os.path.expanduser(r"~\ffmpeg\bin\ffmpeg.exe"),
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


# Animation regions whose frames are index-cropped small boxes (storm floaters,
# meso sectors, sub-CONUS regional crops) rather than full CONUS/FD grids. Two
# things follow: their per-frame footprint is a fraction of a full-sector
# render, and their wall time is dominated by the per-frame network fetch
# (S3 ranged reads / RAMMB / SLIDER tiles / NRL) rather than CPU -- measured on
# a 12-frame WV floater loop, 10 in-flight frames held the box at ~20% CPU.
_SMALL_ANIM_REGIONS = frozenset((
    'goes_east_floater', 'goes_west_floater', 'himawari_floater',
    'himawari_raw_floater', 'meteosat_0_floater', 'meteosat_iodc_floater',
    'tcweb_floater', 'fbmw_floater',
    'east_meso1', 'east_meso2', 'west_meso1', 'west_meso2',
    *US_REGIONAL_CROPS,
))


def _anim_worker_count(n_frames, product_code=None, region=None):
    """How many frames to render at once.

    Priority: FROSTBYTE_ANIM_WORKERS env override -> RAM-aware auto-scale ->
    fixed fallback. Each in-flight frame is a separate spawn process, so its
    PEAK footprint = a fresh interpreter with matplotlib/cartopy/xarray loaded
    (~0.6 GB before any data) PLUS the frame data: IR/WV singles are the light
    case; the 0.64um visible and the RGBs (201-207) hold ~16x the pixels / 3-4
    channel grids; composite regions stitch a second bird's scan and a full
    float32 RGBA canvas on top of whatever band they carry. _SMALL_ANIM_REGIONS
    frames carry only an index-cropped storm-box slice of any of that.

    CPU: target ~75% of the box. Full-sector frames are CPU-bound, so their
    cap IS that budget -- workers past it would just queue against the
    fb_limits CPUQuota (same 75%) while burning RAM. Small-region frames
    mostly WAIT (network), so they fan one-per-core to overlap fetches; their
    render bursts still aggregate under the cgroup quota, and each worker is
    BLAS-pinned to 1 thread either way.

    If psutil is missing, fall back to a fixed cap (6 small / 2 visible / 4
    otherwise). Override everything with FROSTBYTE_ANIM_WORKERS (1 = sequential)."""
    n_frames = max(1, int(n_frames))
    env = os.environ.get("FROSTBYTE_ANIM_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_frames))
        except ValueError:
            pass

    cores = os.cpu_count() or 2
    small = str(region or "") in _SMALL_ANIM_REGIONS
    core_cap = cores if small else max(1, round(cores * 0.75))
    # Heavy classes: the 0.64um visible (product 2) and the multi-band RGB
    # composites (201-207), which hold 3-4 channel grids per frame.
    is_visible = int(product_code or 0) in (2, 201, 202, 203, 204, 205, 206, 207)
    is_composite = (str(region or "").startswith("composite")
                    or region == 'goes_composite')
    fixed_cap = 6 if small else (2 if is_visible else 4)   # used only if no psutil

    try:
        import psutil
        # Use currently-available RAM (not total) so we don't fight other apps.
        # 20% headroom (was 30%): the fb_limits cgroup MemoryMax, the workers'
        # oom_score_adj=500, and the sequential fallback now catch an overshoot
        # before it can reach the desktop, so the estimate can run tighter.
        usable_gb = (psutil.virtual_memory().available / (1024 ** 3)) * 0.80
        if small:
            per_worker_gb = 0.6 + (0.6 if is_visible else 0.3)
        else:
            per_worker_gb = 0.6 + (2.5 if is_visible else 1.2) \
                + (1.5 if is_composite else 0.0)
        ram_cap = int(usable_gb // per_worker_gb)
        return max(1, min(ram_cap, core_cap, n_frames))
    except Exception:
        # psutil absent or unreadable -> preserve the original conservative cap.
        return max(1, min(fixed_cap, core_cap, n_frames))


def _anim_pool_init():
    """Runs in each spawn worker before any frame work. Marks the worker as
    the kernel's preferred OOM victim (a dead worker just drops the run to the
    sequential fallback; a dead GUI/desktop app does not recover) and sheds a
    little scheduling priority so foreground apps stay responsive even when
    the pool is launched from a plain terminal instead of the GUI."""
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("500")
    except OSError:
        pass
    try:
        os.nice(5)
    except (AttributeError, OSError):
        pass
    # Die with the driver. A worker blocked in an S3 read never notices the parent
    # is gone -- it finishes its ~176 tiles, keeps its ~10 sockets, and starves the
    # NEXT run of bandwidth. Orphans used to pile up for a whole session and only
    # cleared on reboot. PR_SET_PDEATHSIG (1) is delivered when the thread that
    # spawned us exits, which for a ProcessPoolExecutor submit is the driver's own
    # thread -- so it covers SIGKILL too, which no atexit/finally can.
    try:
        if os.getppid() == 1:               # parent died before we got here
            os._exit(0)
        import ctypes
        import signal as _signal
        ctypes.CDLL("libc.so.6").prctl(1, _signal.SIGTERM)
    except Exception:
        pass


_WORKER_THREAD_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                      "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")


def _pin_worker_blas_threads(n=1):
    """Cap each spawn worker's BLAS/OpenMP pool to `n` threads.

    A spawn worker re-imports this module and loads a FRESH OpenBLAS, which by
    default starts one thread per core (12 on this box) no matter how few frame
    workers we run -- so N workers oversubscribe the CPU ~N*12-fold and quietly
    defeat the 'leave 2 cores free' budget in _anim_worker_count. Workers
    inherit the parent env at spawn, so setting these BEFORE the pool is built
    makes every worker single-threaded for BLAS. The frame render is
    qhull/cartopy/I-O bound, not BLAS bound, so per-frame speed is unchanged;
    what changes is that `workers` processes now really use ~`workers` cores.

    Returns the prior values for _restore_worker_thread_env. An explicit user
    override is respected -- only vars that aren't already set are touched."""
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


def _render_frame_task(payload):
    """Worker entry point: render ONE animation frame in a separate process.
    Launched via a 'spawn' pool, so each worker is a fresh interpreter with its
    own s3fs client and matplotlib Agg state -- no shared globals, no forked
    async loops. Returns (offset, path_or_None, error_or_None)."""
    global _PROGRESS_ENABLED, _BARE_IMAGE_ENABLED
    _PROGRESS_ENABLED = False          # silence the inner per-frame PROGRESS chatter
    # A frame is not a print-out, and the plain PNGs would land in the run
    # directory the encoder globs (see _BARE_IMAGE_ENABLED).
    _BARE_IMAGE_ENABLED = False
    k = payload["k"]
    try:
        sat(payload["region"], payload["product_code"], payload["tmp_path"],
            overlay_glm=payload["overlay_glm"], frame_offset=k, archive=False,
            announce=False,
            storm_id=payload["storm_id"], storm_lat=payload["storm_lat"],
            storm_lon=payload["storm_lon"], geo_zoom=payload["geo_zoom"],
            box_deg=payload["box_deg"], basin=payload["basin"],
            sat_override=payload["sat_override"], storm_obj=payload["storm_obj"],
            source=payload["source"], rt_product=payload["rt_product"],
            slider_product=payload.get("slider_product"),
            mw_product=payload.get("mw_product"), mw_platform=payload.get("mw_platform"),
            radar_overlay=payload.get("radar_overlay", False),
            anchor_time=payload.get("anchor_time"),
            style=payload.get("style", "tv"))
        ok = os.path.exists(payload["tmp_path"])
        return (k, payload["tmp_path"] if ok else None, None if ok else "no output file")
    except Exception as e:
        return (k, None, str(e))


def _seviri_prefetch_concurrency():
    """How many SEVIRI slots to convert at once during the animation pre-fetch.
    EUMETSAT Data Tailor caps the account at 3 queued+running customisations, so
    we default to 3 and hard-cap there. FROSTBYTE_SEVIRI_PREFETCH overrides
    (set 1 for bulletproof-serial if EUMETSAT is throttling you)."""
    env = os.environ.get("FROSTBYTE_SEVIRI_PREFETCH")
    if env:
        try:
            return max(1, min(3, int(env)))
        except ValueError:
            pass
    return 3


def _sector_uses_seviri(sector):
    """True if a composite sector pulls a Meteosat/SEVIRI bird (EUMETSAT Data
    Tailor) and therefore needs the pre-fetch. Driven off the bird registry so
    any new cross-agency sector is covered automatically."""
    cfg = COMPOSITE_SECTORS.get(sector)
    if not cfg:
        return False
    birds = cfg.get('birds', ('goes_west', 'goes_east'))
    return any(COMPOSITE_BIRDS.get(b, {}).get('kind') == 'seviri' for b in birds)


def _seviri_prefetch_plan(region, product_code, n_frames, anchor=None):
    """(date, channel, is_iodc) for every SEVIRI slot this animation's frames will
    request, so sat_animate can warm the /tmp slot cache BEFORE fanning out.

    Both live fetch paths -- _composite_fetch_seviri (Meteosat-0 composite pane)
    and sat()'s single EUMETSAT map (IODC where applicable) -- now resolve their
    slot through _seviri_slot_time, so this plan is built from the same helper
    with the same `anchor`. That shared origin is what makes the plan match what
    the frames later ask for: build it from a bare dt.now() and a render long
    enough to cross a repeat cycle leaves the workers requesting slots nobody
    warmed. Returns [] when the region has no SEVIRI dependency (pure GOES /
    Himawari), which makes the pre-fetch a no-op for those animations."""
    channel = {2: 'VIS006', 9: 'WV_062', 10: 'WV_073', 14: 'IR_108', 114: 'IR_108',
               5: 'IR_016', 12: 'IR_097'}.get(int(product_code))
    # RGB composites (201-205) pre-warm EVERY recipe channel per slot.
    chans = list(SEVIRI_RGB_RECIPES[int(product_code)]['channels']) \
        if int(product_code) in SEVIRI_RGB_RECIPES else ([channel] if channel else [])
    if not chans:
        return []
    if region in COMPOSITE_SECTORS and _sector_uses_seviri(region):
        # (composite sectors only ever request 2/9/14 -> one channel here)
        is_iodc = False
    elif region in EUMETSAT_REGIONS:
        is_iodc = region in IODC_REGIONS
    else:
        return []
    return [{'date': _seviri_slot_time(k, anchor), 'channel': ch, 'is_iodc': is_iodc}
            for k in range(n_frames) for ch in chans]


def _prefetch_seviri_slots(plan):
    """Warm the /tmp SEVIRI slot cache for every frame BEFORE the parallel render
    pool starts, so the render workers never contend on EUMETSAT Data Tailor.

    Why this exists: Data Tailor caps the account at 3 queued+running
    customisations. The animation fans frames across up to a dozen worker
    processes, and each frame's SEVIRI fetch tried to spin up its OWN
    customisation -- so 9+ instantly 500'd ("exceeding your maximum number 3"),
    workers deleted each other's in-flight jobs ("invalid parameter" /
    "impossible to delete"), and download 403s piled on top (the NRT license
    gate; see fetch_seviri -- misdiagnosed as a fair-use throttle at the time).
    Most frames produced no image. Converting each distinct 15-min slot once, up
    front and rate-limited to the 3-job ceiling, sidesteps all of it; the render
    workers then hit fetch_seviri's local slot cache and keep full GOES-speed
    parallelism.

    Non-fatal by design: a slot that won't convert (e.g. a genuine 403 throttle)
    is logged and left to that frame's own live fetch, which may retry or simply
    drop the one frame -- never the whole loop."""
    total = len(plan)
    if not total:
        return
    conc = _seviri_prefetch_concurrency()
    _emit_progress(0.02, f"Pre-fetching {total} Meteosat/SEVIRI slot(s) via "
                         f"EUMETSAT Data Tailor ({conc} at a time)...")

    def _one(p, manage):
        try:
            # parse=False: warming the cache means getting the netCDF onto disk,
            # nothing more. These calls run on threads, and netCDF4's HDF5 is not
            # thread-safe -- parsing here used to hand it 3 concurrent threads and
            # corrupt its free lists (see _NETCDF_OPEN_LOCK), which is what aborted
            # the 2026-08-11 Atlantic loop at exit with every frame already on disk.
            fetch_seviri(p['date'], p['channel'],
                         is_iodc=p['is_iodc'], manage_workspace=manage, parse=False)
            return True
        except Exception as e:
            logging.warning(f"SEVIRI pre-fetch slot {p['date']:%Y-%m-%d %H:%M} "
                            f"failed ({e}).")
            return False

    done = 0
    errors = 0
    # Prime slot 0 ALONE with the workspace sweep enabled, so leftovers from a
    # crashed/killed prior run clear while nothing else is in flight. The
    # concurrent slots below then run with manage_workspace=False and never race
    # to delete a sibling's DONE job.
    done += 1
    if not _one(plan[0], True):
        errors += 1
    _emit_progress(0.02 + 0.10 * (done / total),
                   f"Pre-fetched {done}/{total} SEVIRI slots...")

    rest = plan[1:]
    if rest:
        with ThreadPoolExecutor(max_workers=max(1, min(conc, len(rest)))) as tx:
            futs = [tx.submit(_one, p, False) for p in rest]
            for fut in as_completed(futs):
                done += 1
                if not fut.result():
                    errors += 1
                _emit_progress(0.02 + 0.10 * (done / total),
                               f"Pre-fetched {done}/{total} SEVIRI slots...")

    if errors:
        logging.warning(f"SEVIRI pre-fetch: {errors}/{total} slot(s) did not convert "
                        "(EUMETSAT refusal or Data Tailor failure -- see the NRT "
                        "license-gate note in fetch_seviri); those frames will try "
                        "a live fetch and may fail individually.")
    else:
        logging.info(f"SEVIRI pre-fetch complete: {total} slot(s) cached locally.")


def sat_animate(region, product_code, out_dir, n_frames=12, fps=10, make_mp4=True, overlay_glm=False,
                storm_id=None, storm_lat=None, storm_lon=None, geo_zoom=None, box_deg=FLOATER_HALF_DEG,
                basin='wpac', sat_override=None,
                source='auto', rt_product=TC_RT_PRODUCT, slider_product=None,
                mw_product=None, mw_platform=None, radar_overlay=False,
                style="tv"):
    """
    Render an N-frame loop for a region/product and (optionally) encode an MP4.

    Strategy: reuse the proven single-frame sat() once per time-offset. offset=0 is
    the newest scan, offset=N-1 the oldest. Frames are renamed chronologically
    (frame_000 = oldest) so both the GUI flip-player and ffmpeg read them in order.

    GLM in animations is TIME-WINDOWED: each frame pulls only the LCFA granules
    from the GLM_WINDOW_SEC window ending at that frame's ABI scan time, so the
    lightning moves with the loop instead of freezing. Flashes are age-binned
    (GLM_AGE_BIN_SEC) purple (earliest) -> red (mid) -> yellow (latest), with a
    matching 3-row timestamp column in the map's bottom-left corner.
    GOES regions only; Himawari/EUMETSAT regions silently skip GLM.

    Emits PROGRESS lines for the GUI and prints a machine-readable manifest:
        ANIM_FRAMES_DIR <abs dir>
        ANIM_FRAME_COUNT <int>
        ANIM_FPS <int>
        ANIM_MP4 <abs path | NONE>
    """
    global _PROGRESS_ENABLED, _BARE_IMAGE_ENABLED
    region = region.lower()
    orig_region = region
    region, sat_override = _remap_forced_floater(region, sat_override, product_code)
    product_code = int(product_code)
    n_frames = max(2, int(n_frames))
    fps = max(1, int(fps))

    # Each run gets its own date/time-stamped folder so nothing overwrites prior
    # runs. The GUI is handed this folder via the manifest, so it still finds the
    # frames. e.g. output/sat/<YYYYMMDD>/anim_conus_14_20260627_065000/
    run_stamp = dt.now().strftime("%Y%m%d_%H%M%S")
    base_tag = f"{orig_region}_{product_code}_{run_stamp}"
    run_dir = f"{out_dir.rstrip('/').rstrip(os.sep)}_{run_stamp}"
    os.makedirs(run_dir, exist_ok=True)

    _emit_progress(0.01, f"Animation: collecting {n_frames} frames for {region.upper()}...")

    # Resolve the floater storm ONCE for the whole run. Tropycal's realtime read
    # takes ~30 s, and the storm's fix is identical across the frames of a single
    # loop, so resolving per-frame just multiplied that cost by n_frames. We hand
    # the resolved fix to every frame via sat(..., storm_obj=...).
    storm_obj = None
    # (region is already _remap_forced_floater'd: a code-2 Meteosat floater is now
    # 'himawari_floater'; the raw IR/WV/Dvorak/RGB Meteosat floaters keep their own
    # region and resolve the same one-time fix for the SEVIRI branch.)
    if region in ("himawari_floater", "himawari_raw_floater",
                  "goes_east_floater", "goes_west_floater",
                  "meteosat_0_floater", "meteosat_iodc_floater"):
        _emit_progress(0.01, "Resolving storm (one-time)...")
        storm_obj = _resolve_floater_storm(storm_id, storm_lat, storm_lon, basin)
        # Fail fast if the storm is off the forced bird's disk, before fanning out
        # 48 renders that would each die at set_extent with a NaN-extent error.
        _assert_floater_on_disk(region, sat_override, storm_obj)
        _emit_progress(0.02, f"Locked on {storm_obj.get('name', 'storm')}; rendering {n_frames} frames...")

    rendered = []  # (offset, temp_path)

    # ONE time origin for the whole loop, resolved here and handed to every frame
    # (same pattern as storm_obj above). Frames used to each call dt.now() when
    # they computed their own SEVIRI slot, so a render that outlasted a 15-min
    # repeat cycle -- routine at 48 frames -- walked the slots forward mid-flight:
    # neighbouring frames collided on one slot or skipped one, and they drifted
    # off the slots the pre-fetch had just warmed.
    anchor_time = dt.now(timezone.utc)

    # Every frame is an independent render, so fan them out across CPU cores.
    # Each payload is a fully self-contained job for a worker process.
    payloads = [dict(k=k, tmp_path=os.path.join(run_dir, f"_off_{k:03d}.png"),
                     anchor_time=anchor_time,
                     region=region, product_code=product_code, overlay_glm=overlay_glm,
                     storm_id=storm_id, storm_lat=storm_lat, storm_lon=storm_lon,
                     geo_zoom=geo_zoom, box_deg=box_deg, basin=basin,
                     sat_override=sat_override, storm_obj=storm_obj,
                     source=source, rt_product=rt_product, slider_product=slider_product,
                     mw_product=mw_product, mw_platform=mw_platform,
                     radar_overlay=radar_overlay, style=style)
                for k in range(n_frames)]

    # Pre-warm the EUMETSAT SEVIRI slot cache before fanning out the render pool.
    # Data Tailor caps the account at 3 concurrent customisations, so letting the
    # worker processes each fire their own SEVIRI job blew past the limit and most
    # frames failed (see _prefetch_seviri_slots). Convert each distinct 15-min slot
    # once, up front and rate-limited; the workers below then hit the local cache
    # and keep full GOES-speed parallelism. No-op for pure GOES/Himawari regions,
    # and wrapped so a pre-fetch hiccup can never sink the whole animation.
    try:
        seviri_plan = _seviri_prefetch_plan(region, product_code, n_frames,
                                            anchor=anchor_time)
        if seviri_plan:
            _prefetch_seviri_slots(seviri_plan)
    except Exception as e:
        logging.warning(f"SEVIRI pre-fetch skipped ({e}); frames will fetch live.")

    workers = _anim_worker_count(n_frames, product_code, region)
    used_parallel = False
    if workers > 1:
        # 'spawn' (not fork) so each worker gets a clean s3fs/async state -- forking
        # a process that already holds an fsspec event loop can deadlock. A generous
        # overall timeout + non-blocking shutdown guarantee we can always drop back
        # to the sequential path instead of freezing if a worker wedges on I/O.
        ctx = multiprocessing.get_context("spawn")
        total_timeout = max(600, 75 * n_frames)   # ceiling for the whole batch
        # Pin each worker's OpenBLAS to 1 thread BEFORE the pool spawns (workers
        # inherit this env), so `workers` processes use ~`workers` cores instead
        # of workers*12 -- makes the cores-2 budget above actually hold and keeps
        # the desktop responsive. Restored in `finally` so the parent env is left
        # exactly as we found it.
        _blas_prior = _pin_worker_blas_threads(1)
        ex = ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                                 initializer=_anim_pool_init)
        try:
            done = 0
            _emit_progress(0.02, f"Rendering {n_frames} frames on {workers} workers...")
            futures = [ex.submit(_render_frame_task, p) for p in payloads]
            for fut in as_completed(futures, timeout=total_timeout):
                k, path, err = fut.result()
                done += 1
                _emit_progress(0.02 + 0.88 * (done / n_frames),
                               f"Rendered {done}/{n_frames} frames...")
                if path:
                    rendered.append((k, path))
                else:
                    logging.warning(f"Frame offset {k} failed ({err}).")
            used_parallel = True
        except Exception as e:
            # Any pool-level failure (pickling, spawn, OOM, timeout) -> sequential.
            logging.warning(f"Parallel render unavailable ({e}); using sequential.")
            rendered = []
            used_parallel = False
        finally:
            # wait only if we finished cleanly; otherwise cancel + don't block.
            ex.shutdown(wait=used_parallel, cancel_futures=not used_parallel)
            _restore_worker_thread_env(_blas_prior)

    if not used_parallel:
        # ---- Original sequential path (unchanged), used when workers==1 or as
        #      a fallback if the parallel pool couldn't start. ----
        for k in range(n_frames):
            tmp_path = os.path.join(run_dir, f"_off_{k:03d}.png")
            # Per-frame bar: spread frames across 0.02..0.90 of the run.
            _emit_progress(0.02 + 0.88 * (k / n_frames), f"Rendering frame {k+1}/{n_frames}...")
            _PROGRESS_ENABLED = False
            _BARE_IMAGE_ENABLED = False
            try:
                sat(region, product_code, tmp_path, overlay_glm=overlay_glm,
                    frame_offset=k, archive=False, announce=False,
                    storm_id=storm_id, storm_lat=storm_lat, storm_lon=storm_lon,
                    geo_zoom=geo_zoom, box_deg=box_deg,
                    basin=basin, sat_override=sat_override, storm_obj=storm_obj,
                    source=source, rt_product=rt_product, slider_product=slider_product,
                    mw_product=mw_product, mw_platform=mw_platform,
                    radar_overlay=radar_overlay, anchor_time=anchor_time,
                    style=style)
                if os.path.exists(tmp_path):
                    rendered.append((k, tmp_path))
                else:
                    logging.warning(f"Frame offset {k} produced no file; stopping early.")
                    break
            except Exception as e:
                logging.warning(f"Frame offset {k} failed ({e}); stopping at {len(rendered)} frames.")
                _PROGRESS_ENABLED = True
                break
            finally:
                _PROGRESS_ENABLED = True
                _BARE_IMAGE_ENABLED = True

    if len(rendered) < 2:
        raise RuntimeError(f"Animation needs at least 2 frames; only rendered {len(rendered)}.")

    # Chronological order = oldest first = highest offset first.
    rendered.sort(key=lambda t: -t[0])
    frames = []
    for i, (k, tmp_path) in enumerate(rendered):
        # Date/time-stamped, zero-padded so lexical sort == chronological order.
        final_path = os.path.join(run_dir, f"{base_tag}_{i:03d}.png")
        try:
            os.replace(tmp_path, final_path)
        except OSError:
            shutil.copyfile(tmp_path, final_path)
        frames.append(final_path)
    count = len(frames)

    mp4_path = ""
    mp4_note = ""
    if make_mp4:
        ffmpeg_exe = _find_ffmpeg()
        if not ffmpeg_exe:
            mp4_note = "ffmpeg not found. Install ffmpeg, or: pip install imageio-ffmpeg"
            logging.warning(mp4_note)
            print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
        else:
            mp4_path = os.path.join(run_dir, f"anim_{base_tag}.mp4")
            _emit_progress(0.95, "Encoding MP4 (ffmpeg, crf 18)...")
            # Lock every frame onto the first frame's (even) canvas. This guards
            # against both odd dimensions and any 1px size drift between frames,
            # either of which makes the image2 demuxer abort.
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
            cmd = [
                ffmpeg_exe, "-y", "-framerate", str(fps),
                "-i", os.path.join(run_dir, f"{base_tag}_%03d.png"),
                "-vf", vf,
                "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
                mp4_path,
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True, text=True)
                logging.info(f"Encoded MP4 via {ffmpeg_exe}: {mp4_path}")
            except subprocess.CalledProcessError as e:
                mp4_note = f"ffmpeg failed: {((e.stderr or '').strip()[-300:]) or 'unknown error'}"
                logging.warning(mp4_note)
                print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
                mp4_path = ""
            except Exception as e:
                mp4_note = f"ffmpeg error: {e}"
                logging.warning(mp4_note)
                print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
                mp4_path = ""

    _emit_progress(1.0, "Done")
    print(f"ANIM_FRAMES_DIR {os.path.abspath(run_dir)}")
    print(f"ANIM_FRAME_COUNT {count}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {os.path.abspath(mp4_path) if mp4_path else 'NONE'}")
    print(f"Success: animation with {count} frames for {region.upper()} -> {run_dir}"
          + (f" (MP4: {mp4_path})" if mp4_path else f" (MP4: none - {mp4_note})"))
    return


if __name__ == "__main__":
    import sys
    import argparse

    parser = argparse.ArgumentParser(
        description="FrostByte Satellite Plotter (GOES + EUMETSAT SEVIRI + Himawari GeoColor)")
    parser.add_argument("region", nargs="?", help="region (e.g. conus, himawari, himawari_floater)")
    parser.add_argument("product_code", nargs="?", type=int,
                        help="channel/product code (ignored for GeoColor). Singles: 2 vis, 9 WV, "
                             "14 IR, 114 Dvorak BD, 4 cirrus (GOES only), 5 snow/ice, "
                             "6 particle size (GOES/Himawari), 12 ozone. RGB composites: "
                             "201 day cloud phase, 202 nighttime microphysics, 203 fire/natural "
                             "color, 204 vis+IR sandwich, 205 airmass, 206 dust (SAL, day+night), "
                             "207 day convection")
    parser.add_argument("output", nargs="?", help="output image file (single frame) OR output directory (animation)")
    parser.add_argument("glm", nargs="?", default="false",
                        help="'true' to overlay GLM (GOES regions; time-windowed per frame in animations)")
    parser.add_argument("--frames", type=int, default=0, help="render an N-frame animation instead of one image")
    parser.add_argument("--fps", type=int, default=10, help="animation playback / MP4 frame rate")
    parser.add_argument("--no-mp4", action="store_true", help="skip MP4 encoding (frames only)")
    parser.add_argument("--style", choices=PRODUCT_STYLES, default="tv",
                        help="tv (default): the broadcast plate -- banner over "
                             "the map, scale under it -- with the plain picture "
                             "saved beside it as <name>_plain. simple: the plain "
                             "picture IS the product (imagery, graticule, slim "
                             "scale, data bar along the foot) and no plate is "
                             "written; an animation encodes a plain loop.")
    parser.add_argument("--radar", action="store_true",
                        help="blend NOAA MRMS base reflectivity over US GOES regions "
                             "(conus, meso sectors, and the regional crops: southeast, "
                             "florida, texas, ...); time-matched per frame in animations")
    # --- GeoColor floater options (any basin) ---
    parser.add_argument("--list-storms", action="store_true",
                        help="print active invests/cyclones for --basin (for the GUI picker) and exit")
    parser.add_argument("--storm", default=None,
                        help="storm id/name/designation for himawari_floater (e.g. 09W, 96W, 05L, 01E, WP092026)")
    parser.add_argument("--basin", default="wpac",
                        help="basin for --storm/--list-storms: wpac, atlantic, epac, "
                             "cpac (Central Pacific / CPHC, 140W-180), nio, shem, all")
    parser.add_argument("--sat", default=None,
                        help="force a GeoColor satellite (goes-19, goes-18, himawari, "
                             "meteosat-0deg, meteosat-9); default auto-picks from the storm's "
                             "longitude across the full globe")
    parser.add_argument("--lat", type=float, default=None, help="floater center latitude (overrides --storm)")
    parser.add_argument("--lon", type=float, default=None, help="floater center longitude (0-360 or -180..180)")
    parser.add_argument("--zoom", type=int, default=None, help="GeoColor tile zoom (2=disk, 3=floater, 4=sharp)")
    parser.add_argument("--box", type=float, default=FLOATER_HALF_DEG, help="floater half-width in degrees")
    parser.add_argument("--source", choices=["auto", "rt", "slider"], default="auto",
                        help="floater imagery source: rt=RAMMB TC Real-Time storm-centered, "
                             "slider=SLIDER GeoColor full-disk crop, auto=RAMMB then SLIDER (default)")
    parser.add_argument("--rt-product", default=TC_RT_PRODUCT,
                        help="RAMMB TC Real-Time product id (e.g. 4kmirimg, geocolorimg)")
    parser.add_argument("--slider-product", default=None,
                        help="CIRA SLIDER product for hs_* geographic sectors: "
                             "geocolor, band_13 (IR), band_08/band_09/band_10 (WV upper/mid/lower)")
    # --- NRL tcweb passive-microwave (region 'tcweb_floater') ---
    parser.add_argument("--mw-product", default=None,
                        help="NRL tcweb product for region tcweb_floater "
                             "(e.g. color89, 89pct, 37V, color37, 183-1H, windspeed)")
    parser.add_argument("--mw-platform", default=None,
                        help="pin the tcweb product to a platform (e.g. gcom-w1, F17, GPM)")
    parser.add_argument("--overpass", action="store_true",
                        help="print predicted microwave satellite overpasses for --storm and exit")
    parser.add_argument("--overpass-hours", type=int, default=24,
                        help="overpass prediction horizon in hours (default 24)")
    parser.add_argument("--list-products", action="store_true",
                        help="print the NRL tcweb passive-microwave product guide and exit")
    parser.add_argument("--mw-availability", action="store_true",
                        help="print which tcweb products actually exist for --storm "
                             "(machine-readable, drives the GUI's product gating) and exit")
    parser.add_argument("--ledger", action="store_true",
                        help="print the EUMETSAT download ledger (spend gauge) and exit")
    parser.add_argument("--no-archive", action="store_true",
                        help="skip the stamped archive copy in the dated output folder "
                             "(for callers that already write their image there)")

    args = parser.parse_args()

    # --- EUMETSAT spend gauge, then exit. ---
    if args.ledger:
        print(_ledger_gauge_line())
        # Recent activity tail so "what just spent my quota?" is answerable.
        try:
            import json as _json
            with open(LEDGER_PATH) as _lf:
                _tail = [_json.loads(l) for l in _lf.readlines()[-12:]]
            print("Recent events:")
            for r in _tail:
                extra = r.get('channel', '')
                if r.get('bytes'):
                    extra += f" {float(r['bytes'])/1e6:.0f}MB"
                print(f"  {r.get('t','?')}  {r.get('event','?'):14s} {extra}")
        except OSError:
            print("(no ledger file yet -- it appears after the first SEVIRI fetch)")
        sys.exit(0)

    # --- Passive-microwave product guide, then exit. ---
    if args.list_products:
        import sat_tcweb
        print(sat_tcweb.sensor_guide_text())
        sys.exit(0)

    # --- What passive-microwave imagery this storm actually has, then exit. ---
    # A storm only carries the products its overpasses happened to deliver: an
    # ATMS-only system has no 37 GHz, an ASCAT-less one has no windspeed. The GUI
    # runs this to gray out products it can't render for the selected cyclone.
    # machine-readable: MWPROD <product>|<platform>|<sensor>|<count>|<latest>
    # plus MWDESC <product>|<label>|<desc> so the GUI can tooltip each product in
    # plain English without importing sat_tcweb (which forces matplotlib's Agg
    # backend and would fight the GUI's own Qt canvases).
    if args.mw_availability:
        import sat_tcweb
        if not args.storm:
            print("--mw-availability needs --storm (e.g. --mw-availability --storm WP092026)")
            sys.exit(1)
        st = sat_tcweb.resolve_storm(args.storm, basin=args.basin)
        if not st:
            print(f"No active NRL tcweb storm matches '{args.storm}'.")
            sys.exit(1)
        rows = sat_tcweb.available_products(st["id"], skip_frostbyte=True)
        print(f"MWSTORM {st['id']}|{st.get('name', '')}", flush=True)
        for r in rows:
            print(f"MWPROD {r['product']}|{r.get('platform') or ''}|{r.get('sensor') or ''}|"
                  f"{r.get('count') or 0}|{r.get('latest') or ''}", flush=True)
        for prod, meta in sat_tcweb.PRODUCT_CATALOG.items():
            desc = str(meta.get("desc") or "").replace("|", "/").replace("\n", " ")
            print(f"MWDESC {prod}|{meta.get('label') or prod}|{desc}", flush=True)
        print(f"Found {len(rows)} product record(s) for {st['id']}.")
        sys.exit(0)

    # --- Predicted microwave overpasses for a storm, then exit. ---
    if args.overpass:
        import sat_tcweb
        if not args.storm:
            print("--overpass needs --storm (e.g. --overpass --storm WP092026)")
            sys.exit(1)
        st = sat_tcweb.resolve_storm(args.storm, basin=args.basin)
        if not st:
            print(f"No active NRL tcweb storm matches '{args.storm}'.")
            sys.exit(1)
        rows = sat_tcweb.predict_overpasses(st["lat"], st["lon"], horizon_h=args.overpass_hours)
        print(sat_tcweb.format_overpass_table(rows, storm=st, horizon_h=args.overpass_hours))
        sys.exit(0)

    # --- List active systems for the GUI's storm picker, then exit. ---
    if args.list_storms:
        systems = fetch_active_systems(args.basin)
        for s in systems:
            v = "" if s.get('vmax') is None else f"{int(round(s['vmax']))}"
            desig = _jtwc_designation(s['id'])
            # machine-readable: STORM <id>|<name>|<kind>|<lat>|<lon>|<vmax>|<designation>
            # (7th field is new; older GUIs that split on the first 6 still work.)
            print(f"STORM {s['id']}|{s['name']}|{s['kind']}|{s['lat']:.1f}|{s['lon']:.1f}|{v}|{desig}", flush=True)
        print(f"Found {len(systems)} active {args.basin} system(s).")
        sys.exit(0)

    if not (args.region and args.product_code is not None and args.output):
        parser.print_help()
        print(f"\nExample single frame: python sat.py west_fulldisk 14 fd_ir.jpg")
        print(f"Example GeoColor:     python sat.py himawari 2 him.jpg")
        print(f"Example floater:      python sat.py himawari_floater 2 floater.jpg --storm 09W")
        print(f"Atlantic floater:     python sat.py himawari_floater 2 floater.jpg --storm 05L --basin atlantic")
        print(f"IODC IR floater:      python sat.py meteosat_iodc_floater 14 floater.jpg --storm 03S --basin shem")
        print(f"Prime GeoColor:       python sat.py meteosat_0_floater 2 floater.jpg --storm 91L --basin atlantic")
        print(f"List active storms:   python sat.py --list-storms --basin atlantic")
        print(f"Example animation:    python sat.py conus 14 output/sat/anim_conus_14 --frames 12 --fps 10")
        print(f"Supported Custom Regions: {', '.join(CUSTOM_REGIONS.keys())}")
        sys.exit(1)

    region       = args.region
    product_code = args.product_code
    output_path  = args.output
    overlay_glm  = str(args.glm).lower() == 'true'

    try:
        if args.frames and args.frames >= 2:
            sat_animate(region, product_code, output_path,
                        n_frames=args.frames, fps=args.fps,
                        make_mp4=not args.no_mp4, overlay_glm=overlay_glm,
                        storm_id=args.storm, storm_lat=args.lat, storm_lon=args.lon,
                        geo_zoom=args.zoom, box_deg=args.box,
                        basin=args.basin, sat_override=args.sat,
                        source=args.source, rt_product=args.rt_product,
                        slider_product=args.slider_product,
                        mw_product=args.mw_product, mw_platform=args.mw_platform,
                        radar_overlay=args.radar, style=args.style)
        else:
            result = sat(region, product_code, output_path, overlay_glm,
                         archive=not args.no_archive,
                         storm_id=args.storm, storm_lat=args.lat, storm_lon=args.lon,
                         geo_zoom=args.zoom, box_deg=args.box,
                         basin=args.basin, sat_override=args.sat,
                         source=args.source, rt_product=args.rt_product,
                         slider_product=args.slider_product,
                         mw_product=args.mw_product, mw_platform=args.mw_platform,
                         radar_overlay=args.radar, style=args.style)
            if result:
                print(result)
        sys.exit(0)
    except RuntimeError as e:
        if "Failed to fetch SEVIRI data" in str(e):
             logging.critical(f"EUMETSAT SERVER FAILURE: {e}")
             print(f"EUMETSAT SERVER FAILURE: {e}")
             sys.exit(1)
        elif "Failed to find latest file" in str(e):
             logging.critical(f"Couldn't find the latest image on the data "
                              f"server: {e}")
             print(f"Couldn't find the latest image on the data server: {e}")
             sys.exit(1)
        elif "Failed to find any Himawari data" in str(e):
             logging.critical(f"HIMAWARI S3 FAILURE: {e}")
             print(f"HIMAWARI S3 FAILURE: {e}")
             sys.exit(1)
        else:
            logging.critical(f"SCRIPT FAILED: {e}", exc_info=True) 
            print(f"SCRIPT FAILED: {e}")
            sys.exit(1)
    except ImportError as e:
        logging.critical(f"SCRIPT FAILED (Missing Library): {e}", exc_info=True) 
        print(f"SCRIPT FAILED: {e}")
        sys.exit(1)
    except Exception as e:
        logging.critical(f"SCRIPT FAILED: {e}", exc_info=True) 
        print(f"SCRIPT FAILED: {e}")
        sys.exit(1)