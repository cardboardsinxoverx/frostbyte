#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte tropical core -- the half of the NHC basin products that is not the basin.

tropical_atl.py and tropical_epac.py were the same program twice. 8,135 of the
Atlantic file's 8,502 lines were byte-identical to the Pacific one, and the
Atlantic had no function the Pacific lacked -- the epac file says so in its own
opening line ("Twin of tropical_atl.py"). What actually differed was basin
identity: the cone radii NHC publishes per basin, the geography labels, which
satellite the cyclone products background on, and the names in the CLI.

Everything a fix had to be applied to twice now lives here once. What stayed in
the twins is what is genuinely per-basin.

WHAT IS IN HERE, AND HOW IT WAS CHOSEN
--------------------------------------
Not by reading. A function was moved only if BOTH of these held:

  1. Its source text was byte-identical in the two files, and
  2. every global name it reads binds to the same thing in both modules.

The second test is the one that matters and the one an eye would miss. A
function whose text is identical can still behave differently after a move,
because it resolves its free names in its module's globals -- move a function
that reads TRACK_ERROR_NM into a shared module and it silently stops seeing the
basin's own cone table. Everything that failed that test stayed put. That is
why draw_geo_labels is NOT here despite being byte-identical: it reads
GEO_LABELS, which is Pacific-facing in one file and Atlantic-facing in the
other, and is exactly the kind of difference this module must not swallow.

SHARED STATE, DELIBERATELY
--------------------------
Three of the names here are mutable and are now shared by both basins rather
than duplicated:

  * _US_ROAD_GEOMS -- the lazy cache behind _get_us_road_geoms. The TIGER
    primary-roads shapefile is 8.3 MB and has nothing to do with which ocean
    the storm is in; reading it once per process instead of once per basin is
    the only behavior this move changes, and it changes it for the better.
  * _ICON_CACHE, _NHC_TEXT_MEMO -- same argument, smaller stakes.

_FB_CAPTURE is shared too, and that one needed checking rather than asserting:
the twins still read and write it from code that stayed behind. It is safe
because the name is bound exactly once and only its KEYS are ever assigned --
both modules hold a reference to the same dict, so a capture started in the
twin is seen by the helper here. If anyone ever rebinds _FB_CAPTURE rather than
mutating it, that stops being true and the capture silently half-works. Mutate
its keys; do not reassign the name.

IMPORTING
---------
The twins re-export everything here, so `tropical_atl.haversine` still resolves
and nothing that imports the twins had to change. New code should prefer
`from tropical_core import ...` directly.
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
import os as _os, sys as _sys
import fb_paths
import fb_banner
import re
import asyncio
import gzip
from io import BytesIO, StringIO
import pandas as pd
import numpy as np
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
from datetime import datetime, timedelta, timezone
import requests
from matplotlib.patches import Patch, Rectangle, FancyBboxPatch
from scipy.optimize import brentq
import re
from PIL import Image as PILImage
import math
import xarray as xr
import netCDF4 as nc
import warnings
import tempfile
import ssl
import zipfile
import fb_softfail            # records a layer this file draws but loses
try:
    from marine_common import (frame_marine_window, draw_observed_track, draw_forecast_track,
                               category_legend_entries, style_category_header,
                               graticule_lon_locator, light_up_land_under)
except Exception:
    frame_marine_window = draw_observed_track = draw_forecast_track = None
    graticule_lon_locator = light_up_land_under = None
    category_legend_entries = style_category_header = None


# --- SSL Patch for DoD Servers & Tropycal ---
def create_unverified_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx

GLASS_ACCENT = '#00BFFF'

GLASS_FILL = '#222A35'

# --- Base-map palette (used when there's no satellite/SST layer over the map) ---
# Deep desaturated navy sea + cool slate land reads as a real dark cartographic
# map and pops off the grey figure border, instead of the near-flat grey-on-grey
# fallback. Cyan coasts (GLASS_ACCENT) glow against the navy.
LAND_COLOR = '#39434F'   # cool slate — clearly lighter than the sea, not muddy

OCEAN_COLOR = '#0E2130'  # deep navy-slate sea

LAND_EDGE = '#4A5765'    # soft steel rim on land (mostly under the cyan coastline)

# ============================================================================
# FrostByte interactive capture. Used ONLY when render_interactive drives a run
# (the GUI's "Interactive" toggle). For every normal CLI / subprocess run
# _FB_CAPTURE["on"] is False, so none of this executes and behavior is unchanged
# -- interactive_viewer / PyQt6 are imported lazily and never touched otherwise.
# ============================================================================
_FB_CAPTURE = {"on": False, "figs": []}

def _fb_pos(lat, lon):
    """Compact '18.4N 129.7E' label from lat/lon (any longitude frame)."""
    try:
        la = float(lat)
        lo = ((float(lon) + 180.0) % 360.0) - 180.0
        return f"{abs(la):.1f}{'N' if la >= 0 else 'S'} {abs(lo):.1f}{'E' if lo >= 0 else 'W'}"
    except Exception:
        return ""

def _fb_aslist(v):
    """Coerce a value (list, tuple, numpy array, or None) to a plain list WITHOUT
    ever triggering numpy's ambiguous-truth-value error. `array or []` raises for
    multi-element arrays -- which silently killed the forecast-point hover -- so we
    never use `or` on a possibly-array value."""
    if v is None:
        return []
    try:
        return list(v)
    except Exception:
        return []

def _fb_build_track_points(official_forecast, lat, lon, initial_vmax, mslp,
                           storm_name, storm_id):
    """Hover targets for the map: the current fix + each official forecast point,
    in GEOGRAPHIC lon/lat (projected into the axes frame by _fb_capture_fig)."""
    pts = []
    try:
        if lat is not None and lon is not None and not (np.isnan(float(lat)) or np.isnan(float(lon))):
            lines = ["Current fix"]
            try:
                if initial_vmax:
                    lines.append(f"{int(round(float(initial_vmax)))} kt")
            except Exception:
                pass
            try:
                if mslp not in (None, 'N/A') and float(mslp) == float(mslp):
                    lines.append(f"{int(round(float(mslp)))} mb")
            except Exception:
                pass
            lines.append(_fb_pos(lat, lon))
            pts.append({"lon": float(lon), "lat": float(lat),
                        "title": f"{storm_id} {storm_name}".strip(),
                        "lines": lines, "color": "#FF4D4D"})
    except Exception:
        pass
    try:
        of = official_forecast if isinstance(official_forecast, dict) else {}
        flon = _fb_aslist(of.get('lon'))
        flat = _fb_aslist(of.get('lat'))
        ffhr = _fb_aslist(of.get('fhr'))
        fvmx = _fb_aslist(of.get('vmax'))
        fmsl = _fb_aslist(of.get('mslp'))
        for i in range(min(len(flon), len(flat))):
            la, lo = float(flat[i]), float(flon[i])
            lines = []
            if i < len(ffhr):
                try:
                    lines.append(f"Tau {int(round(float(ffhr[i])))}h")
                except Exception:
                    pass
            if i < len(fvmx):
                try:
                    v = float(fvmx[i])
                    if v == v:
                        lines.append(f"{int(round(v))} kt")
                except Exception:
                    pass
            if i < len(fmsl):
                try:
                    p = float(fmsl[i])
                    if p == p:
                        lines.append(f"{int(round(p))} mb")
                except Exception:
                    pass
            lines.append(_fb_pos(la, lo))
            pts.append({"lon": lo, "lat": la, "title": f"{storm_id} forecast",
                        "lines": lines, "color": GLASS_ACCENT})
    except Exception:
        pass
    return pts

def _fb_dest(lat, lon, bearing_deg, dist_nm):
    """Great-circle destination point from (lat,lon) along a bearing for a given
    distance in nautical miles -- used to place hover targets on the wind-radii
    rings' quadrant tips."""
    R = 3440.065   # Earth radius in nautical miles
    br = math.radians(float(bearing_deg))
    la1 = math.radians(float(lat))
    lo1 = math.radians(float(lon))
    dr = float(dist_nm) / R
    la2 = math.asin(math.sin(la1) * math.cos(dr) +
                    math.cos(la1) * math.sin(dr) * math.cos(br))
    lo2 = lo1 + math.atan2(math.sin(br) * math.sin(dr) * math.cos(la1),
                           math.cos(dr) - math.sin(la1) * math.sin(la2))
    return math.degrees(la2), math.degrees(lo2)

def _fb_build_radii_points(lat, lon, radii_34, radii_64):
    """Hover targets sampled ALONG the current fix's wind-radii rings (every ~15°
    across each quadrant's arc, not just the tips), so hovering anywhere on a ring
    reports its wind threshold, quadrant, and radius (nm) from center."""
    pts = []
    try:
        if lat is None or lon is None or np.isnan(float(lat)) or np.isnan(float(lon)):
            return pts
    except Exception:
        return pts
    # quadrant -> (label, bearing range)
    quads = [("NE", 0, 90), ("SE", 90, 180), ("SW", 180, 270), ("NW", 270, 360)]
    rings = [("34-kt", radii_34, "#FFD400"), ("64-kt", radii_64, "#FF3B3B")]
    for label, radii, color in rings:
        try:
            q = radii.get(0) if isinstance(radii, dict) else None
        except Exception:
            q = None
        if q is None or len(q) < 4:       # avoid `not array` (ambiguous truth)
            continue
        for i, (qn, b0, b1) in enumerate(quads):
            try:
                r = float(q[i])
            except Exception:
                continue
            if r <= 0 or r != r:
                continue
            brg = b0
            while brg <= b1 + 0.001:
                try:
                    la, lo = _fb_dest(lat, lon, brg, r)
                    pts.append({"lon": lo, "lat": la,
                                "title": f"{label} wind radius",
                                "lines": [f"{qn} quadrant", f"{int(round(r))} nm from center"],
                                "color": color})
                except Exception:
                    pass
                brg += 15.0
    return pts

def _fb_build_obs_points(obs_lats, obs_lons):
    """Hover targets on the observed-track fixes (position readout)."""
    pts = []
    try:
        la = list(obs_lats)
        lo = list(obs_lons)
    except Exception:
        return pts
    for i in range(min(len(la), len(lo))):
        try:
            a, o = float(la[i]), float(lo[i])
            if a != a or o != o:
                continue
            pts.append({"lon": o, "lat": a, "title": "Observed fix",
                        "lines": [_fb_pos(a, o)], "color": "#FFFFFF"})
        except Exception:
            continue
    return pts

def _fb_build_line_points(ax, max_points=4000):
    """Hover targets read from an axes' own labeled Line2D artists -- used for the
    intensity chart so each model curve becomes hoverable (model name + forecast
    hour + wind). Reads the finished figure's artists, so it needs no knowledge of
    how the chart was built. Points are already in axes DATA coordinates."""
    bodies = []
    try:
        lines = ax.get_lines()
    except Exception:
        return bodies
    for ln in lines:
        try:
            label = ln.get_label() or ""
            if not label or label.startswith("_"):   # skip auto/hidden labels
                continue
            xd = list(ln.get_xdata())
            yd = list(ln.get_ydata())
            try:
                color = ln.get_color()
                if not isinstance(color, str):
                    color = mcolors.to_hex(color)
            except Exception:
                color = GLASS_ACCENT
            for x, y in zip(xd, yd):
                xf, yf = float(x), float(y)
                if xf != xf or yf != yf:
                    continue
                bodies.append({"x": xf, "y": yf, "title": label,
                               "lines": [f"F{int(round(xf)):03d}", f"{int(round(yf))} kt"],
                               "color": color})
                if len(bodies) >= max_points:
                    return bodies
        except Exception:
            continue
    return bodies

def _fb_capture_fig(fig, title, ax=None, hover_points=None, data_bodies=None):
    """Stash a live figure (as an interactive_viewer Page) instead of closing it.
    `hover_points` are GEOGRAPHIC lon/lat and get projected into `ax`'s data frame
    (the map uses PlateCarree with a non-zero central_longitude); `data_bodies` are
    already in axes data coordinates (e.g. the intensity chart's hour/wind)."""
    try:
        from interactive_viewer import Page
    except Exception:
        return
    panels = []
    if ax is not None and (hover_points or data_bodies):
        bodies = []
        for b in (data_bodies or []):
            try:
                bodies.append({"x": float(b["x"]), "y": float(b["y"]),
                               "title": b.get("title", ""),
                               "lines": b.get("lines", []),
                               "color": b.get("color", GLASS_ACCENT)})
            except Exception:
                continue
        if hover_points:
            proj = getattr(ax, "projection", None)
            for hp in hover_points:
                try:
                    lo, la = float(hp["lon"]), float(hp["lat"])
                    if proj is not None:
                        x, y = proj.transform_point(lo, la, ccrs.PlateCarree())
                    else:
                        x, y = lo, la
                    if x != x or y != y:      # NaN guard (point off the projection)
                        continue
                    bodies.append({"x": x, "y": y, "title": hp.get("title", ""),
                                   "lines": hp.get("lines", []),
                                   "color": hp.get("color", GLASS_ACCENT)})
                except Exception:
                    continue
        if bodies:
            panels.append({"ax": ax, "bodies": bodies})
    _FB_CAPTURE["figs"].append(Page(fig, title=title, panels=panels))

# Natural Earth resolution for coastlines/borders/land. '10m' is the crispest
# (best island & coast detail); drop to '50m' if first-time downloads or render
# time become an issue.
COAST_RES = '10m'

def _draw_base_features(ax, ocean_alpha=1.0):
    """Styled dark base map for when there's no satellite/imagery underlay:
    navy sea, cool-slate land, filled lakes, and a soft steel land rim. The cyan
    coastline (added later, over this) provides the crisp outline on top.

    `ocean_alpha` lets the ocean product punch through to the SST fill beneath
    (zorder 0.5) exactly like the satellite fallback does (same 0.82), so a
    failed satellite fetch doesn't leave the fill fully opaque-covered while a
    successful one shows it translucently."""
    ax.add_feature(cfeature.OCEAN.with_scale(COAST_RES), facecolor=OCEAN_COLOR, alpha=ocean_alpha, zorder=1.0)
    ax.add_feature(cfeature.LAND.with_scale(COAST_RES),
                   facecolor=LAND_COLOR, edgecolor=LAND_EDGE, linewidth=0.4, zorder=1.05)
    try:
        ax.add_feature(cfeature.LAKES.with_scale(COAST_RES),
                       facecolor=OCEAN_COLOR, edgecolor=GLASS_ACCENT, linewidth=0.5, zorder=1.1)
    except Exception:
        fb_softfail.note_current('lakes')

# --- Zoomed-in reference detail: county lines + interstates -------------------------------------
# Both are drawn ONLY when the view is a storm-scale zoom (<= this many degrees of longitude), so
# basin-wide / ensemble maps stay clean; on those the counties/roads would be an unreadable mat.
# Kept faint (low alpha, thin lines) so they read as reference under the forecast graphics.
COUNTY_ROAD_MAX_SPAN = 22.0        # deg lon; above this the layers are skipped entirely

COUNTY_LINE_COLOR = '#00BFFF'      # same accent as the state lines, but fainter (see alpha below)

ROAD_COLOR = '#E8A33D'             # muted amber for interstates -- visible on land, not garish
_US_ROAD_GEOMS = None              # lazy cache: None = untried, [] = tried & unavailable

def _get_us_road_geoms():
    """TIGER 2023 US primary roads (Interstates + US/state highways) as a cached geometry list,
    loaded once on first zoomed-in draw. Most products never zoom in far enough to need it, so it
    is NOT read at import. Returns [] (and warns once) if the shapefile is missing."""
    global _US_ROAD_GEOMS
    if _US_ROAD_GEOMS is None:
        try:
            _shp = os.path.join(fb_paths.BASE_DIR, 'shapefiles', 'tl_2023_us_primaryroads.shp')
            _US_ROAD_GEOMS = list(shpreader.Reader(_shp).geometries())
            print(f"[DEBUG] Loaded {len(_US_ROAD_GEOMS)} US primary-road geometries "
                  f"(interstates) for zoomed maps.")
        except Exception as _re:
            print(f"[DEBUG] US primary-roads shapefile unavailable ({type(_re).__name__}: {_re}); "
                  f"interstates off.")
            _US_ROAD_GEOMS = []
    return _US_ROAD_GEOMS

def draw_zoom_detail(ax):
    """County lines + interstates for storm-zoomed maps. No-op when the view is wider than
    COUNTY_ROAD_MAX_SPAN. Layered as base reference (just above states, under the gridlines and
    cone fills) so the forecast graphics always sit on top. Both are wrapped: metpy's county
    shapefile downloads on first use, and either layer is optional."""
    try:
        _x0, _x1, _y0, _y1 = ax.get_extent(crs=ccrs.PlateCarree())
    except Exception:
        return
    if abs(_x1 - _x0) > COUNTY_ROAD_MAX_SPAN:
        return
    # Counties -- the faintest layer: thin dotted, low alpha, just above the state lines.
    try:
        from metpy.plots import USCOUNTIES
        ax.add_feature(USCOUNTIES.with_scale('20m'), facecolor='none', edgecolor=COUNTY_LINE_COLOR,
                       linestyle=':', linewidth=0.3, zorder=1.97, alpha=0.28)
    except Exception as _ce:
        print(f"[DEBUG] county lines unavailable ({type(_ce).__name__}); skipping.")
    # Interstates -- bbox-filtered to the view for speed, then a thin black halo under a muted
    # amber line so they stay legible over land without competing with the cone.
    _roads = _get_us_road_geoms()
    if _roads:
        _vis = [g for g in _roads if g.bounds[2] >= _x0 and g.bounds[0] <= _x1
                and g.bounds[3] >= _y0 and g.bounds[1] <= _y1]
        if _vis:
            ax.add_geometries(_vis, ccrs.PlateCarree(), edgecolor='black', facecolor='none',
                              linewidth=1.1, zorder=2.04, alpha=0.35)
            ax.add_geometries(_vis, ccrs.PlateCarree(), edgecolor=ROAD_COLOR, facecolor='none',
                              linewidth=0.6, zorder=2.05, alpha=0.6)

# FrostByte emblem badge (replaces the old drawn FROSTBYTE banner). Point this at
# your SVG; the loader will also use a same-named .png if present, or fall back to
# the drawn banner if neither the icon nor an SVG rasterizer is available.
ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')

FROSTBYTE_ICON = os.path.join(ICON_DIR, 'frostbyte_metoc_icon.svg')

_ICON_CACHE = {}

def _city_pop_floor(span_x):
    """Minimum secondary-city TIER (thousands) to show at this view width (deg lon). Wider view
    -> higher floor -> fewer, bigger cities; a tight storm zoom shows the local towns too. Mirrors
    the zoom ladder used by sat.py's populated-place overlay, tuned a touch conservative here so
    the cone stays readable under its callouts."""
    if span_x >= 45:  return 10_000_000   # basin / continental view: majors only, no minors
    if span_x >= 28:  return 900
    if span_x >= 18:  return 450
    if span_x >= 11:  return 250
    if span_x >= 6:   return 90
    return 0                              # tight zoom: every secondary city in view

pe_stroke = [pe.withStroke(linewidth=2, foreground='black')]

def label_track_intervals(ax, fhrs, lons, lats, label_fn, color_fn,
                          interval_h=24, fontsize=6, start_h=None, stroke_lw=2.2,
                          leader=False, leader_sign=1, max_h=168.0, sink=None):
    """Place colored, black-outlined value stamps at `interval_h`-hour points
    along a track (hour 0 / the clustered common origin is skipped). label_fn(k)
    builds the stamp text (or returns None to skip); color_fn(k) returns the text
    color, so each stamp matches its line — a fixed model color for deterministic
    tracks, or the MSLP color at that point for ensemble members. No box: the
    text alone (with a halo) reads cleanly and avoids the box pile-up.

    With leader=True, each stamp is pulled off the track by a thin VERTICAL leader whose
    length grows with lead time (mirrors the cone callouts), on the side given by leader_sign
    (+1 above / -1 below) so different models separate. This unstacks the stamps in the
    converged near-storm corridor instead of piling them on the track."""
    if start_h is None:
        start_h = interval_h
    stroke = [pe.withStroke(linewidth=stroke_lw, foreground='black')]
    fhrs = np.asarray(fhrs, dtype=float)
    lons = np.asarray(lons, dtype=float)
    lats = np.asarray(lats, dtype=float)
    _mh = max(float(max_h), 1.0)
    for k in range(len(fhrs)):
        f, lo, la = fhrs[k], lons[k], lats[k]
        if not (np.isfinite(f) and np.isfinite(lo) and np.isfinite(la)):
            continue
        fi = int(round(f))
        if fi >= start_h and fi % interval_h == 0:
            txt = label_fn(k)
            if not txt:
                continue
            if sink is not None:
                # defer to the collision-aware placer: record the request instead of drawing.
                _length = 14 + (min(fi, _mh) / _mh) * 50
                sink.append({'xy': (lo, la), 'text': txt, 'color': color_fn(k),
                             'fontsize': fontsize, 'sign': (1 if leader_sign >= 0 else -1),
                             'base': _length, 'leader': True})
            elif leader:
                # vertical leader, length grows with lead time; side fixed per track so the
                # model's stamps fan out along one side instead of stacking on the corridor.
                _length = 14 + (min(fi, _mh) / _mh) * 62      # points of offset (grows with tau)
                _dy = (1 if leader_sign >= 0 else -1) * _length
                ax.annotate(txt, xy=(lo, la), xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                            xytext=(0, _dy), textcoords='offset points',
                            fontsize=fontsize, color=color_fn(k), fontweight='bold',
                            ha='center', va=('bottom' if _dy > 0 else 'top'),
                            zorder=6.3, clip_on=True, path_effects=stroke,
                            arrowprops=dict(arrowstyle='-', color=color_fn(k), lw=0.8,
                                            alpha=0.65, shrinkA=0.5, shrinkB=2.0),
                            annotation_clip=True)
            else:
                ax.text(lo, la, txt, transform=ccrs.PlateCarree(), fontsize=fontsize,
                        color=color_fn(k), fontweight='bold', ha='center', va='center',
                        zorder=6.3, clip_on=True, path_effects=stroke)

def register_label_fence(ax, geom):
    """Mark a lon/lat geometry the leader-label placer should keep callouts off (a
    watch/warning coast, a zone fill). Stored on the axes; read by
    declutter_leader_labels(avoid_land=True)."""
    if geom is None or getattr(geom, 'is_empty', True):
        return
    reg = getattr(ax, '_fb_label_fences', None)
    if reg is None:
        reg = []
        ax._fb_label_fences = reg
    reg.append(geom)


def _label_obstacles_display(ax, renderer, clip_bb):
    """Land (Natural Earth at COAST_RES) and registered fences, as shapely geometry in
    DISPLAY pixels, clipped to the axes box. Returns (land, fences), either None when
    unavailable. Projection goes through the axes' own CRS, so a dateline-recentred
    window comes out continuous."""
    try:
        from shapely.geometry import box as _sbox
        from shapely.ops import unary_union as _sunion, transform as _stransform
    except Exception:
        return None, None
    _clip = _sbox(clip_bb.x0, clip_bb.y0, clip_bb.x1, clip_bb.y1)
    _tdata = ax.transData

    def _to_disp(geoms):
        out = []
        for g in geoms:
            try:
                pg = ax.projection.project_geometry(g, ccrs.PlateCarree())
                if pg.is_empty:
                    continue
                dg = _stransform(lambda x, y, z=None: tuple(
                    np.asarray(_tdata.transform(np.column_stack([x, y]))).T), pg)
                dg = dg.intersection(_clip)
                if not dg.is_empty:
                    out.append(dg.simplify(0.8))
            except Exception:
                continue
        if not out:
            return None
        try:
            return _sunion(out)
        except Exception:
            return None

    land = None
    try:
        x0, x1, y0, y1 = ax.get_extent(crs=ccrs.PlateCarree())
        _land_feat = cfeature.NaturalEarthFeature('physical', 'land', COAST_RES)
        _geoms = list(_land_feat.intersecting_geometries((x0 - 1, x1 + 1, y0 - 1, y1 + 1)))
        land = _to_disp(_geoms)
    except Exception as e:
        print(f"[DEBUG] declutter: land fence unavailable ({type(e).__name__}); labels may sit on land.")
    fences = None
    _fg = getattr(ax, '_fb_label_fences', None)
    if _fg:
        fences = _to_disp(_fg)
        if fences is not None:
            fences = fences.buffer(4.0)   # a coast LINE has no area: give it a rim
    return land, fences


def declutter_leader_labels(ax, fig, requests, pad_px=2.0, text_pe=None, avoid_land=False):
    """Place value callouts, each tethered to its data point by a thin leader, so they dodge
    everything already on the map.

    HARD obstacles (a callout goes on one only if nothing else is left): every text already
    on the axes, every callout's own marker (all request anchors, not just its own), the
    leaders of callouts already placed, and -- the other way round -- a leader that would
    cut through a callout already placed.

    SOFT obstacles (with avoid_land=True): land and the registered watch/warning fences
    (register_label_fence). Soft because a landfalling track has NO water to put a label
    on. Land counts only for a point that is itself over water: there any touch of land
    (label or leader) costs a flat fee on top of the area, so a callout will not park on
    Oahu when open water is a few points further out. A point already inland (China,
    Texas) places as if there were no land at all -- the fences still count.

    Candidates (vertical both sides, diagonals, sideways) are tried nearest-first, with
    anything ALONG the local track axis made to look farther than it is, so callouts sit
    perpendicular to the track (above/below an east-west track, beside a north-south
    one), plus a small head start for vertical and for the preferred side. The first candidate clear
    of EVERYTHING wins outright; otherwise the cheapest one does.

    request keys: xy=(lon,lat), text, color, fontsize; optional sign(+1 up/-1 down preferred),
                  base(starting leader length in pts), leader(bool), zorder."""
    if not requests:
        return
    from matplotlib.transforms import Bbox
    def _pad(bb, px=pad_px):
        return Bbox.from_extents(bb.x0 - px, bb.y0 - px, bb.x1 + px, bb.y1 + px)
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception as e:
        renderer = None
        print(f"[DEBUG] declutter: renderer unavailable ({e}); placing at preferred offsets.")
    occupied = []
    if renderer is not None:
        for t in ax.texts:
            try:
                bb = t.get_window_extent(renderer)
                # A framed label (the consensus note) fences off its FRAME, not just its
                # glyphs: Text.get_window_extent stops at the text, so a callout was free
                # to tuck under the note's rim and padding.
                _fp = t.get_bbox_patch()
                if _fp is not None:
                    try:
                        bb = Bbox.union([bb, _fp.get_window_extent(renderer)])
                    except Exception:
                        pass
                if bb.width > 1 and bb.height > 1:
                    occupied.append(_pad(bb))
            except Exception:
                pass
    tr = ccrs.PlateCarree()._as_mpl_transform(ax)
    _px_per_pt = fig.dpi / 72.0

    # KEEP EVERY LABEL ON THE MAP.
    #
    # The candidate ladder below reaches 250 pt -- three and a half inches -- and a
    # placement past the frame was never rejected: the axes CLIPS the text, but
    # get_window_extent still reports the full, unclipped box. So the placer booked
    # space the reader never sees, the visible half of the label was free to sit on
    # top of the next callout, and the ones that ran off the top edge were sliced in
    # two. Bounding the search to the frame's inside is what makes the overlap test
    # mean what it says.
    try:
        _ax_bb = ax.get_window_extent(renderer) if renderer is not None else None
    except Exception:
        _ax_bb = None
    if _ax_bb is not None:
        _in = 3.0                       # hold the label off the frame's own rim
        _ax_bb = Bbox.from_extents(_ax_bb.x0 + _in, _ax_bb.y0 + _in,
                                   _ax_bb.x1 - _in, _ax_bb.y1 - _in)

    # Every callout's marker is a hard obstacle for EVERY callout: a label parked on
    # the next point's category dot hides the dot.
    markers = []
    _mr = 8.0 * _px_per_pt
    for r in requests:            # index-aligned with requests (None = off-frame)
        _mb = None
        try:
            _mx, _my = tr.transform(r['xy'])
            if np.isfinite(_mx) and np.isfinite(_my):
                _mb = Bbox.from_extents(_mx - _mr, _my - _mr, _mx + _mr, _my + _mr)
        except Exception:
            pass
        markers.append(_mb)
    # ...and so is every OTHER scatter marker already down (observed-track fixes, the
    # current-position dot): a callout on the best-track dots hides the storm's history.
    _others = []
    _sr = 5.0 * _px_per_pt
    for _coll in ax.collections:
        if type(_coll).__name__ != 'PathCollection':
            continue
        try:
            _offs = _coll.get_offset_transform().transform(_coll.get_offsets())
        except Exception:
            continue
        for _ox, _oy in np.asarray(_offs, dtype=float).reshape(-1, 2):
            if np.isfinite(_ox) and np.isfinite(_oy) and (
                    _ax_bb is None or (_ax_bb.x0 <= _ox <= _ax_bb.x1 and _ax_bb.y0 <= _oy <= _ax_bb.y1)):
                _others.append(Bbox.from_extents(_ox - _sr, _oy - _sr, _ox + _sr, _oy + _sr))

    land = fences = None
    _shp = None
    if avoid_land and renderer is not None and _ax_bb is not None:
        land, fences = _label_obstacles_display(ax, renderer, _ax_bb)
    try:
        from shapely.geometry import box as _sbox, LineString as _SLine, Point as _SPt
        from shapely.prepared import prep as _sprep
        _shp = (_sbox, _SLine, _SPt)
        _land_p = _sprep(land) if land is not None else None
        _fence_p = _sprep(fences) if fences is not None else None
    except Exception:
        _land_p = _fence_p = None
    leaders = []          # placed leaders, display-space LineStrings (buffered)
    leader_lines = []     # the same leaders, unbuffered, for the crossing test
    placed_boxes = []     # placed callout boxes, for the leader-crossing test
    _LAND_TOUCH = (30.0 * _px_per_pt) ** 2   # flat fee for touching land at all: a 30x30 pt patch

    def _inside(bb):
        return _ax_bb is None or (bb.x0 >= _ax_bb.x0 and bb.x1 <= _ax_bb.x1
                                  and bb.y0 >= _ax_bb.y0 and bb.y1 <= _ax_bb.y1)

    def _boxes_overlap(bb, boxes):
        _tot = 0.0
        for o in boxes:
            _w = min(bb.x1, o.x1) - max(bb.x0, o.x0)
            _h = min(bb.y1, o.y1) - max(bb.y0, o.y0)
            if _w > 0 and _h > 0:
                _tot += _w * _h
        return _tot

    def _leader_line(anchor, bb):
        """Display-space leader from the anchor to the nearest point of the label box --
        what the drawn leader (shrinkB into the text) visibly covers."""
        ax_, ay_ = anchor
        cx = min(max(ax_, bb.x0), bb.x1)
        cy = min(max(ay_, bb.y0), bb.y1)
        return (ax_, ay_, cx, cy)

    def _cost(bb, anchor, own_marker, land_counts=True, dots=None):
        """(clear, cost). Hard hits dominate; land is soft; a longer leader costs a
        little so the nearest good spot wins among equals."""
        hard = _boxes_overlap(bb, occupied)
        hard += _boxes_overlap(bb, [m for m in markers if m is not None and m is not own_marker])
        hard += _boxes_overlap(bb, _others) if _others else 0.0
        soft = 0.0
        if _shp is not None:
            _b = _shp[0](bb.x0, bb.y0, bb.x1, bb.y1)
            for L in leaders:
                if L.intersects(_b):
                    hard += L.intersection(_b).area
            ax_, ay_, cx, cy = _leader_line(anchor, bb)
            _own = _shp[1]([(ax_, ay_), (cx, cy)]) if (cx, cy) != (ax_, ay_) else None
            if _own is not None:
                # Only the leader's run AWAY from its own point counts: in a stalled
                # cluster (three points 0.4 deg apart) every leader has to leave past a
                # neighbour's dot, and that unavoidable first nick sent the current-fix
                # label clear across the map.
                try:
                    _own = _own.difference(_shp[2](ax_, ay_).buffer(12.0 * _px_per_pt))
                except Exception:
                    pass
            if _own is not None and not _own.is_empty:
                # A leader through another point's dot, or across another leader, reads
                # as the wrong tether -- on a tight track (Texas, north-south) the
                # vertical leaders ran through two markers each.
                if dots is not None and dots.intersects(_own):
                    hard += 8.0 * dots.intersection(_own).length * _px_per_pt
                for _ol in leader_lines:
                    if _own.intersects(_ol):
                        hard += 40.0 * _px_per_pt ** 2
                for pb in placed_boxes:
                    _pb = _shp[0](pb.x0, pb.y0, pb.x1, pb.y1)
                    if _own.intersects(_pb):
                        hard += 6.0 * _own.intersection(_pb).length * _px_per_pt
                # A leader across an island hides it as surely as a label does (the
                # 25/21Z leader that ran straight up the Big Island's warning coast).
                if land_counts and _land_p is not None and _land_p.intersects(_own):
                    soft += 0.5 * _LAND_TOUCH + 40.0 * land.intersection(_own).length
                if _fence_p is not None and _fence_p.intersects(_own):
                    soft += 1.5 * _LAND_TOUCH + 120.0 * fences.intersection(_own).length
            if land_counts and _land_p is not None and _land_p.intersects(_b):
                soft += _LAND_TOUCH + land.intersection(_b).area
            if _fence_p is not None and _fence_p.intersects(_b):
                soft += 3.0 * _LAND_TOUCH + 3.0 * fences.intersection(_b).area
        clear = hard <= 0.0 and soft <= 0.0
        _dist = math.hypot(bb.x0 + bb.width / 2 - anchor[0], bb.y0 + bb.height / 2 - anchor[1])
        _cost.last = (hard, soft, _dist)
        return clear, 60.0 * hard + soft + 20.0 * _dist

    def _lengths(base):
        """Leader lengths to try, nearest-the-preferred first: the requested length,
        then alternately longer and SHORTER.

        The old ladder only ever grew -- `range(b, b + 250)`. `base` reaches 150 pt so
        the long-range points fan out, and on a map barely twice that tall EVERY
        candidate for a mid-track point was a throw clean past the frame. It had
        nowhere legal to go, so it went off the top edge and the axes sliced it in
        half. Being allowed to pull IN is what gives it somewhere to land."""
        b = int(base)
        out = [b]
        for d in range(16, 252, 16):
            out.append(b + d)
            if b - d >= 12:                 # never let the label sit on its own marker
                out.append(b - d)
        return out

    # Local TRACK AXIS at every point, from its nearest distinct neighbours (display
    # space): callouts belong PERPENDICULAR to the track. An east-west track wants them
    # above/below (vertical leaders); a north-south one (a landfall up Texas) wants them
    # beside it -- trying vertical first there stacked the labels along the track and
    # threaded each leader through the next point's dot.
    _anch = []
    for r in requests:
        try:
            _a = tuple(float(v) for v in tr.transform(r['xy']))
        except Exception:
            _a = (float('nan'), float('nan'))
        _anch.append(_a)
    _anch_a = np.asarray(_anch, dtype=float)

    def _track_axis(i):
        p0 = _anch_a[i]
        if not np.all(np.isfinite(p0)):
            return (1.0, 0.0)
        d = np.hypot(*(_anch_a - p0).T)
        # Neighbours at least ~30 pt off: inside a stalled cluster (NOLO's first three
        # points sit 0.4 deg apart, stacked north-south) the nearest ones give the
        # cluster's shape, not the track's.
        ok = np.isfinite(d) & (d > 30.0 * _px_per_pt)
        if not ok.any():
            ok = np.isfinite(d) & (d > 4.0 * _px_per_pt)
        if not ok.any():
            return (1.0, 0.0)
        idx = np.argsort(np.where(ok, d, np.inf))[:3]
        idx = [j for j in idx if ok[j]]
        pts = np.vstack([p0] + [_anch_a[j] for j in idx])
        if len(pts) < 2:
            return (1.0, 0.0)
        c = pts - pts.mean(axis=0)
        w, v = np.linalg.eigh(c.T @ c)
        ux, uy = v[:, int(np.argmax(w))]
        n = math.hypot(ux, uy)
        return (ux / n, uy / n) if n > 0 else (1.0, 0.0)

    def _cands(sign, base, axis=(1.0, 0.0)):
        c = []
        # vertical, preferred side then the other
        for L in _lengths(base):
            c.append((0, sign * L, 'center'))
            c.append((0, -sign * L, 'center'))
        # diagonals at widening horizontal offsets
        for dx in (28, -28, 52, -52, 84, -84, 120, -120, 170, -170):
            ha = 'left' if dx > 0 else 'right'
            for L in _lengths(base):
                c.append((dx, sign * L, ha))
                c.append((dx, -sign * L, ha))
        # sideways, level with the point: what an inland or boxed-in point often needs
        for dx in (22, -22, 48, -48, 90, -90):
            c.append((dx, 0, 'left' if dx > 0 else 'right'))
        # Nearest first. Trying EVERY vertical length before any diagonal meant a clear
        # vertical 100 pt away beat a clear diagonal at 30 -- the long leaders. Vertical
        # and the preferred side still win ties (a small head start each).
        def _pref(cand):
            dx, dy, _ha = cand
            L = math.hypot(dx, dy)
            _along = abs(dx * axis[0] + dy * axis[1]) / L if L > 0 else 0.0
            return (L * (1.0 + 0.9 * _along) + (0.0 if dx == 0 else 6.0)
                    + (0.0 if dy * sign > 0 else 8.0))
        c.sort(key=_pref)
        return c

    for ri, r in enumerate(requests):
        lon, lat = r['xy']
        sign = 1 if r.get('sign', 1) >= 0 else -1
        base = float(r.get('base', 30))
        leader = r.get('leader', True)
        zo = r.get('zorder', 6.3)
        try:
            anchor = tuple(tr.transform((lon, lat)))
        except Exception:
            anchor = (0.0, 0.0)
        own_marker = markers[ri]
        # Land only counts for a point OVER WATER. A point already inland has nowhere
        # better to put its words: steering them to the sea only dragged long leaders
        # across the coast (tested over Guangdong and Texas).
        _dots = None
        if _shp is not None:
            try:
                from shapely.ops import unary_union as _sunion
                from shapely.prepared import prep as _sprep2
                _db = [m for m in markers if m is not None and m is not own_marker] + _others
                # the leader starts ON its own marker: skip anything under the anchor itself
                _db = [d for d in _db if not (d.x0 <= anchor[0] <= d.x1 and d.y0 <= anchor[1] <= d.y1)]
                if _db:
                    _dg = _sunion([_shp[0](d.x0, d.y0, d.x1, d.y1) for d in _db])
                    _dots = type('_D', (), {'intersects': _sprep2(_dg).intersects,
                                            'intersection': _dg.intersection})()
            except Exception:
                _dots = None
        _land_counts = True
        if _land_p is not None:
            try:
                from shapely.geometry import Point as _SPoint
                _land_counts = not _land_p.contains(_SPoint(anchor))
            except Exception:
                pass
        # Text ONLY (no arrow): an annotation's window extent otherwise swallows the whole leader
        # line, inflating every box and causing false overlaps. We add the leader separately once
        # the text has found a clear spot.
        ann = ax.annotate(
            r['text'], xy=(lon, lat), xycoords=tr,
            xytext=(0, sign * base), textcoords='offset points',
            fontsize=r['fontsize'], color=r['color'], fontweight='bold',
            ha='center', va=('bottom' if sign > 0 else 'top'), multialignment='center',
            zorder=zo, clip_on=True, path_effects=text_pe, annotation_clip=True)
        final = (0, sign * base)

        def _set(dx, dy, ha):
            ann.set_position((dx, dy))
            ann.set_ha(ha)
            ann.set_va('bottom' if dy > 0 else ('top' if dy < 0 else 'center'))

        if renderer is not None:
            best = None      # (cost, (dx, dy, ha), bb) -- least-bad on-map spot
            _won = None
            for (dx, dy, ha) in _cands(sign, base, _track_axis(ri)):
                _set(dx, dy, ha)
                try:
                    bb = _pad(ann.get_window_extent(renderer))
                except Exception:
                    _won = ((dx, dy, ha), None)
                    break
                if not _inside(bb):
                    continue          # off the map: it would only be clipped
                clear, cost = _cost(bb, anchor, own_marker, _land_counts, _dots)
                if clear:
                    _won = ((dx, dy, ha), bb)
                    break
                if best is None or cost < best[0]:
                    best = (cost, (dx, dy, ha), bb)
                    _best_parts = _cost.last
            if _won is None and best is not None:
                _won = (best[1], best[2])
            if _won is None:
                _won = ((0, sign * base, 'center'), None)   # taller than the frame: leave it home
            if os.environ.get('FB_DECLUTTER_DEBUG'):     # tuning aid: where each callout went, and why
                print(f"[declutter] {r['text'].splitlines()[0]:>8} "
                      f"{'least-bad' if best is not None and _won[0] == best[1] and _won[1] is best[2] else 'clear'} "
                      f"-> {_won[0]}  (hard, soft, dist) of cheapest miss = {_best_parts if best else None}")
            (dx, dy, ha), bb = _won
            _set(dx, dy, ha)
            final = (dx, dy)
            if bb is None:
                try:
                    bb = _pad(ann.get_window_extent(renderer))
                except Exception:
                    bb = None
            if bb is not None:
                occupied.append(bb)
                placed_boxes.append(bb)
                if leader and _shp is not None:
                    ax_, ay_, cx, cy = _leader_line(anchor, bb)
                    if (cx, cy) != (ax_, ay_):
                        _ln = _shp[1]([(ax_, ay_), (cx, cy)])
                        leader_lines.append(_ln)
                        leaders.append(_ln.buffer(2.0 * _px_per_pt))
        # draw the leader from the data point to wherever the label ended up
        if leader:
            if r.get('leader_dashed_blue'):
                # Cone-callout style: dashed blue leader wrapped in a thin black outline.
                # Made deliberately BOLD (1.9-px blue in a 3.2-px black stroke) -- at map
                # scale a 1.1-px line was swamped by its own outline and read as a faint
                # gray hair, which is why the dashes weren't visible.
                _lkw = dict(arrowstyle='-', color='#33B5FF', lw=1.9, alpha=1.0,
                            linestyle=(0, (5, 3)), shrinkA=1.0, shrinkB=3.0,
                            path_effects=[pe.withStroke(linewidth=3.2, foreground='black'),
                                          pe.Normal()])
            else:
                _lkw = dict(arrowstyle='-', color=r['color'], lw=0.9,
                            alpha=0.75, shrinkA=1.0, shrinkB=3.0)
            ax.annotate('', xy=(lon, lat), xycoords=tr,
                        xytext=final, textcoords='offset points',
                        arrowprops=_lkw,
                        zorder=zo - 0.05, annotation_clip=True)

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

def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None):
    """Place the square FrostByte emblem with its right edge at x_right and its
    bottom at y_bottom (figure fractions), kept square in inches and sized to
    `size_frac` of the figure height. Returns the badge's left x for layout, or
    None if the icon couldn't be loaded."""
    if fb_banner.banner_enabled():
        # The banner carries the emblem in its bezel; draw nothing here, but
        # return the x the caller's layout math expects so the title plate's
        # width cap (and the legacy-fallback branch) behave unchanged.
        fig_w_in, fig_h_in = fig.get_size_inches()
        return x_right - (size_frac * fig_h_in) / fig_w_in

    if icon is None:
        icon = load_badge_icon()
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
    """Draw the FrostByte gradient banner with a white rounded rim. The blue
    gradient is clipped to the rim so there's no blue border around the white
    line; everything outside the rim is transparent (shows the map underneath)."""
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
    if fb_banner.banner_enabled():
        # House header: the two-tier banner replaces the plate. main_text's last
        # line and `accent_text` are the qualifier/valid-time rows the plate used
        # to stack, so they become the banner's sub-bar.
        _lines = [l for l in str(main_text).split('\n') if l.strip()]
        _title = _lines[0] if _lines else str(main_text)
        _sub = '  ·  '.join([l for l in _lines[1:]] + ([accent_text] if accent_text else []))
        fb_banner.draw_top_banner(fig, _title, _sub or None, split=not _sub)
        return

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

def style_glass_legend(legend, alpha=0.85):
    """Give a legend the FrostByte blue-glass theme: dark GLASS_FILL fill + cyan
    GLASS_ACCENT rim at 2pt, matching the title plate. Keeps matplotlib's rounded
    (fancybox) corners. Call after the legend is created."""
    if legend is None:
        return legend
    fr = legend.get_frame()
    fr.set_facecolor(GLASS_FILL)
    fr.set_edgecolor(GLASS_ACCENT)
    fr.set_linewidth(2.0)
    fr.set_alpha(alpha)
    return legend

def synoptic_floor(dt):
    """Floor a UTC datetime to the most recent 6-hourly synoptic cycle (00/06/12/18Z).
    Models and JTWC warnings initialize on that schedule, so this turns a wall-clock or
    slightly-off timestamp into the actual init hour the product was built from."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    return dt.replace(hour=(dt.hour // 6) * 6, minute=0, second=0, microsecond=0)

# NHC/CPHC reference their advisory times to the storm's REGIONAL zone (Atlantic ->
# Eastern, E-Pac -> Pacific, Central-Pac -> Hawaii), while JTWC (WPac) is Zulu-native.
# NHC issues the full advisory package every 6 h at 0300/0900/1500/2100 UTC (intermediate
# advisories every 3 h at 0000/0600/1200/1800 UTC when US coastal watches/warnings are up).
_ADVISORY_TZ = {'AL': 'America/New_York', 'EP': 'America/Los_Angeles',
                'CP': 'Pacific/Honolulu'}

_OFFICE_NAME = {'CPHC': 'Central Pacific Hurricane Center  Honolulu, HI',
                'NHC': 'National Hurricane Center  Miami, FL'}

def cone_office_credit(office_name):
    """The cone chart's office-credit line -- names the issuing office as the
    DATA the chart is built from, not its author.

    The centerline and cone polygon are the office's official forecast, but
    everything else on the chart -- wind-radii drawn in a convention borrowed
    from the OTHER agency, the 34-kt wind risk zone, watches/warnings, county
    detail -- is FrostByte's own composite. A bare office name (what this line
    used to be: 'National Hurricane Center Miami, FL') reads as if that office
    had made the whole product, which it didn't (Evan, 2026-09-22). The
    chart's own byline rides the minimal look's brand row instead -- see
    fb_banner.LITE_BRAND -- so this line stays a plain data credit."""
    return f'Data: {office_name}'

def _advisory_office(storm_id, pub_adv=None):
    """'CPHC' or 'NHC' -- who is responsible for this storm's advisories RIGHT NOW.

    Prefers what the bulletin said about itself (parse_nhc_tcp -> 'office'); falls back to
    the ATCF prefix, which is right for every storm that never changes hands."""
    off = (pub_adv or {}).get('office')
    return off if off in _OFFICE_NAME else ('CPHC' if str(storm_id)[:2].upper() == 'CP' else 'NHC')

def _advisory_valid_str(disp_utc, storm_id, tz_abbr=None):
    """The advisory's OWN valid time as a display string, for the cone title/footer -- NOT
    the render wall-clock. `tz_abbr` is the zone the bulletin stamped itself with (from
    parse_nhc_tcp); given one, the time is shown in exactly that zone. Without one the
    storm's basin picks the zone and zoneinfo supplies the DST abbreviation (EDT/EST,
    PDT/PST, HST-no-DST) for that date; JTWC (WPac) stays UTC/Zulu. `disp_utc` is the parsed
    advisory DTG (UTC datetime); '' if None.
    e.g. 0300Z -> '8:00 PM PDT Fri Jul 17 2026 (0300 UTC)' for an E-Pac storm."""
    if disp_utc is None:
        return ''
    if disp_utc.tzinfo is None:
        disp_utc = disp_utc.replace(tzinfo=timezone.utc)
    _utc = disp_utc.strftime('%H%M UTC %a %b %d %Y')
    _abbr = str(tz_abbr or '').upper()
    _off = _TCP_TZ_TO_UTC.get(_abbr)
    if _off:                                                 # the advisory's own zone
        _loc = disp_utc - timedelta(hours=_off)
        _h = _loc.strftime('%I').lstrip('0') or '12'
        return (f"{_h}:{_loc.strftime('%M %p')} {_abbr} {_loc.strftime('%a %b %d %Y')} "
                f"({disp_utc.strftime('%H%M UTC')})")
    if _off == 0:                                            # advisory stamped in UTC/Zulu
        return _utc
    _zone = _ADVISORY_TZ.get(str(storm_id)[:2].upper())       # no stamp -> fall back to basin
    if not _zone:
        return _utc                                          # JTWC / WPac -> Zulu only
    try:
        from zoneinfo import ZoneInfo
        loc = disp_utc.astimezone(ZoneInfo(_zone))
        _h = loc.strftime('%I').lstrip('0') or '12'          # 12-hour, no leading zero
        return f"{_h}:{loc.strftime('%M %p %Z %a %b %d %Y')} ({disp_utc.strftime('%H%M UTC')})"
    except Exception:
        return _utc                                          # zoneinfo/tzdata missing -> UTC

# Which advisory a finished product was actually BUILT from, recorded beside it.
#
# The background rota (fb_trop_auto) judges freshness by file mtime, and an mtime cannot
# see content. While Lowell was frozen on advisory 11 the tracker was faithfully rebuilt
# every three hours and the Tropical panel reported "all current" every time -- truthfully,
# about the FILE. A product quoting a superseded bulletin is stale however new its mtime
# is, so the cone drops a one-line stamp naming the advisory it drew and the rota compares
# that against the advisory NHC/CPHC currently has out.
#
# Written next to the image so it travels with the product and a wiped output tree takes
# its stamps with it. One file per storm per basin folder, overwritten each run: the
# question is only ever "what does the newest one say". Never fatal -- the picture is saved
# and reported before this runs, and a rota that cannot read a stamp simply falls back to
# the mtime rule it used before.
def write_advisory_stamp(output_dir, storm_id, adv_nr, office=None, adv_time=None,
                         consensus=False):
    """Record the advisory this product was built from. Returns the path, or None.

    `consensus` marks a cone drawn as FrostByte's consensus stand-in while that advisory's
    official forecast was not to be had; the planner treats such a stamp as stale, so the
    official cone is built when it posts rather than a refresh window later.

    The format belongs to fb_trop_auto, which is what reads it back -- one definition,
    so a stamp this writes and a stamp the planner expects cannot drift apart. A tree
    without that module still renders; it just gets no stamp, which is the same
    fall-back-to-mtime the planner already handles."""
    try:
        import fb_trop_auto
    except ImportError:
        return None
    path = fb_trop_auto.write_advisory_stamp(output_dir, storm_id, adv_nr,
                                             office=office, adv_time=adv_time,
                                             consensus=consensus)
    print(f"[DEBUG] Advisory stamp: {storm_id} built from advisory {adv_nr}"
          f"{' (' + office + ')' if office else ''}"
          f"{' as a consensus stand-in' if consensus else ''}." if path
          else f"[DEBUG] Advisory stamp not written for {storm_id}.")
    return path


# An invest is nobody's depression, storm or hurricane: it is an area being watched, and
# no office is advising on it. The titles used to classify one off its winds like any
# warned system -- "Tropical Depression INVEST", "Tropical Storm INVEST" at 34 kt -- on
# every guidance, ensemble, ocean and intensity chart, which the auto-build now makes
# without a click. The letter each basin's invests are designated with, where the id says
# it: an Indian Ocean invest is A or B and a Southern Hemisphere one S or P by where it
# formed, which the id does not carry.
_INVEST_LETTER = {'AL': 'L', 'EP': 'E', 'CP': 'C', 'WP': 'W'}


def invest_label(storm_id, storm_name=None):
    """'INVEST 98L' for an invest ('INVEST' where the id carries no letter), None for a
    warned system. The number decides: 90-99 is an invest, and 01-89 is a system an office
    is warning on even while its deck still carries the name INVEST, as a new depression's
    often does. Only an id that does not parse falls back on the name."""
    m = re.match(r'^([A-Za-z]{2})(\d{2})\d{4}$', str(storm_id or '').strip())
    if m is None:
        return "INVEST" if str(storm_name or '').strip().upper() == 'INVEST' else None
    if not 90 <= int(m.group(2)) <= 99:
        return None
    letter = _INVEST_LETTER.get(m.group(1).upper())
    return f"INVEST {m.group(2)}{letter}" if letter else "INVEST"


def invest_parts(label):
    """(storm_type, storm_name) for the products that print '<type> <name> (<id>)' --
    ('INVEST', '98L') -- from invest_label's answer."""
    head, _, tag = str(label).partition(' ')
    return head, tag

def _dtg_to_dt(ddhhmm, ref=None):
    """Parse a JTWC 'DDHHMM' day-hour-minute group into the UTC datetime closest to ref
    (handles month/year rollover without needing them in the string)."""
    ref = ref or datetime.now(timezone.utc)
    try:
        dd, hh, mm = int(ddhhmm[0:2]), int(ddhhmm[2:4]), int(ddhhmm[4:6])
    except Exception:
        return None
    best = None
    for dmo in (0, -1, 1):
        yr, mo = ref.year, ref.month + dmo
        if mo < 1: mo += 12; yr -= 1
        elif mo > 12: mo -= 12; yr += 1
        try:
            cand = datetime(yr, mo, dd, hh % 24, mm % 60, tzinfo=timezone.utc)
        except ValueError:
            continue
        if best is None or abs((cand - ref).total_seconds()) < abs((best - ref).total_seconds()):
            best = cand
    return best

# NHC/CPHC rotate each basin's advisory text through five fixed product slots, and a slot
# KEEPS serving its last bulletin until a new storm claims it -- so a storm's DEAD page can
# sit in one slot for weeks while its live advisory is issued from another. Two rules follow:
#
#   * SCAN EVERY SLOT AND TAKE THE FRESHEST. Returning the first slot whose body carried the
#     storm id froze Lowell (EP122026) on advisory 11 -- MIATCPEP2, 30 Aug, the last bulletin
#     NHC issued before handing the storm off -- while advisory 29 sat live in slot 4. Four
#     days of every title, cone gate and freshness oracle quoting a dead bulletin.
#   * SCAN BOTH PACIFIC OFFICES' PREFIXES. A storm keeps its ATCF id when it crosses 140W,
#     but CPHC (HFO...CP...) takes over issuing for it -- so an 'EP' id is served from the CP
#     slots for the rest of its life, and a CP id can appear in the EP slots.
#
# Freshness = the advisory number, which only ever climbs for a given storm; an intermediate
# advisory's letter ('11A') sorts after its parent ('11'). A matching page whose number won't
# parse sorts last, but is still returned if nothing better matched.
# The intermediate/special letter is written flush against the number ('ADVISORY NUMBER
# 11A'); allowing space between them would swallow the 'N' of the 'NWS ...' line that
# follows a plain number, and sort a real '11A' BEHIND its own parent advisory.
_ADV_NR_RE = re.compile(r'ADVISORY\s+NUMBER\s+(\d+)([A-Z]?)\b')

# Both fetchers below are called several times per plot (reconcile oracle, TCM->OFCL
# synthesis, header stamp, current-conditions stamp) and each call now sweeps up to ten
# slots. Memoize the sweep for far less than one advisory cycle so the extra breadth costs
# one scan per run, not one per call site.
_NHC_TEXT_MEMO = {}          # (kind, storm_id) -> (fetched_utc, text|None)

_NHC_TEXT_TTL = 180.0        # seconds; the advisory cycle is 6 h (3 h with intermediates)

def _adv_sort_key(text):
    """(number, letter) of the advisory a product page is serving, for picking the freshest.

    (-1, '') when the number can't be read, so any page we CAN date beats one we can't."""
    m = _ADV_NR_RE.search((text or '').upper())
    return (int(m.group(1)), m.group(2)) if m else (-1, '')

def _fetch_nhc_product(storm_id, kind, timeout=10):
    """Freshest NHC/CPHC text product of `kind` ('TCM' or 'TCP') for this storm, or None.

    Slots are named {office}TC{M|P}{basin}{1..5}; a page counts as this storm's only if its
    body carries the full ATCF id (e.g. 'EP122026'), which is printed on the bulletin's
    header line. See the block comment above for why every slot is swept."""
    b = storm_id[:2].upper()
    offices = {
        'AL': (('MIA', 'AT'),),
        'EP': (('MIA', 'EP'), ('HFO', 'CP')),
        'CP': (('MIA', 'CP'), ('HFO', 'CP'), ('MIA', 'EP')),
    }.get(b)
    if not offices:
        return None

    memo_key = (kind, storm_id.upper())
    _now = datetime.now(timezone.utc)
    _hit = _NHC_TEXT_MEMO.get(memo_key)
    if _hit and (_now - _hit[0]).total_seconds() < _NHC_TEXT_TTL:
        return _hit[1]

    sess = requests.Session()
    sess.headers.update({'User-Agent': 'Mozilla/5.0 FrostByte/1.0'})
    cb = int(_now.timestamp())   # cache-buster (NHC pages cache hard)
    want = storm_id.upper()
    best = best_key = best_slot = None
    seen = []
    for office, basin in offices:
        for i in range(1, 6):
            slot = f"{office}{kind}{basin}{i}"
            try:
                r = sess.get(f"https://www.nhc.noaa.gov/text/{slot}.shtml?v={cb}", timeout=timeout)
            except Exception:
                continue
            if r.status_code != 200 or want not in r.text.upper():
                continue
            key = _adv_sort_key(r.text)
            seen.append((slot, key))
            if best_key is None or key > best_key:
                best, best_key, best_slot = r.text, key, slot

    label = 'TCM (forecast/advisory)' if kind == 'TCM' else 'TCP (public advisory)'
    if best is None:
        print(f"[DEBUG] No NHC/CPHC {label} slot is serving {storm_id}.")
    else:
        # Name the slots left holding an OLDER bulletin -- the exact trap this scan exists to
        # clear. A slot repeating the WINNING number is just the other office's copy, not stale.
        stale = [f"{s}#{k[0]}{k[1]}" for s, k in seen if k < best_key]
        note = f" (older copies still posted in {', '.join(stale)})" if stale else ""
        print(f"[DEBUG] NHC/CPHC {label} for {storm_id}: slot {best_slot}, "
              f"advisory #{best_key[0]}{best_key[1]}{note}.")
    _NHC_TEXT_MEMO[memo_key] = (_now, best)
    return best

def fetch_nhc_tcm(storm_id, timeout=10):
    """Fetch the latest NHC/CPHC Forecast/Advisory (TCM) TEXT for this storm, or None.

    The TCM is the 6-hourly product the cone track is built from; it only ever updates on
    the 0300/0900/1500/2100 UTC synoptic cycle."""
    return _fetch_nhc_product(storm_id, 'TCM', timeout=timeout)

def fetch_nhc_tcp(storm_id, timeout=10):
    """Fetch the latest NHC/CPHC Public Advisory (TCP) TEXT for this storm, or None.

    The TCP is the product that carries INTERMEDIATE and SPECIAL advisories -- the
    2 AM / 8 AM (etc.) bulletins issued between the 6-hourly Forecast/Advisories when
    watches/warnings are in effect. Its number carries a letter ('5A') and its issuance
    time is the intermediate time, so it is the freshest official statement available."""
    return _fetch_nhc_product(storm_id, 'TCP', timeout=timeout)

# Local-time -> UTC offsets for the timezones NHC/CPHC stamp on public advisories. The
# advisory text prints its LOCAL issuance time ('200 AM EDT Mon Jul 20 2026'); the number is
# how many hours to ADD to that local time to get UTC (EDT is UTC-4, so +4).
_TCP_TZ_TO_UTC = {
    'AST': 4, 'ADT': 3, 'EST': 5, 'EDT': 4, 'CST': 6, 'CDT': 5,
    'MST': 7, 'MDT': 6, 'PST': 8, 'PDT': 7, 'HST': 10, 'HDT': 9,
    'GMT': 0, 'UTC': 0, 'ZULU': 0, 'Z': 0,
    # Eastern Atlantic: NHC stamps a storm near the Cabo Verde Islands in their zone
    # (Gonzalo AL072026 adv 8, '800 PM CVT'). Unknown here, the advisory time came back
    # None and took the cycle reconcile + the fix's valid time down with it: the chart
    # drew the stale 12Z OFCL behind a 21Z fix, hooking the line backward.
    'CVT': 1, 'AZOT': 1, 'AZOST': 0,
}

# --- HELPER FUNCTIONS ---
_KML_NUM = r'[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?'

_KML_PAIR_RE = re.compile(rf'({_KML_NUM})\s*,\s*({_KML_NUM})(?:\s*,\s*{_KML_NUM})?')

def _kmz_coords(text):
    """Parse a KML <coordinates> blob into [(lon,lat),...]. Regex tuple extraction, so it
    survives every layout advisory generators emit: packed 'lon,lat,alt lon,lat,alt',
    comma-space 'lon, lat, alt', newline-separated tuples, pairs without altitude, etc.
    The old whitespace-split parser shattered comma-space tuples into fragments, producing
    a PARTIAL ring that matplotlib closed with a straight chord -- the mangled-cone bug."""
    out = []
    if not text:
        return out
    for m in _KML_PAIR_RE.finditer(text):
        try:
            out.append((float(m.group(1)), float(m.group(2))))
        except ValueError:
            pass
    return out

# Local-time zone abbreviations NHC prints in its KMZ point labels / public advisories.
_NHC_TZ_OFFSETS = {'AST': -4, 'EDT': -4, 'EST': -5, 'CDT': -5, 'CST': -6,
                   'MDT': -6, 'MST': -7, 'PDT': -7, 'PST': -8,
                   'GMT': 0, 'UTC': 0, 'CVT': -1, 'HST': -10, 'HDT': -9}

_NHC_MONTHS = {'JANUARY': 1, 'FEBRUARY': 2, 'MARCH': 3, 'APRIL': 4, 'MAY': 5, 'JUNE': 6,
               'JULY': 7, 'AUGUST': 8, 'SEPTEMBER': 9, 'OCTOBER': 10, 'NOVEMBER': 11,
               'DECEMBER': 12}

def _parse_kmz_time(label, ref):
    """Parse a KMZ point label's valid time into a UTC datetime near ref, handling
    month/year rollover. Understands both the terse 'DD/HHZ' style and NHC's verbose
    'Valid at: 5:00 PM AST August 22, 2025' style (the TRACK KMZ placemark tables).
    Returns None if no time token is present."""
    up = (label or '').upper()
    # NHC 'Valid at: H:MM AM/PM TZ Month D, YYYY' -- full date, no rollover ambiguity.
    mn = re.search(r'VALID\s+AT:?\s*(\d{1,2}):(\d{2})\s*(AM|PM)\s+([A-Z]{3,4})\s+'
                   r'([A-Z]+)\s+(\d{1,2}),?\s+(\d{4})', up)
    if mn:
        try:
            hh12 = int(mn.group(1)) % 12 + (12 if mn.group(3) == 'PM' else 0)
            mo = _NHC_MONTHS.get(mn.group(5))
            off = _NHC_TZ_OFFSETS.get(mn.group(4))
            if mo is not None and off is not None:
                loc = datetime(int(mn.group(7)), mo, int(mn.group(6)), hh12,
                               int(mn.group(2)), tzinfo=timezone.utc)
                return loc - timedelta(hours=off)
        except Exception:
            pass
    m = re.search(r'(\d{2})/(\d{2})\s*Z', up)
    if not m:
        return None
    dd, hh = int(m.group(1)), int(m.group(2))
    for mo_off in (0, 1, -1):
        yr, mo = ref.year, ref.month + mo_off
        if mo < 1:
            mo += 12; yr -= 1
        elif mo > 12:
            mo -= 12; yr += 1
        try:
            cand = datetime(yr, mo, dd, hh, tzinfo=timezone.utc)
        except ValueError:
            continue
        if abs((cand - ref).days) <= 10:
            return cand
    return None

def _clean_forecast_track(lat, lon, fhr, vmax):
    """Order a forecast track by fhr and strip stray vertices a KMZ sometimes carries (a
    mis-placed or duplicated point). Two passes: (1) iteratively remove whichever point makes
    the sharpest kink (>120 deg turn) — a backward/stray point does exactly that; (2) drop any
    remaining step that is a gross outlier vs the median step (catches a stray first/last point)."""
    lat = np.asarray(lat, float); lon = np.asarray(lon, float)
    fhr = np.asarray(fhr, float); vmax = np.asarray(vmax, float)
    if len(lat) < 3:
        return lat, lon, fhr, vmax
    o = np.argsort(fhr, kind='stable'); lat, lon, fhr, vmax = lat[o], lon[o], fhr[o], vmax[o]
    keep = np.concatenate(([True], np.diff(fhr) > 0)); lat, lon, fhr, vmax = lat[keep], lon[keep], fhr[keep], vmax[keep]

    def _brg(la1, lo1, la2, lo2):
        dLon = math.radians(lo2 - lo1)
        y = math.sin(dLon) * math.cos(math.radians(la2))
        x = math.cos(math.radians(la1)) * math.sin(math.radians(la2)) - math.sin(math.radians(la1)) * math.cos(math.radians(la2)) * math.cos(dLon)
        return (math.degrees(math.atan2(y, x)) + 360) % 360

    idx = list(range(len(lat)))
    while len(idx) >= 3:
        worst, wt = None, 120.0
        for j in range(1, len(idx) - 1):
            a, b, c = idx[j - 1], idx[j], idx[j + 1]
            t = abs((_brg(lat[b], lon[b], lat[c], lon[c]) - _brg(lat[a], lon[a], lat[b], lon[b]) + 180) % 360 - 180)
            if t > wt:
                wt, worst = t, j
        if worst is None:
            break
        print(f"[DEBUG] Dropping KMZ track kink ({lat[idx[worst]]:.1f}N/{lon[idx[worst]]:.1f}E, {wt:.0f}deg turn).")
        idx.pop(worst)
    idx = np.array(idx, dtype=int); lat, lon, fhr, vmax = lat[idx], lon[idx], fhr[idx], vmax[idx]

    if len(lat) >= 4:
        steps = np.array([haversine(lat[i - 1], lon[i - 1], lat[i], lon[i]) for i in range(1, len(lat))])
        med = float(np.median(steps))
        keep = [0]
        for i in range(1, len(lat)):
            if haversine(lat[keep[-1]], lon[keep[-1]], lat[i], lon[i]) > max(3.0 * med, 300.0):
                print(f"[DEBUG] Dropping KMZ track step-outlier ({lat[i]:.1f}N/{lon[i]:.1f}E).")
                continue
            keep.append(i)
        idx = np.array(keep, dtype=int); lat, lon, fhr, vmax = lat[idx], lon[idx], fhr[idx], vmax[idx]
    return lat, lon, fhr, vmax

def kmz_official_forecast(parsed, initial_vmax, init_dt=None):
    """Turn a parsed JTWC cone KMZ into an official_forecast dict (lat/lon/fhr/vmax/mslp/init)
    so the cone chart is built from JTWC's own track rather than the model consensus. Track
    geometry comes from the forecast POINTS when present (their labels carry intensity AND the
    valid time), else from the longest LineString. Forecast hour is read from the labels'
    'DD/HHZ' when available (exact), otherwise assigned on JTWC's 12-hourly schedule; intensity
    is read from labels ('... 35 KT ...') when available, otherwise interpolated/held."""
    STD = [0, 12, 24, 36, 48, 72, 96, 120, 144, 168]
    pts = parsed.get('points', [])
    lines = parsed.get('lines', [])
    labels = None
    if len(pts) >= 3:
        lons = [p[0] for p in pts]; lats = [p[1] for p in pts]
        labels = [p[2] for p in pts]
        vmax = []
        for lab in labels:
            m = re.search(r'(\d{2,3})\s*(?:KTS?|KNOTS?)', (lab or '').upper())
            vmax.append(float(m.group(1)) if m else np.nan)
        vmax = np.asarray(vmax, dtype=float)
    elif lines:
        c = max(lines, key=len)
        lons = [p[0] for p in c]; lats = [p[1] for p in c]
        vmax = np.full(len(lons), np.nan)
    else:
        return None

    n = len(lons)
    if n < 2:
        return None

    # Forecast hour: prefer the exact DD/HHZ stamps in the point labels; the first stamped
    # time becomes tau=0 (init). Fall back to JTWC's synoptic schedule if labels lack times.
    fhr = None
    ref = init_dt or datetime.now(timezone.utc)
    if labels is not None:
        times = [_parse_kmz_time(lab, ref) for lab in labels]
        if sum(t is not None for t in times) >= max(3, n // 2):
            t0 = next(t for t in times if t is not None)
            raw = np.array([((t - t0).total_seconds() / 3600.0) if t is not None else np.nan for t in times])
            idx = np.arange(n); good = np.isfinite(raw)
            fhr = np.interp(idx, idx[good], raw[good])
            init_dt = t0
    if fhr is None:
        fhr = np.array([STD[i] if i < len(STD) else STD[-1] + 24 * (i - len(STD) + 1) for i in range(n)], dtype=float)
        if init_dt is None:
            init_dt = ref.replace(hour=(12 if ref.hour >= 12 else 0), minute=0, second=0, microsecond=0)

    if not np.any(np.isfinite(vmax)):
        vmax = np.full(n, float(initial_vmax))
    else:
        idx = np.arange(n); good = np.isfinite(vmax)
        vmax = np.interp(idx, idx[good], vmax[good])

    lat_a = np.asarray(lats, dtype=float); lon_a = np.asarray(lons, dtype=float)
    fhr_a = np.asarray(fhr, dtype=float); vmax_a = np.asarray(vmax, dtype=float)

    # Order by forecast hour and remove stray/mis-ordered vertices (the kink + step-outlier
    # cleaner) — a single bad KMZ vertex was what drew that long line across the map.
    lat_a, lon_a, fhr_a, vmax_a = _clean_forecast_track(lat_a, lon_a, fhr_a, vmax_a)

    of = {'lat': lat_a, 'lon': lon_a, 'fhr': fhr_a, 'vmax': vmax_a,
          'mslp': np.full(len(lat_a), np.nan), 'init': init_dt, 'source': 'kmz'}
    print(f"[DEBUG] KMZ official forecast: {len(lat_a)} pts, init {init_dt.strftime('%d %Hz')}, "
          f"fhr {np.round(fhr_a).astype(int).tolist()}, vmax {np.round(vmax_a).astype(int).tolist()}")
    print(f"[DEBUG] KMZ track lat/lon: " +
          ", ".join(f"({la:.1f},{lo:.1f})" for la, lo in zip(lat_a, lon_a)))
    return of

def fetch_ocean_currents(extent):
    print("\n[DEBUG] --- MARINE DATA FETCH (RTOFS Direct Download with Cache) ---")
    import time
    cache_dir = fb_paths.CACHE_DIR
    os.makedirs(cache_dir, exist_ok=True)
    temp_file = os.path.join(cache_dir, "rtofs_today.nc")
    part_file = f"{temp_file}.{os.getpid()}.part"
    download_needed = True

    if os.path.exists(temp_file):
        file_age = time.time() - os.path.getmtime(temp_file)
        file_size = os.path.getsize(temp_file)
        if file_age < 43200 and file_size > 10000000:
            print(f"[DEBUG] Found valid cached RTOFS data ({int(file_age/60)} mins old). Skipping download.", flush=True)
            download_needed = False
        else:
            print("[DEBUG] Cached file is old or corrupted. Redownloading...", flush=True)
            try: os.remove(temp_file)
            except: pass

    if download_needed:
        print("[DEBUG] Attempting to fetch RTOFS data via direct HTTPS...")
        today = datetime.now(timezone.utc)
        dates_to_try = [today, today - timedelta(days=1), today - timedelta(days=2)]
        session = requests.Session()
        session.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})
        files_to_try = ["rtofs_glo_2ds_f000_prog.nc", "rtofs_glo_2ds_f024_prog.nc", "rtofs_glo_2ds.f000.nc", "rtofs_glo_2ds.f024.nc"]

        success = False
        for date_obj in dates_to_try:
            if success: break
            date_str = date_obj.strftime('%Y%m%d')
            base_url = f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtofs/prod/rtofs.{date_str}"

            for filename in files_to_try:
                url = f"{base_url}/{filename}"
                print(f"[DEBUG] Trying {url}", flush=True)
                try:
                    head = session.head(url, timeout=10)
                    if head.status_code != 200:
                        print(f"[DEBUG] Not found (Status: {head.status_code}).", flush=True)
                        continue
                    total = int(head.headers.get('Content-Length', 0) or 0)
                    print(f"[DEBUG] Downloading RTOFS ({total/1e6:.0f} MB)...", flush=True)
                    r = session.get(url, stream=True, timeout=30)
                    if r.status_code == 200:
                        done = 0
                        next_mark = 16 * 1024 * 1024
                        t0 = time.time()
                        # Into a private .part, moved into place only once whole. Every
                        # basin's tracker shares rtofs_today.nc and trusts any file over
                        # 10 MB and under 12 h old, so a download streamed straight into it
                        # handed a second tracker (the auto-build's, say, beside a hand
                        # click) a half-written file -- and a truncated one stuck for 12 h.
                        with open(part_file, 'wb') as f:
                            for chunk in r.iter_content(chunk_size=8192):
                                if not chunk: continue
                                f.write(chunk)
                                done += len(chunk)
                                if done >= next_mark:
                                    next_mark += 16 * 1024 * 1024
                                    rate = done / max(time.time() - t0, 1e-6) / 1024
                                    pct = f" ({100*done/total:.0f}%)" if total else ""
                                    print(f"[DEBUG] RTOFS: {done/1e6:.0f}/{total/1e6:.0f} MB{pct} at {rate:.0f} KB/s", flush=True)
                        if total and done != total:
                            raise IOError(f"short download: {done} of {total} bytes")
                        os.replace(part_file, temp_file)
                        success = True
                        print(f"[DEBUG] RTOFS download done ({done/1e6:.0f} MB in {time.time()-t0:.0f}s).", flush=True)
                        break
                    else:
                        print(f"[DEBUG] Failed (Status: {r.status_code}).", flush=True)
                except Exception as e:
                    print(f"[DEBUG] Error ({e}).", flush=True)
                    if os.path.exists(part_file):
                        try: os.remove(part_file)
                        except OSError: pass
                    continue
        
        if not success:
            print("[DEBUG] All direct RTOFS downloads failed.")
            return None, None, None, None, None, None

    print("[DEBUG] Extracting RTOFS data...", end=" ", flush=True)
    try:
        ds = nc.Dataset(temp_file, 'r')
    except Exception as e:
        # A cached file that will not open is a truncated or corrupt one, and left in place
        # it would be trusted -- and fail -- for every basin for the next 12 hours.
        print(f"Error opening the RTOFS file ({e}); removing it so the next run refetches.")
        try: os.remove(temp_file)
        except OSError: pass
        return None, None, None, None, None, None
    try:
        lat_var = next((v for v in ['lat', 'Latitude', 'latitude'] if v in ds.variables), None)
        lon_var = next((v for v in ['lon', 'Longitude', 'longitude'] if v in ds.variables), None)

        lats_raw = ds.variables[lat_var][:]
        lons_raw = ds.variables[lon_var][:]
        
        # Safe fallback if extent crosses 180 (antimeridian)
        lon_min, lon_max = extent[0] - 2, extent[1] + 2
        if lon_max < lon_min: lon_min, lon_max = -180, 180

        lons_raw = np.where(lons_raw > 180, lons_raw - 360, lons_raw)
        lat_min, lat_max = extent[2] - 2, extent[3] + 2

        if lats_raw.ndim == 2:
            mask = (lats_raw >= lat_min) & (lats_raw <= lat_max) & (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs, x_idxs = np.where(mask)
        else:
            y_mask = (lats_raw >= lat_min) & (lats_raw <= lat_max)
            x_mask = (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs = np.where(y_mask)[0]
            x_idxs = np.where(x_mask)[0]

        if len(y_idxs) == 0 or len(x_idxs) == 0:
            print("[DEBUG] Extent not in grid.")
            ds.close()
            return None, None, None, None, None, None

        y_min_idx, y_max_idx = y_idxs.min(), y_idxs.max()
        x_min_idx, x_max_idx = x_idxs.min(), x_idxs.max()

        if lats_raw.ndim == 2:
            lats = lats_raw[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            lons = lons_raw[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
        else:
            lats = lats_raw[y_min_idx:y_max_idx+1]
            lons = lons_raw[x_min_idx:x_max_idx+1]

        sst_var = next((v for v in ['sst', 'SST', 'temperature', 'temp', 'sea_surface_temperature'] if v in ds.variables), None)
        u_var   = next((v for v in ['u_velocity', 'u', 'water_u', 'U', 'u_comp', 'velocity_u', 'surf_u'] if v in ds.variables), None)
        v_var   = next((v for v in ['v_velocity', 'v', 'water_v', 'V', 'v_comp', 'velocity_v', 'surf_v'] if v in ds.variables), None)
        sal_var = next((v for v in ['sss', 'SSS', 'salinity', 'salt', 'Salinity'] if v in ds.variables), None)

        def safe_slice(vname):
            if not vname: return None
            var_obj = ds.variables[vname]
            ndim = len(var_obj.shape)
            if ndim == 2: return var_obj[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 3: return var_obj[0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 4: return var_obj[0, 0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            return None

        w_temp = safe_slice(sst_var)
        w_temp = np.asarray(w_temp, dtype=np.float32) if w_temp is not None else np.full(lats.shape, np.nan, dtype=np.float32)
        w_u = safe_slice(u_var)
        w_u = np.asarray(w_u, dtype=np.float32) if w_u is not None else np.full_like(w_temp, np.nan)
        w_v = safe_slice(v_var)
        w_v = np.asarray(w_v, dtype=np.float32) if w_v is not None else np.full_like(w_temp, np.nan)
        salinity = safe_slice(sal_var)
        salinity = np.asarray(salinity, dtype=np.float32) if salinity is not None else np.full_like(w_temp, np.nan)

        valid_temp = w_temp[np.isfinite(w_temp) & (w_temp > -50) & (w_temp < 100)]
        if len(valid_temp) > 10 and np.nanmax(valid_temp) < 100:
            w_temp = np.where(np.isfinite(w_temp), w_temp + 273.15, w_temp)

        ocean_mask = (np.isfinite(w_temp) & (w_temp > 270) & (w_temp < 310) & np.isfinite(w_u) & np.isfinite(w_v)) 
        w_temp = np.where(ocean_mask, w_temp, np.nan)
        w_u    = np.where(ocean_mask, w_u,    np.nan)
        w_v    = np.where(ocean_mask, w_v,    np.nan)
        salinity = np.where(ocean_mask, salinity, np.nan)

        print("Success! ✅ (ocean masked)")
        ds.close()
        return lats, lons, w_temp, w_u, w_v, salinity

    except Exception as e:
        print(f"Error ({e}).")
        if 'ds' in locals():
            try: ds.close()
            except: pass
        return None, None, None, None, None, None

def haversine(lat1, lon1, lat2, lon2):
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return (R * c) / 1.852

def calculate_bearing_and_speed(lat1, lon1, lat2, lon2, hours=6):
    if np.isnan(lat1) or np.isnan(lat2): return 0, 0
    dLon = math.radians(lon2 - lon1)
    y = math.sin(dLon) * math.cos(math.radians(lat2))
    x = math.cos(math.radians(lat1)) * math.sin(math.radians(lat2)) - \
        math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dLon)
    bearing = (math.degrees(math.atan2(y, x)) + 360) % 360
    dist_nm = haversine(lat1, lon1, lat2, lon2)
    speed_kt = dist_nm / hours if hours > 0 else 0
    return bearing, speed_kt

def get_category_color(vmax_kt):
    if vmax_kt < 34: return '#00BFFF', '^' 
    elif vmax_kt < 64: return '#00FA9A', 'o' 
    elif vmax_kt < 83: return '#FFD700', 'o' 
    elif vmax_kt < 96: return '#FFA500', 'o' 
    elif vmax_kt < 113: return '#FF4500', 'o' 
    elif vmax_kt < 137: return '#DA70D6', 'o'   # Cat 4 (113-136 kt)
    else: return '#000000', 'o'                 # Cat 5 (>= 137 kt) -- black fill, white number

def get_category_text_color(vmax_kt):
    """Contrast color for the category number drawn INSIDE the marker. Cat 5 markers
    are filled black, so their number is white; every lighter category keeps a black
    number against its bright fill."""
    return 'white' if vmax_kt >= 137 else 'black'

# ATCF storm-type codes (a-deck column 11) for a system that is no longer a tropical
# cyclone at that tau: extratropical, post-tropical, remnant low, wave, disturbance,
# inland, dissipating. NHC's cone graphic draws these points hollow -- white with a
# dark letter -- and so does FrostByte: white fill, the category's own color moved to the
# edge and letter (a cyan-rimmed D, a green-rimmed S, a gold-rimmed 1...).
POST_TROPICAL_TYPES = frozenset({'EX', 'ET', 'PT', 'LO', 'WV', 'DB', 'IN', 'DS', 'MD'})
POST_TROPICAL_FACE = 'white'
POST_TROPICAL_INK = '#00BFFF'   # the legend key's rim (the TD cyan); points use their own

# Subtropical depression / storm: a hybrid, so a hybrid stamp -- left half the
# category color, right half white (between the solid tropical and hollow post-tropical).
SUBTROPICAL_TYPES = frozenset({'SD', 'SS'})

def _fhrs_of(types_by_fhr, codes):
    out = set()
    for fh, ty in (types_by_fhr or {}).items():
        if str(ty or '').strip().upper() in codes:
            try:
                out.add(int(round(float(fh))))
            except (TypeError, ValueError):
                pass
    return out

def post_tropical_fhrs(types_by_fhr):
    """{fhr: ATCF type} -> the set of integer taus that are post-tropical."""
    return _fhrs_of(types_by_fhr, POST_TROPICAL_TYPES)

def subtropical_fhrs(types_by_fhr):
    """{fhr: ATCF type} -> the set of integer taus that are subtropical."""
    return _fhrs_of(types_by_fhr, SUBTROPICAL_TYPES)

# JTWC writes the status under a warning's position/wind lines, one line to itself:
# 'EXTRATROPICAL' once transition is complete, 'DISSIPATED AS A SIGNIFICANT TROPICAL
# CYCLONE OVER WATER' at the end. 'BECOMING EXTRATROPICAL' is still a tropical
# cyclone mid-transition and stays solid -- hence the start-of-line anchor.
_JTWC_TYPE_RE = re.compile(r'^\s*(EXTRATROPICAL|DISSIPATED\s+AS\s+A\s+SIGNIFICANT)\b', re.I)

def jtwc_block_type(line):
    """'EX' / 'DS' for a JTWC warning status line, else ''."""
    m = _JTWC_TYPE_RE.match(line or '')
    if not m:
        return ''
    return 'EX' if m.group(1).upper().startswith('EXTRA') else 'DS'

def forecast_marker_style(vmax_kt, post_tropical=False, subtropical=False):
    """(face, edge, letter color, alt face) for a track-point marker.
    Post-tropical swaps to NHC's hollow look (white, category rim and letter);
    subtropical is half-filled -- `alt` is the right half's face (white), else None;
    everything else keeps its category fill with a black rim."""
    face, _mk = get_category_color(vmax_kt)
    if post_tropical:
        return POST_TROPICAL_FACE, face, face, None
    if subtropical:
        return face, face, get_category_text_color(vmax_kt), POST_TROPICAL_FACE
    return face, 'black', get_category_text_color(vmax_kt), None

def plot_stamp(ax, lon, lat, marker, face, edge, alt, s, lw, zorder, transform):
    """Draw one track stamp. A half-filled (subtropical) one needs plot()'s fillstyle,
    which scatter() lacks; markersize is a diameter where scatter's s is an area, so
    sqrt(s) keeps the two the same size."""
    if alt is None:
        ax.scatter(lon, lat, color=face, marker=marker, s=s, edgecolors=edge,
                   linewidths=lw, transform=transform, zorder=zorder, clip_on=True)
    else:
        ax.plot([lon], [lat], linestyle='None', marker=marker, markersize=math.sqrt(s),
                fillstyle='left', markerfacecolor=face, markerfacecoloralt=alt,
                markeredgecolor=edge, markeredgewidth=lw, transform=transform,
                zorder=zorder, clip_on=True)

def estimate_wind_radii(V_th_kt, vmax_kt, mslp_mb, lat_deg, motion_dir_deg, motion_speed_kt):
    """Per-quadrant radius (nm) of the V_th-kt wind: NE, SE, SW, NW. Solves a Holland-style
    symmetric radius, then applies the storm-motion asymmetry PER QUADRANT by subtracting the
    motion component from the threshold — so the right-of-track quadrant runs much longer than
    the left (the lopsided 'pac-man' shape) and the radius scales freely with intensity (NO
    fixed cap: a 125-kt point is much larger than a 45-kt one). This is the original FrostByte
    logic — the intensity-scaling and asymmetry the earlier smoothed/capped rewrite lost."""
    V_th_ms = V_th_kt * 0.514444
    vmax_ms = vmax_kt * 0.514444
    rho = 1.15
    Pn_mb = 1010.0
    # No closed radius for a wind stronger than the storm's own peak.
    if (not np.isfinite(vmax_kt)) or vmax_kt <= V_th_kt:
        return [0.0, 0.0, 0.0, 0.0]
    if np.isnan(mslp_mb) or mslp_mb >= Pn_mb or mslp_mb <= 0:
        deltaP_mb = (vmax_ms ** 2 * rho * np.e) / 100.0
        mslp_mb = Pn_mb - deltaP_mb
    deltaP_mb = Pn_mb - mslp_mb
    # Consistency guard: the wind field is sized from vmax, but a supplied MSLP that is too
    # shallow for that vmax forces the Holland B (below) to saturate at its 2.5 cap, so the
    # modeled peak wind falls short of vmax and the 50/64-kt radii collapse to a thin ring
    # (or vanish). This only bites the INITIAL fix -- the sole point given a real analyzed
    # MSLP; forecast points carry MSLP=0 and already derive deltaP from vmax. If the supplied
    # deltaP is below the floor that keeps B at/under the cap, fall back to the same
    # vmax-consistent deltaP the missing-MSLP branch uses, so the initial point matches the
    # forecast wedges. Genuinely deep storms clear the floor and pass through untouched.
    B_MAX = 2.5  # must match the upper clip on B below
    deltaP_floor_mb = (vmax_ms ** 2 * rho * np.e) / B_MAX / 100.0
    if deltaP_mb < deltaP_floor_mb:
        deltaP_mb = (vmax_ms ** 2 * rho * np.e) / 100.0
    deltaP_Pa = deltaP_mb * 100.0
    f = 2 * 7.292e-5 * np.sin(np.deg2rad(abs(lat_deg)))

    deltaP_mb_safe = max(deltaP_mb, 1.0)
    rmw_km = np.exp(2.635 - 0.00005086 * deltaP_mb_safe ** 2 + 0.0394899 * abs(lat_deg))
    rmw_nm = float(np.clip(rmw_km / 1.852, 5.0, 200.0))
    rmw_m = rmw_nm * 1.852 * 1000.0
    B = np.clip((vmax_ms ** 2 * rho * np.e) / deltaP_Pa, 0.8, 2.5)

    def dP_dr(r):
        if r <= 0: return 0.0
        A = (rmw_m / r) ** B
        return deltaP_Pa * (B / r) * A * np.exp(-A)

    def V_sym_ms(r):
        if r <= 0: return 0.0
        term1 = (r * dP_dr(r)) / rho
        term2 = (f * r / 2) ** 2
        return - (f * r / 2) + np.sqrt(max(term1 + term2, 0.0))

    # Per-quadrant: subtract the storm-motion component from the threshold. Right-of-motion
    # quadrant -> lower effective threshold -> larger radius; left -> higher -> smaller.
    quad_azims = [45, 135, 225, 315]   # NE, SE, SW, NW
    has_motion = (motion_dir_deg is not None) and (motion_speed_kt is not None) and (motion_speed_kt > 0)
    motion_speed_ms = motion_speed_kt * 0.514444 if has_motion else 0.0

    quad_radii_nm = []
    for azim_deg in quad_azims:
        asym_ms = motion_speed_ms * np.sin(np.deg2rad(azim_deg - motion_dir_deg)) if has_motion else 0.0
        V_th_eff_ms = V_th_ms - asym_ms
        if V_th_eff_ms <= 0:
            r_nm = 300.0
        else:
            try:
                r_sol_m = brentq(lambda r: V_sym_ms(r) - V_th_eff_ms, rmw_m * 1.01, 2000e3, rtol=1e-4)
                r_nm = (r_sol_m / 1000.0) / 1.852
            except ValueError:
                r_nm = 0.0
        quad_radii_nm.append(max(r_nm, 0.0))
    return quad_radii_nm

def estimate_wind_radii_climo(V_th_kt, vmax_kt, mslp_mb, lat_deg, motion_dir_deg, motion_speed_kt):
    """Climatological first-guess quadrant wind radii (nm; NE, SE, SW, NW).

    A modified-Rankine wind profile V(r) = Vmax*(Rmw/r)^x anchored on the Knaff et al. (2016)
    climatological radius-of-maximum-wind, with a wavenumber-1 storm-motion asymmetry laid on
    top. This is the class of statistical model NHC/JTWC first-guess a wind field with before
    aircraft/scatterometer fixes exist. It is the fallback used ONLY where the multi-model
    radii consensus (real HAFS/HWRF/HMON/COAMPS-TC radii) leaves a tau/threshold empty.

    Chosen over the Holland gradient-wind solver (estimate_wind_radii, still used to size the
    cone swath) because that solver's B saturates when only vmax is known and collapses the
    50/64-kt rings to a thin sliver -- exactly the void this fills. Like the Holland version it
    keeps FREE intensity scaling (no radius cap) and runs longer to the right of motion.

    mslp_mb is accepted for a drop-in signature match with estimate_wind_radii but unused: the
    climatology is keyed on vmax + latitude, which is all a consensus point reliably carries."""
    if (not np.isfinite(vmax_kt)) or vmax_kt <= V_th_kt:
        return [0.0, 0.0, 0.0, 0.0]
    V_th_kt = float(V_th_kt)
    lat = abs(float(lat_deg)) if np.isfinite(lat_deg) else 15.0
    # Knaff et al. (2016) climatological RMW (km) from vmax (kt) and latitude, clipped to a
    # sane 6-150 nm so a degenerate fit at the extremes can't produce a zero/huge eye.
    rmw_km = (218.3784 - 1.2014 * vmax_kt + (vmax_kt / 10.9844) ** 2
              - (vmax_kt / 35.3052) ** 3 - 145.509 * np.cos(np.deg2rad(lat)))
    rmw_nm = float(np.clip(rmw_km / 1.852, 6.0, 150.0))
    x = 0.5   # canonical modified-Rankine outer-wind decay exponent
    # Symmetric radius where the mean wind falls to the threshold: r = Rmw*(Vmax/Vth)^(1/x).
    r_sym_nm = rmw_nm * (vmax_kt / V_th_kt) ** (1.0 / x)
    has_motion = (motion_dir_deg is not None) and (motion_speed_kt is not None) and (motion_speed_kt > 0)
    # ~0.6 of the translation speed projects onto the surface wind (Schwerdt-style), added
    # vectorially -> largest to the RIGHT of motion, smallest to the left.
    asym_kt = 0.6 * float(motion_speed_kt) if has_motion else 0.0
    quad_azims = [45, 135, 225, 315]   # NE, SE, SW, NW
    out = []
    for az in quad_azims:
        shift = asym_kt * np.sin(np.deg2rad(az - motion_dir_deg)) if has_motion else 0.0
        V_eff = V_th_kt - shift
        if V_eff <= 1.0:
            r_nm = r_sym_nm * 1.6
        else:
            r_nm = rmw_nm * (vmax_kt / V_eff) ** (1.0 / x)
        out.append(max(float(r_nm), 0.0))
    return out

def _nest_quads(outer, inner):
    """Clamp an inner (stronger-wind) quad-radius list so it never exceeds the outer
    (weaker-wind) one, per quadrant. Physically R64 <= R50 <= R34; the multi-model radii
    consensus can mix a model-mean outer radius with a climatological inner one (or vice
    versa) at a given point, which would otherwise draw a stronger-wind ring poking OUTSIDE a
    weaker-wind ring. No-ops on None/empty (plot_wind_field then skips it)."""
    if not inner or not outer:
        return inner
    return [min(float(i), float(o)) if (o and o > 0) else float(i)
            for i, o in zip(inner, outer)]

def _wind_field_outline(center_lon, center_lat, quad_radii):
    """The hard-quadrant 'pac-man' outline (NE/SE/SW/NW each at its own radius) as closed
    lon/lat arrays. Split out of plot_wind_field so the dimming pass can rebuild geometry."""
    angles = np.linspace(0, 360, 361)
    lons, lats = [], []
    for angle in angles:
        quad = int(angle // 90) % 4
        rad = quad_radii[quad]
        dlat = (rad / 60.0) * np.cos(np.deg2rad(angle))
        dlon = (rad / 60.0) * np.sin(np.deg2rad(angle)) / np.cos(np.deg2rad(center_lat))
        lons.append(center_lon + dlon)
        lats.append(center_lat + dlat)
    lons.append(lons[0]); lats.append(lats[0])
    return lons, lats

def plot_wind_field(ax, center_lon, center_lat, quad_radii, color, label=None, alpha=0.4, transform=ccrs.PlateCarree(), zorder=4.7):
    """DEFERRED registration: stores the wedge outline on the axes; flush_wind_fields(ax)
    then draws the whole set with SAME-COLOR intersection dimming -- any segment of a ring
    that lies INSIDE a sibling ring of the same color renders as a dim (alpha) version of
    itself, so where rings pile up point-on-point only the outer union edge stays bright.
    (The old fill-alpha argument is accepted but intentionally unused.)"""
    if not quad_radii or all(r == 0 for r in quad_radii): return
    ring_lons, ring_lats = _wind_field_outline(center_lon, center_lat, quad_radii)
    reg = getattr(ax, '_fb_wedges', None)
    if reg is None:
        reg = []
        ax._fb_wedges = reg
    reg.append({'lons': ring_lons, 'lats': ring_lats, 'color': color,
                'transform': transform, 'zorder': zorder, 'label': label})

def flush_wind_fields(ax, dim_alpha=0.30):
    """Draw every registered wedge. Rings are grouped BY COLOR (34/50/64-kt families); for
    each ring, the parts of its boundary inside the union of its same-color siblings draw
    as the color alone at dim_alpha (no black core), while the parts outside keep the full
    bright black-core + color-wrap ring style. Falls back to plain full-bright rings if
    shapely is unavailable or the geometry misbehaves. Idempotent: clears the registry."""
    reg = getattr(ax, '_fb_wedges', None)
    if not reg:
        return
    ax._fb_wedges = []
    by_color = {}
    for w in reg:
        by_color.setdefault(w['color'], []).append(w)
    try:
        from shapely.geometry import Polygon as _SPoly, LineString as _SLine
        from shapely.ops import unary_union as _sunion
        _shp_ok = True
    except Exception:
        _shp_ok = False

    def _bright(xs, ys, w):
        ax.plot(xs, ys, color='black', linewidth=1.6,
                path_effects=[pe.withStroke(linewidth=4.0, foreground=w['color']), pe.Normal()],
                transform=w['transform'], clip_on=True, zorder=w['zorder'] + 0.1,
                label=w.pop('label', None), solid_capstyle='round')

    for color, ws in by_color.items():
        polys = [None] * len(ws)
        if _shp_ok and len(ws) > 1:
            for i, w in enumerate(ws):
                try:
                    _p = _SPoly(zip(w['lons'], w['lats'])).buffer(0)
                    polys[i] = _p if not _p.is_empty else None
                except Exception:
                    polys[i] = None
        for i, w in enumerate(ws):
            _done = False
            others = [p for j, p in enumerate(polys) if j != i and p is not None]
            if others and polys[i] is not None:
                try:
                    U = _sunion(others)
                    line = _SLine(list(zip(w['lons'], w['lats'])))
                    for part, is_dim in ((line.difference(U), False), (line.intersection(U), True)):
                        for g in getattr(part, 'geoms', [part]):
                            if g.is_empty or g.geom_type != 'LineString' or len(g.coords) < 2:
                                continue
                            xs, ys = zip(*g.coords)
                            if is_dim:
                                ax.plot(xs, ys, color=color, alpha=dim_alpha, linewidth=2.0,
                                        transform=w['transform'], clip_on=True,
                                        zorder=w['zorder'], solid_capstyle='round')
                            else:
                                _bright(xs, ys, w)
                    _done = True
                except Exception:
                    _done = False
            if not _done:
                _bright(w['lons'], w['lats'], w)

def _last_finite(seq):
    """Return the last finite value in a Tropycal track array. Realtime feeds often carry
    a NaN placeholder at the newest synoptic slot, so a bare [-1] can hand back NaN even
    when a valid fix sits one row back. Scalars pass through; None/all-NaN inputs -> None.
    (Same helper the outlook script uses, so both tools read intensity the same way.)"""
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

def parse_nhc_tcm_text(text):
    """Parse an NHC Forecast/Advisory (TCM, the MIATCMxxN product) into an
    official-forecast dict, or None.

    Handles NHC's real block layout: an hour-0 block
        'HURRICANE CENTER LOCATED NEAR 40.0N  59.7W AT 22/2100Z'
        'ESTIMATED MINIMUM CENTRAL PRESSURE  968 MB'
        'MAX SUSTAINED WINDS  80 KT WITH GUSTS  95 KT.'
        '64 KT....... 40NE  40SE  30SW  40NW.'  (+ 50/34 KT and '4 M SEAS....' lines)
    followed by forecast blocks
        'FORECAST VALID 23/1800Z 43.9N  50.0W...POST-TROP/EXTRATROP'
        'MAX WIND  70 KT...GUSTS  85 KT.'  (+ radii lines)
    and long-range 'OUTLOOK VALID' blocks. Positions are signed (W negative).
    'REPEAT...CENTER LOCATED' echo lines re-select the hour-0 block harmlessly.
    Dissipated/absorbed outlook points carry no position and are skipped.
    This is the universal NHC fallback: a TCM exists for every active NHC storm
    (including Potential Tropical Cyclones), whereas the a-deck OFCL rows can lag."""
    if not text or 'FORECAST/ADVISORY' not in text.upper():
        return None
    up = text.upper()
    ctr_re  = re.compile(r'CENTER\s+(?:WAS\s+)?LOCATED\s+NEAR\s+(\d+(?:\.\d+)?)\s*([NS])\s+'
                         r'(\d+(?:\.\d+)?)\s*([EW])\s+AT\s+(\d{2})/(\d{4})Z')
    fc_re   = re.compile(r'(?:FORECAST|OUTLOOK)\s+VALID\s+(\d{2})/(\d{4})Z\s+'
                         r'(\d+(?:\.\d+)?)\s*([NS])\s+(\d+(?:\.\d+)?)\s*([EW])'
                         r'(?:\.*\s*POST-TROP(?:/(EXTRATROP|REMNT LOW))?)?')
    wind0_re = re.compile(r'MAX\s+SUSTAINED\s+WINDS\s+(\d+)\s*KT')
    windf_re = re.compile(r'MAX\s+WIND\s+(\d+)\s*KT')
    rad_re  = re.compile(r'^\s*(34|50|64)\s*KT\.*\s*(\d+)NE\s+(\d+)SE\s+(\d+)SW\s+(\d+)NW')
    # Seas line: NHC now writes the same 12-ft threshold metrically ('4 M SEAS....'),
    # with the legacy '12 FT SEAS..' still turning up on older/archived advisories.
    seas_re = re.compile(r'^\s*(?:12\s*FT|4\s*M)\s+SEAS\.*\s*(\d+)NE\s+(\d+)SE\s+'
                         r'(\d+)SW\s+(\d+)NW')
    mslp_re = re.compile(r'MINIMUM\s+CENTRAL\s+PRESSURE\s+(\d+)\s*MB')

    # Header: classification + name + advisory number, and the issuance timestamp.
    cls = name = None; adv_nr = None
    mh = re.search(r'(TROPICAL DEPRESSION|TROPICAL STORM|HURRICANE|SUBTROPICAL DEPRESSION|'
                   r'SUBTROPICAL STORM|POTENTIAL TROPICAL CYCLONE|POST-TROPICAL CYCLONE|'
                   r'REMNANTS OF)\s+([A-Z0-9\- ]+?)\s+(?:SPECIAL\s+)?FORECAST/ADVISORY'
                   r'\s+NUMBER\s+(\d+)', up)
    if mh:
        cls, name, adv_nr = mh.group(1), mh.group(2).strip(), int(mh.group(3))
    diss = None
    md = re.search(r'(\d{4})\s+UTC\s+[A-Z]{3}\s+([A-Z]{3})\s+(\d{1,2})\s+(\d{4})', up)
    if md:
        try:
            diss = datetime.strptime(f"{md.group(4)} {md.group(2)} {int(md.group(3)):02d} "
                                     f"{md.group(1)}", '%Y %b %d %H%M').replace(tzinfo=timezone.utc)
        except ValueError:
            pass

    def _near(dd, hhmm, ref):
        """DD/HHMMZ -> full UTC datetime nearest ref (month/year rollover-safe)."""
        for mo_off in (0, 1, -1):
            yr, mo = ref.year, ref.month + mo_off
            if mo < 1: mo += 12; yr -= 1
            elif mo > 12: mo -= 12; yr += 1
            try:
                cand = datetime(yr, mo, dd, hhmm // 100, hhmm % 100, tzinfo=timezone.utc)
            except ValueError:
                continue
            if abs((cand - ref).days) <= 12:
                return cand
        return None

    ref = diss or datetime.now(timezone.utc)
    pts, radii, seas12, types = {}, {}, None, {}
    init_dt, cur, mslp0 = None, None, None
    for line in up.splitlines():
        mc = ctr_re.search(line)
        if mc:
            # hour-0 analysis (the 'REPEAT...' echo and the 'AT xx/xxxxZ CENTER WAS LOCATED'
            # history line both re-match; only the FIRST fix sets init/position).
            if init_dt is None:
                la = float(mc.group(1)) * (1 if mc.group(2) == 'N' else -1)
                lo = float(mc.group(3)) * (1 if mc.group(4) == 'E' else -1)
                init_dt = _near(int(mc.group(5)), int(mc.group(6)), ref) or ref
                pts[0] = [la, lo, None]
            cur = 0
            continue
        mf = fc_re.search(line)
        if mf:
            vt = _near(int(mf.group(1)), int(mf.group(2)), init_dt or ref)
            if vt is None or init_dt is None:
                cur = None
                continue
            fh = round((vt - init_dt).total_seconds() / 3600.0)
            if fh <= 0:
                cur = None
                continue
            la = float(mf.group(3)) * (1 if mf.group(4) == 'N' else -1)
            lo = float(mf.group(5)) * (1 if mf.group(6) == 'E' else -1)
            pts[int(fh)] = [la, lo, None]
            if mf.group(0).rstrip().endswith(('POST-TROP', 'EXTRATROP', 'REMNT LOW')):
                types[int(fh)] = {'EXTRATROP': 'EX', 'REMNT LOW': 'LO'}.get(mf.group(7), 'PT')
            cur = int(fh)
            continue
        if cur is not None:
            mw = wind0_re.search(line) if cur == 0 else windf_re.search(line)
            if mw and pts.get(cur) is not None and pts[cur][2] is None:
                pts[cur][2] = float(mw.group(1))
                continue
            mr = rad_re.search(line)
            if mr:
                radii.setdefault(cur, {})[int(mr.group(1))] = [float(mr.group(2)), float(mr.group(3)),
                                                               float(mr.group(4)), float(mr.group(5))]
                continue
            ms = seas_re.search(line)
            if ms and cur == 0:
                seas12 = [float(ms.group(1)), float(ms.group(2)), float(ms.group(3)), float(ms.group(4))]
                continue
        if mslp0 is None:
            mp = mslp_re.search(line)
            if mp:
                mslp0 = float(mp.group(1))

    valid = sorted((f, v) for f, v in pts.items() if v[0] is not None and v[1] is not None)
    if len(valid) < 2:
        return None
    # A SUBTROPICAL advisory tags only a change of state (POST-TROP...), so every
    # untagged tau of one is still subtropical -- the a-deck's SD/SS, spelled out.
    if cls and cls.startswith('SUBTROPICAL'):
        for f, v in valid:
            if f not in types:
                types[f] = 'SS' if (v[2] is not None and v[2] >= 34) else 'SD'
    fhr  = np.array([f for f, _ in valid], dtype=float)
    lat  = np.array([v[0] for _, v in valid], dtype=float)
    lon  = np.array([v[1] for _, v in valid], dtype=float)
    vmax = np.array([(v[2] if v[2] is not None else np.nan) for _, v in valid], dtype=float)
    mslp = np.full(len(fhr), np.nan)
    if mslp0 is not None and fhr[0] == 0:
        mslp[0] = mslp0
    # Clean radii: keep only thresholds with a real (>0) value somewhere.
    radii_out = {}
    for tau, thr_map in radii.items():
        clean = {thr: qq for thr, qq in thr_map.items() if any(q > 0 for q in qq)}
        if clean:
            radii_out[int(tau)] = clean
    return {'lat': lat, 'lon': lon, 'fhr': fhr, 'vmax': vmax, 'mslp': mslp,
            'init': (init_dt or ref), 'disseminated': diss, 'radii': radii_out,
            'seas12': seas12, 'wave_ft': None, 'adv_nr': adv_nr,
            'name': (name.title() if name else None), 'cls': cls, 'source': 'tcm',
            'types': types, 'post_trop': post_tropical_fhrs(types),
            'subtrop': subtropical_fhrs(types)}

def ofcl_atcf_from_tcm(tcm_text, storm_id, expected_cycle):
    """Synthesize a-deck OFCL rows (list of ATCF lines) for the current advisory's
    cycle from the NHC Forecast/Advisory (TCM) text, or None.

    CYCLE-RECONCILE FALLBACK: the TCM ships in the SAME issuance package as the
    public advisory, so the instant a TCP exists its official forecast exists too --
    only the aid_public a-deck mirror lags, sometimes well past the retry window
    (observed 10+ min on AL022026 adv #10). Splicing these rows into the raw deck
    lets the whole pipeline "catch up" in one place: track extraction, the OFCL
    radii harvest, the KMZ cone-coverage gate and the header all advance to the
    current advisory together, instead of the guard pinning the chart to the
    previous cycle with a self-drawn envelope.

    Rows mirror NHC's real OFCL block: tau 0 = the synoptic fix (the TCM's
    'AT DD/HHMMZ CENTER WAS LOCATED' history line), tau ~3 = the advisory-time
    fix, then the FORECAST/OUTLOOK taus -- one row per 34/50/64-kt threshold where
    the TCM carries radii (NEQ quadrant order), a single bare row elsewhere. The
    current-fix radii are written at BOTH tau 0 and the advisory tau, exactly as
    NHC writes them, so hour-0 wedge lookups (radii[thr][0]) keep resolving.
    Returns None when the TCM slot is still serving an older advisory (its own
    driving cycle is compared against `expected_cycle`) or parses thin."""
    parsed = parse_nhc_tcm_text(tcm_text) if tcm_text else None
    if parsed is None or len(parsed.get('fhr', [])) < 2:
        return None
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', str(storm_id or ''))
    if m is None:
        return None
    init_dt = parsed.get('init')
    if init_dt is None:
        return None
    # The TCM's own driving cycle, via the same time-3h synoptic floor the TCP-side
    # oracle uses -- a NEWER advisory than expected is fine (rows are emitted for the
    # TCM's cycle and still satisfy the freshness check); an older one is the stale
    # slot of a previous/killed advisory and is rejected.
    tcm_cycle = synoptic_floor(init_dt - timedelta(hours=3))
    if tcm_cycle < expected_cycle:
        return None
    init_off_h = int(round((init_dt - tcm_cycle).total_seconds() / 3600.0))
    if not (0 <= init_off_h <= 9):
        return None

    def _near_dt(dd, hhmm, ref):
        for mo_off in (0, 1, -1):
            yr, mo = ref.year, ref.month + mo_off
            if mo < 1: mo += 12; yr -= 1
            elif mo > 12: mo -= 12; yr += 1
            try:
                cand = datetime(yr, mo, dd, hhmm // 100, hhmm % 100, tzinfo=timezone.utc)
            except ValueError:
                continue
            if abs((cand - ref).days) <= 12:
                return cand
        return None

    vmax0 = parsed['vmax'][0] if np.isfinite(parsed['vmax'][0]) else 0.0
    mslp0 = parsed['mslp'][0] if np.isfinite(parsed['mslp'][0]) else 0.0
    radii = parsed.get('radii') or {}
    pts = []   # (tau, lat, lon, vmax_kt, mslp_mb, radii_map_or_None, atcf_type)
    types = parsed.get('types') or {}
    # Synoptic tau-0 fix from the history line (only when it lands exactly on the cycle).
    if init_off_h > 0:
        mh = re.search(r'AT\s+(\d{2})/(\d{4})Z\s+CENTER\s+WAS\s+LOCATED\s+NEAR\s+'
                       r'(\d+(?:\.\d+)?)\s*([NS])\s+(\d+(?:\.\d+)?)\s*([EW])',
                       tcm_text.upper())
        if mh:
            h_dt = _near_dt(int(mh.group(1)), int(mh.group(2)), init_dt)
            if h_dt == tcm_cycle:
                h_la = float(mh.group(3)) * (1 if mh.group(4) == 'N' else -1)
                h_lo = float(mh.group(5)) * (1 if mh.group(6) == 'E' else -1)
                pts.append((0, h_la, h_lo, vmax0, mslp0, radii.get(0), 'XX'))
    for i, fh in enumerate(parsed['fhr']):
        fh = int(round(fh))
        vm = parsed['vmax'][i]
        pts.append((fh + init_off_h, float(parsed['lat'][i]), float(parsed['lon'][i]),
                    (vm if np.isfinite(vm) else 0.0),
                    (mslp0 if fh == 0 else 0.0), radii.get(fh), types.get(fh, 'XX')))

    basin2, num = m.group(1).upper(), m.group(2)
    dtg = f"{tcm_cycle:%Y%m%d%H}"
    lines = []
    for tau, la, lo, vm, mp, rd, ty in pts:
        lat_s = f"{abs(la) * 10:.0f}{'N' if la >= 0 else 'S'}"
        lon_e = lo % 360.0
        lon_s = f"{lon_e * 10:.0f}E" if lon_e <= 180 else f"{(360 - lon_e) * 10:.0f}W"
        base = (f"{basin2}, {num}, {dtg}, 03, OFCL, {tau:3d}, "
                f"{lat_s}, {lon_s}, {int(round(vm)):3d}, {int(round(mp)):4d}, {ty}")
        emitted = 0
        for thr in (34, 50, 64):
            qq = (rd or {}).get(thr)
            if qq and any(q > 0 for q in qq):
                lines.append(base + f", {thr:2d}, NEQ, "
                             + ", ".join(f"{int(round(q)):4d}" for q in qq))
                emitted += 1
        if not emitted:
            lines.append(base)
    return lines or None

async def fetch_and_plot_wwa(ax, storm_id, adv_num, session, transform):
    """NHC coastal watches/warnings, drawn under the track (z 3.5-3.8). Two sources:
      1) NWS Alerts API, ZONE-RESOLVED -- the feed attaches a ~20-vertex courtesy sketch
         to these zone products (Niihau as a lump), so wwa_overlay.fetch_tc_zone_geoms
         rebuilds each alert from its zones and the fill hugs the actual coastline.
         Land zones only; US territory (the NHC 5-day ZIP only carries coastal
         breakpoints, and the marine watches are that layer's job).
      2) NHC GIS 5-day forecast ZIP -- the coastal breakpoint lines/polygons, keyed by the
         TCWW code (HWR/HWA/TWR/TWA). This is what covers international coastlines
         (Mexico, Cuba, the Bahamas...) that the NWS API doesn't.
    Watches draw first (underneath), warnings on top. Returns (drew, hazards):
    whether anything was PAINTED, plus every zone-resolved area (marine included)
    for the interactive viewer's toggleable WWA layer.
    Ported from the legacy tropical_atl.py -- this is NHC-specific and has no JTWC analog."""
    from shapely.geometry import shape   # ships with cartopy
    drew = False
    hazards = []          # every zone-resolved area, land AND marine, for the viewer

    try:
        import wwa_overlay
        _zone_geoms = await asyncio.to_thread(
            wwa_overlay.fetch_tc_zone_geoms,
            ('Hurricane Warning', 'Hurricane Watch',
             'Tropical Storm Warning', 'Tropical Storm Watch'), 20, False)
    except Exception as e:
        print(f"[DEBUG] WWA: NWS zone geometry skipped ({e}).")
        _zone_geoms = []
    # Drawn OPAQUE (alpha=1.0) so they carry the same visual weight as NHC's
    # bold coastal WWA breakpoints below -- the old alpha=0.4 left them
    # looking washed-out and secondary. The MARINE side is fetched but NOT
    # painted here -- an ocean-sized opaque fill would bury the chart -- it
    # rides `hazards` into the interactive viewer, whose fills are
    # translucent and toggleable.
    _zstyles = {'Hurricane Warning': ('red', 3.7),
                'Tropical Storm Warning': ('blue', 3.8),
                'Hurricane Watch': ('magenta', 3.5),
                'Tropical Storm Watch': ('yellow', 3.6)}
    _n = 0
    for _event, _zgeom, _marine in _zone_geoms:
        _fc, _zo = _zstyles.get(_event, (None, None))
        if _fc is None:
            continue
        hazards.append({'event': _event, 'color': _fc, 'marine': _marine,
                        'geom': _zgeom})
        if _marine:
            continue
        ax.add_geometries([_zgeom], transform, facecolor=_fc, edgecolor='black',
                          linewidth=0.5, alpha=1.0, zorder=_zo)
        register_label_fence(ax, _zgeom)     # cone callouts keep off the painted zone
        drew = True; _n += 1
    if hazards:
        print(f"[DEBUG] WWA: {_n} zone-resolved land fill(s) drawn, "
              f"{len(hazards) - _n} marine area(s) for the viewer.")

    # NHC GIS coastal breakpoints (the [storm]_5day_[adv].zip 'ww' shapefile).
    urls_to_try = []
    if adv_num:
        urls_to_try.append(f"https://www.nhc.noaa.gov/gis/forecast/archive/{storm_id.lower()}_5day_{adv_num}.zip")
        if not str(adv_num).isdigit():
            base_adv = ''.join(filter(str.isdigit, str(adv_num))).zfill(3)
            urls_to_try.append(f"https://www.nhc.noaa.gov/gis/forecast/archive/{storm_id.lower()}_5day_{base_adv}.zip")
    urls_to_try.append(f"https://www.nhc.noaa.gov/gis/forecast/archive/{storm_id.lower()}_5day_latest.zip")

    for url in urls_to_try:
        try:
            async with session.get(url) as response:
                if response.status != 200:
                    continue
                content = await response.read()
                with tempfile.TemporaryDirectory() as tmpdir:
                    with zipfile.ZipFile(BytesIO(content)) as z:
                        z.extractall(tmpdir)
                    all_files = os.listdir(tmpdir)
                    ww_candidates = [f for f in all_files if 'ww' in f.lower() and f.endswith('.shp')]
                    if not ww_candidates:
                        continue
                    shp_path = None
                    # prefer polygon geometry; fall back to breakpoint lines
                    for f in ww_candidates:
                        test_path = os.path.join(tmpdir, f)
                        try:
                            geoms = list(shpreader.Reader(test_path).geometries())
                            if geoms and geoms[0].geom_type in ('Polygon', 'MultiPolygon'):
                                shp_path = test_path
                                break
                        except Exception:
                            continue
                    if not shp_path:
                        lin_files = [f for f in ww_candidates if 'lin' in f.lower()]
                        shp_path = os.path.join(tmpdir, lin_files[0]) if lin_files else os.path.join(tmpdir, ww_candidates[0])

                    reader = shpreader.Reader(shp_path)
                    records_geoms = list(zip(reader.records(), reader.geometries()))
                    thick_outline = [pe.Stroke(linewidth=8.0, foreground='black'), pe.Normal()]
                    thin_outline = [pe.Stroke(linewidth=5.5, foreground='black'), pe.Normal()]

                    _nn = 0
                    # One pass per code, watches under warnings. A breakpoint
                    # LINE has no area of its own -- over the NWHI it reads as
                    # a bar over open water -- so the land it warns is lit up
                    # (light_up_land_under) and the connector slims down to
                    # let the islets carry the message. The plain heavy
                    # segment stays for coasts where nothing lit (Mexico,
                    # Cuba: the line hugs a real coastline there).
                    _ww_codes = (('HWA', 'Hurricane Watch', 'magenta', 6.0, thick_outline, 3.5),
                                 ('TWA', 'Tropical Storm Watch', 'yellow', 3.5, thin_outline, 3.6),
                                 ('HWR', 'Hurricane Warning', 'red', 6.0, thick_outline, 3.7),
                                 ('TWR', 'Tropical Storm Warning', 'blue', 3.5, thin_outline, 3.8))
                    for _code, _evname, _color, _lw, _pe_out, _zo in _ww_codes:
                        for record, geom in records_geoms:
                            tcww = record.attributes.get('TCWW') or record.attributes.get('WARN')
                            if tcww != _code:
                                continue
                            if geom.geom_type in ('Polygon', 'MultiPolygon'):
                                ax.add_geometries([geom], transform, facecolor=_color,
                                                  edgecolor='black', linewidth=0.5,
                                                  alpha=0.4, zorder=_zo)
                            else:
                                _lit = (light_up_land_under(ax, geom, _color,
                                                            transform, _zo)
                                        if light_up_land_under else 0)
                                _use_lw = 3.0 if _lit else _lw
                                _use_pe = ([pe.Stroke(linewidth=_use_lw + 1.8,
                                                      foreground='black'), pe.Normal()]
                                           if _lit else _pe_out)
                                ax.add_geometries([geom], transform, facecolor='none',
                                                  edgecolor=_color, linewidth=_use_lw,
                                                  path_effects=_use_pe, zorder=_zo)
                                if _lit:
                                    print(f"[DEBUG] WWA: lit {_lit} islet(s) under a "
                                          f"{_evname} breakpoint segment.")
                            register_label_fence(ax, geom)   # ...and off the breakpoint coast
                            hazards.append({'event': _evname, 'color': _color,
                                            'marine': True, 'geom': geom})
                            drew = True; _nn += 1
                    print(f"[DEBUG] WWA: drew {_nn} coastal breakpoint feature(s) from {url.rsplit('/', 1)[-1]}.")
                return drew, hazards
        except Exception as _cbe:
            print(f"[DEBUG] WWA: coastal breakpoint source {url.rsplit('/', 1)[-1]} failed ({type(_cbe).__name__}: {_cbe}); trying next.")
            continue
    return drew, hazards

def _official_fhr0(off):
    """The hour-0 analysis (lat, lon in [-180,180], vmax_kt, mslp_mb) from an official
    forecast dict, or None. This is NHC's authoritative CURRENT position + intensity as
    published in the warning/KMZ, and is preferred over A-deck CARQ / b-deck aids for the
    current fix -- it doesn't depend on the (sometimes slow/timed-out) b-deck read, and it
    keeps the current-position marker on the official track instead of at an offset aid fix."""
    if not off:
        return None
    try:
        fhrs = np.asarray(off.get('fhr', []), dtype=float)
        if fhrs.size == 0 or fhrs[0] != 0:
            return None
        lat0 = float(np.asarray(off['lat'], dtype=float)[0])
        lon0 = float(np.asarray(off['lon'], dtype=float)[0])
        lon0 = ((lon0 + 180.0) % 360.0) - 180.0          # KMZ stores E-lon as (E-360); fold back
        _v = np.asarray(off.get('vmax', [np.nan]), dtype=float)
        _m = np.asarray(off.get('mslp', [np.nan]), dtype=float)
        v0 = float(_v[0]) if _v.size else float('nan')
        m0 = float(_m[0]) if _m.size else float('nan')
        if not (np.isfinite(lat0) and np.isfinite(lon0)):
            return None
        return (lat0, lon0, v0, m0)
    except Exception:
        return None

def _derive_motion(obs_lats, obs_lons, official_forecast):
    """Return (motion_dir_deg, speed_kt, dir_str, speed_mph). Prefer the last observed leg;
    if there's no usable observed track (e.g. the b-deck timed out), fall back to the first
    leg of JTWC's official forecast so 'present movement' isn't left blank."""
    _dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    d = s = 0.0
    if len(obs_lats) >= 2:
        d, s = calculate_bearing_and_speed(obs_lats[-2], obs_lons[-2], obs_lats[-1], obs_lons[-1], 6)
    elif official_forecast and len(np.asarray(official_forecast.get('lat', []))) >= 2:
        _fl = np.asarray(official_forecast['lat'], dtype=float)
        _fo = np.asarray(official_forecast['lon'], dtype=float)
        _ff = np.asarray(official_forecast['fhr'], dtype=float)
        d, s = calculate_bearing_and_speed(_fl[0], _fo[0], _fl[1], _fo[1], max(1.0, float(_ff[1] - _ff[0])))
    else:
        return 0.0, 0.0, 'N/A', 0.0
    return d, s, _dirs[int((d / 22.5) + 0.5) % 16], s * 1.15078

# ATCF single-letter basin codes used in NOMADS/HAFS storm ids (e.g. WP09 -> '09w').
_ATCF_BASIN_LETTER = {'WP': 'w', 'EP': 'e', 'CP': 'c', 'AL': 'l', 'SH': 's', 'IO': 'b'}

def _fetch_hafs_nomads(storm_id, max_cycles=4):
    """Fetch HAFS-A/-B ATCF track files ('atcfunix', a-deck format) from NOMADS for one storm.

    The public UCAR a-deck omits the vortex-resolving hurricane models for WPac; NOAA publishes
    HAFS tracks per active storm on NOMADS. We DISCOVER the exact filename from the Apache
    directory listing (rather than guessing), across a few plausible path layouts, newest cycle
    first, for hfsa and hfsb. Returns the concatenated raw atcfunix text (HFSA/HFSB lines) to be
    appended to the main a-deck. Any failure returns '' -- the caller then falls back to the
    Atkinson-Holliday pressure relationship, so this can never break the run.

    NOTE: NOMADS' directory layout has shifted across HAFS versions. If the debug shows nothing
    found, grab a working listing URL from a browser and adjust `bases` / the dir templates."""
    import requests, urllib3, time, re as _re
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    m = _re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    sid = f"{num}{_ATCF_BASIN_LETTER.get(basin2, basin2[0].lower())}"   # e.g. '09w'

    # Per-model NOMADS trees. HWRF and HMON were slated for decommissioning in 2023 but the
    # retirement has been repeatedly postponed -- both are STILL RUNNING operationally in
    # 2026, under their own /com trees. CONFIRMED live via curl 2026-07-04: their prod
    # trees hold DATE-ONLY cycle dirs (hwrf.YYYYMMDD/) with hour and/or per-storm subdirs
    # ('18/', 'bavi09w/') below, which the two-level descent handles. Also note NOMADS
    # fronts everything with Akamai, which answers 403 for NONEXISTENT paths (not 404)
    # and sometimes emits redirects with whitespace-padded Location values.
    model_bases = {
        'hfsa': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/prod',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/para',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.0',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.1'],
        'hfsb': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/prod',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/para',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.0',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.1'],
        'hwrf': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hwrf/prod'],
        'hmon': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hmon/prod'],
    }
    headers = {'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html,text/plain,*/*'}

    def _get(url, timeout=8):
        r = requests.get(url, headers=headers, verify=False, timeout=timeout)
        if 300 <= r.status_code < 400:
            # requests follows well-formed redirects itself; ending on a 3xx means the
            # Location was missing or malformed (Akamai pads header values with
            # whitespace) -- strip and follow once ourselves.
            from urllib.parse import urljoin as _uj
            loc = (r.headers.get('Location') or '').strip()
            if loc:
                r = requests.get(_uj(url, loc), headers=headers, verify=False,
                                 timeout=timeout)
        return r

    def _dir_candidates(base, sub, ymd, hh):
        # HAFS uses date/hour dirs; HWRF/HMON use DATE-ONLY dirs (confirmed live
        # 2026-07-04) -- probe that shape FIRST for the legacy pair, keeping the
        # older split/combined shapes as cheap fallbacks.
        if sub in ('hwrf', 'hmon'):
            return [f"{base}/{sub}.{ymd}/",
                    f"{base}/{sub}.{ymd}/{hh}/",
                    f"{base}/{sub}.{ymd}{hh}/"]
        return [f"{base}/{sub}.{ymd}/{hh}/",
                f"{base}/{sub}.{ymd}{hh}/",
                f"{base}/{sub}.{ymd}/{hh}/{sid}/"]

    now = datetime.now(timezone.utc)
    # newest synoptic cycles, most recent first
    cyc0 = now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // 6) * 6)
    cycles = [cyc0 - timedelta(hours=6 * k) for k in range(max_cycles)]

    # Hard wall-clock budget so a slow/unreachable NOMADS can't stall the whole run; on any
    # timeout we abandon the HAFS attempt and let Atkinson-Holliday take over.
    _deadline = time.monotonic() + 55.0
    merged, tried = [], []
    for sub in ('hfsa', 'hfsb', 'hwrf', 'hmon'):
        got = False
        for cyc in cycles:
            if got or time.monotonic() > _deadline:
                break
            ymd, hh = cyc.strftime('%Y%m%d'), cyc.strftime('%H')
            for base in model_bases[sub]:
                if got or time.monotonic() > _deadline:
                    break
                for dir_url in _dir_candidates(base, sub, ymd, hh):
                    if time.monotonic() > _deadline:
                        break
                    tried.append(dir_url)
                    try:
                        r = _get(dir_url)
                    except Exception:
                        continue
                    if r.status_code != 200 or '<html' not in r.text.lower():
                        continue   # incl. Akamai's 403-for-nonexistent-path answers
                    # Apache autoindex: find atcfunix links for this storm's track
                    # Accept BOTH '*.trak.atcfunix' and '*.trak.atcfunix.all' -- some cycles
                    # publish only the .all (3-hourly) variant, which the old ending-anchored
                    # pattern walked right past. Prefer the plain 6-hourly file when both exist.
                    _link_pat = r'href="([^"?][^"]*\.atcfunix(?:\.all)?)"'
                    links = _re.findall(_link_pat, r.text)
                    if not links:
                        # Descend up to TWO levels: date-only dirs hold hour dirs ('18/'),
                        # cycle-tagged dirs, and/or per-storm dirs ('bavi09w/') above the
                        # track files -- follow whichever of those are present.
                        def _kids(txt, here):
                            out = []
                            for d in _re.findall(r'href="([^"?][^"]+/)"', txt):
                                leaf = d.rstrip('/').rsplit('/', 1)[-1].lower()
                                if sid in leaf or leaf == hh or (ymd + hh) in leaf:
                                    out.append(d if d.startswith('http')
                                               else here + d.lstrip('/'))
                            return out[:3]
                        frontier = _kids(r.text, dir_url)
                        for _depth in range(2):
                            nxt = []
                            for _sd_url in frontier:
                                if time.monotonic() > _deadline:
                                    break
                                try:
                                    r2 = _get(_sd_url)
                                except Exception:
                                    continue
                                if r2.status_code != 200:
                                    continue
                                links = _re.findall(_link_pat, r2.text)
                                if links:
                                    dir_url = _sd_url
                                    break
                                nxt += _kids(r2.text, _sd_url)
                            if links:
                                break
                            frontier = nxt[:4]
                    # Prefer THIS cycle's file first: date-only dirs hold several cycles,
                    # and splicing a stale cycle's track in would silently skew the merge.
                    cand = [l for l in links
                            if sid in l.lower() and 'trak' in l.lower() and (ymd + hh) in l]
                    if not cand:
                        cand = [l for l in links
                                if sid in l.lower() and 'trak' in l.lower() and sub in l.lower()]
                    if not cand:
                        cand = [l for l in links if sid in l.lower() and 'trak' in l.lower()]
                    if not cand:
                        continue
                    cand.sort(key=lambda l: l.lower().endswith('.all'))
                    file_url = cand[0] if cand[0].startswith('http') else dir_url + cand[0].lstrip('/')
                    try:
                        fr = _get(file_url, timeout=10)
                    except Exception:
                        continue
                    if fr.status_code == 200 and fr.text.count(',') > 10 and '<html' not in fr.text.lower():
                        merged.append(fr.text)
                        print(f"[DEBUG] Hurricane-model merge: {sub.upper()} {ymd}{hh} <- {file_url}")
                        got = True
                        break
        if not got:
            print(f"[DEBUG] Hurricane-model merge: no {sub.upper()} atcfunix on NOMADS "
                  f"(tried {len({t for t in tried})} dir URLs; newest cycle {cycles[0]:%Y%m%d%H}).")
    return '\n'.join(merged)

def _fetch_gfs_tracker_nomads(storm_id, max_cycles=4):
    """Operational GFS cyclone-tracker output (AVNO lines, atcfunix) from NOMADS' ens_tracker
    product: ens_tracker/prod/gfs.YYYYMMDD/HH/tctrack/avno.tHHz.cyclone.trackatcfunix -- NOT
    gfs/prod/.../atmos/, which carries no tracker files at all. The public UCAR a-deck omits
    AVNO for WPac, and AVNO is the raw material for AVNI, the interpolated GFS aid on
    Burg/NHC-style intensity charts. The tctrack file already labels the tech ID as AVNO (the
    GFSO->AVNO rename happens upstream) and holds EVERY tracked storm globally, so only this
    storm's lines are returned. Fail-soft: any problem returns ''."""
    import requests, urllib3, time as _time
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    headers = {'User-Agent': 'Mozilla/5.0', 'Accept': 'text/plain,*/*'}
    now = datetime.now(timezone.utc)
    # Most recent 6-hourly cycle boundary...
    cyc0 = now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // 6) * 6)
    # ...but tctrack lags its model run by ~4-5 h (GFS post + GFDL vortex tracker), so the
    # freshest boundary usually isn't on the server yet. Inside that lag window, start one
    # cycle back to skip a guaranteed 404 on the newest cycle.
    if (now - cyc0) < timedelta(hours=4):
        cyc0 -= timedelta(hours=6)
    _deadline = _time.monotonic() + 25.0
    for k in range(max_cycles):
        if _time.monotonic() > _deadline:
            break
        cyc = cyc0 - timedelta(hours=6 * k)
        url = ("https://nomads.ncep.noaa.gov/pub/data/nccf/com/ens_tracker/prod/"
               f"gfs.{cyc:%Y%m%d}/{cyc:%H}/tctrack/avno.t{cyc:%H}z.cyclone.trackatcfunix")
        try:
            r = requests.get(url, headers=headers, verify=False, timeout=10)
        except Exception:
            continue
        if r.status_code != 200 or '<html' in r.text[:200].lower():
            continue
        keep = []
        for ln in r.text.splitlines():
            p = [c.strip() for c in ln.split(',')]
            if len(p) > 5 and p[0].upper() == basin2 and p[1] == num:
                keep.append(ln)
        if keep:
            print(f"[DEBUG] GFS tracker: AVNO {cyc:%Y%m%d%H} <- {url}")
            return chr(10).join(keep)
    return ''

# COAMPS-TC tech IDs as they appear in ATCF decks. CTCX = the operational GFS-initialized
# COAMPS-TC run; CTCI = its 6-h interpolated 'early' aid (the pair DETERMINISTIC_MODEL_IDS
# already displays as 'COAMPS-TC'). COTC/COTI are the retired NAVGEM-initialized runs, kept
# so retrospective decks (2021 and earlier) still light up when replaying old storms.
_COAMPS_TECH_IDS = ('CTCX', 'CTCI', 'COTC', 'COTI')

def _fetch_coamps_tc_adeck(storm_id, existing_deck_text=''):
    """COAMPS-TC (CTCX/CTCI) tracker lines for one storm, to be spliced into the a-deck
    exactly like the HAFS/GFS NOMADS merges above.

    WHY THIS EXISTS: the Navy pulled its aids from the public a-deck feeds years ago, so the
    open UCAR/NHC WPac decks almost never carry CTCX -- which is why the 'COAMPS-TC' slot in
    DETERMINISTIC_MODEL_IDS has sat empty on every plot. FNMOC does, however, push full
    COAMPS-TC decks to UCAR's Tropical Cyclone Guidance Project under an explicit
    public-dissemination agreement (hurricanes.ral.ucar.edu/repository/contributors/ --
    "FNMOC has granted TCGP permission to publicly disseminate"), landing in
    repository/data/fnmoc/ (plus NRL-side contributions in .../nrlmry/). That feed flaps:
    verified populated through the 2025 season, silent for 2026 storms as of 2026-07-08
    (fnmoc/2026/ empty, newest top-level per-storm decks from 2024). Hence a chain:

      0. the main deck we already fetched -- if the Navy ever resumes publishing into the
         open decks, this returns immediately with nothing to do;
      1. TCGP fnmoc/ and nrlmry/ per-storm decks: top level first (where an ACTIVE feed
         drops current storms), then the YYYY/ archive dirs (note the SHEM season-vs-
         calendar quirk: a 2027-season deck can be filed under 2026/);
      2. the Navy's own servers: NRL ATCF current_storms and the JTWC metoc path. These are
         DoD-hosted -- they refuse robots, 403 many datacenter IPs, and drop python TLS
         handshakes while accepting curl -k, so failures here fall through to a curl retry
         (same trick _fetch_adeck already relies on). From a residential connection they
         frequently answer even when cloud probes cannot.

    Only lines whose TECH field is in _COAMPS_TECH_IDS are returned, deduped against the
    existing deck text, so the splice can never duplicate the AVNO/EGRR/JTWC lines the main
    deck already carries. Any OTHER COAMPS-looking techs found (say, a future COAMPS-TC
    ensemble) are reported in the debug output but not spliced, so new Navy aids surface in
    the logs instead of vanishing. Fail-soft: every problem returns ''."""
    import requests, urllib3, subprocess
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)

    def _tech(ln):
        p = ln.split(',')
        return p[4].strip().upper() if len(p) > 5 else ''

    have = {ln.strip() for ln in (existing_deck_text or '').splitlines() if ln.strip()}
    if any(_tech(ln) in _COAMPS_TECH_IDS for ln in have):
        print("[DEBUG] COAMPS-TC: CTCX/CTCI already present in the main a-deck feed "
              "(Navy aids restored upstream?) -- no splice needed.")
        return ''

    stem = f"a{basin}{num}{year}.dat"
    ral = "https://hurricanes.ral.ucar.edu/repository/data"
    urls = [
        # TCGP Navy side-channels (public by explicit FNMOC/NRL arrangement)
        f"{ral}/fnmoc/{stem}",
        f"{ral}/fnmoc/{year}/{stem}",
        f"{ral}/fnmoc/{int(year)-1}/{stem}",     # SHEM/season-vs-calendar filing quirk
        f"{ral}/nrlmry/{stem}",
        f"{ral}/nrlmry/{year}/{stem}",
        # The Navy's own ATCF mirrors (DoD: expect 403/TLS refusals from some networks)
        f"https://www.nrlmry.navy.mil/atcf_web/docs/current_storms/{stem}",
        f"https://www.metoc.navy.mil/jtwc/products/atcf/{basin}/{stem}",
    ]
    headers = {'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                              '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'),
               'Accept': 'text/plain,text/html,*/*'}

    def _looks_like_deck(txt):
        return txt and '<html' not in txt[:400].lower() and txt.count(',') > 10

    for url in urls:
        text = None
        try:
            r = requests.get(url, headers=headers, verify=False, timeout=12)
            if r.status_code == 200 and _looks_like_deck(r.text):
                text = r.text
        except Exception:
            pass
        if text is None and 'navy.mil' in url:
            # DoD fallback: python TLS often refused where curl -k succeeds.
            try:
                res = subprocess.run(['curl', '-s', '-A', headers['User-Agent'], '-k',
                                      '--max-time', '12', url],
                                     capture_output=True, text=True, timeout=15)
                if res.returncode == 0 and _looks_like_deck(res.stdout):
                    text = res.stdout
            except Exception:
                pass
        if text is None:
            continue

        keep, other_navy = [], set()
        for ln in text.splitlines():
            t = _tech(ln)
            if t in _COAMPS_TECH_IDS:
                s = ln.strip()
                if s and s not in have:
                    keep.append(s)
                    have.add(s)          # also dedupes literal repeats within THIS deck
            elif t.startswith('CTC') or t.startswith('COT') or t in ('COAL', 'COEM', 'CTEM'):
                other_navy.add(t)
        if other_navy:
            print(f"[DEBUG] COAMPS-TC: unrecognized COAMPS-family techs in {url}: "
                  f"{sorted(other_navy)} (not spliced -- add to _COAMPS_TECH_IDS/registry "
                  f"if wanted).")
        if keep:
            # Freshness note: the TCGP mirror can lag a cycle, and the deterministic plot's
            # MAX_MODEL_AGE_H staleness gate will silently drop anything >12 h behind the
            # freshest deck cycle -- surface the newest CTCX init here so that's diagnosable.
            try:
                newest = max(int(ln.split(',')[2]) for ln in keep)
                age_h = (datetime.now(timezone.utc)
                         - datetime.strptime(str(newest), '%Y%m%d%H').replace(
                             tzinfo=timezone.utc)).total_seconds() / 3600.0
                print(f"[DEBUG] COAMPS-TC merge: +{len(keep)} lines "
                      f"({'/'.join(sorted({_tech(l) for l in keep}))}) <- {url} "
                      f"(newest cycle {newest}, {age_h:.0f}h old).")
            except Exception:
                print(f"[DEBUG] COAMPS-TC merge: +{len(keep)} lines <- {url}")
            return chr(10).join(keep)
        # A deck answered but held no COAMPS lines -- keep walking the chain.
        print(f"[DEBUG] COAMPS-TC: deck answered but carried no CTCX/CTCI: {url}")
    return ''

def _fetch_ral_bdeck(storm_id, timeout=12, max_age_h=18):
    """Observed track (BEST lines) from NHC's live best-track dir (ftp.nhc.noaa.gov/atcf/btk/,
    the authoritative Atlantic/EPac b-deck, updated every 6 h) with UCAR/RAL's open b-deck
    repository as fallback -- ONE ~3 KB HTTP GET instead of Tropycal's 30-40 s whole-basin
    realtime read. Returns dict(time, lat, lon, vmax, mslp, name) sorted by time, or None
    when unavailable or STALE (newest fix older than max_age_h -> likely an ended/recycled
    system; the caller then falls back to Tropycal)."""
    import requests, urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)
    urls = [
        f"https://ftp.nhc.noaa.gov/atcf/btk/b{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/b{basin}{num}{year}.dat",
        f"https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/b{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/b{basin}{num}{year}.dat",
        # NHC's per-season archive covers ended storms (out-of-season testing).
        f"https://ftp.nhc.noaa.gov/atcf/archive/{year}/b{basin}{num}{year}.dat.gz",
    ]
    headers = {'User-Agent': 'Mozilla/5.0'}
    txt = None
    for u in urls:
        try:
            r = requests.get(u, headers=headers, verify=False, timeout=timeout)
            if r.status_code != 200:
                continue
            _t = r.text
            if u.endswith('.gz'):
                try:
                    _t = gzip.GzipFile(fileobj=BytesIO(r.content)).read().decode('utf-8', errors='ignore')
                except Exception:
                    continue
            if _t.count(',') > 10 and '<html' not in _t[:200].lower():
                txt = _t
                print(f"[DEBUG] B-deck fetched: {u}", flush=True)
                break
        except Exception:
            continue
    if not txt:
        print(f"[DEBUG] B-deck: no deck found for {storm_id} (tried {len(urls)} URLs).", flush=True)
        return None

    def _coord(s):
        s = str(s).strip()
        try:
            v = float(s[:-1]) / 10.0
            return -v if s[-1] in ('S', 'W') else v
        except Exception:
            return np.nan

    rows, name = {}, None
    for ln in txt.splitlines():
        p = [c.strip() for c in ln.split(',')]
        if len(p) < 10 or p[4].upper() != 'BEST':
            continue
        try:
            dt = datetime.strptime(p[2], '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except Exception:
            continue
        la, lo = _coord(p[6]), _coord(p[7])
        try:
            vv = float(p[8])
        except Exception:
            vv = np.nan
        try:
            pp = float(p[9])
        except Exception:
            pp = np.nan
        # one line per wind-radii threshold at each time -- keep the first (same vmax/mslp)
        if dt not in rows and np.isfinite(la) and np.isfinite(lo):
            rows[dt] = (la, lo, vv, pp)
        if len(p) > 27 and p[27] and not p[27].isdigit():
            name = p[27]
    if not rows:
        return None
    times = sorted(rows)
    if (datetime.now(timezone.utc) - times[-1]).total_seconds() > max_age_h * 3600.0 \
            and os.environ.get('FB_ALLOW_STALE', '') != '1':
        print(f"[DEBUG] B-deck stale (newest fix {times[-1]:%d/%HZ}); "
              f"falling back to Tropycal (FB_ALLOW_STALE=1 accepts it).", flush=True)
        return None
    return {'time': times,
            'lat': np.array([rows[t][0] for t in times]),
            'lon': np.array([rows[t][1] for t in times]),
            'vmax': np.array([rows[t][2] for t in times]),
            'mslp': np.array([rows[t][3] for t in times]),
            'name': name}

def _fetch_ral_tcvitals(storm_id, timeout=10, max_age_h=18):
    """INSTANT existence probe + current fix from UCAR/RAL's open tcvitals: one small GET
    answers 'does JTWC/NHC actively track this system?' without the multi-minute Tropycal
    whole-globe read. Works for INVESTS (9x). Returns dict(lat, lon, vmax, mslp, name,
    time) from the newest matching vitals line, or None (missing / stale / unparseable).
    Vitals winds are m/s -> converted to kt."""
    import requests, urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None
    basin2, num, year = m.group(1).upper(), m.group(2), m.group(3)
    _letters = {'WP': ('W',), 'AL': ('L',), 'EP': ('E',), 'CP': ('C',),
                'SH': ('S', 'P'), 'IO': ('A', 'B')}.get(basin2, ())
    _ydirs = [year] if basin2 != 'SH' else [year, str(int(year) - 1)]
    # SEASON WINDOW: invest numbers (9x) recycle, so '97S' lines from LAST season are
    # ghosts of a different system. Only vitals dated within this storm's season count:
    # SHEM season YYYY runs Jul 1 (YYYY-1) .. Jun 30 (YYYY); NH basins use calendar year.
    if basin2 == 'SH':
        _season_start = datetime(int(year) - 1, 7, 1, tzinfo=timezone.utc)
    else:
        _season_start = datetime(int(year), 1, 1, tzinfo=timezone.utc)
    headers = {'User-Agent': 'Mozilla/5.0'}
    base = "https://hurricanes.ral.ucar.edu/repository/data/tcvitals_open"
    _cal = str(datetime.now(timezone.utc).year)
    urls = ([f"{base}/{_yd}/{storm_id.lower()}-tcvitals.dat" for _yd in _ydirs]
            + [f"{base}/{storm_id.lower()}-tcvitals.dat",              # flat top level
               f"{base}/combined_tcvitals.dat"]                         # flat combined
            + [f"{base}/combined_tcvitals.{_yd}.dat" for _yd in _ydirs]
            # NCEP's LIVE rolling vitals (what modeling centers seed from): the fastest
            # public appearance of a brand-new invest, hours before mirrors catch up.
            + [f"https://ftpprd.ncep.noaa.gov/data/nccf/com/obsproc/prod/syndat/syndat_tcvitals.{_cal}",
               f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/obsproc/prod/syndat/syndat_tcvitals.{_cal}",
               f"https://ftpprd.ncep.noaa.gov/data/nccf/com/gfs/prod/syndat/syndat_tcvitals.{_cal}"])
    texts = []
    for u in urls:
        try:
            r = requests.get(u, headers=headers, verify=False, timeout=timeout)
            if r.status_code == 200 and '<html' not in r.text[:200].lower() and r.text.strip():
                texts.append(r.text)
                if len(texts) >= 2:      # a per-storm/combined hit + one live source is plenty
                    break
        except Exception:
            continue
    if not texts:
        print(f"[DEBUG] RAL/NCEP tcvitals: no source reachable for {storm_id}.", flush=True)
        return None
    best = None
    for ln in "\n".join(texts).splitlines():
        p = ln.split()
        if len(p) < 13:
            continue
        sid = p[1].upper()
        if not (sid[:2] == num and sid[2:3] in _letters):
            continue
        try:
            dt = datetime.strptime(p[3] + p[4], '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
            la = float(p[5][:-1]) / 10.0 * (-1 if p[5][-1] in 'S' else 1)
            lo = float(p[6][:-1]) / 10.0 * (-1 if p[6][-1] in 'W' else 1)
            pc = float(p[9])
            vk = float(p[12]) * 1.94384          # m/s -> kt
        except Exception:
            continue
        if not (0 < vk < 220 and 850 < pc < 1030):
            continue
        if dt < _season_start:
            continue          # recycled invest number from a previous season -> ghost
        if best is None or dt > best[0]:
            best = (dt, la, lo, vk, pc, p[2])
    if best is None:
        return None
    dt, la, lo, vk, pc, nm = best
    if (datetime.now(timezone.utc) - dt).total_seconds() > max_age_h * 3600.0:
        print(f"[DEBUG] tcvitals stale for {storm_id} (newest in-season fix {dt:%d/%H%MZ}).", flush=True)
        return None
    print(f"[DEBUG] RAL tcvitals: {storm_id} tracked -- {la:.1f}N {lo:.1f}E "
          f"{vk:.0f}kt {pc:.0f}mb ({dt:%d/%H%MZ}).", flush=True)
    return {'lat': la, 'lon': lo, 'vmax': round(vk), 'mslp': pc, 'name': nm, 'time': dt}

def get_category_label(vmax_kt):
    if vmax_kt < 34: return 'D'
    elif vmax_kt < 64: return 'S'
    elif vmax_kt < 83: return '1'
    elif vmax_kt < 96: return '2'
    elif vmax_kt < 113: return '3'
    elif vmax_kt < 137: return '4'   # Cat 4 (113-136 kt)
    else: return '5'                 # Cat 5 (>= 137 kt)

def _forecast_has_track(fc):
    """True if a forecast dict carries at least two points beyond hour 0 (i.e. a drawable cone)."""
    if not fc:
        return False
    try:
        fh = np.asarray(fc.get('fhr', []), dtype=float)
    except Exception:
        return False
    return int(np.count_nonzero(fh > 0)) >= 2

# A-deck tech IDs whose rows carry trustworthy vortex-scale quadrant wind radii. These are the
# same vortex-resolving hurricane models FrostByte already trusts for MSLP (MSLP_MODEL_DONORS):
# HAFS-A/-B, HWRF, HMON, COAMPS-TC -- and their 6-h interpolated 'early' siblings. The global
# and ensemble members (GFS/ECMWF/GEFS/EPS...) do not resolve an eyewall and either omit radii
# or report unreliable ones, so they are deliberately excluded from the radii mean.
RADII_DONOR_TECH_IDS = ('HFSA', 'HFAI', 'HFSB', 'HFBI', 'HWRF', 'HWFI',
                        'HMON', 'HMNI', 'CTCX', 'CTCI', 'COTC', 'COTI')

def build_consensus_radii(df_a, std_hours, anchor_dt=None):
    """Multi-model quadrant wind-radii consensus (nm; NE, SE, SW, NW) at the cone's std taus.

    Averages the real rad1..rad4 the vortex-resolving hurricane models publish in the a-deck
    (see RADII_DONOR_TECH_IDS) per quadrant / tau / threshold, so the consensus cone's wedges
    are a genuine multi-model wind field rather than a single parametric guess. Returns a
    threshold-major dict {34:{tau:[NE,SE,SW,NW]}, 50:{...}, 64:{...}} shaped exactly like
    official_forecast['radii'], so it drops straight into the cone's _radii_at lookup. Taus /
    thresholds no donor model covers are simply absent -> the caller's climatological estimator
    (estimate_wind_radii_climo) fills them at draw time.

    Only each donor's freshest cycle is used, and a quadrant a model reports as 0 (no wind that
    far in that direction) is treated as missing rather than averaged in as a hard zero."""
    # With anchor_dt (the consensus cone's init = the fix time) each row's tau is re-counted
    # from it, so a donor from an older cycle lands on the same VALID time as the cone
    # point it is drawn at (see align_member_to_fix).
    _anchor = _atcf_cycle_dt(anchor_dt)
    need = ('model', 'fhr', 'rad', 'rad1', 'rad2', 'rad3', 'rad4', 'date')
    if df_a is None or len(df_a) == 0 or any(c not in getattr(df_a, 'columns', []) for c in need):
        return {}
    d = df_a[df_a['model'].astype(str).str.strip().isin(RADII_DONOR_TECH_IDS)].copy()
    if d.empty:
        return {}
    for _c in ('fhr', 'rad', 'rad1', 'rad2', 'rad3', 'rad4', 'date'):
        d[_c] = pd.to_numeric(d[_c], errors='coerce')
    # Keep only each donor model's newest init so a stale earlier cycle can't skew the mean.
    d = d[d['date'] == d.groupby(d['model'].astype(str).str.strip())['date'].transform('max')]
    std = {int(round(float(h))) for h in np.asarray(std_hours, dtype=float) if np.isfinite(h)}
    accum = {34: {}, 50: {}, 64: {}}   # thr -> tau -> list of per-model [NE,SE,SW,NW]
    for _, r in d.iterrows():
        thr, tau = r['rad'], r['fhr']
        if thr not in (34.0, 50.0, 64.0) or not np.isfinite(tau):
            continue
        if _anchor is not None:
            _cyc = _atcf_cycle_dt(r['date'])
            if _cyc is not None:
                tau = float(tau) + (_cyc - _anchor).total_seconds() / 3600.0
        tau = int(round(float(tau)))
        if tau not in std:
            continue
        quads = [r['rad1'], r['rad2'], r['rad3'], r['rad4']]
        quads = [float(q) if np.isfinite(q) else 0.0 for q in quads]
        if any(q > 0 for q in quads):
            accum[int(thr)].setdefault(tau, []).append(quads)
    out = {34: {}, 50: {}, 64: {}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        for thr, taus in accum.items():
            for tau, stack in taus.items():
                arr = np.asarray(stack, dtype=float)          # (n_models, 4)
                arr = np.where(arr > 0, arr, np.nan)          # 0 = quadrant not reported
                q = np.nanmean(arr, axis=0)
                out[thr][tau] = [float(v) if np.isfinite(v) else 0.0 for v in q]
    return {k: v for k, v in out.items() if v}

# Raw ensemble-member ATCF IDs -> excluded from the cone-intensity consensus. These are the
# faint spaghetti on the intensity chart, NOT the main model lines; averaging them would re-
# inject the coarse under-deepening bias. Mirrors the member patterns in the model-parsing block.
# Used as a safety net inside intensity_main_population; the primary scope gate is
# _intensity_chart_scope (defined by the intensity chart, near _intensity_family).
_ENS_MEMBER_ID_RE = re.compile(
    r'^(?:GE|AP|CP|CC|EP|EE|NP|NC)\d{2}$|^F0[0-4]\d$|^G0[0-4]\d$|^FE[0-3]\d$|^CHP\d$')

def intensity_main_population(intensity_tracks, fhr_targets):
    """Shared MAIN-model intensity population, aligned to fhr_targets. This is the SINGLE source of
    truth for both the consensus cone's intensity AND the intensity chart's Consensus(Mean)/IQR, so
    the two can never disagree -- both run the identical _intensity_chart_scope gate:
      * ensemble-member clouds are excluded (GEFS/GEPS/EPS/NAVGEM-ens + DeepMind FGN + GenCast +
        FBYT-ens members) -- they're the faint spaghetti, not guidance lines, and a 50-member
        ensemble (FGN) would otherwise outvote every deterministic model 50:1 and hijack the mean;
      * the coarse globals + their ensemble means are excluded (hurricane-scale scope), except the
        interp-set keepers (GFS/ECMWF), matching the bold lines actually drawn on the chart;
      * the FBYT family (baseline / -dry / -e / ens-mean) is COLLAPSED to ONE representative line
        (its per-hour mean) so frostbyte's own aid gets a single vote, not four.
    Returns (stack, names): stack is (n_aids, len(fhr_targets)) with NaN outside each aid's range;
    names is the aligned list of contributing labels. Returns (None, []) if the population is empty."""
    if not intensity_tracks:
        return None, []
    # SAME scope as the plotted chart lines -> the cone and the white dash are one population.
    scoped = _intensity_chart_scope(intensity_tracks, hurricane_only=True)
    if not scoped:
        return None, []
    fhr_targets = np.asarray(fhr_targets, dtype=float)

    def _interp_row(_tr):
        fh = np.asarray(_tr.get('fhr', []), dtype=float)
        vm = np.asarray(_tr.get('vmax', []), dtype=float)
        good = np.isfinite(fh) & np.isfinite(vm) & (vm > 0.0)
        if int(good.sum()) < 3:
            return None
        o = np.argsort(fh[good])
        return np.interp(fhr_targets, fh[good][o], vm[good][o], left=np.nan, right=np.nan)

    rows, used, fbyt_rows, fbyt_names = [], [], [], []
    for _name, _tr in scoped.items():
        _nm = str(_name).strip()
        if _ENS_MEMBER_ID_RE.match(_nm):    # safety net (any raw member the scope didn't drop)
            continue
        _row = _interp_row(_tr)
        if _row is None:
            continue
        if _nm.upper().startswith('FBYT'):   # collapse the whole FBYT family to one line
            fbyt_rows.append(_row)
            fbyt_names.append(_nm)
        else:
            rows.append(_row)
            used.append(_nm)
    if fbyt_rows:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            rows.append(np.nanmean(np.vstack(fbyt_rows), axis=0))
        used.append(f"FBYT*(mean of {len(fbyt_names)})")
    if not rows:
        return None, []
    return np.vstack(rows), used

def intensity_consensus_vmax(intensity_tracks, fhr_targets, min_support=2):
    """Consensus-cone INTENSITY (kt) at fhr_targets: the per-hour MEAN of the shared MAIN-model
    population (intensity_main_population). The cone's SHAPE/POSITION stays the TRACK-guidance mean
    (build_consensus_forecast); only its winds come from here, because the track-member vmax mean is
    dominated by coarse globals that under-deepen. Returns an array aligned to fhr_targets (NaN where
    fewer than min_support aids contribute), or None if the population is too thin.  (Swap
    nanmean->nanmedian if a lone hot hurricane run ever over-inflates the trace.)"""
    stack, used = intensity_main_population(intensity_tracks, fhr_targets)
    if stack is None or stack.shape[0] < min_support:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mean = np.nanmean(stack, axis=0)
    support = np.sum(np.isfinite(stack), axis=0)
    print(f"[DEBUG] Cone intensity population ({len(used)} aids, FBYT collapsed): {sorted(used)}")
    return np.where(support >= min_support, mean, np.nan)

def _unwrap_lons_to_ref(lons, ref):
    """Fold longitudes onto a single continuous frame within +/-180 deg of `ref`.

    JTWC / NWS-Guam cone KMZs store East longitudes in a 'continued' form (E - 360) so a
    dateline-hugging cone stays one un-split polygon -- e.g. 162E arrives as -198.1, 143E as
    -216.6. The current-fix `lon`, however, is a normal positive East value. Mixing the two
    (current fix at +163, forecast points at -198..-216) leaves a ~360 deg jump between the
    first centerline point and the rest, which is exactly what draws the stray horizontal
    forecast line and cone band across the map. Anchoring every longitude to within +/-180 of
    the current fix removes that jump; a real cyclone cone never spans 180 deg of longitude,
    so per-point anchoring also keeps consecutive points continuous. cartopy still wraps the
    result to the correct on-map position, so absolute offset does not matter -- only that the
    sequence is internally continuous."""
    a = np.asarray(lons, dtype=float)
    return ref + ((a - ref + 180.0) % 360.0) - 180.0

def _atcf_cycle_dt(x):
    """An a-deck cycle (YYYYMMDDHH int/str) or a datetime -> tz-aware UTC datetime, else None."""
    if x is None:
        return None
    if isinstance(x, datetime):
        return x if x.tzinfo else x.replace(tzinfo=timezone.utc)
    try:
        return datetime.strptime(str(int(float(x))), '%Y%m%d%H').replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None

# A consensus member whose position at the fix time sits farther than this (deg, great-circle-
# ish) from the fix is following some other vortex; it is left out rather than dragged onto it.
CONSENSUS_MAX_FIX_OFFSET_DEG = 5.0

def align_member_to_fix(fh, la, lo, member_init, anchor_dt, fix_lat, fix_lon):
    """Put one consensus member on the fix's clock and the fix's position.

    Every aid's fhr counts from its OWN init, and the members of a consensus come from mixed
    cycles (00Z globals beside 06Z interpolated aids), so averaging them at the same fhr
    averages positions 6 h apart. EP902026 (2026-09-26): the 06Z fix sat at 11.3N 97.6W and the
    point labeled 12 h later came out at 10.8N -- south of the fix, a backward step -- because
    most members were 00Z runs whose vortex they had analyzed near 10N.

    Two corrections, the way NHC's interpolator builds its early ('I') aids:
      * time -- fhr is re-counted from anchor_dt (the fix time): fhr + (member_init - anchor);
      * position -- the member's position AT the fix time is shifted onto the fix, and the
        same offset is applied to every point (NHC applies a track offset undecayed).
    A member that doesn't reach the fix time keeps its raw positions (nothing to measure the
    offset against); one more than CONSENSUS_MAX_FIX_OFFSET_DEG off returns None.
    Returns (fh, la, lo) as float arrays, or None to drop the member."""
    fh = np.asarray(fh, dtype=float)
    la = np.asarray(la, dtype=float)
    lo = np.asarray(lo, dtype=float)
    _mi, _an = _atcf_cycle_dt(member_init), _atcf_cycle_dt(anchor_dt)
    if _mi is not None and _an is not None:
        fh = fh + (_mi - _an).total_seconds() / 3600.0
    if not (np.isfinite(fix_lat) and np.isfinite(fix_lon)):
        return fh, la, lo
    ok = np.isfinite(fh) & np.isfinite(la) & np.isfinite(lo)
    if int(ok.sum()) < 2:
        return fh, la, lo
    o = np.argsort(fh[ok])
    _fh, _la, _lo = fh[ok][o], la[ok][o], lo[ok][o]
    if not (_fh[0] <= 0.0 <= _fh[-1]):
        return fh, la, lo
    dlat = float(fix_lat) - float(np.interp(0.0, _fh, _la))
    dlon = float(fix_lon) - float(np.interp(0.0, _fh, _lo))
    if np.hypot(dlat, dlon * np.cos(np.deg2rad(float(fix_lat)))) > CONSENSUS_MAX_FIX_OFFSET_DEG:
        return None
    return fh, la + dlat, lo + dlon

def _style_colorbar_frame(cbar, lw=2.0):
    """Rim a colorbar in the FrostByte cyan accent -- same treatment as the map frame,
    title plate and legend box -- instead of matplotlib's default black outline. Covers
    the bar body AND the 'extend' arrow caps (separate patches on some matplotlib
    versions), falling back gracefully across versions."""
    try:
        cbar.outline.set_edgecolor(GLASS_ACCENT)
        cbar.outline.set_linewidth(lw)
    except Exception:
        pass
    try:
        for _p in cbar.ax.patches:
            _p.set_edgecolor(GLASS_ACCENT)
            _p.set_linewidth(lw)
    except Exception:
        pass
    try:
        for _s in cbar.ax.spines.values():
            _s.set_edgecolor(GLASS_ACCENT)
            _s.set_linewidth(lw)
    except Exception:
        pass

def _capture_label(title_suffix, storm_name):
    """GUI result-deck label '<name> — <suffix>', minus the '<name> —' prefix when
    the suffix already names the storm (same de-dupe as _plot_title)."""
    if storm_name and str(storm_name) in title_suffix:
        return title_suffix
    return f"{storm_name} — {title_suffix}"

def _intensity_family(key):
    """Which dimmed member-cloud a track belongs to, or None if it's a main (bold) model."""
    k = str(key)
    if k.startswith('AP'):
        return 'GEFS'
    if k.startswith('CP') or k == 'CC00':
        return 'GEPS'
    if k.startswith('NP') or k == 'NC00':
        return 'NAVGEM-ens'
    if (k.startswith(('EP', 'EE')) and k != 'EEMN'):
        return 'EPS'
    if re.fullmatch(r'F0[0-4]\d', k):
        return 'FGN-ens'
    if re.fullmatch(r'CHP\d', k):
        return 'CHIPS-ens'   # CHIPS alternate-track variants (CHP2..CHP7)
    return None

# --- Intensity-chart SCOPE (shared) --------------------------------------------------------
# One definition of "which aids belong on the intensity chart", used for BOTH the plotted lines
# AND the Consensus(Mean)/IQR + cone intensity, so the white dash is exactly the mean of the bold
# lines shown and the cone can never disagree with the chart. Hurricane-scale intensity aids only:
# coarse globals + their ensembles get their own track products and mostly add noise here.
_INTENSITY_GLOBAL_NAMES = {'GFS', 'ECMWF', 'UKMET', 'CMC', 'NAVGEM', 'JMA-GSM',
                           'GFS ens mean', 'ECMWF ens mean', 'CMC ens mean', 'NAVGEM ens mean',
                           'AIFS', 'GraphCast', 'Pangu', 'FourCastNet'}

_INTENSITY_GLOBAL_FAMILIES = {'GEFS', 'GEPS', 'NAVGEM-ens', 'EPS'}

# AVNI/EMXI exception: the interpolated GFS/ECMWF are core members of the classic '-I' intensity
# set, so those deterministic lines stay even though the other coarse globals are dropped.
_INTENSITY_INTERP_KEEP = {'GFS', 'ECMWF', 'ECMWF ens mean'}

_INTENSITY_EXCLUDE_NAMES = {'GenCast'}   # track-only aid (weak intensity), mean line kept off

# Member-cloud IDs kept off the intensity chart entirely: GenCast G0xx, FBYT-ens FE3x, and the
# DeepMind FGN TC-ensemble members F0xx. The FGN members were previously shown here; Evan moved
# them to the TRACK product only (2026-07-22) -- the DeepMind MEAN line ('DeepMind') still stays.
_INTENSITY_MEMBER_EXCLUDE_RE = re.compile(r'(?:G0[0-4]|FE[0-3]|F0[0-4])\d')

def _intensity_chart_scope(tracks, hurricane_only=True):
    """Filter a track dict to the intensity chart's displayed aids. Drops GenCast + the member
    clouds kept off the panel (GenCast / FBYT-ens / DeepMind-FGN members), and -- when
    hurricane_only -- the coarse globals and their ensembles except the interp-set keepers."""
    out = {k: v for k, v in tracks.items()
           if str(k) not in _INTENSITY_EXCLUDE_NAMES
           and not _INTENSITY_MEMBER_EXCLUDE_RE.fullmatch(str(k).strip())}
    if hurricane_only:
        out = {k: v for k, v in out.items()
               if k in _INTENSITY_INTERP_KEEP
               or (k not in _INTENSITY_GLOBAL_NAMES
                   and _intensity_family(k) not in _INTENSITY_GLOBAL_FAMILIES)}
    return out

def fetch_ecmwf_wave(lon0, lon1, lat0, lat1, timeout=90):
    """Fallback seas field for the marine chart: ECMWF open-data WAM significant wave
    height (`swh`, CC-BY-4.0), used when the GFS-Wave fetch fails outright (NOMADS down
    or a persistent throttle the retries can't clear). Returns (hsig_ft_dataarray,
    cycle_dt) sliced to the basin box with lon/lat ascending, or (None, None) on any
    failure. SYNC (ecmwf-opendata + cfgrib block) -> call via asyncio.to_thread.

    The ECMWF wave grid is already on a -180..180 axis (no 0-360 fold, unlike GFS), and
    `swh` is metres (converted to feet here, same as the GFS path). Tries the ECMWF
    portal then the AWS mirror. NOTE this is the WAM SEAS field only; it carries no 10-m
    wind (that lives in ECMWF's separate 'oper' stream), so on the fallback the wind-barb
    layer -- if enabled -- has no data and is simply omitted."""
    try:
        from ecmwf.opendata import Client
    except Exception as e:                                # noqa: BLE001
        print(f"[DEBUG] ECMWF-Wave fallback: ecmwf-opendata not installed ({e}); skipping.")
        return None, None
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.close()
    try:
        for _src in ('ecmwf', 'aws'):
            try:
                _cl = Client(source=_src)
                _cl.retrieve(stream='wave', type='fc', param='swh', step=0, target=tf.name)
                ds = xr.open_dataset(tf.name, engine='cfgrib', backend_kwargs=dict(indexpath=''))
                h = (ds['swh'] * 3.28084).squeeze()       # m -> ft
                h = h.sortby('longitude').sortby('latitude')
                h = h.sel(longitude=slice(lon0, lon1), latitude=slice(lat0, lat1))
                _cyc = None
                try:
                    _cyc = pd.to_datetime(ds['time'].values).to_pydatetime()
                    if _cyc.tzinfo is None:
                        _cyc = _cyc.replace(tzinfo=timezone.utc)
                except Exception:
                    pass
                ds.close()
                print(f"[DEBUG] ECMWF-Wave fallback via {_src}: seas field valid {_cyc}.")
                return h, _cyc
            except Exception as _e:                        # noqa: BLE001
                print(f"[DEBUG] ECMWF-Wave fallback via {_src} failed "
                      f"({type(_e).__name__}: {_e}); trying next source.")
        return None, None
    finally:
        try:
            os.unlink(tf.name)
        except Exception:
            pass
