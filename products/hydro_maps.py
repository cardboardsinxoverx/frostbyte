"""FrostByte — River Flood Status & Streamflow (NOAA National Water Model / NWPS).

Hydrology for the suite: where rivers are flooding now, where they're forecast to
flood, and how much water is moving. Driven by the NOAA **National Water
Prediction Service** (NWPS) — the operational delivery of the **National Water
Model** — which serves, per river gauge, the observed and NWM/RFC-forecast flood
category plus current flow, with coordinates, in ONE public request.

WHY NWPS AND NOT RAW NWM channel_rt: the raw NWM streamflow files (~13 MB) carry
no geometry — mapping their 2.7 M reaches needs the RouteLink geometry, which
ships only as a 4.68 GB tarball (a non-starter for a distributable app). NWPS
gives the human-meaningful flood *category* (which raw cms cannot) plus flow and
lat/lon in a single ~12 k-gauge CONUS call, cached and cropped per region like
the wave global file. Full-network NWM streamflow is a future enhancement gated
on that geometry.

PRODUCTS:
  floodstatus   Gauges by OBSERVED flood category (major→action) — flooding now.
  floodoutlook  Gauges by FORECAST flood category — the NWM-driven outlook.
  streamflow    Gauges by observed flow (kcfs, log scale) — how much water.

DATA: NWPS  https://api.water.noaa.gov/nwps/v1/gauges  (anonymous HTTPS).
      status.observed / status.forecast .floodCategory ∈ {major, moderate, minor,
      action, no_flooding, low_threshold, not_defined, ...}; observed.secondary =
      flow (kcfs). One CONUS bbox returns every gauge (~42 s); cached ~1 h.

USAGE:  python3 hydro_maps.py <floodstatus|floodoutlook|streamflow> --region <name>
        python3 hydro_maps.py regions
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
import glob
import json
import math
import time
import logging
import argparse
from datetime import datetime, timezone

import numpy as np
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.dates as mdates
from matplotlib.lines import Line2D
from matplotlib.path import Path
import cartopy.crs as ccrs
import cartopy.feature as cfeature
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

from gfswave_maps import (
    _ocean_figure, _finish, _TEXT_OUTLINE, _LINE_OUTLINE, GLASS_ACCENT,
)

log = logging.getLogger("hydro")
# Cache + output under the user-writable dirs (fb_paths) so they work in a
# read-only installed app; a dev checkout resolves them back in-tree.
try:
    import fb_paths
    OUTPUT_DIR = os.path.join(fb_paths.OUTPUT_DIR, "hydro_maps")
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "hydro")
except Exception:
    OUTPUT_DIR = os.path.join("output", "hydro_maps")
    CACHE_DIR = os.path.join("cache", "hydro")
os.makedirs(OUTPUT_DIR, exist_ok=True)
_HDRS = {'User-Agent': 'FrostByte-Hydro/1.0'}
NWPS = "https://api.water.noaa.gov/nwps/v1/gauges"

REGIONS = {
    'conus':      dict(extent=[-125, -66, 23, 50],  name='CONUS'),
    'northeast':  dict(extent=[-82, -66, 37, 47.5], name='Northeast'),
    'southeast':  dict(extent=[-92, -75, 24, 37],   name='Southeast'),
    'midwest':    dict(extent=[-98, -80, 36, 49.5], name='Midwest / Ohio Valley'),
    'splains':    dict(extent=[-107, -90, 25.5, 40],name='Southern Plains'),
    'west':       dict(extent=[-125, -102, 31, 49.5],name='West'),
}

# NWS flood-category display: value -> (colour, label, marker size, z-boost).
CATS = [
    ('major',     '#e040fb', 'Major flood',    150, 6),
    ('moderate',  '#f44336', 'Moderate flood', 110, 5),
    ('minor',     '#ff9800', 'Minor flood',     80, 4),
    ('action',    '#ffd54f', 'Action stage',    55, 3),
    ('no_flooding', '#26a69a', 'No flooding',    9, 1),
]
CAT_COLOR = {c: col for c, col, _l, _s, _z in CATS}
CAT_SIZE = {c: s for c, _col, _l, s, _z in CATS}
FLOOD_CATS = ('major', 'moderate', 'minor', 'action')   # the ones that matter
INACTIVE = ('not_defined', 'out_of_service', 'obs_not_current',
            'fcst_not_current', 'low_threshold', None, '')


# ===========================================================================
# FETCH  (one CONUS NWPS call serves every region + product; cached ~1 h)
# ===========================================================================
def _nwps_bbox(xmin, ymin, xmax, ymax, tries=4):
    """One NWPS bbox query -> raw gauge list, or None if EVERY attempt failed, so
    callers can tell a rate-limited/errored tile from a genuinely empty one (an
    ocean tile returns []). Retries on 5xx/timeouts and, with a longer growing
    backoff, on 429 rate-limits (the API throttles rapid tile bursts)."""
    for t in range(tries):
        wait = 2.0 * (t + 1)
        try:
            r = requests.get(NWPS, params={'bbox.xmin': xmin, 'bbox.ymin': ymin,
                             'bbox.xmax': xmax, 'bbox.ymax': ymax, 'srid': 'EPSG_4326'},
                             headers=_HDRS, timeout=90)
            if r.status_code == 200:
                return r.json().get('gauges', [])
            if r.status_code == 429:                          # throttled: back off harder
                wait = 6.0 * (t + 1)
            log.info("NWPS bbox HTTP %s (try %d/%d)", r.status_code, t + 1, tries)
        except Exception as e:                                # noqa: BLE001
            log.info("NWPS bbox %s (try %d/%d)", type(e).__name__, t + 1, tries)
        if t < tries - 1:
            time.sleep(wait)
    return None


def _latest_good_cache(exclude=None):
    """The prior NWPS cache with the MOST gauges (best spatial coverage), used to
    backfill a rate-limited fetch. Max-by-count skips earlier truncated caches.
    `exclude` is a path to ignore (this hour's own file). -> list or None."""
    best = None
    for p in glob.glob(os.path.join(CACHE_DIR, "nwps_*.json")):
        if exclude and os.path.abspath(p) == os.path.abspath(exclude):
            continue
        try:
            with open(p) as f:
                d = json.load(f)
        except Exception:                                    # noqa: BLE001
            continue
        if d and (best is None or len(d) > len(best)):
            best = d
    return best


def fetch_gauges(max_age_min=60):
    """All CONUS river gauges (obs/forecast flood category + flow + geometry),
    fetched by TILING the domain into smaller bboxes (robust vs the API's 504s on
    a single CONUS call) and de-duping by gauge id. Cached ~1 h; one fetch serves
    every product and region."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H")
    cache = os.path.join(CACHE_DIR, f"nwps_{stamp}.json")
    if os.path.exists(cache) and (time.time() - os.path.getmtime(cache)) < max_age_min * 60:
        with open(cache) as f:
            return json.load(f)
    log.info("Fetching NWPS gauges (tiled)...")
    # 5 lon columns × 3 lat rows over CONUS (+ margins) — each tile is small and
    # fast; overlaps are removed by the lid de-dup.
    xs = np.linspace(-125, -66, 6)
    ys = np.linspace(23, 50, 4)
    tiles = [(xs[i], ys[j], xs[i + 1], ys[j + 1])
             for i in range(len(xs) - 1) for j in range(len(ys) - 1)]
    by_lid = {}
    failed = 0
    for n, (x0, y0, x1, y1) in enumerate(tiles):
        rows = _nwps_bbox(x0, y0, x1, y1)
        if rows is None:                     # tile rate-limited/errored (NOT empty)
            failed += 1
            rows = []
        for g in rows:
            st = g.get('status', {}) or {}
            obs, fc = st.get('observed', {}) or {}, st.get('forecast', {}) or {}
            try:
                lat, lon = float(g['latitude']), float(g['longitude'])
            except (KeyError, TypeError, ValueError):
                continue
            if not (-180 <= lon <= 0 and 15 <= lat <= 72):
                continue
            lid = g.get('lid')
            if lid in by_lid:
                continue
            flow = obs.get('secondary')
            by_lid[lid] = {
                'lid': lid, 'name': g.get('name'), 'lat': lat, 'lon': lon,
                'obs_cat': obs.get('floodCategory'), 'fcst_cat': fc.get('floodCategory'),
                'flow': flow if isinstance(flow, (int, float)) and flow > -900 else None,
            }
        print(f"PROGRESS {0.1 + 0.85 * (n + 1) / len(tiles):.3f} "
              f"NWPS tiles {n + 1}/{len(tiles)} · {len(by_lid)} gauges", flush=True)
        if n < len(tiles) - 1:
            time.sleep(0.5)                  # pace tiles so we don't trip the 429 throttle
    out = list(by_lid.values())

    # A rate-limited fetch drops WHOLE regions (e.g. everything east of ~83°W).
    # Never let that truncated set become the canonical hourly cache and poison
    # every product/region: backfill the gaps from the best prior cache, and only
    # persist when we end up with full coverage (a clean fetch, or a successful
    # backfill). A partial with nothing to fall back on is served but NOT saved,
    # so the next call retries instead of locking the gap in for the whole hour.
    complete = failed == 0
    if failed:
        prev = _latest_good_cache(exclude=cache)
        if prev:
            merged = {g['lid']: g for g in prev}
            merged.update({g['lid']: g for g in out})        # fresh tiles win
            out = list(merged.values())
            complete = True
            log.warning("NWPS: %d/%d tiles failed; backfilled from last good "
                        "cache -> %d gauges.", failed, len(tiles), len(out))
        else:
            log.warning("NWPS: %d/%d tiles failed, no prior cache to backfill; "
                        "serving %d gauges without caching.", failed, len(tiles), len(out))
    if not out:
        raise RuntimeError("NWPS returned no gauges (service down?).")
    if complete:
        with open(cache, 'w') as f:
            json.dump(out, f)
        log.info("NWPS: %d gauges cached", len(out))
    return out


# ===========================================================================
# BASE MAP
# ===========================================================================
def _base_map(extent):
    fig, ax, geom = _ocean_figure(extent)
    ax.add_feature(cfeature.LAND.with_scale('50m'), facecolor='#232a33', zorder=0.5)
    ax.add_feature(cfeature.OCEAN.with_scale('50m'), facecolor='#1a2733', zorder=0.4)
    ax.add_feature(cfeature.LAKES.with_scale('50m'), facecolor='#1a2733',
                   edgecolor='#3a5566', linewidth=0.4, zorder=0.9)
    ax.add_feature(cfeature.RIVERS.with_scale('50m'), edgecolor='#3d6b8a',
                   linewidth=0.6, alpha=0.8, zorder=1.0)
    ax.add_feature(cfeature.STATES.with_scale('50m'), edgecolor='#5a6675',
                   linewidth=0.6, zorder=1.5)
    ax.add_feature(cfeature.COASTLINE.with_scale('50m'), edgecolor=GLASS_ACCENT,
                   linewidth=0.9, zorder=1.6)
    ax.add_feature(cfeature.BORDERS.with_scale('50m'), edgecolor=GLASS_ACCENT,
                   linewidth=0.8, zorder=1.6)
    gl = ax.gridlines(draw_labels=True, alpha=0.35, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.5, zorder=2,
                      path_effects=_LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 9, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    gl.ylabel_style = {'size': 9, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    return fig, ax, geom


def _in(extent, g):
    return extent[0] <= g['lon'] <= extent[1] and extent[2] <= g['lat'] <= extent[3]


# ===========================================================================
# PRODUCTS
# ===========================================================================
def _render_category(product, gauges, region, cat_key, output):
    r = REGIONS[region]
    extent = r['extent']
    sub = [g for g in gauges if _in(extent, g)]
    fig, ax, geom = _base_map(extent)

    # Inactive/undefined gauges: faint gray context dots.
    inact = [g for g in sub if g[cat_key] in INACTIVE]
    if inact:
        ax.scatter([g['lon'] for g in inact], [g['lat'] for g in inact], s=4,
                   c='#4b5563', alpha=0.5, zorder=3, transform=ccrs.PlateCarree(),
                   edgecolors='none')
    # Everything with a real category, drawn worst-on-top.
    counts = {}
    for cat, color, label, size, zb in CATS:
        pts = [g for g in sub if g[cat_key] == cat]
        counts[cat] = len([g for g in gauges if g[cat_key] == cat])  # national count
        if not pts:
            continue
        ax.scatter([g['lon'] for g in pts], [g['lat'] for g in pts], s=size,
                   c=color, alpha=0.95, zorder=3 + zb, transform=ccrs.PlateCarree(),
                   edgecolors='black', linewidths=0.5)

    # Legend with NATIONAL counts (context beyond the crop).
    handles = [Line2D([0], [0], marker='o', linestyle='', markerfacecolor=col,
               markeredgecolor='black', markersize=np.sqrt(sz) * 0.9,
               label=f"{lab}  ({counts.get(cat, 0)})")
               for cat, col, lab, sz, _z in CATS]
    leg = ax.legend(handles=handles, loc='lower left', fontsize=9, framealpha=0.9,
                    facecolor='#20262F', edgecolor=GLASS_ACCENT, labelcolor='white',
                    title='Flood category (national gauge count)')
    leg.get_title().set_color('white')
    leg.set_zorder(20)

    kind = 'Observed' if cat_key == 'obs_cat' else 'Forecast'
    main = (f"River {kind} Flood Status — {r['name']}\n"
            f"NOAA National Water Model / NWPS  ·  {len(sub)} gauges shown")
    n_flood = sum(counts.get(c, 0) for c in FLOOD_CATS)
    bits = [f"{n_flood} U.S. gauges at/above flood stage" if kind == 'Observed'
            else f"{n_flood} U.S. gauges forecast to flood", "src: NOAA NWPS"]
    return _finish(fig, ax, geom, main, bits, output)


def render_floodstatus(region='conus', output=None):
    g = fetch_gauges()
    return _render_category('floodstatus', g, region, 'obs_cat',
                            output or os.path.join(OUTPUT_DIR, f"hydro_floodstatus_{region}.png"))


def render_floodoutlook(region='conus', output=None):
    g = fetch_gauges()
    return _render_category('floodoutlook', g, region, 'fcst_cat',
                            output or os.path.join(OUTPUT_DIR, f"hydro_floodoutlook_{region}.png"))


def render_streamflow(region='conus', output=None):
    r = REGIONS[region]
    extent = r['extent']
    gauges = fetch_gauges()
    sub = [g for g in gauges if _in(extent, g) and g['flow'] is not None and g['flow'] > 0]
    fig, ax, geom = _base_map(extent)
    if not sub:
        raise RuntimeError("No gauges with flow in region.")
    flows = np.array([g['flow'] for g in sub])          # kcfs
    lo, hi = np.nanpercentile(flows, 2), np.nanpercentile(flows, 98)
    norm = mcolors.LogNorm(vmin=max(lo, 0.01), vmax=max(hi, 1.0))
    cmap = plt.cm.turbo
    sizes = 8 + 60 * np.clip((np.log10(flows + 0.1) - np.log10(max(lo, 0.01))) /
                             (np.log10(max(hi, 1.0)) - np.log10(max(lo, 0.01)) + 1e-6), 0, 1)
    sc = ax.scatter([g['lon'] for g in sub], [g['lat'] for g in sub], c=flows,
                    s=sizes, cmap=cmap, norm=norm, alpha=0.9, zorder=4,
                    transform=ccrs.PlateCarree(), edgecolors='black', linewidths=0.3)
    from gfswave_maps import _glass_cbar
    _glass_cbar(fig, geom, sc, 0.12, 0.76, 'Observed streamflow (kcfs, log scale)',
                extend='both')
    main = (f"River Streamflow — {r['name']}\n"
            f"NOAA National Water Model / NWPS  ·  {len(sub)} gauges")
    bits = ["observed flow (kcfs)", "src: NOAA NWPS"]
    return _finish(fig, ax, geom, main, bits,
                   output or os.path.join(OUTPUT_DIR, f"hydro_streamflow_{region}.png"))


# ===========================================================================
# POINT HYDROGRAPH  (nearest NWPS gauge to a clicked lat/lon)
# ===========================================================================
NWPS_GAUGE = "https://api.water.noaa.gov/nwps/v1/gauges"
NWS_ZONE_URL = "https://api.weather.gov/zones"     # UGC county/zone -> geometry
# Observed flood-category severity for ranking gauges within a UGC area
# (higher = worse). Anything else (no_flooding / not_defined / None) ranks 0.
_CAT_SEVERITY = {'major': 4, 'moderate': 3, 'minor': 2, 'action': 1}
# Flood-category threshold line colors (match the map legend CATS).
_CAT_ORDER = [('major', '#e040fb'), ('moderate', '#f44336'),
              ('minor', '#ff9800'), ('action', '#ffd54f')]


def _nearest_gauge(lat, lon, max_deg=1.5):
    """Nearest NWPS gauge to (lat, lon) from the cached CONUS set, within
    `max_deg` (great-circle-ish, longitude scaled by cos-lat). Raises if none."""
    gauges = fetch_gauges()
    clat = math.cos(math.radians(lat))
    best, bestd = None, 1e9
    for g in gauges:
        d = math.hypot(g['lat'] - lat, (g['lon'] - lon) * clat)
        if d < bestd:
            best, bestd = g, d
    if best is None or bestd > max_deg:
        raise RuntimeError(f"No river gauge within {max_deg}° of "
                           f"{lat:.2f},{lon:.2f} (nearest {bestd:.2f}°).")
    return best, bestd


def _zone_geom(ugc, timeout=20):
    """(rings, label) for a UGC county/zone code from the NWS zones API. `rings`
    is a list of exterior rings [(lon, lat), ...]; `label` is e.g. 'Forsyth, GA'.
    Zone shapes are static, so successful lookups are cached to disk. Returns
    ([], ugc) on any failure."""
    ugc = ugc.upper()
    ztype = 'county' if len(ugc) >= 3 and ugc[2] == 'C' else 'forecast'
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache = os.path.join(CACHE_DIR, f"zone_{ugc}.json")
    if os.path.exists(cache):
        try:
            with open(cache) as f:
                d = json.load(f)
            return d['rings'], d.get('label', ugc)
        except Exception:                                # noqa: BLE001
            pass
    try:
        r = requests.get(f"{NWS_ZONE_URL}/{ztype}/{ugc}", timeout=timeout,
                         headers={'User-Agent': _HDRS['User-Agent'],
                                  'Accept': 'application/geo+json'})
        if r.status_code != 200:
            return [], ugc
        j = r.json() or {}
    except Exception:                                    # noqa: BLE001
        return [], ugc
    geom = j.get('geometry') or {}
    props = j.get('properties') or {}
    coords = geom.get('coordinates') or []
    if geom.get('type') == 'Polygon':
        raw = [coords[0]] if coords else []
    elif geom.get('type') == 'MultiPolygon':
        raw = [poly[0] for poly in coords if poly]       # exterior ring per part
    else:
        raw = []
    rings = [[(float(x), float(y)) for x, y in ring] for ring in raw if ring]
    nm, st = props.get('name'), props.get('state')
    label = f"{nm}, {st}" if nm and st else (nm or ugc)
    if rings:
        try:
            with open(cache, 'w') as f:
                json.dump({'rings': rings, 'label': label}, f)
        except Exception:                                # noqa: BLE001
            pass
    return rings, label


def _rings_bbox_centroid(rings):
    """(xmin, ymin, xmax, ymax, clat, clon) for a set of (lon, lat) rings."""
    xs = [p[0] for ring in rings for p in ring]
    ys = [p[1] for ring in rings for p in ring]
    return (min(xs), min(ys), max(xs), max(ys),
            sum(ys) / len(ys), sum(xs) / len(xs))


def _in_rings(rings, lon, lat):
    """True if (lon, lat) falls inside any of the exterior rings."""
    return any(Path(ring).contains_point((lon, lat)) for ring in rings)


def _gauge_for_ugc(ugc):
    """Resolve a UGC county/zone code to the single most relevant NWPS gauge:
    the one at the highest observed flood category inside that area, tie-broken
    by proximity to the area centroid (so when nothing is flooding this reduces
    to nearest-to-centroid). Queries ONLY the county/zone bbox -- not the ~10 k
    national set -- with the cached national set as a fallback only if that small
    query comes back rate-limited or empty. Returns (lid, context)."""
    rings, label = _zone_geom(ugc)
    if not rings:
        raise RuntimeError(f"Could not resolve UGC '{ugc}' via the NWS zones API "
                           f"-- check the code, or use a gauge id / lat-lon.")
    xmin, ymin, xmax, ymax, clat, clon = _rings_bbox_centroid(rings)
    cand = []                                    # (lid, lat, lon, obs_category)
    pad = 0.05                                    # nudge the bbox past the border
    for g in _nwps_bbox(xmin - pad, ymin - pad, xmax + pad, ymax + pad):
        try:
            glat, glon = float(g['latitude']), float(g['longitude'])
        except (KeyError, TypeError, ValueError):
            continue
        if _in_rings(rings, glon, glat):
            cat = ((g.get('status', {}) or {}).get('observed', {}) or {}).get('floodCategory')
            cand.append((g.get('lid'), glat, glon, cat))
    if not cand:                                  # rate-limited or genuinely none
        log.info("County bbox query empty for %s; using cached national set.", ugc)
        for g in fetch_gauges():
            if _in_rings(rings, g['lon'], g['lat']):
                cand.append((g['lid'], g['lat'], g['lon'], g.get('obs_cat')))
    if not cand:
        raise RuntimeError(f"No NWPS river gauge found within {label} ({ugc}).")
    clat_cos = math.cos(math.radians(clat))

    def _rank(c):
        _lid, glat, glon, cat = c
        return (_CAT_SEVERITY.get(cat, 0),
                -math.hypot(glat - clat, (glon - clon) * clat_cos))
    lid, _glat, _glon, cat = max(cand, key=_rank)
    pick = 'most-flooded' if _CAT_SEVERITY.get(cat, 0) > 0 else 'nearest to centroid'
    log.info("UGC %s (%s): %d gauge(s) in area, picked %s (%s, cat=%s).",
             ugc, label, len(cand), lid, pick, cat or 'none')
    return lid, {'kind': 'ugc', 'ugc': ugc, 'label': label, 'pick': pick,
                 'n': len(cand)}


def _parse_series(sec):
    """NWPS stageflow section -> (times[datetime], primary[float], name, units).
    Drops missing (< -900) points."""
    name = (sec.get('primaryName') or 'Stage').strip() or 'Stage'
    units = (sec.get('primaryUnits') or 'ft').strip() or 'ft'
    ts, vs = [], []
    for p in sec.get('data', []) or []:
        try:
            v = float(p.get('primary'))
        except (TypeError, ValueError):
            continue
        if v < -900:
            continue
        try:
            t = datetime.fromisoformat(p['validTime'].replace('Z', '+00:00'))
        except Exception:                            # noqa: BLE001
            continue
        ts.append(t)
        vs.append(v)
    return ts, vs, name, units


def render_gauge(lat=None, lon=None, lid=None, context=None, output=None):
    """River hydrograph (observed + NWM/RFC forecast) with flood-category
    threshold bands — the point companion to the flood maps. Target the gauge
    either directly by `lid` (from a UGC or gauge-id lookup) or by `lat`/`lon`
    (the nearest gauge to a clicked point). `context` drives the sub-header
    locator line."""
    if lid is None:
        if lat is None or lon is None:
            raise ValueError("render_gauge needs a gauge lid or both lat & lon.")
        g, dist = _nearest_gauge(lat, lon)
        lid = g['lid']
        context = {'kind': 'nearest', 'lat': lat, 'lon': lon, 'dist': dist}
        log.info("Nearest gauge to %.3f,%.3f = %s (%.2f°)", lat, lon, lid, dist)
    context = context or {'kind': 'id'}
    log.info("Rendering hydrograph for gauge %s.", lid)
    meta = requests.get(f"{NWPS_GAUGE}/{lid}", headers=_HDRS, timeout=45).json()
    sf = requests.get(f"{NWPS_GAUGE}/{lid}/stageflow", headers=_HDRS, timeout=45).json()
    to, vo, pname, punits = _parse_series(sf.get('observed', {}) or {})
    tf, vf, _fn, _fu = _parse_series(sf.get('forecast', {}) or {})
    if not to and not vf:
        raise RuntimeError(f"Gauge {lid} has no stage/flow time series.")

    # Category thresholds in the primary metric (stage or flow).
    flood = meta.get('flood', {}) or {}
    cats = flood.get('categories', {}) or {}
    metric = 'flow' if pname.lower().startswith('flow') else 'stage'
    thr = {}
    for cat, _c in _CAT_ORDER:
        v = (cats.get(cat, {}) or {}).get(metric)
        if isinstance(v, (int, float)) and v > -900:
            thr[cat] = float(v)

    from forecast_meteogram import (draw_frostbyte_header, GLASS_ACCENT,
                                    FIG_BG_COLOR, TEXT_OUTLINE, style_legend)
    fig = plt.figure(figsize=(16, 8), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.09, 0.9, 0.76])
    ax.set_facecolor('#20262F')
    for sp in ax.spines.values():
        sp.set_color(GLASS_ACCENT)
    # Tick marks/spines cyan, but tick NUMBERS white (suite convention — matches
    # the lat/lon labels on the map products). labelcolor survives redraws.
    ax.tick_params(colors=GLASS_ACCENT, labelcolor='white', labelsize=9)
    ax.grid(True, color='#3A4450', linewidth=0.6, alpha=0.7)

    allv = [v for v in (vo + vf)]
    ymin, ymax = (min(allv), max(allv)) if allv else (0, 1)
    # Category bands (shaded from each threshold up to the next / top).
    ordered = sorted(thr.items(), key=lambda kv: kv[1])
    band_col = dict(_CAT_ORDER)
    top = max(ymax, max(thr.values()) if thr else ymax) * 1.08 + 1e-6
    for i, (cat, lev) in enumerate(ordered):
        hi = ordered[i + 1][1] if i + 1 < len(ordered) else top
        ax.axhspan(lev, hi, color=band_col[cat], alpha=0.13, zorder=0)
        ax.axhline(lev, color=band_col[cat], lw=1.2, ls='--', alpha=0.9, zorder=1)
        ax.text(0.004, lev, f" {cat.title()} ({lev:g})", transform=ax.get_yaxis_transform(),
                color=band_col[cat], fontsize=9, fontweight='bold', va='bottom',
                ha='left', path_effects=TEXT_OUTLINE, zorder=6)

    if to:
        ax.plot(to, vo, color='#00BFFF', lw=2.4, zorder=4, label='Observed',
                path_effects=TEXT_OUTLINE)
        ax.scatter([to[-1]], [vo[-1]], s=45, color='white', edgecolor='#00BFFF',
                   zorder=5, linewidths=1.5)
    if tf:
        ax.plot(tf, vf, color='#ffb74d', lw=2.4, ls=(0, (6, 2)), zorder=4,
                label='Forecast (NWM/RFC)', path_effects=TEXT_OUTLINE)
    now = datetime.now(timezone.utc)
    ax.axvline(now, color='white', lw=1.0, alpha=0.5, ls=':', zorder=2)
    ax.set_ylabel(f"{pname} ({punits})", color=GLASS_ACCENT, fontsize=12,
                  fontweight='bold', path_effects=TEXT_OUTLINE)
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%a\n%m/%d'))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=12))
    for lb in ax.get_xticklabels():
        lb.set_color('white')
        lb.set_path_effects(TEXT_OUTLINE)
    for lb in ax.get_yticklabels():
        lb.set_color('white')
        lb.set_path_effects(TEXT_OUTLINE)
    leg = ax.legend(loc='upper left', fontsize=10)
    style_legend(leg)

    cur = vo[-1] if vo else (vf[0] if vf else float('nan'))
    ocat = (meta.get('status', {}) or {}).get('observed', {}).get('floodCategory') \
        or 'n/a'

    def _abbr(x):                                    # wfo/state come as dicts
        return (x.get('abbreviation') or x.get('name') or '') if isinstance(x, dict) else (x or '')
    gname = (meta.get('name') or lid).strip()
    locbits = " ".join(b for b in (_abbr(meta.get('state')), _abbr(meta.get('wfo'))) if b)
    title = f"River Hydrograph — {gname}  ({lid})"
    # This is a short (8-in-tall) figure, so the header badge/plate — which size
    # as a fraction of figure HEIGHT — must be scaled up to stay proportional to
    # the wide product (the default 0.042/0.030 render ~half-size here). Emblem
    # centred on a taller glass plate, matching the map products.
    draw_frostbyte_header(fig, title, x0=0.07, x1=0.97, band_bottom=0.90,
                          plate_h=0.075, badge_size=0.11, badge_align='center')
    kind = context.get('kind')
    if kind == 'nearest':
        locator = (f"nearest gauge to {context['lat']:.2f}, {context['lon']:.2f} "
                   f"({context['dist']:.2f}°)")
    elif kind == 'ugc':
        locator = (f"{context['label']} [{context['ugc']}]  ·  {context['pick']} "
                   f"of {context['n']} gauge(s) in area")
    else:
        locator = f"gauge {lid}"
    fig.text(0.07, 0.877,
             f"NOAA NWPS / National Water Model   ·   {locbits}   ·   current "
             f"{pname.lower()} {cur:.1f} {punits} ({str(ocat).replace('_', ' ')})"
             f"   ·   {locator}   ·   dashed = flood categories",
             fontsize=10, color=GLASS_ACCENT, fontweight='bold',
             path_effects=TEXT_OUTLINE, ha='left', va='center')

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = output or os.path.join(OUTPUT_DIR, f"hydro_gauge_{lid}.png")
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {out}", flush=True)
    return out


_PRODUCTS = {
    'floodstatus': render_floodstatus,
    'floodoutlook': render_floodoutlook,
    'streamflow': render_streamflow,
}


def _parse_location(loc_input):
    """'lat/lon', 'lat, lon', or an ICAO code -> (lat, lon). Mirrors the
    meteogram/plume parser so the GUI 'River gauge' button accepts the same
    input the click-to-inspect menu passes as --lat/--lon."""
    loc_input = loc_input.strip()
    if '/' in loc_input:
        lat_str, lon_str = loc_input.split('/', 1)
        return round(float(lat_str), 4), round(float(lon_str), 4)
    parts = [p for p in re.split(r'[,\s]+', loc_input) if p]
    if len(parts) == 2:
        try:
            return round(float(parts[0]), 4), round(float(parts[1]), 4)
        except ValueError:
            pass
    icao = loc_input.upper()
    if len(icao) == 3:
        icao = 'K' + icao
    try:
        import airportsdata
    except Exception:
        raise SystemExit("airportsdata not installed; use lat/lon instead.")
    airports = airportsdata.load('ICAO')
    if icao not in airports:
        raise SystemExit(f"Unknown ICAO code: {icao}")
    a = airports[icao]
    return round(a['lat'], 4), round(a['lon'], 4)


def _resolve_loc(loc_input):
    """Resolve a --loc string to a render target, WITHOUT the national gauge
    crawl where possible:
      ('lid', lid, context)   -- a UGC county/zone code (GAC117) or a raw NWS
                                 gauge id (LWRG1): the gauge is targeted directly.
      ('point', lat, lon)     -- lat/lon or an ICAO code: nearest gauge to that
                                 point (the original click-to-inspect behavior).
    """
    s = loc_input.strip().upper()
    # UGC county/zone: 2-letter state + C|Z + 3 digits (GAC117 county, GAZ021 zone).
    if re.fullmatch(r'[A-Z]{2}[CZ]\d{3}', s):
        lid, ctx = _gauge_for_ugc(s)
        return ('lid', lid, ctx)
    # Raw NWS gauge id (NWSLI): 5 alphanumerics, 4 leading letters + a digit
    # (e.g. LWRG1, CEDG1). No ICAO is 5 chars, so this can't collide with one.
    if len(s) == 5 and s[:4].isalpha() and s[-1].isdigit():
        return ('lid', s, {'kind': 'id'})
    # Everything else (lat/lon, ICAO) -> a point; nearest gauge as before.
    lat, lon = _parse_location(loc_input)
    return ('point', lat, lon)


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte NWM/NWPS river flood & streamflow maps.")
    p.add_argument('product', choices=list(_PRODUCTS) + ['gauge', 'regions'])
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--region', default='conus', choices=list(REGIONS))
    p.add_argument('--lat', type=float, default=None, help="latitude (gauge product)")
    p.add_argument('--lon', type=float, default=None, help="longitude (gauge product)")
    p.add_argument('--loc', default=None,
                   help="gauge target: UGC county/zone (GAC117), NWS gauge id "
                        "(LWRG1), ICAO (KATL), or lat/lon (34.1/-84.8)")
    args = p.parse_args(argv)
    if args.product == 'regions':
        for k, v in REGIONS.items():
            print(f"  {k:10s} {str(v['extent']):26s} {v['name']}")
        return
    if args.product == 'gauge':
        if args.loc:
            target = _resolve_loc(args.loc)
            if target[0] == 'lid':
                render_gauge(lid=target[1], context=target[2], output=args.output)
            else:
                render_gauge(lat=target[1], lon=target[2], output=args.output)
        elif args.lat is not None and args.lon is not None:
            render_gauge(lat=args.lat, lon=args.lon, output=args.output)
        else:
            p.error("gauge needs --loc (UGC, gauge id, ICAO, or lat/lon) "
                    "or --lat and --lon")
        return
    _PRODUCTS[args.product](region=args.region, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
