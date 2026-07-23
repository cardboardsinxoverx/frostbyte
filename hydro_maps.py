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
import os
import re
import sys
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
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "hydro")
except Exception:
    OUTPUT_DIR = "output"
    CACHE_DIR = os.path.join("cache", "hydro")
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
def _nwps_bbox(xmin, ymin, xmax, ymax, tries=3):
    """One NWPS bbox query -> raw gauge list. Retries on 5xx/timeouts (the API
    504s on large/slow queries), so tiling + retry beats one giant CONUS call."""
    for t in range(tries):
        try:
            r = requests.get(NWPS, params={'bbox.xmin': xmin, 'bbox.ymin': ymin,
                             'bbox.xmax': xmax, 'bbox.ymax': ymax, 'srid': 'EPSG_4326'},
                             headers=_HDRS, timeout=90)
            if r.status_code == 200:
                return r.json().get('gauges', [])
            log.info("NWPS bbox HTTP %s (try %d/%d)", r.status_code, t + 1, tries)
        except Exception as e:                                # noqa: BLE001
            log.info("NWPS bbox %s (try %d/%d)", type(e).__name__, t + 1, tries)
        time.sleep(2.0 * (t + 1))
    return []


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
    for n, (x0, y0, x1, y1) in enumerate(tiles):
        for g in _nwps_bbox(x0, y0, x1, y1):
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
    out = list(by_lid.values())
    if not out:
        raise RuntimeError("NWPS returned no gauges (service down?).")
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


def render_gauge(lat, lon, output=None):
    """River hydrograph (observed + NWM/RFC forecast) for the NWPS gauge nearest
    a clicked lat/lon, with flood-category threshold bands — the point companion
    to the flood maps."""
    g, dist = _nearest_gauge(lat, lon)
    lid = g['lid']
    log.info("Nearest gauge to %.3f,%.3f = %s (%.2f°)", lat, lon, lid, dist)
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
        or g.get('obs_cat') or 'n/a'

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
    fig.text(0.07, 0.877,
             f"NOAA NWPS / National Water Model   ·   {locbits}   ·   current "
             f"{pname.lower()} {cur:.1f} {punits} ({str(ocat).replace('_', ' ')})"
             f"   ·   nearest gauge to {lat:.2f}, {lon:.2f} ({dist:.2f}°)   ·   "
             f"dashed = flood categories",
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


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte NWM/NWPS river flood & streamflow maps.")
    p.add_argument('product', choices=list(_PRODUCTS) + ['gauge', 'regions'])
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--region', default='conus', choices=list(REGIONS))
    p.add_argument('--lat', type=float, default=None, help="latitude (gauge product)")
    p.add_argument('--lon', type=float, default=None, help="longitude (gauge product)")
    p.add_argument('--loc', default=None,
                   help="ICAO or lat/lon for gauge product (e.g. KATL or 34.1/-84.8)")
    args = p.parse_args(argv)
    if args.product == 'regions':
        for k, v in REGIONS.items():
            print(f"  {k:10s} {str(v['extent']):26s} {v['name']}")
        return
    if args.product == 'gauge':
        if args.loc:
            lat, lon = _parse_location(args.loc)
        elif args.lat is not None and args.lon is not None:
            lat, lon = args.lat, args.lon
        else:
            p.error("gauge needs --loc (ICAO or lat/lon) or --lat and --lon")
        render_gauge(lat, lon, output=args.output)
        return
    _PRODUCTS[args.product](region=args.region, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
