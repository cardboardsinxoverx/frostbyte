#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Space Weather (polar aurora forecast)
=================================================
Standalone polar-stereographic renderer for NOAA SWPC space-weather grids,
cloned from ``antarctica_polar.py``'s disc machinery (round axes, projected
-coordinate contouring, glass header/watermark/colorbar). First product:

    aurora    OVATION Prime aurora probability (%), either hemisphere,
              with the night side shaded in twilight bands — aurora is
              only visible from the dark side of the terminator.

Data is NOAA SWPC's public keyless JSON (no cycle resolution, no THREDDS):
the OVATION grid is a single ~90-minute-ahead nowcast on a 1° world grid,
so there is no --fhr loop here; each run renders the latest forecast. The
last good grid is cached under cache/ and reused (with a warning) for up
to 3 h if SWPC is unreachable.

USAGE
-----
    python space_wx.py aurora                        # north disc
    python space_wx.py aurora --hemisphere south
    python space_wx.py aurora --hemisphere both
    python space_wx.py aurora --lon0 20 --latmax 45  # Europe at top
"""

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
# --- end FrostByte paths ---
import sys
import json
import time
import logging
import argparse
from datetime import datetime, timedelta, timezone

import xml.etree.ElementTree as ET

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.path as mpath
import matplotlib.dates as mdates
import matplotlib.patheffects as pe
from matplotlib.patches import FancyBboxPatch
import cartopy.crs as ccrs
from scipy.ndimage import gaussian_filter
from scipy.interpolate import RectBivariateSpline
import requests

import weather_maps as wm
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

OVATION_URL = 'https://services.swpc.noaa.gov/json/ovation_aurora_latest.json'
KP_URL = 'https://services.swpc.noaa.gov/json/planetary_k_index_1m.json'
_UA = {'User-Agent': 'FrostByte weather graphics (usmclane92@gmail.com)'}

# Base for the swx (dashboard) + bands products. All keyless.
S = 'https://services.swpc.noaa.gov'
N0NBH_URL = 'https://www.hamqsl.com/solarxml.php'

# Chart house-style (matches tc_diagnostics / the FrostByte frost theme). Kept
# as module constants only — NOT pushed into rcParams so the aurora product's
# rendering stays byte-for-byte identical.
AXES_BG_COLOR = wm.LAND_COLOR          # '#2B2B2B' — cool dark panel
GRID_COLOR = '#555555'
BYLINE_GRAY = '#9AA0A6'
_PE = wm.TEXT_OUTLINE                   # [Stroke(2.5, black), Normal()]

CACHE_DIR = fb_paths.CACHE_DIR          # cwd is the read-only app dir when installed
OVATION_CACHE = os.path.join(CACHE_DIR, 'ovation_latest.json')
CACHE_MAX_AGE_S = 3 * 3600     # reuse a cached grid at most this long

# Computed, not created: every writer below makes the folder before it saves,
# and a module that is merely imported (a lane, the GUI) must not leave an
# empty <script>/<today>/ in the output tree. See fb_paths.output_dir.
OUTPUT_DIR = fb_paths.output_dir(create=False)

# Equatorward edge of the disc (magnitude, both hemispheres). 40° shows the
# whole auroral oval plus the mid-latitude "is it visible from here" belt.
LAT_EDGE_DEFAULT = 40.0
# Longitude placed at the TOP of the disc (see _make_disc for the north-
# hemisphere fold): North America up for the north disc, AU/NZ up for south.
TOP_LON_DEFAULT = {'north': -100.0, 'south': 140.0}

# gaussian_filter mode per axis (lat, lon): nearest at the poleward edge,
# WRAP the periodic longitude so smoothing has no meridian seam.
_SMODE = ('nearest', 'wrap')


# ====================================================================
# DATA (NOAA SWPC keyless JSON)
# ====================================================================
def _fetch_json(url, timeout=25):
    r = requests.get(url, headers=_UA, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _iso(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def _parse_ovation(d):
    """Validate an OVATION payload and grid it. Raises (KeyError/ValueError/
    IndexError/TypeError) on any malformed body — SWPC can serve HTTP 200
    with a maintenance/error object instead of the grid."""
    coords = np.asarray(d['coordinates'], dtype='float64')   # [lon, lat, %]
    if coords.ndim != 2 or coords.shape[1] != 3 or coords.shape[0] < 1000:
        raise ValueError(f"unexpected OVATION grid shape {coords.shape}")
    lon_i = np.round(coords[:, 0]).astype(int) % 360
    lat_i = np.clip(np.round(coords[:, 1]).astype(int) + 90, 0, 180)
    prob = np.zeros((181, 360))
    prob[lat_i, lon_i] = coords[:, 2]
    return {'prob': prob, 'obs_dt': _iso(d['Observation Time']),
            'fcst_dt': _iso(d['Forecast Time'])}


def fetch_ovation():
    """Latest OVATION Prime aurora grid. Returns dict(prob (181, 360) float
    % on the 1° lat -90..90 x lon 0..359 grid, obs_dt, fcst_dt, stale) or
    None. The payload is VALIDATED before the cache is refreshed (a bad
    HTTP-200 body must never clobber the last good grid); any fetch/parse
    failure falls back to cache/ovation_latest.json for up to
    CACHE_MAX_AGE_S."""
    try:
        raw = _fetch_json(OVATION_URL)
        out = _parse_ovation(raw)         # validate BEFORE touching the cache
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            tmp = OVATION_CACHE + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(raw, f)
            os.replace(tmp, OVATION_CACHE)
        except Exception as e:
            logging.warning(f"OVATION cache write skipped: {e}")
        out['stale'] = False
        return out
    except Exception as e:
        logging.warning(f"OVATION fetch failed ({e}); trying cache...")
    try:
        age = time.time() - os.path.getmtime(OVATION_CACHE)
        if age > CACHE_MAX_AGE_S:
            logging.error(f"OVATION cache is {age / 60:.0f} min old — too "
                          f"stale to plot an aurora nowcast.")
            return None
        with open(OVATION_CACHE) as f:
            out = _parse_ovation(json.load(f))
        logging.warning(f"using cached OVATION grid ({age / 60:.0f} min old)")
        out['stale'] = True
        return out
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e2:
        logging.error(f"no usable OVATION cache: {e2}")
        return None


def fetch_kp():
    """Latest estimated planetary K-index (float) or None. Chip garnish —
    never fatal."""
    try:
        rows = _fetch_json(KP_URL, timeout=15)
        return float(rows[-1]['estimated_kp'])
    except Exception as e:
        logging.warning(f"Kp fetch failed: {e}")
        return None


def _solar_altitude(lat_deg, lon_deg, when_utc):
    """Solar altitude angle (deg, array-capable) via the NOAA approximation
    (Spencer 1971 series). Mirrors sat.py's _solar_zenith_cos math —
    reimplemented here because sat.py (h5py) can't share a process with the
    netCDF4 stack weather_maps loads. Good to ~0.1°, plenty for twilight
    banding."""
    t = when_utc.utctimetuple()
    fh = t.tm_hour + t.tm_min / 60.0 + t.tm_sec / 3600.0
    g = 2.0 * np.pi / 365.0 * (t.tm_yday - 1 + (fh - 12.0) / 24.0)
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g)
                    - 0.014615 * np.cos(2 * g) - 0.040849 * np.sin(2 * g))
    decl = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g)
            - 0.006758 * np.cos(2 * g) + 0.000907 * np.sin(2 * g)
            - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    tst = fh * 60.0 + eqt + 4.0 * np.asarray(lon_deg, dtype='float64')
    ha = np.deg2rad(tst / 4.0 - 180.0)
    la = np.deg2rad(np.asarray(lat_deg, dtype='float64'))
    cosz = (np.sin(la) * np.sin(decl)
            + np.cos(la) * np.cos(decl) * np.cos(ha))
    return np.rad2deg(np.arcsin(np.clip(cosz, -1.0, 1.0)))


# ====================================================================
# DISC (round polar axes, cloned from antarctica_polar)
# ====================================================================
def _cyclic(lon, lat, *fields):
    """Append a wrap-around column (first column repeated at lon+360) so
    contourf closes the ±180 seam — without it the antimeridian gap fans
    into a wedge from the pole to the disc edge."""
    lon2 = np.concatenate([np.asarray(lon), np.asarray(lon)[:, :1] + 360.0], axis=1)
    lat2 = np.concatenate([np.asarray(lat), np.asarray(lat)[:, :1]], axis=1)
    out = [np.concatenate([np.asarray(f), np.asarray(f)[:, :1]], axis=1) for f in fields]
    return (lon2, lat2, *out)


def _pcontourf(ax, proj, lon, lat, z, **kw):
    """contourf in PROJECTED coordinates (transform first, contour with no
    `transform`) — sidesteps cartopy's polar branch-cut radial spoke."""
    xy = proj.transform_points(ccrs.PlateCarree(), np.asarray(lon), np.asarray(lat))
    return ax.contourf(xy[..., 0], xy[..., 1], z, **kw)


def _pcontour(ax, proj, lon, lat, z, **kw):
    """contour twin of _pcontourf (same projected-coordinate trick)."""
    xy = proj.transform_points(ccrs.PlateCarree(), np.asarray(lon), np.asarray(lat))
    return ax.contour(xy[..., 0], xy[..., 1], z, **kw)


def _make_disc(hemi, lat_edge, top_lon):
    """Square figure + round polar-stereo axis with the frost geography.
    `top_lon` is the longitude at the TOP of the disc in BOTH hemispheres:
    SouthPolarStereo puts the central meridian's equatorward direction at
    the top, NorthPolarStereo at the BOTTOM (verified), so the north disc
    folds the central longitude by 180°."""
    if hemi == 'north':
        central = ((top_lon + 180.0 + 180.0) % 360.0) - 180.0
        proj = ccrs.NorthPolarStereo(central_longitude=central)
        extent = [-180, 180, lat_edge, 90]
        rings = range(80, int(lat_edge), -10)
        rim_lat = lat_edge
    else:
        proj = ccrs.SouthPolarStereo(central_longitude=top_lon)
        extent = [-180, 180, -90, -lat_edge]
        rings = range(-80, -int(lat_edge), 10)
        rim_lat = -lat_edge

    fig = plt.figure(figsize=(13, 13.6), facecolor=wm.FIG_BG_COLOR)
    # Bottom raised so the outside-rim longitude labels clear the colorbar row.
    ax = fig.add_axes([0.045, 0.103, 0.91, 0.775], projection=proj)
    ax.set_extent(extent, ccrs.PlateCarree())

    theta = np.linspace(0, 2 * np.pi, 240)
    circle = mpath.Path(np.vstack([np.sin(theta), np.cos(theta)]).T * 0.5 + [0.5, 0.5])
    ax.set_boundary(circle, transform=ax.transAxes)
    wm.style_axes_blue_border(ax)
    # style_axes_blue_border force-shows every spine — keep only the round
    # 'geo' spine or it also draws a cyan RECTANGLE around the disc.
    for _name, _sp in ax.spines.items():
        if _name != 'geo':
            _sp.set_visible(False)

    wm.draw_geo_cyan(ax)

    # Graticule: lon spokes every 30°, lat rings. xlocs start at -150: listing
    # -180 draws the seam meridian on both branch edges and the interleaved
    # dash phases read as a fake solid radial stripe.
    ax.gridlines(draw_labels=False, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                 alpha=0.4, linestyle='--',
                 ylocs=[float(r) for r in rings],
                 xlocs=np.arange(-150, 181, 30))

    _lbl_kw = dict(fontsize=10, color='white', fontweight='bold', zorder=6,
                   ha='center', va='center', path_effects=wm.TEXT_OUTLINE)
    # Latitude ring labels march outward along the top_lon+45 diagonal
    # (between two spokes so they never sit on a longitude label).
    for ring in rings:
        ax.text(top_lon + 45, ring, f"{abs(ring)}°{'N' if hemi == 'north' else 'S'}",
                transform=ccrs.PlateCarree(), **_lbl_kw)

    # Longitude labels just outside the rim; placement is direction-from-centre
    # in axes coordinates, so it rides any --lon0 rotation in either hemisphere.
    ax.apply_aspect()
    pos = ax.get_position()
    to_axes = ax.transData + ax.transAxes.inverted()
    for lon in range(-180, 180, 30):
        x, y = proj.transform_point(lon, rim_lat, ccrs.PlateCarree())
        fx, fy = to_axes.transform((x, y))
        dx, dy = fx - 0.5, fy - 0.5
        r = np.hypot(dx, dy) or 1.0
        lx, ly = 0.5 + dx / r * 0.542, 0.5 + dy / r * 0.542
        # The top-left arc shares its figure row with the source/legend
        # chips — skip any label that would land under them (one missing
        # spoke label beats a collision, and which spoke it is depends on
        # the --lon0 rotation).
        gx, gy = pos.x0 + pos.width * lx, pos.y0 + pos.height * ly
        if gy > 0.878 and gx < 0.46:
            continue
        lbl = '180°' if abs(lon) == 180 else ('0°' if lon == 0 else
              (f"{lon}°E" if lon > 0 else f"{abs(lon)}°W"))
        ax.text(lx, ly, lbl, transform=ax.transAxes, clip_on=False, **_lbl_kw)
    return fig, ax, proj


def _cbar(fig, ax, cf, label, ticks=None):
    """Horizontal colorbar spanning the disc diameter, pixel-parity with the
    engine's add_clean_colorbar (which hard-anchors its cax inside this
    figure's disc, so it can't be called directly)."""
    ax.apply_aspect()
    pos = ax.get_position()
    cax = fig.add_axes([pos.x0, 0.042, pos.width, 0.020])
    cb = fig.colorbar(cf, cax=cax, orientation='horizontal', extendfrac=0.012)
    cb.set_label(label, fontsize=13, fontweight='bold', color=wm.GLASS_ACCENT, labelpad=8, path_effects=wm.TEXT_OUTLINE)
    cb.ax.xaxis.label.set_path_effects(wm.TEXT_OUTLINE)
    if ticks is not None:
        vmin, vmax = cf.get_clim()
        valid = [t for t in np.asarray(ticks) if vmin <= t <= vmax]
        cb.set_ticks(valid)
        cb.ax.set_xticklabels([f'{t:g}' for t in valid],
                              fontsize=11, fontweight='bold', color='white')
    cb.ax.tick_params(axis='x', length=0, colors='white', labelsize=11)
    for tl in cb.ax.get_xticklabels():
        tl.set_path_effects(wm.TEXT_OUTLINE)
        tl.set_fontweight('bold'); tl.set_color('white')
    cb.outline.set_edgecolor(wm.GLASS_ACCENT)
    cb.outline.set_linewidth(1.6)
    return cb


# ====================================================================
# AURORA PRODUCT
# ====================================================================
def get_aurora_cmap():
    """Auroral ramp: deep green through electric green and yellow into the
    storm-level oranges/magenta — glows against the frost night shading."""
    from matplotlib.colors import LinearSegmentedColormap
    anchors = [
        (0.00, '#123b2a'), (0.12, '#1c6b3c'), (0.30, '#2fb54a'),
        (0.48, '#7ee04e'), (0.62, '#e8f75a'), (0.75, '#ffc233'),
        (0.88, '#ff7a1a'), (1.00, '#ff2a72'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_aurora', anchors, N=256)


AURORA_LEVELS = [2, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90]
VIEWLINE_P = 10.0    # red dashed rim: aurora likely overhead (P >= 10%)


def render_aurora(hemi, lat_edge, top_lon, data, kp=None):
    """One hemisphere's OVATION disc: night-side twilight shading under the
    aurora probability fill, viewline rim, Kp/source chip, glass header."""
    lats = np.arange(-90.0, 91.0)
    lons = np.arange(0.0, 360.0)
    # Hemisphere rows plus a small margin so rim-crossing contours close.
    sel = lats >= (lat_edge - 3.0) if hemi == 'north' else lats <= -(lat_edge - 3.0)
    lat_s = lats[sel]
    pr = gaussian_filter(data['prob'][sel].astype('float64'), sigma=1.2,
                         mode=_SMODE)
    # The 1° OVATION grid contours stair-stepped at disc scale; spline-
    # upsample 3x on a wrap-padded lon axis (pad, fit, resample) so the
    # bands come out smooth with no antimeridian seam.
    pad = 8
    lon_pad = np.concatenate([lons[-pad:] - 360.0, lons, lons[:pad] + 360.0])
    pr_pad = np.concatenate([pr[:, -pad:], pr, pr[:, :pad]], axis=1)
    sp = RectBivariateSpline(lat_s, lon_pad, pr_pad, kx=3, ky=3)
    lat_f = np.linspace(lat_s[0], lat_s[-1], lat_s.size * 3)
    lon_f = np.arange(0.0, 360.0, 1.0 / 3.0)
    pr = np.clip(sp(lat_f, lon_f), 0.0, 100.0)   # clip spline ringing
    # Light post-upsample smoothing irons out the residual scalloping the
    # clipped spline leaves along the outer band edge (~0.7° at 1/3° cells).
    pr = gaussian_filter(pr, sigma=2.0, mode=_SMODE)
    lon2, lat2 = np.meshgrid(lon_f, lat_f)
    alt = _solar_altitude(lat2, lon2, data['fcst_dt'])
    lon_c, lat_c, pr_c, alt_c = _cyclic(lon2, lat2, pr, alt)

    fig, ax, proj = _make_disc(hemi, lat_edge, top_lon)

    # Night side FIRST (under the aurora): astronomical/nautical/civil
    # twilight bands, darkest where the sun is deepest below the horizon.
    _pcontourf(ax, proj, lon_c, lat_c, alt_c,
               levels=[-90.0, -18.0, -12.0, -6.0, 0.0],
               colors=[(0.00, 0.00, 0.02, 0.60), (0.00, 0.00, 0.03, 0.48),
                       (0.00, 0.01, 0.05, 0.34), (0.01, 0.02, 0.08, 0.18)],
               zorder=1.2)
    ct = _pcontour(ax, proj, lon_c, lat_c, alt_c, levels=[0.0],
                   colors='#9fd8ff', linewidths=1.1, alpha=0.75,
                   linestyles='dashed', zorder=1.35)
    ct.set_path_effects([pe.Stroke(linewidth=2.0, foreground='black'), pe.Normal()])

    show = np.where(pr_c >= AURORA_LEVELS[0], pr_c, np.nan)
    cf = _pcontourf(ax, proj, lon_c, lat_c, show, levels=AURORA_LEVELS,
                    cmap=get_aurora_cmap(), extend='max', alpha=0.80,
                    zorder=1.8)
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    cv = _pcontour(ax, proj, lon_c, lat_c, pr_c, levels=[VIEWLINE_P],
                   colors='#ff4040', linewidths=1.6, linestyles='--',
                   zorder=2.2)
    cv.set_path_effects([pe.Stroke(linewidth=2.8, foreground='black'), pe.Normal()])

    _cbar(fig, ax, cf, 'Aurora Probability (%)', ticks=AURORA_LEVELS)

    # Source chip in the family style — kept SHORT so it clears the rim
    # longitude labels that arc through the same figure row; the legend
    # line lives below it (the polar caveat spot).
    chip = (f"NOAA SWPC OVATION Prime · obs {data['obs_dt']:%H:%MZ} → valid "
            f"{data['fcst_dt']:%H:%MZ}")
    if kp is not None:
        chip += f" · Kp {kp:.1f} (est)"
    if data.get('stale'):
        chip += " · CACHED (SWPC unreachable)"
    fig.text(0.045, 0.902, chip, ha='left', va='bottom', fontsize=8.5,
             color='white', fontweight='bold',
             path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
             bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                       boxstyle='round,pad=0.35', alpha=0.85))
    fig.text(0.045, 0.884,
             "red dash: aurora likely overhead (P≥10%) — visible from the "
             "shaded (night) side only",
             ha='left', va='bottom', fontsize=8.5, color='#9fd8ff',
             path_effects=[pe.Stroke(linewidth=2.2, foreground='black'), pe.Normal()])

    side = 'Northern' if hemi == 'north' else 'Southern'
    wm.draw_glass_map_header(fig, f"SWPC Aurora Forecast — {side} Hemisphere",
                             data['fcst_dt'].strftime('%d %B %Y %H:%MZ'),
                             x0=0.045, width=0.91, tray=None,
                             badge_text="FROSTBYTE", ax=None)

    # Ghost emblem stamped directly (header runs with ax=None here, so its
    # watermark chokepoint doesn't fire); pad_frac=1.5 keeps the anchor
    # inside the inscribed circle (rim point is at 0.146, 0.146).
    #
    # AFTER the header, not before: watermarking also lays down the full-canvas
    # anti-tamper background axes, and a banner asked to clear the topmost axes
    # would read that [0,0,1,1] chrome as content reaching the ceiling and grow
    # the figure ~1.24in to make room — a dead band of background above the disc.
    if draw_map_watermark is not None:
        try:
            draw_map_watermark(ax, pad_frac=1.5)
        except Exception as _e:
            logging.warning(f"watermark skipped: {_e}")

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR,
                       f"aurora_{hemi[0]}_{data['fcst_dt']:%Y%m%d_%H%MZ}.png")
    plt.savefig(out, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    logging.info(f"✅ Saved: {out}")
    print(f"✅ Saved: {out}", flush=True)
    return out


# ====================================================================
# SPACE-WEATHER DASHBOARD + HF BANDS — shared fetch/theme helpers
# ====================================================================
# Every feed here is garnish for a multi-panel product: a single feed failing
# must NEVER crash the render (the panel just carries a "feed unavailable"
# note). All of these swallow their exceptions and return None on any failure.

def _swx_get_json(path_or_url, timeout=25):
    url = path_or_url if path_or_url.startswith('http') else (S + path_or_url)
    try:
        r = requests.get(url, headers=_UA, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        logging.warning(f"feed unavailable: {url} ({e})")
        return None


def _swx_get_text(url, timeout=25):
    try:
        r = requests.get(url, headers=_UA, timeout=timeout)
        r.raise_for_status()
        return r.text
    except Exception as e:
        logging.warning(f"feed unavailable: {url} ({e})")
        return None


def _swx_iso(s):
    """Parse an SWPC time_tag (with or without trailing Z / 'T') to aware UTC."""
    s = str(s).strip().replace('Z', '')
    for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S',
                '%Y-%m-%d %H:%M'):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def fetch_xray():
    """GOES X-ray long channel (0.1-0.8 nm) 6-hour history -> (times, flux) or None."""
    d = _swx_get_json('/json/goes/primary/xrays-6-hour.json')
    if not d:
        return None
    ts, fx = [], []
    for r in d:
        if r.get('energy') != '0.1-0.8nm':
            continue
        t = _swx_iso(r.get('time_tag'))
        try:
            v = float(r.get('flux'))
        except Exception:
            v = np.nan
        # >1e-9 drops sub-instrument-floor dropout samples that otherwise
        # spike the log-y trace straight down to the axis floor.
        if t is not None and np.isfinite(v) and v > 1e-9:
            ts.append(t); fx.append(v)
    if not ts:
        return None
    order = np.argsort(ts)
    return np.array(ts)[order], np.array(fx)[order]


def fetch_kp_1m():
    """1-minute estimated planetary Kp -> (times, estimated_kp) or None."""
    d = _swx_get_json(KP_URL)
    if not d:
        return None
    ts, kp = [], []
    for r in d:
        t = _swx_iso(r.get('time_tag'))
        try:
            v = float(r.get('estimated_kp'))
        except Exception:
            continue
        if t is not None and np.isfinite(v):
            ts.append(t); kp.append(v)
    if not ts:
        return None
    order = np.argsort(ts)
    return np.array(ts)[order], np.array(kp)[order]


def fetch_kp_forecast():
    """NOAA 3-day planetary-Kp forecast -> list of {t, kp, observed, scale}.
    Handles BOTH shapes SWPC has served: an array-of-arrays with a header row,
    and a plain list of dicts (the shape live as of this writing)."""
    d = _swx_get_json('/products/noaa-planetary-k-index-forecast.json')
    if not d:
        return None
    rows = []
    if isinstance(d[0], list):                       # header-row + array rows
        hdr = [str(c).strip() for c in d[0]]
        idx = {c: i for i, c in enumerate(hdr)}
        body = d[1:]
        for row in body:
            try:
                t = _swx_iso(row[idx['time_tag']])
                kp = float(row[idx['kp']])
            except Exception:
                continue
            if t is None:
                continue
            rows.append({'t': t, 'kp': kp,
                         'observed': row[idx.get('observed', -1)] if idx.get('observed') is not None else None,
                         'scale': row[idx.get('noaa_scale', -1)] if idx.get('noaa_scale') is not None else None})
    else:                                            # list of dicts
        for r in d:
            t = _swx_iso(r.get('time_tag'))
            try:
                kp = float(r.get('kp'))
            except Exception:
                continue
            if t is None:
                continue
            rows.append({'t': t, 'kp': kp, 'observed': r.get('observed'),
                         'scale': r.get('noaa_scale')})
    return rows or None


def fetch_solar_wind():
    """Propagated solar wind (1-hour) -> dict(times, speed, bz) or None. The feed
    is an array-of-arrays whose FIRST row names the columns."""
    d = _swx_get_json('/products/geospace/propagated-solar-wind-1-hour.json')
    if not d or not isinstance(d[0], list):
        return None
    hdr = [str(c).strip() for c in d[0]]
    idx = {c: i for i, c in enumerate(hdr)}
    if 'time_tag' not in idx or 'speed' not in idx or 'bz' not in idx:
        return None
    ts, sp, bz = [], [], []
    for row in d[1:]:
        t = _swx_iso(row[idx['time_tag']])
        if t is None:
            continue
        def _n(k):
            try:
                return float(row[idx[k]])
            except Exception:
                return np.nan
        ts.append(t); sp.append(_n('speed')); bz.append(_n('bz'))
    if not ts:
        return None
    order = np.argsort(ts)
    return {'t': np.array(ts)[order], 'speed': np.array(sp)[order],
            'bz': np.array(bz)[order]}


def fetch_protons():
    """GOES integral protons, >=10 MeV channel (1-day) -> (times, flux pfu) or None."""
    d = _swx_get_json('/json/goes/primary/integral-protons-1-day.json')
    if not d:
        return None
    ts, fx = [], []
    for r in d:
        if r.get('energy') != '>=10 MeV':
            continue
        t = _swx_iso(r.get('time_tag'))
        try:
            v = float(r.get('flux'))
        except Exception:
            v = np.nan
        if t is not None and np.isfinite(v):
            ts.append(t); fx.append(v)
    if not ts:
        return None
    order = np.argsort(ts)
    return np.array(ts)[order], np.array(fx)[order]


def fetch_scales():
    """Current NOAA R/S/G scale status (the '0' = now block) -> dict or None."""
    d = _swx_get_json('/products/noaa-scales.json')
    if not isinstance(d, dict):
        return None
    return d.get('0')


def fetch_n0nbh():
    """N0NBH solar/HF feed (hamqsl.com XML) -> dict of indices + band/VHF ratings,
    or None. Every value is stripped (the feed pads several with a leading space)."""
    txt = _swx_get_text(N0NBH_URL)
    if not txt:
        return None
    try:
        root = ET.fromstring(txt)
    except Exception as e:
        logging.warning(f"N0NBH XML parse failed: {e}")
        return None
    sd = root.find('solardata')
    if sd is None:
        return None

    def _g(tag):
        el = sd.find(tag)
        return el.text.strip() if el is not None and el.text else None

    out = {k: _g(k) for k in ('updated', 'solarflux', 'sunspots', 'aindex',
                              'kindex', 'xray', 'protonflux', 'electonflux',
                              'aurora', 'solarwind', 'magneticfield', 'muf',
                              'geomagfield', 'signalnoise')}
    bands = {}
    for b in sd.findall('.//calculatedconditions/band'):
        nm, tm = b.get('name'), b.get('time')
        if nm and tm and b.text:
            bands[(nm, tm)] = b.text.strip()
    vhf = {}
    for ph in sd.findall('.//calculatedvhfconditions/phenomenon'):
        nm, loc = ph.get('name'), ph.get('location')
        if nm and loc and ph.text:
            vhf[(nm, loc)] = ph.text.strip()
    out['bands'] = bands
    out['vhf'] = vhf
    return out


# --- classification / coloring -------------------------------------------------
def flare_class(flux):
    """GOES long-channel flux (W/m^2) -> Dvorak-style flare class string."""
    try:
        f = float(flux)
    except Exception:
        return '—'
    if not np.isfinite(f) or f <= 0:
        return '—'
    if f >= 1e-4:
        return f"X{f / 1e-4:.1f}"
    if f >= 1e-5:
        return f"M{f / 1e-5:.1f}"
    if f >= 1e-6:
        return f"C{f / 1e-6:.1f}"
    if f >= 1e-7:
        return f"B{f / 1e-7:.1f}"
    return f"A{max(f / 1e-8, 0.0):.1f}"


def _scale_color(scale):
    """NOAA R/S/G scale (0-5) -> traffic-light color."""
    try:
        s = int(float(scale))
    except Exception:
        s = 0
    if s <= 0:
        return '#2fb54a'      # green
    if s <= 2:
        return '#ffc233'      # amber
    if s == 3:
        return '#ff7a1a'      # orange
    return '#ff4040'          # red


def _kp_color(kp):
    """Kp -> G-scale color (G1 at 5, G2 at 6, G3 at 7, G4+ at 8)."""
    if kp < 4:
        return '#2fb54a'      # quiet
    if kp < 5:
        return '#9acd32'      # unsettled/active (yellow-green)
    if kp < 6:
        return '#ffd700'      # G1
    if kp < 7:
        return '#ff8c00'      # G2
    if kp < 8:
        return '#e8590c'      # G3
    return '#ff4040'          # G4+


# --- shared chart styling ------------------------------------------------------
def _style_chart_ax(ax, grid=True):
    """FrostByte frost look on a plain Matplotlib axis (cyan rim, dark panel,
    white outlined ticks). Applied per-axis so global rcParams stay untouched."""
    ax.set_facecolor(AXES_BG_COLOR)
    for sp in ax.spines.values():
        sp.set_color(wm.GLASS_ACCENT)
        sp.set_linewidth(2.0)
    ax.tick_params(colors='white', labelsize=10)
    if grid:
        ax.grid(True, color=GRID_COLOR, linestyle=':', alpha=0.5, zorder=0)
    for lab in ax.get_xticklabels() + ax.get_yticklabels():
        lab.set_color('white'); lab.set_fontweight('bold')
        lab.set_path_effects(_PE)
    ax.xaxis.label.set_path_effects(_PE)
    ax.yaxis.label.set_path_effects(_PE)


def _stroke_lines(ax):
    """Black halo behind every plotted line so it reads on the dark theme."""
    for ln in ax.get_lines():
        lw = ln.get_linewidth()
        if lw and lw > 0:
            ln.set_path_effects([pe.withStroke(linewidth=lw + 2.0, foreground='black'),
                                 pe.Normal()])


def _panel_title(ax, text, color='white'):
    ax.set_title(text, color=color, fontweight='bold', fontsize=12,
                 loc='left', pad=6).set_path_effects(_PE)


def _chip(fig, x, y, name, value, facecolor, w=0.118, h=0.052):
    """A rounded status chip (small label over a big value) centered at (x, y)."""
    fig.text(x, y + 0.011, name, ha='center', va='center', fontsize=9.5,
             color='white', fontweight='bold', zorder=20, path_effects=_PE)
    fig.text(x, y - 0.013, value, ha='center', va='center', fontsize=15,
             color='white', fontweight='bold', zorder=20, path_effects=_PE)
    fig.add_artist(FancyBboxPatch(
        (x - w / 2, y - h / 2), w, h, transform=fig.transFigure,
        boxstyle='round,pad=0,rounding_size=0.012', mutation_aspect=0.5,
        facecolor=facecolor, edgecolor='black', linewidth=1.6, alpha=0.92,
        zorder=19))


def _no_data(ax, msg='feed unavailable'):
    ax.text(0.5, 0.5, msg, transform=ax.transAxes, ha='center', va='center',
            color='#ff8080', fontsize=13, fontweight='bold', path_effects=_PE)


# ====================================================================
# PRODUCT: swx — Space Weather Dashboard (multi-panel time series)
# ====================================================================
def render_dashboard():
    """One tall multi-panel figure: R/S/G status strip + GOES X-ray, planetary
    Kp (with 3-day forecast), solar wind (speed / Bz), and >=10 MeV protons.
    Every feed is optional; a missing one leaves its panel/chip annotated but
    never aborts the render. Returns the saved path (always a PNG)."""
    from matplotlib.lines import Line2D
    now = datetime.now(timezone.utc)

    print("PROGRESS 0.15 Fetching GOES X-ray / Kp...", flush=True)
    xray = fetch_xray()
    kp1m = fetch_kp_1m()
    kpfc = fetch_kp_forecast()
    print("PROGRESS 0.35 Fetching solar wind / protons...", flush=True)
    wind = fetch_solar_wind()
    prot = fetch_protons()
    print("PROGRESS 0.50 Fetching NOAA scales / N0NBH...", flush=True)
    scales = fetch_scales()
    n0 = fetch_n0nbh()

    print("PROGRESS 0.65 Composing dashboard...", flush=True)
    fig = plt.figure(figsize=(14, 17), facecolor=wm.FIG_BG_COLOR)

    # ---- Status strip (six chips just under the header) ----
    def _rsg(letter, name):
        blk = (scales or {}).get(letter) if scales else None
        sc = blk.get('Scale') if isinstance(blk, dict) else None
        code = f"{letter}{int(float(sc))}" if sc not in (None, '') else f"{letter}?"
        return name, code, _scale_color(sc if sc not in (None, '') else 0)

    kp_now = float(kp1m[1][-1]) if kp1m else None
    chips = [
        _rsg('R', 'Radio Blackout'),
        _rsg('S', 'Solar Radiation'),
        _rsg('G', 'Geomagnetic'),
        ('Solar Flux', (n0 or {}).get('solarflux') or '—', wm.GLASS_FILL),
        ('Sunspots', (n0 or {}).get('sunspots') or '—', wm.GLASS_FILL),
        ('Kp (now)', f"{kp_now:.1f}" if kp_now is not None else '—',
         _kp_color(kp_now) if kp_now is not None else wm.GLASS_FILL),
    ]
    # strip_y kept low enough that the chip tops clear the glass header's
    # "created by" byline (~0.925).
    x_left, x_right, strip_y = 0.07, 0.93, 0.884
    xs = np.linspace(x_left + (x_right - x_left) / 12.0,
                     x_right - (x_right - x_left) / 12.0, len(chips))
    for xc, (nm, val, col) in zip(xs, chips):
        _chip(fig, xc, strip_y, nm, val, col)

    # ---- Panel A: GOES X-ray long channel ----
    axA = fig.add_axes([0.07, 0.685, 0.86, 0.150])
    _style_chart_ax(axA)
    axA.set_yscale('log'); axA.set_ylim(1e-9, 1e-3)
    if xray:
        axA.plot(xray[0], xray[1], color='#00BFFF', lw=2.0, zorder=5)
        for yv, lab in ((1e-5, 'M1'), (1e-4, 'X1')):
            axA.axhline(yv, color='#ff5555', lw=1.2, ls='--', zorder=3)
            axA.text(xray[0][0], yv, f" {lab}", color='#ff9a9a', fontsize=9,
                     va='bottom', ha='left', fontweight='bold', path_effects=_PE)
        cur = flare_class(xray[1][-1])
        _panel_title(axA, f"GOES X-ray Flux (0.1–0.8 nm)   —   current: {cur}")
        axA.xaxis.set_major_formatter(mdates.DateFormatter('%H:%MZ'))
        # Right spine: flare-class letters at each decade.
        axR = axA.twinx()
        axR.set_yscale('log'); axR.set_ylim(1e-9, 1e-3)
        axR.set_yticks([1e-8, 1e-7, 1e-6, 1e-5, 1e-4])
        axR.set_yticklabels(['A', 'B', 'C', 'M', 'X'])
        axR.tick_params(colors='white', labelsize=11)
        for lab in axR.get_yticklabels():
            lab.set_color('white'); lab.set_fontweight('bold'); lab.set_path_effects(_PE)
        for sp in axR.spines.values():
            sp.set_color(wm.GLASS_ACCENT); sp.set_linewidth(2.0)
    else:
        _panel_title(axA, "GOES X-ray Flux (0.1–0.8 nm)")
        _no_data(axA)
    axA.set_ylabel('Flux (W m$^{-2}$)', fontweight='bold', color='#00BFFF', path_effects=_PE)
    _stroke_lines(axA)

    # ---- Panel B: Planetary Kp (estimated + 3-day forecast) ----
    axB = fig.add_axes([0.07, 0.475, 0.86, 0.150])
    _style_chart_ax(axB)
    axB.set_ylim(0, 9)
    axB.set_yticks(range(0, 10, 1))
    have_kp = False
    if kp1m:
        t, k = kp1m
        wdt = np.median(np.diff(mdates.date2num(t))) if len(t) > 1 else 0.0007
        axB.bar(mdates.date2num(t), k, width=wdt * 1.02,
                color=[_kp_color(v) for v in k], edgecolor='none', zorder=5)
        have_kp = True
    if kpfc:
        # SWPC labels the current day's remaining 3-hour periods 'estimated'
        # and only tomorrow's onward 'predicted'. Drawing the predicted rows
        # alone left the rest of today blank -- the hours a reader planning
        # tonight actually wants -- so both go on, hatched as a forecast.
        # 'observed' rows are past and the 1-minute series already has them.
        fut = [r for r in kpfc
               if str(r.get('observed')).lower() in ('predicted', 'estimated')
               and r['t'] >= now - timedelta(hours=1)]
        if fut:
            axB.bar(mdates.date2num([r['t'] for r in fut]), [r['kp'] for r in fut],
                    width=0.115, align='center', color=[_kp_color(r['kp']) for r in fut],
                    edgecolor='white', linewidth=0.6, hatch='///', alpha=0.55, zorder=4)
            have_kp = True
    if have_kp:
        axB.axhline(5, color='#ffd700', lw=1.3, ls='--', zorder=6)
        axB.text(axB.get_xlim()[0], 5, ' G1 storm', color='#ffe680', fontsize=9,
                 va='bottom', ha='left', fontweight='bold', path_effects=_PE)
        axB.axvline(mdates.date2num(now), color='white', lw=1.4, ls=':', zorder=7)
        axB.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d %HZ'))
        axB.xaxis.set_major_locator(mdates.AutoDateLocator())
        _panel_title(axB, "Planetary K-index — estimated + 3-day forecast (hatched)")
    else:
        _panel_title(axB, "Planetary K-index")
        _no_data(axB)
    axB.set_ylabel('Kp', fontweight='bold', color='#00BFFF', path_effects=_PE)

    # ---- Panel C: Solar wind speed (left) + Bz (right) ----
    axC = fig.add_axes([0.07, 0.265, 0.86, 0.150])
    _style_chart_ax(axC)
    if wind:
        axC.plot(wind['t'], wind['speed'], color='#00E5FF', lw=2.0, zorder=5)
        axC.set_ylabel('Speed (km s$^{-1}$)', fontweight='bold', color='#00E5FF')
        axC2 = axC.twinx()
        axC2.plot(wind['t'], wind['bz'], color='#ffd700', lw=1.8, zorder=5)
        axC2.axhline(0, color='#aaaaaa', lw=1.0, ls='--', zorder=3)
        axC2.fill_between(wind['t'], wind['bz'], 0, where=(wind['bz'] < 0),
                          color='#ff4040', alpha=0.20, zorder=2, interpolate=True)
        axC2.set_ylabel('Bz (nT)', fontweight='bold', color='#ffd700')
        axC2.tick_params(colors='white', labelsize=10)
        for lab in axC2.get_yticklabels():
            lab.set_color('white'); lab.set_fontweight('bold'); lab.set_path_effects(_PE)
        for sp in axC2.spines.values():
            sp.set_color(wm.GLASS_ACCENT); sp.set_linewidth(2.0)
        _stroke_lines(axC2)
        axC.xaxis.set_major_formatter(mdates.DateFormatter('%H:%MZ'))
        leg = axC2.legend(handles=[
            Line2D([0], [0], color='#00E5FF', lw=2.4, label='Speed (km/s)'),
            Line2D([0], [0], color='#ffd700', lw=2.0, label='Bz (nT)')],
            loc='upper left', framealpha=0.9, fontsize=9)
        leg.set_zorder(20)
        leg.get_frame().set_facecolor(wm.GLASS_FILL)
        leg.get_frame().set_edgecolor(wm.GLASS_ACCENT)
        for tx in leg.get_texts():
            tx.set_color('white')
        _panel_title(axC, "Propagated Solar Wind — speed & IMF Bz")
    else:
        _panel_title(axC, "Propagated Solar Wind")
        _no_data(axC)
        axC.set_ylabel('Speed (km s$^{-1}$)', fontweight='bold', color='#00BFFF', path_effects=_PE)
    _stroke_lines(axC)

    # ---- Panel D: >=10 MeV integral protons ----
    axD = fig.add_axes([0.07, 0.055, 0.86, 0.150])
    _style_chart_ax(axD)
    axD.set_yscale('log'); axD.set_ylim(0.1, 1e5)
    if prot:
        axD.plot(prot[0], prot[1], color='#ff7a1a', lw=2.0, zorder=5)
        for yv, lab in ((10, 'S1'), (100, 'S2'), (1e3, 'S3'), (1e4, 'S4'), (1e5, 'S5')):
            axD.axhline(yv, color='#ff9a4d', lw=1.0, ls='--', alpha=0.7, zorder=3)
            axD.text(prot[0][0], yv, f" {lab}", color='#ffbf80', fontsize=9,
                     va='bottom', ha='left', fontweight='bold', path_effects=_PE)
        axD.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d %HZ'))
        _panel_title(axD, "GOES Integral Protons (≥10 MeV)")
    else:
        _panel_title(axD, "GOES Integral Protons (≥10 MeV)")
        _no_data(axD)
    axD.set_ylabel('Flux (pfu)', fontweight='bold', color='#00BFFF', path_effects=_PE)
    axD.set_xlabel('Time (UTC)', fontweight='bold', color='#00BFFF', path_effects=_PE)
    _stroke_lines(axD)

    wm.draw_glass_map_header(fig, "FrostByte Space Weather Dashboard",
                             now.strftime('%d %B %Y %H:%MZ'),
                             x0=0.07, width=0.86, tray=None,
                             badge_text="FROSTBYTE", ax=None)

    # Ghost emblem on the bottom panel; header runs with ax=None (no double
    # stamp), and it goes AFTER the header — watermarking also lays down the
    # full-canvas anti-tamper background axes, which a banner measuring the
    # topmost axes reads as content reaching the ceiling, growing the figure to
    # make room it already had.
    if draw_map_watermark is not None:
        try:
            draw_map_watermark(axD)
        except Exception as e:
            logging.warning(f"watermark skipped: {e}")

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR, f"spacewx_dashboard_{now:%Y%m%d_%H%MZ}.png")
    print("PROGRESS 0.90 Saving dashboard...", flush=True)
    plt.savefig(out, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    logging.info(f"✅ Saved: {out}")
    print(f"✅ Saved: {out}", flush=True)
    return out


# ====================================================================
# PRODUCT: bands — HF Band Conditions (N0NBH / hamqsl.com)
# ====================================================================
_BAND_ROWS = ['80m-40m', '30m-20m', '17m-15m', '12m-10m']
_RATING_COLOR = {'good': '#2fb54a', 'fair': '#ffc233', 'poor': '#ff4040'}


def _rating_color(val):
    return _RATING_COLOR.get(str(val).strip().lower(), '#666666')


def _cell(ax, cx, cy, w, h, text, facecolor, tcolor='white', fs=12):
    ax.add_patch(FancyBboxPatch(
        (cx - w / 2, cy - h / 2), w, h,
        boxstyle='round,pad=0,rounding_size=0.012', mutation_aspect=1.0,
        facecolor=facecolor, edgecolor='black', linewidth=1.4, alpha=0.95,
        transform=ax.transAxes, zorder=4))
    ax.text(cx, cy, text, transform=ax.transAxes, ha='center', va='center',
            color=tcolor, fontsize=fs, fontweight='bold', zorder=5, path_effects=_PE)


def render_bands():
    """HF band-conditions panel from the N0NBH feed: a left column of index
    tiles and a right Day/Night grid of band ratings, plus a VHF row. Returns
    the saved path, or None if the N0NBH feed is entirely unavailable."""
    print("PROGRESS 0.20 Fetching N0NBH band conditions...", flush=True)
    n0 = fetch_n0nbh()
    if not n0:
        logging.error("N0NBH feed unavailable — nothing to render for bands.")
        return None

    now = datetime.now(timezone.utc)
    print("PROGRESS 0.55 Composing band-conditions panel...", flush=True)
    fig = plt.figure(figsize=(13, 8), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.03, 0.06, 0.94, 0.80])
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis('off')

    # ---- LEFT: index tiles ----
    tiles = [
        ('Solar Flux', n0.get('solarflux'), ''),
        ('Sunspots', n0.get('sunspots'), ''),
        ('A-index', n0.get('aindex'), ''),
        ('K-index', n0.get('kindex'), ''),
        ('X-ray', n0.get('xray'), ''),
        ('Proton Flux', n0.get('protonflux'), ''),
        ('Solar Wind', n0.get('solarwind'), ' km/s'),
        ('Bz (IMF)', n0.get('magneticfield'), ' nT'),
        ('Aurora', n0.get('aurora'), ''),
    ]
    muf = n0.get('muf')
    if muf:
        tiles.append(('MUF', muf, ''))

    tx, tw = 0.135, 0.24
    n = len(tiles)
    top, bot = 0.985, 0.015
    th = (top - bot) / n
    ax.text(tx, 1.0, 'SOLAR-TERRESTRIAL INDICES', transform=ax.transAxes,
            ha='center', va='bottom', color=wm.GLASS_ACCENT, fontsize=11,
            fontweight='bold', path_effects=_PE)
    for i, (label, val, unit) in enumerate(tiles):
        cy = top - (i + 0.5) * th
        ax.add_patch(FancyBboxPatch(
            (tx - tw / 2, cy - th / 2 + 0.006), tw, th - 0.012,
            boxstyle='round,pad=0,rounding_size=0.010', mutation_aspect=1.0,
            facecolor=wm.GLASS_FILL, edgecolor=wm.GLASS_ACCENT, linewidth=1.6,
            alpha=0.92, transform=ax.transAxes, zorder=3))
        ax.text(tx - tw / 2 + 0.016, cy, label, transform=ax.transAxes,
                ha='left', va='center', color='#bfefff', fontsize=11,
                fontweight='bold', path_effects=_PE, zorder=5)
        shown = f"{val}{unit}" if val not in (None, '') else '—'
        ax.text(tx + tw / 2 - 0.016, cy, shown, transform=ax.transAxes,
                ha='right', va='center', color='white', fontsize=13,
                fontweight='bold', path_effects=_PE, zorder=5)

    # ---- RIGHT: Day / Night band grid ----
    bands = n0.get('bands', {})
    gx0, gx1 = 0.36, 0.99
    day_cx = gx0 + (gx1 - gx0) * 0.42
    night_cx = gx0 + (gx1 - gx0) * 0.80
    cell_w = (gx1 - gx0) * 0.34
    ax.text((gx0 + gx1) / 2, 1.0, 'HF BAND CONDITIONS', transform=ax.transAxes,
            ha='center', va='bottom', color=wm.GLASS_ACCENT, fontsize=11,
            fontweight='bold', path_effects=_PE)
    ax.text(day_cx, 0.955, 'DAY', transform=ax.transAxes, ha='center',
            va='center', color='white', fontsize=12, fontweight='bold', path_effects=_PE)
    ax.text(night_cx, 0.955, 'NIGHT', transform=ax.transAxes, ha='center',
            va='center', color='white', fontsize=12, fontweight='bold', path_effects=_PE)

    row_top, row_h = 0.90, 0.135
    for i, bn in enumerate(_BAND_ROWS):
        cy = row_top - (i + 0.5) * row_h
        ax.text(gx0 - 0.005, cy, bn, transform=ax.transAxes, ha='right',
                va='center', color='#bfefff', fontsize=12, fontweight='bold',
                path_effects=_PE)
        dv = bands.get((bn, 'day'), '—')
        nv = bands.get((bn, 'night'), '—')
        _cell(ax, day_cx, cy, cell_w, row_h - 0.03, dv, _rating_color(dv))
        _cell(ax, night_cx, cy, cell_w, row_h - 0.03, nv, _rating_color(nv))

    # ---- VHF row ----
    vhf = n0.get('vhf', {})
    def _vhf_color(v):
        return '#888888' if 'closed' in str(v).lower() else '#2fb54a'
    vhf_items = [
        ('Aurora', vhf.get(('vhf-aurora', 'northern_hemi'), '—')),
        ('E-Skip N.America', vhf.get(('E-Skip', 'north_america'), '—')),
        ('E-Skip Europe', vhf.get(('E-Skip', 'europe'), '—')),
    ]
    # Extra drop so the section header clears the bottom band cell.
    vy = row_top - len(_BAND_ROWS) * row_h - 0.115
    ax.text((gx0 + gx1) / 2, vy + 0.075, 'VHF / E-SKIP', transform=ax.transAxes,
            ha='center', va='center', color=wm.GLASS_ACCENT, fontsize=11,
            fontweight='bold', path_effects=_PE)
    vcx = np.linspace(gx0 + (gx1 - gx0) / 6, gx1 - (gx1 - gx0) / 6, 3)
    vw = (gx1 - gx0) / 3.4
    for cx, (lab, val) in zip(vcx, vhf_items):
        ax.text(cx, vy + 0.030, lab, transform=ax.transAxes, ha='center',
                va='center', color='#bfefff', fontsize=10.5, fontweight='bold',
                path_effects=_PE)
        _cell(ax, cx, vy - 0.020, vw, 0.055, val, _vhf_color(val), fs=10.5)

    # Footer credit.
    fig.text(0.5, 0.022, "Source: NOAA SWPC via N0NBH (hamqsl.com)",
             ha='center', va='center', color=BYLINE_GRAY, fontsize=9,
             fontweight='bold')

    updated = n0.get('updated') or now.strftime('%d %b %Y %H%MZ')
    wm.draw_glass_map_header(fig, "HF Band Conditions",
                             f"updated {updated}", x0=0.03, width=0.94,
                             tray=None, badge_text="FROSTBYTE", ax=None)

    # After the header: watermarking also lays down the full-canvas anti-tamper
    # background axes, which a banner measuring the topmost axes reads as
    # content reaching the ceiling, growing the figure to make room it had.
    if draw_map_watermark is not None:
        try:
            draw_map_watermark(ax, corner='br')
        except Exception as e:
            logging.warning(f"watermark skipped: {e}")

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR, f"band_conditions_{now:%Y%m%d_%H%MZ}.png")
    print("PROGRESS 0.90 Saving band conditions...", flush=True)
    plt.savefig(out, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    logging.info(f"✅ Saved: {out}")
    print(f"✅ Saved: {out}", flush=True)
    return out


# ====================================================================
# ENTRY POINT
# ====================================================================
def main():
    p = argparse.ArgumentParser(description="FROSTBYTE Space Weather (SWPC polar products)")
    p.add_argument('product', nargs='?', default='aurora',
                   choices=['aurora', 'swx', 'bands'],
                   help="product to render (aurora | swx | bands)")
    p.add_argument('--hemisphere', default='north',
                   choices=['north', 'south', 'both'],
                   help="which polar disc (default north; 'both' renders two)")
    p.add_argument('--latmax', type=float, default=LAT_EDGE_DEFAULT, metavar='LAT',
                   help=f"equatorward edge of the disc, degrees latitude "
                        f"magnitude (default {LAT_EDGE_DEFAULT:g}; clamped 30-60)")
    p.add_argument('--lon0', type=float, default=None, metavar='LON',
                   help="longitude at the TOP of the disc (default -100 for "
                        "north — North America up; 140 for south — AU/NZ up)")
    args = p.parse_args()

    # New non-polar products branch off BEFORE the aurora path (they ignore
    # --hemisphere/--latmax/--lon0). Each keeps the sys.exit(1)-on-nothing quirk.
    if args.product == 'swx':
        print("PROGRESS 0.05 Fetching space-weather feeds...", flush=True)
        if not render_dashboard():
            logging.error("Space-weather dashboard did not render.")
            sys.exit(1)
        return
    if args.product == 'bands':
        print("PROGRESS 0.05 Fetching HF band conditions...", flush=True)
        if not render_bands():
            logging.error("No HF band conditions rendered.")
            sys.exit(1)
        return

    lat_edge = min(60.0, max(30.0, abs(args.latmax)))
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    print("PROGRESS 0.05 Fetching SWPC OVATION grid...", flush=True)
    data = fetch_ovation()
    if not data:
        logging.error("No OVATION data — nothing to render.")
        sys.exit(1)
    age = datetime.now(timezone.utc) - data['obs_dt']
    if age > timedelta(hours=2):
        logging.warning(f"OVATION observation is {age.total_seconds() / 60:.0f} "
                        f"min old — SWPC feed may be lagging.")
    kp = fetch_kp()

    hemis = ['north', 'south'] if args.hemisphere == 'both' else [args.hemisphere]
    saved = 0
    for i, h in enumerate(hemis):
        print(f"PROGRESS {0.15 + 0.80 * i / len(hemis):.2f} "
              f"Rendering {h}ern disc...", flush=True)
        top = args.lon0 if args.lon0 is not None else TOP_LON_DEFAULT[h]
        # Point the engine's module-global extent at this disc (in place —
        # engine helpers captured the list object), matching the polar
        # renderer's convention.
        wm.EXTENT[:] = ([-180.0, 180.0, lat_edge, 90.0] if h == 'north'
                        else [-180.0, 180.0, -90.0, -lat_edge])
        try:
            render_aurora(h, lat_edge, top, data, kp)
            saved += 1
        except Exception as e:
            logging.error(f"aurora ({h}) failed: {e}", exc_info=True)
    if not saved:
        # Exit nonzero so the GUI reports a real failure instead of the
        # 'Success.'-with-no-product quirk.
        logging.error("No aurora discs rendered.")
        sys.exit(1)


if __name__ == "__main__":
    main()
