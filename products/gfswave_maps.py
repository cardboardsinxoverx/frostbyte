"""FrostByte — Ocean Waves & Swell (NOAA GFS-Wave / WAVEWATCH III).

A standalone ocean-domain product family in the mould of the *_sst_currents.py
scripts: self-contained glass-theme figures, one raw global download shared by
every region (like the RTOFS cache), the FrostByte emblem + in-map watermark.

DATA — NOAA's *free, public* WAVEWATCH III implementation, i.e. GFS-Wave. This
is the NCEP community model, NOT the Navy/FNMOC restricted configuration. Source
is the same NOMADS tree the marine key-messages product already pulls from:

    gfs.{YYYYMMDD}/{HH}/wave/gridded/gfswave.t{HH}z.global.0p25.f{FHR:03d}.grib2

f000 is the analysis (nowcast seas); any forecast hour is the same file name with
FHR stepped. One global 0.25-deg file (~12 MB) carries every field and serves
every region, so it is cached once per (cycle, fhr) under cache/ and cropped per
region. If GFS-Wave is down/throttled past its retries, significant wave height
falls back to ECMWF open-data WAM `swh` (CC-BY-4.0) so the anchor map still draws.

FIELDS (probed live off the operational file):
  surface group (typeOfLevel='surface'):
    swh   Sig. height of combined wind waves + swell   (the anchor)
    perpw / dirpw   Primary wave mean period / direction
    shww / mpww / wvdir   Wind-wave height / period / direction
    ws / wdir / u / v     10-m wind
  partition group (typeOfLevel='orderedSequenceData', 3 partitions):
    shts / mpts / swdir   Total-swell height / mean period / direction, per train

PRODUCTS:
  htsgw       Significant wave height (ft, m in parens) + 10-m wind barbs
  swell       Primary swell period (s) fill + propagation-direction arrows
  windsea     Locally-generated wind-sea height + direction
  swelltrains Up to 3 separated swell trains — the novel one: combined-swell
              height fill + one period-coloured arrow field per train
  point       Point time-series (height / period / direction) at a lat/lon

Height is shown in FEET as the primary unit (US marine/surf convention, matching
the °F/hPa buoy blend) with METRES in parentheses on every colorbar; period is
seconds. Longitudes are folded 0-360 -> -180..180 so basin slices work.

USAGE:
  python3 gfswave_maps.py <product> --region <name> [--fhr N] [out.png]
  python3 gfswave_maps.py point --lat 31.0 --lon -75.0 [--hours 0-120/6]
  python3 gfswave_maps.py regions          # list region windows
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
import sys
import json
import time
import math
import logging
import argparse
import tempfile
import urllib.request
from datetime import datetime, timezone, timedelta

# Import fb_paths BEFORE xarray/cfgrib so eccodes gets pointed at the bundled
# grib definitions (installed app has no `conda activate` to set the path, and
# our transitive pull-in via tropical_outlook_wpac is behind a try/except).
try:
    import fb_paths  # noqa: F401  (side effect: hardens stdio + eccodes path)
except Exception:                                             # noqa: BLE001
    pass

import numpy as np
import fb_banner        # broadcast banner (shared house header)
import xarray as xr
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib import patheffects
from matplotlib.patches import FancyBboxPatch, Rectangle
import cartopy.crs as ccrs
import cartopy.feature as cfeature

# FrostByte emblem + in-map watermark, shared with the ocean/outlook suite.
# Both guarded: a missing helper degrades to a text banner / no watermark, never
# fatal (same contract as wpac_sst_currents.py).
try:
    from tropical_outlook_wpac import draw_frostbyte_icon, BADGE_SIZE
except Exception:                                             # noqa: BLE001
    draw_frostbyte_icon, BADGE_SIZE = None, 0.075
try:
    from fb_watermark import draw_map_watermark
except Exception:                                             # noqa: BLE001
    draw_map_watermark = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# NOMADS throttles bare/absent user-agents first; identify the fetcher.
_HDRS = {'User-Agent': 'FrostByte-Marine/1.0 (GFS-Wave)'}
_M_TO_FT = 3.28084
# Cache + default output go to the user-writable dirs (fb_paths) so they work
# in a read-only installed app; a dev checkout resolves them back in-tree.
try:
    CACHE_DIR = fb_paths.CACHE_DIR
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
except (NameError, AttributeError):
    CACHE_DIR, OUTPUT_DIR = 'cache', 'output'

# --- FrostByte glass theme accents (shared across the suite) ---
GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'
LAND_FILL = '#1C1F28'


# ---------------------------------------------------------------------------
# Region registry.  extent = [lon_min, lon_max, lat_min, lat_max] on -180..180.
# Windows deliberately reuse the basin boxes of the sibling products so the wave
# maps pair up with the SST / shear / outlook maps for the same basin.
# ---------------------------------------------------------------------------
REGIONS = {
    'global':   dict(extent=[-180, 180, -72, 72],  name='Global',
                     sub='Global 0.25° wave field'),
    'atlantic': dict(extent=[-100, -10, 5, 55],    name='Atlantic, Gulf & Caribbean',
                     sub='North Atlantic basin'),
    'epac':     dict(extent=[-140, -80, 5, 40],    name='Eastern Pacific',
                     sub='East Pacific basin'),
    'wpac':     dict(extent=[100, 180, 0, 40],     name='Western Pacific',
                     sub='West Pacific basin'),
    'useast':   dict(extent=[-82, -58, 23, 46],    name='U.S. East Coast',
                     sub='Western North Atlantic shelf'),
    'uswest':   dict(extent=[-130, -113, 30, 49],  name='U.S. West Coast',
                     sub='Eastern North Pacific shelf'),
    'mideast':  dict(extent=[30, 78, 5, 32],       name='Arabian Sea & Persian Gulf',
                     sub='Red Sea · Gulf of Oman · Arabian Gulf'),
}

# Surface fields to lift out of the grib (cfgrib shortName -> our attr name).
_SURFACE_VARS = {
    'swh': 'swh', 'perpw': 'perpw', 'dirpw': 'dirpw',
    'shww': 'shww', 'mpww': 'mpww', 'wvdir': 'wvdir',
    'ws': 'ws', 'wdir': 'wdir', 'u': 'u', 'v': 'v',
}
_PARTITION_VARS = {'shts': 'shts', 'mpts': 'mpts', 'swdir': 'swdir'}


# ===========================================================================
# FETCH LAYER
# ===========================================================================
class WaveData:
    """Decoded, cropped GFS-Wave fields for one region + forecast hour. Every
    field is an xarray DataArray on (latitude, longitude) except the partition
    trio which carry a leading `orderedSequenceData` (train) axis. Heights are
    FEET; periods seconds; directions meteorological degrees (coming-FROM)."""
    def __init__(self):
        self.cycle = None          # model cycle datetime (UTC)
        self.fhr = 0
        self.valid = None          # cycle + fhr
        self.source = 'GFS-Wave'
        self.extent = None
        for a in list(_SURFACE_VARS.values()) + list(_PARTITION_VARS.values()):
            setattr(self, a, None)


def _cycle_walk():
    """Yield the last 12 synoptic cycles, newest first."""
    base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    base = base.replace(hour=(base.hour // 6) * 6)
    for k in range(12):
        yield base - timedelta(hours=6 * k)


def _grib_url(dt, fhr):
    return (f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/"
            f"gfs.{dt:%Y%m%d}/{dt.hour:02d}/wave/gridded/"
            f"gfswave.t{dt.hour:02d}z.global.0p25.f{fhr:03d}.grib2")


def _head_ok(url, tries=3):
    """HEAD-probe a cycle. 200 -> exists; 404 -> not posted (caller walks older);
    transient (429/302/timeout) -> retry. Mirrors the marine-product probe."""
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers=_HDRS, method='HEAD')
            with urllib.request.urlopen(req, timeout=20) as r:
                if r.status == 200:
                    return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            logging.info(f"GFS-Wave HEAD {e.code} (try {t+1}/{tries})")
        except Exception as e:                                # noqa: BLE001
            logging.info(f"GFS-Wave HEAD {type(e).__name__} (try {t+1}/{tries})")
        if t < tries - 1:
            time.sleep(1.5 * (t + 1))
    return False


def _download(url, dest, tries=3):
    """Download a grib to `dest` with retries; returns True on a plausible file."""
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers=_HDRS)
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
            if data and len(data) > 5000:
                with open(dest, 'wb') as f:
                    f.write(data)
                return True
            logging.info(f"GFS-Wave GET short read (try {t+1}/{tries})")
        except Exception as e:                                # noqa: BLE001
            logging.info(f"GFS-Wave GET {type(e).__name__} (try {t+1}/{tries})")
        if t < tries - 1:
            time.sleep(2.0 * (t + 1))
    return False


def _grib_at(cycle, fhr):
    """Cache + return the global grib for a SPECIFIC cycle + forecast hour, or
    None if that file isn't posted. The file is global, so one download serves
    every region — cached as cache/gfswave_{YYYYMMDDHH}_f{fhr:03d}.grib2."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache = os.path.join(CACHE_DIR, f"gfswave_{cycle:%Y%m%d%H}_f{fhr:03d}.grib2")
    if os.path.exists(cache) and os.path.getsize(cache) > 5000:
        return cache
    url = _grib_url(cycle, fhr)
    if not _head_ok(url):
        return None
    tmp = cache + '.part'
    if _download(url, tmp):
        os.replace(tmp, cache)
        logging.info(f"GFS-Wave cached {os.path.basename(cache)}")
        return cache
    return None


_RESOLVED_CYCLE = None


def resolve_cycle():
    """Newest cycle whose f000 analysis is posted (memoised per process). Walks
    back up to 12 synoptic cycles. Returns a datetime or None."""
    global _RESOLVED_CYCLE
    if _RESOLVED_CYCLE is not None:
        return _RESOLVED_CYCLE
    for dt in _cycle_walk():
        # A cached f000 for this cycle proves it exists without a network hit.
        if os.path.exists(os.path.join(CACHE_DIR, f"gfswave_{dt:%Y%m%d%H}_f000.grib2")):
            _RESOLVED_CYCLE = dt
            _prune_stale_gribs(dt)
            return dt
        if _head_ok(_grib_url(dt, 0)):
            _RESOLVED_CYCLE = dt
            _prune_stale_gribs(dt)
            return dt
    return None


def _prune_stale_gribs(keep_cycle):
    """Drop cached wave gribs from any cycle other than `keep_cycle` — the point
    forecast pulls ~20 per-hour files, so without this the cache grows one full
    set per cycle. Bounds the wave cache to the live cycle; once-per-process."""
    keep = f"gfswave_{keep_cycle:%Y%m%d%H}_"
    try:
        for f in os.listdir(CACHE_DIR):
            if f.startswith('gfswave_') and f.endswith('.grib2') and not f.startswith(keep):
                try:
                    os.remove(os.path.join(CACHE_DIR, f))
                except OSError:
                    pass
    except OSError:
        pass


def _raw_grib(fhr, cycle=None):
    """Locate + cache the global grib for forecast hour `fhr`. If `cycle` is
    given it is used directly (forecast series pin to one cycle); otherwise the
    latest posted cycle is resolved. Returns (path, cycle_dt) or (None, None)."""
    if cycle is None:
        cycle = resolve_cycle()
    if cycle is None:
        return None, None
    path = _grib_at(cycle, fhr)
    return path, (cycle if path else None)


def _crop(da, extent, pad=2.0):
    """Fold longitudes 0-360 -> -180..180, sort, and slice to `extent` (+pad)."""
    da = da.assign_coords(longitude=((da.longitude + 180) % 360) - 180)
    da = da.sortby('longitude').sortby('latitude')
    lo0, lo1, la0, la1 = extent
    # A global request keeps the whole (already-folded) field; a basin crop pads.
    if lo1 - lo0 < 359:
        da = da.sel(longitude=slice(lo0 - pad, lo1 + pad))
    da = da.sel(latitude=slice(la0 - pad, la1 + pad))
    return da


def _ecmwf_swh(extent, timeout=90):
    """Fallback significant wave height: ECMWF open-data WAM `swh` (CC-BY-4.0),
    already on -180..180. Returns (swh_ft_DataArray, cycle_dt) or (None, None).
    Ported from tropical_atl.fetch_ecmwf_wave — swh only, no wind fields."""
    try:
        from ecmwf.opendata import Client
    except Exception as e:                                    # noqa: BLE001
        logging.info(f"ECMWF-Wave fallback: ecmwf-opendata missing ({e}).")
        return None, None
    lo0, lo1, la0, la1 = extent
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.close()
    try:
        for src in ('ecmwf', 'aws'):
            try:
                Client(source=src).retrieve(stream='wave', type='fc',
                                             param='swh', step=0, target=tf.name)
                ds = xr.open_dataset(tf.name, engine='cfgrib',
                                     backend_kwargs=dict(indexpath=''))
                h = (ds['swh'] * _M_TO_FT).squeeze()
                h = h.sortby('longitude').sortby('latitude')
                h = h.sel(longitude=slice(lo0 - 2, lo1 + 2),
                          latitude=slice(la0 - 2, la1 + 2))
                cyc = None
                try:
                    cyc = pd_to_utc(ds['time'].values)
                except Exception:
                    pass
                ds.close()
                logging.info(f"ECMWF-Wave fallback via {src}.")
                return h, cyc
            except Exception as e:                            # noqa: BLE001
                logging.info(f"ECMWF-Wave via {src} failed ({type(e).__name__}).")
        return None, None
    finally:
        try:
            os.unlink(tf.name)
        except OSError:
            pass


def pd_to_utc(val):
    import pandas as pd
    dt = pd.to_datetime(val).to_pydatetime()
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def fetch_wave(region, fhr=0, want_partitions=False, cycle=None, ecmwf_fallback=True):
    """Fetch + decode + crop GFS-Wave for `region` (name or extent list) at
    forecast hour `fhr`. `cycle` pins a specific model cycle (forecast series);
    default resolves the latest. Returns a WaveData, or raises if neither
    GFS-Wave nor (for swh, when ecmwf_fallback) the ECMWF fallback is reachable."""
    if isinstance(region, str):
        extent = REGIONS[region]['extent']
    else:
        extent = region
    wd = WaveData()
    wd.fhr = fhr
    wd.extent = extent

    path, cycle = _raw_grib(fhr, cycle=cycle)
    if path:
        wd.cycle = cycle
        wd.valid = cycle + timedelta(hours=fhr)
        # Surface group: all 10 fields in one open (shared typeOfLevel).
        ds = xr.open_dataset(path, engine='cfgrib', backend_kwargs={
            'filter_by_keys': {'typeOfLevel': 'surface'}, 'indexpath': ''})
        for short, attr in _SURFACE_VARS.items():
            if short in ds:
                da = ds[short].squeeze()
                if short in ('swh', 'shww'):
                    da = da * _M_TO_FT                         # m -> ft
                setattr(wd, attr, _crop(da, extent))
        ds.close()
        if want_partitions:
            try:
                dp = xr.open_dataset(path, engine='cfgrib', backend_kwargs={
                    'filter_by_keys': {'typeOfLevel': 'orderedSequenceData'},
                    'indexpath': ''})
                for short, attr in _PARTITION_VARS.items():
                    if short in dp:
                        da = dp[short].squeeze()
                        if short == 'shts':
                            da = da * _M_TO_FT
                        setattr(wd, attr, _crop(da, extent))
                dp.close()
            except Exception as e:                            # noqa: BLE001
                logging.info(f"Swell-partition decode failed ({type(e).__name__}).")

    if wd.swh is None:
        if not ecmwf_fallback:
            raise RuntimeError(f"GFS-Wave f{fhr:03d} not available.")
        # GFS-Wave unreachable -> ECMWF-Wave swh so the anchor map still draws.
        logging.info("GFS-Wave unavailable; trying ECMWF-Wave fallback...")
        h, cyc = _ecmwf_swh(extent)
        if h is None:
            raise RuntimeError("GFS-Wave and ECMWF-Wave both unreachable.")
        wd.swh, wd.cycle, wd.valid, wd.source = h, cyc, cyc, 'ECMWF-Wave'
    return wd


# ===========================================================================
# SHARED FIGURE SCAFFOLD  (glass theme, adapted from wpac_sst_currents.py)
# ===========================================================================
_TEXT_OUTLINE = [patheffects.Stroke(linewidth=2.5, foreground='black'),
                 patheffects.Normal()]
_LINE_OUTLINE = [patheffects.Stroke(linewidth=1.5, foreground='black'),
                 patheffects.Normal()]


def _ocean_figure(extent):
    """Build the map figure sized to `extent`'s aspect; returns (fig, ax, geom).
    geom carries the axes fractions the colorbars/title/badge position against."""
    lo0, lo1, la0, la1 = extent
    fig_width = 16.0
    left_m, right_m = 0.5, 0.5
    top_m, bottom_m = 1.6, 1.55
    ax_w_in = fig_width - left_m - right_m
    aspect = (lo1 - lo0) / max(la1 - la0, 1e-6)
    ax_h_in = ax_w_in / aspect
    fig_h = ax_h_in + top_m + bottom_m

    fig = plt.figure(figsize=(fig_width, fig_h), facecolor='#333333')
    x0, y0 = left_m / fig_width, bottom_m / fig_h
    w, h = ax_w_in / fig_width, ax_h_in / fig_h
    ax = fig.add_axes([x0, y0, w, h], projection=ccrs.PlateCarree())
    ax.set_facecolor('#2B2B2B')
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    geom = dict(x0=x0, y0=y0, w=w, h=h, fig_w=fig_width, fig_h=fig_h)
    return fig, ax, geom


def _draw_land(ax):
    ax.add_feature(cfeature.LAND.with_scale('10m'), facecolor=LAND_FILL, zorder=4)
    ax.add_feature(cfeature.LAKES.with_scale('10m'), facecolor='#2B2B2B', zorder=4.1)
    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), linewidth=1.1,
                   edgecolor=GLASS_ACCENT, zorder=4.5)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), linewidth=0.8,
                   edgecolor=GLASS_ACCENT, alpha=0.85, zorder=4.5)
    # State / province lines (Natural Earth 10m admin-1; 50m drops MX/Cuba/
    # Caribbean). Thinner + dimmer than national borders so they stay subordinate.
    ax.add_feature(cfeature.STATES.with_scale('10m'), linewidth=0.4,
                   edgecolor=GLASS_ACCENT, alpha=0.55, zorder=4.4)
    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=5,
                      path_effects=_LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': _TEXT_OUTLINE}


def _glass_cbar(fig, geom, mappable, x_frac, w_frac, title, ticks=None,
                ticklabels=None, extend='max'):
    """One glass-panel horizontal colorbar in the bottom margin. x_frac/w_frac
    are fractions of the map-axes width (like wpac_sst_currents._glass_bar)."""
    x0, w, fig_h = geom['x0'], geom['w'], geom['fig_h']
    # Panel is tall enough to hold the title + bar + BOTH tick-label rows
    # (number over its metric value) with margin — a shorter panel let the
    # bottom "(0.0m)…(12.2m)" row cross the rounded cyan border.
    panel_y, panel_h = 0.14 / fig_h, 1.16 / fig_h
    cax_y, cax_h = 0.65 / fig_h, 0.19 / fig_h
    # Pad the panel well past the bar on both sides so the outer tick labels
    # ((0.0m) / (12.2m)) clear the rounded glass border instead of jamming it.
    fig.add_artist(FancyBboxPatch((x0 + (x_frac - 0.030) * w, panel_y),
                   (w_frac + 0.060) * w, panel_h,
                   boxstyle="round,pad=0,rounding_size=0.008",
                   transform=fig.transFigure, facecolor=GLASS_FILL, alpha=0.85,
                   edgecolor=GLASS_ACCENT, linewidth=1.5, zorder=30.5,
                   mutation_aspect=0.5))
    cax = fig.add_axes([x0 + x_frac * w, cax_y, w_frac * w, cax_h], zorder=31)
    kw = {'extend': extend} if extend else {}
    cb = fig.colorbar(mappable, cax=cax, orientation='horizontal', **kw)
    if ticks is not None:
        cb.set_ticks(ticks)
        if ticklabels is not None:
            cb.set_ticklabels(ticklabels)
    cb.outline.set_edgecolor(GLASS_ACCENT)
    cb.outline.set_linewidth(1.2)
    cax.tick_params(colors='white', labelsize=8.5)
    for t in cax.get_xticklabels():
        t.set_fontweight('bold')
        t.set_path_effects(_TEXT_OUTLINE)
    cax.set_title(title, color='white', fontsize=10, fontweight='bold',
                  path_effects=_TEXT_OUTLINE, pad=4)
    return cb


def _write_geo_sidecar(png_path, geom, west, east, south, north, dpi=150):
    """Write a `<png>.geo.json` sidecar so the GUI can turn a click on this
    saved map into a lat/lon: it records the map-axes pixel box within the image
    and the PlateCarree extent. Non-fatal — a missing sidecar just means the
    image isn't click-inspectable. All _finish products are PlateCarree, so the
    pixel<->degree mapping inside the axes box is linear."""
    try:
        W, H = geom['fig_w'] * dpi, geom['fig_h'] * dpi
        x0, y0, w, h = geom['x0'], geom['y0'], geom['w'], geom['h']
        meta = {
            'image_w': round(W), 'image_h': round(H),
            # left, top, right, bottom in image pixels (y increases downward)
            'axes_px': [round(x0 * W, 1), round((1.0 - (y0 + h)) * H, 1),
                        round((x0 + w) * W, 1), round((1.0 - y0) * H, 1)],
            'extent': [float(west), float(east), float(south), float(north)],
            'proj': 'platecarree',
        }
        with open(png_path + '.geo.json', 'w') as f:
            json.dump(meta, f)
    except Exception:                                         # noqa: BLE001
        pass


def _finish(fig, ax, geom, title_main, valid_bits, output_path, byline_below=False):
    """Cyan frame + glass title plate + FrostByte badge + watermark; save
    timestamped like the outlooks. Returns the final path.

    `byline_below` (opt-in, off for every existing product) reworks the top
    furniture so the "created by" credit sits on its own line UNDER the title
    plate, left-aligned, and the emblem's top edge is flush with the plate's top
    (instead of the credit riding to the left of a centred emblem, which a wide
    plate can collide with). Used by the point-locator basemap."""
    # Cyan FrostByte map frame (kept in both themes — it frames the data, not
    # the header).
    if fb_banner.banner_enabled():
        mx0, mx1 = ax.get_xlim(); my0, my1 = ax.get_ylim()
        ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0, transform=ax.transData,
                               fill=False, edgecolor=GLASS_ACCENT, linewidth=2.5,
                               zorder=30, clip_on=False))
        _bits = list(valid_bits)
        _now, _now_utc = datetime.now(), datetime.now(timezone.utc)
        _bits.append(f"Plotted {_now_utc:%d/%H%MZ} ({_now:%I:%M %p %a %b %d %Y})")
        _lines = [l for l in str(title_main).split('\n') if l.strip()]
        fb_banner.draw_top_banner(
            fig, _lines[0] if _lines else str(title_main),
            '   ·   '.join(_lines[1:] + _bits) or None, split=False)
        return _save_finished(fig, ax, geom, output_path, mx0, mx1, my0, my1)

    # Cyan FrostByte map frame.
    mx0, mx1 = ax.get_xlim()
    my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0, transform=ax.transData,
                           fill=False, edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    x0, w, h, y0, fig_h = geom['x0'], geom['w'], geom['h'], geom['y0'], geom['fig_h']
    now, now_utc = datetime.now(), datetime.now(timezone.utc)
    valid_bits = list(valid_bits)
    valid_bits.append(f"Plotted {now_utc:%d/%H%MZ} ({now:%I:%M %p %a %b %d %Y})")
    valid_str = "   |   ".join(valid_bits)

    # Top-margin furniture (title plate + emblem). The layout is fraction-of-
    # figure and fig height varies with each region's aspect, so size the plate
    # and emblem to FIT the margin above the map and centre them — fixed
    # fractions overflowed into the map on tall regions (useast/uswest) and sat
    # ~3 px inside the cyan frame even on the Atlantic.
    top_margin = 1.0 - (y0 + h)                       # free height above the map
    gap = min(0.012, top_margin * 0.12)               # clearance from the frame
    # Optional credit strip reserved UNDER the plate (byline_below); the plate is
    # lifted to sit above it, and the emblem is top-aligned to the plate below.
    byline_h = min(0.020, top_margin * 0.14) if byline_below else 0.0
    plate_h = min(0.115, top_margin - 2 * gap - byline_h)
    plate_x = x0 - 0.006
    plate_bottom = (y0 + h) + gap + byline_h          # plate bottom clears the strip
    plate_top = plate_bottom + plate_h
    main_y = plate_top - 0.30 * plate_h               # two-line title, upper
    valid_y = plate_bottom + 0.24 * plate_h           # cycle/valid line, lower
    t_main = fig.text(x0 + 0.005, main_y, title_main, fontsize=14,
                      fontweight='bold', color='white', va='center', ha='left',
                      path_effects=_TEXT_OUTLINE, zorder=9)
    t_valid = fig.text(x0 + 0.005, valid_y, valid_str, fontsize=11,
                       fontweight='bold', color=GLASS_ACCENT, va='center',
                       ha='left', path_effects=_TEXT_OUTLINE, zorder=9)
    try:
        rend = fig.canvas.get_renderer()
    except AttributeError:
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
    # Shrink whichever line is too wide so the text never crosses the plate's
    # cyan border, and keep the plate clear of the emblem/byline on the right.
    max_right = (x0 + w) - 0.12

    def _fit(t, floor=8.0):
        while t.get_fontsize() > floor and \
                t.get_window_extent(renderer=rend).x1 / fig.bbox.width > max_right:
            t.set_fontsize(t.get_fontsize() - 0.5)
    _fit(t_main)
    _fit(t_valid)
    text_right = max(t.get_window_extent(renderer=rend).x1
                     for t in (t_main, t_valid)) / fig.bbox.width
    plate_w = min(text_right, max_right) + 0.022 - plate_x
    fig.add_artist(FancyBboxPatch((plate_x, plate_bottom), plate_w, plate_h,
                   boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT,
                   linewidth=2.0, zorder=8, mutation_aspect=0.5))

    # Emblem: never taller than the margin. Default = vertically centred in the
    # margin (even gaps top and bottom); byline_below = top edge flush with the
    # plate top so the two line up while the credit moves to its own strip below.
    badge_h = min(BADGE_SIZE, top_margin - 2 * gap)
    badge_bottom = (plate_top - badge_h if byline_below
                    else (y0 + h) + (top_margin - badge_h) / 2.0)
    right_edge = x0 + w
    badge_left = None
    if draw_frostbyte_icon is not None:
        try:
            badge_left = draw_frostbyte_icon(fig, right_edge, badge_bottom, badge_h)
        except Exception:                                     # noqa: BLE001
            badge_left = None
    if badge_left is None:
        badge_left = right_edge - 0.115
    if byline_below:
        # Own line under the plate, left-aligned with the title text above it.
        fig.text(x0 + 0.005, (y0 + h) + gap + byline_h / 2.0,
                 "created by: Evan J. Lane", ha='left', va='center', fontsize=7,
                 color='#9AA0A6', zorder=13)
    else:
        fig.text(badge_left - 0.006, badge_bottom + badge_h / 2.0,
                 "created by: Evan J. Lane", ha='right', va='center', fontsize=7,
                 color='#9AA0A6', zorder=13)

    return _save_finished(fig, ax, geom, output_path, mx0, mx1, my0, my1)


def _save_finished(fig, ax, geom, output_path, mx0, mx1, my0, my1):
    """Watermark, timestamped save, geo sidecar, close — the tail both header
    themes share, so the banner path can't drift from the legacy one."""
    if draw_map_watermark:
        try:
            draw_map_watermark(ax)
        except Exception:                                     # noqa: BLE001
            pass

    os.makedirs(os.path.dirname(output_path) or '.', exist_ok=True)
    base, ext = os.path.splitext(output_path)
    ext = ext or '.png'
    final = f"{base}_{datetime.now(timezone.utc):%Y_%m_%d_%H%MZ}{ext}"
    plt.savefig(final, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    _write_geo_sidecar(final, geom, mx0, mx1, my0, my1)
    plt.close(fig)
    print(f"✅ Saved: {final}")
    return final


# --- colour ramps -----------------------------------------------------------
def _listed(stops):
    """(bound, color) list -> (cmap, norm, bounds)."""
    bounds = [b for b, _ in stops]
    colors = [c for _, c in stops][:-1]
    cmap = mcolors.ListedColormap(colors)
    cmap.set_over(stops[-1][1])
    cmap.set_under(stops[0][1])
    return cmap, mcolors.BoundaryNorm(bounds, cmap.N), bounds


# Wave-height ramp (feet): calm teal -> blue -> green -> yellow -> red -> violet.
_WVHT_STOPS = [
    (0, '#0b2a3a'), (1, '#12506e'), (2, '#1f7fb0'), (3, '#2ba6c9'),
    (4, '#2ec7b0'), (5, '#3fd07a'), (6, '#8fdc4f'), (8, '#d7e04a'),
    (10, '#f4c430'), (12, '#f59e2b'), (15, '#ef6a2a'), (20, '#df3b2c'),
    (25, '#b81f4a'), (30, '#8e2470'), (40, '#5e2a80'),
]
# Period ramp (seconds): short/choppy purple -> long/organised warm.
_PERIOD_STOPS = [
    (2, '#3b2a63'), (4, '#3f4a9c'), (6, '#2f7fb8'), (8, '#2bb3a3'),
    (10, '#4fcf6a'), (12, '#b7dc3f'), (14, '#f4c430'), (16, '#f2892b'),
    (18, '#e6532a'), (20, '#c22a5a'), (25, '#7e2a80'),
]


def _ft_m_labels(bounds):
    """Colorbar tick labels showing feet with metres in parentheses."""
    return [f"{int(b)}\n({b/_M_TO_FT:.1f}m)" if b == int(b) else f"{b:g}" for b in bounds]


def _stride_for(extent, target=34):
    """Barb/arrow subsample stride: aim for ~`target` glyphs across the width
    of the domain (0.25° native grid)."""
    ncols = (extent[1] - extent[0]) / 0.25
    return max(1, int(round(ncols / target)))


def _mesh(da):
    return np.meshgrid(da.longitude.values, da.latitude.values)


# ===========================================================================
# PRODUCTS
# ===========================================================================
def _title_for(region, product_label, wd):
    r = REGIONS[region] if isinstance(region, str) else {'name': 'Custom', 'sub': ''}
    lead = 'Analysis' if wd.fhr == 0 else f'F{wd.fhr:03d} forecast'
    main = f"{product_label} — {r['name']}\n{wd.source} {lead}  ·  {r['sub']}"
    bits = []
    if wd.cycle:
        bits.append(f"{wd.source} {wd.cycle:%Y-%m-%d %HZ} cycle")
    if wd.valid:
        bits.append(f"Valid {wd.valid:%a %d %HZ}")
    return main, bits


def _direction_uv(dir_from_deg):
    """Met direction (degrees the waves come FROM) -> unit (u, v) of PROPAGATION
    (the way they travel). Arrows point downstream, the intuitive read."""
    theta = np.deg2rad(dir_from_deg)
    u = np.sin(theta)          # from-direction east component
    v = np.cos(theta)
    return -u, -v              # negate to propagation heading


def render_htsgw(region, fhr=0, output=None):
    """Significant wave height (combined sea + swell), ft, + 10-m wind barbs."""
    wd = fetch_wave(region, fhr)
    fig, ax, geom = _ocean_figure(wd.extent)
    cmap, norm, bounds = _listed(_WVHT_STOPS)
    fill = ax.contourf(wd.swh.longitude, wd.swh.latitude, wd.swh,
                       levels=bounds, cmap=cmap, norm=norm, extend='max', zorder=1)
    cl = ax.contour(wd.swh.longitude, wd.swh.latitude, wd.swh, levels=bounds[1::2],
                    colors='black', linewidths=0.4, alpha=0.5, zorder=2.5)
    lbl = ax.clabel(cl, inline=True, fontsize=10, fmt='%1.0f')  # weather_maps.CONTOUR_LABEL_FS
    for t in lbl:
        t.set_color('white')
        t.set_fontweight('bold')
        t.set_path_effects(_TEXT_OUTLINE)
    _draw_land(ax)
    # 10-m wind barbs (kt) where GFS-Wave carried the wind fields.
    if wd.u is not None and wd.v is not None:
        s = _stride_for(wd.extent)
        lon2d, lat2d = _mesh(wd.u)
        ax.barbs(lon2d[::s, ::s], lat2d[::s, ::s],
                 wd.u.values[::s, ::s] * 1.94384, wd.v.values[::s, ::s] * 1.94384,
                 length=5.2, linewidth=0.55, color='white', alpha=0.8,
                 transform=ccrs.PlateCarree(), zorder=6,
                 path_effects=_LINE_OUTLINE)
    _glass_cbar(fig, geom, fill, 0.10, 0.80,
                'Significant Wave Height  ft (m)  ·  barbs = 10-m wind (kt)',
                ticks=bounds, ticklabels=_ft_m_labels(bounds))
    main, bits = _title_for(region, 'Significant Wave Height', wd)
    return _finish(fig, ax, geom, main, bits, output or _default_out('htsgw', region))


def render_swell(region, fhr=0, output=None):
    """Primary swell: mean wave period (s) fill + propagation-direction arrows."""
    wd = fetch_wave(region, fhr)
    if wd.perpw is None:
        raise RuntimeError("Primary-period field unavailable (fallback source?).")
    fig, ax, geom = _ocean_figure(wd.extent)
    cmap, norm, bounds = _listed(_PERIOD_STOPS)
    fill = ax.contourf(wd.perpw.longitude, wd.perpw.latitude, wd.perpw,
                       levels=bounds, cmap=cmap, norm=norm, extend='both', zorder=1)
    _draw_land(ax)
    if wd.dirpw is not None:
        s = _stride_for(wd.extent, target=28)
        lon2d, lat2d = _mesh(wd.dirpw)
        u, v = _direction_uv(wd.dirpw.values)
        ax.quiver(lon2d[::s, ::s], lat2d[::s, ::s], u[::s, ::s], v[::s, ::s],
                  color='white', scale=32, width=0.0022, headwidth=4,
                  alpha=0.85, transform=ccrs.PlateCarree(), zorder=6,
                  path_effects=_LINE_OUTLINE)
    _glass_cbar(fig, geom, fill, 0.10, 0.80,
                'Primary Swell Mean Period (s)  ·  arrows = direction of travel',
                ticks=bounds, extend='both')
    main, bits = _title_for(region, 'Primary Swell Period & Direction', wd)
    return _finish(fig, ax, geom, main, bits, output or _default_out('swell', region))


def render_windsea(region, fhr=0, output=None):
    """Locally-generated wind-sea: height (ft) fill + wind-wave direction arrows."""
    wd = fetch_wave(region, fhr)
    if wd.shww is None:
        raise RuntimeError("Wind-sea field unavailable (fallback source?).")
    fig, ax, geom = _ocean_figure(wd.extent)
    cmap, norm, bounds = _listed(_WVHT_STOPS)
    fill = ax.contourf(wd.shww.longitude, wd.shww.latitude, wd.shww,
                       levels=bounds, cmap=cmap, norm=norm, extend='max', zorder=1)
    _draw_land(ax)
    if wd.wvdir is not None:
        s = _stride_for(wd.extent, target=28)
        lon2d, lat2d = _mesh(wd.wvdir)
        u, v = _direction_uv(wd.wvdir.values)
        ax.quiver(lon2d[::s, ::s], lat2d[::s, ::s], u[::s, ::s], v[::s, ::s],
                  color='white', scale=32, width=0.0022, headwidth=4,
                  alpha=0.8, transform=ccrs.PlateCarree(), zorder=6,
                  path_effects=_LINE_OUTLINE)
    _glass_cbar(fig, geom, fill, 0.10, 0.80,
                'Wind-Sea Height  ft (m)  ·  arrows = wind-wave direction',
                ticks=bounds, ticklabels=_ft_m_labels(bounds))
    main, bits = _title_for(region, 'Wind-Sea (Locally-Generated Waves)', wd)
    return _finish(fig, ax, geom, main, bits, output or _default_out('windsea', region))


def render_swelltrains(region, fhr=0, output=None):
    """Up to 3 separated swell trains: combined-swell height fill + one arrow
    field per train, arrows coloured by that train's mean period. The novel one
    — most renders collapse swell into a single vector; this keeps the trains
    apart so crossing/competing swells are visible."""
    wd = fetch_wave(region, fhr, want_partitions=True)
    if wd.shts is None:
        raise RuntimeError("Swell-partition fields unavailable (fallback source?).")
    fig, ax, geom = _ocean_figure(wd.extent)

    # Fill = combined swell height = energy sum over trains (sqrt of sum of
    # squares), the physically meaningful "how big is the swell" scalar.
    combined = np.sqrt(np.nansum(np.square(wd.shts.values), axis=0))
    cmap, norm, bounds = _listed(_WVHT_STOPS)
    fill = ax.contourf(wd.shts.longitude, wd.shts.latitude, combined,
                       levels=bounds, cmap=cmap, norm=norm, extend='max', zorder=1)
    _draw_land(ax)

    # One arrow field per train. Period sets the colour (via the period ramp),
    # so a long-period groundswell train reads warm and a short local swell cool;
    # a train is skipped where its height is negligible (<1 ft).
    pcmap, pnorm, _pb = _listed(_PERIOD_STOPS)
    ntrain = wd.shts.sizes.get('orderedSequenceData', wd.shts.shape[0])
    s = _stride_for(wd.extent, target=24)
    lon2d, lat2d = _mesh(wd.shts.isel(orderedSequenceData=0))
    for i in range(ntrain):
        ht = wd.shts.isel(orderedSequenceData=i).values
        di = wd.swdir.isel(orderedSequenceData=i).values
        pe = wd.mpts.isel(orderedSequenceData=i).values
        u, v = _direction_uv(di)
        mask = ht[::s, ::s] >= 1.0
        if not np.any(mask):
            continue
        Us = np.where(mask, u[::s, ::s], np.nan)
        Vs = np.where(mask, v[::s, ::s], np.nan)
        ax.quiver(lon2d[::s, ::s], lat2d[::s, ::s], Us, Vs, pe[::s, ::s],
                  cmap=pcmap, norm=pnorm, scale=30, width=0.0024, headwidth=4,
                  alpha=0.92, transform=ccrs.PlateCarree(), zorder=6 + i * 0.1,
                  path_effects=_LINE_OUTLINE)
    _glass_cbar(fig, geom, fill, 0.06, 0.42,
                'Combined Swell Height  ft (m)',
                ticks=bounds, ticklabels=_ft_m_labels(bounds))
    _glass_cbar(fig, geom, plt.cm.ScalarMappable(cmap=pcmap, norm=pnorm),
                0.56, 0.40, 'Swell-Train Period (s)  ·  arrows = each train',
                ticks=_PERIOD_STOPS and [b for b, _ in _PERIOD_STOPS], extend='both')
    main, bits = _title_for(region, 'Swell Trains (Separated Partitions)', wd)
    return _finish(fig, ax, geom, main, bits, output or _default_out('swelltrains', region))


def _default_out(product, region):
    r = region if isinstance(region, str) else 'custom'
    return os.path.join(OUTPUT_DIR, f"gfswave_{product}_{r}.png")


# ===========================================================================
# POINT SWELL FORECAST  (time-series at a lat/lon)
# ===========================================================================
def _parse_hours(spec, cap=384):
    """'0-120/6' | '0,24,48' | '48' -> sorted, de-duped, capped fhr list."""
    spec = str(spec).strip()
    out = set()
    for part in spec.split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            rng, _, step = part.partition('/')
            a, _, b = rng.partition('-')
            a, b = int(a), int(b)
            step = int(step) if step else 6
            out.update(range(a, b + 1, max(step, 1)))
        else:
            out.add(int(part))
    return sorted(h for h in out if 0 <= h <= cap)


def _sample(da, lat, lon):
    """Nearest-grid-point scalar (or per-train vector) at (lat, lon)."""
    if da is None:
        return None
    v = da.sel(longitude=lon, latitude=lat, method='nearest')
    return v.values


def render_point(lat, lon, hours='0-120/6', output=None):
    """Point marine forecast at (lat, lon): height / period / direction time
    series from the pinned latest cycle. Samples the same global gribs the maps
    use (cached), one per forecast hour, skipping any hour not yet posted."""
    cycle = resolve_cycle()
    if cycle is None:
        raise RuntimeError("No GFS-Wave cycle available.")
    fhrs = _parse_hours(hours)
    box = [lon - 0.75, lon + 0.75, lat - 0.75, lat + 0.75]

    T, SWH, WS_H, SW_H = [], [], [], []          # time, combined, wind-sea, swell
    PER, WSPER = [], []                          # primary + wind-sea period
    DIRP, PDIR_PER = [], []                      # primary dir + its period (colour)
    for fhr in fhrs:
        try:
            wd = fetch_wave(box, fhr=fhr, want_partitions=True, cycle=cycle,
                            ecmwf_fallback=False)
        except Exception as e:                                # noqa: BLE001
            logging.info(f"point f{fhr:03d} skipped ({type(e).__name__}).")
            continue
        T.append(wd.valid)
        SWH.append(float(_sample(wd.swh, lat, lon)))
        WS_H.append(float(_sample(wd.shww, lat, lon)) if wd.shww is not None else np.nan)
        if wd.shts is not None:
            trains = _sample(wd.shts, lat, lon)      # (ntrain,) ft
            SW_H.append(float(np.sqrt(np.nansum(np.square(trains)))))
        else:
            SW_H.append(np.nan)
        PER.append(float(_sample(wd.perpw, lat, lon)) if wd.perpw is not None else np.nan)
        WSPER.append(float(_sample(wd.mpww, lat, lon)) if wd.mpww is not None else np.nan)
        DIRP.append(float(_sample(wd.dirpw, lat, lon)) if wd.dirpw is not None else np.nan)
        PDIR_PER.append(PER[-1])
    if not T:
        raise RuntimeError("No forecast hours could be sampled for this point.")

    import matplotlib.dates as mdates
    fig = plt.figure(figsize=(15, 9.5), facecolor='#333333')
    gs = fig.add_gridspec(3, 1, height_ratios=[3, 2, 1.1], hspace=0.16,
                          left=0.07, right=0.95, top=0.86, bottom=0.09)
    axh = fig.add_subplot(gs[0]); axp = fig.add_subplot(gs[1], sharex=axh)
    axd = fig.add_subplot(gs[2], sharex=axh)
    for a in (axh, axp, axd):
        a.set_facecolor('#20262F')
        for sp in a.spines.values():
            sp.set_color(GLASS_ACCENT)
        a.tick_params(colors='white', labelsize=9)
        a.grid(True, color='#3A4450', linewidth=0.6, alpha=0.7)

    # --- Panel A: heights (ft, m on the right axis) ---
    axh.fill_between(T, SWH, color=GLASS_ACCENT, alpha=0.25, zorder=1)
    axh.plot(T, SWH, color=GLASS_ACCENT, lw=2.6, label='Combined seas', zorder=4,
             path_effects=_LINE_OUTLINE)
    axh.plot(T, SW_H, color='#8f6fff', lw=2.0, label='Total swell', zorder=3)
    axh.plot(T, WS_H, color='#f59e2b', lw=2.0, label='Wind-sea', zorder=3)
    axh.set_ylabel('Wave height (ft)', color=GLASS_ACCENT, fontsize=11, fontweight='bold',
                   path_effects=_TEXT_OUTLINE)
    axh.legend(loc='upper left', facecolor='#20262F', edgecolor=GLASS_ACCENT,
               labelcolor='white', fontsize=9, framealpha=0.85)
    axm = axh.twinx()
    axm.set_ylim([v / _M_TO_FT for v in axh.get_ylim()])
    axm.set_ylabel('(m)', color='#9AA0A6', fontsize=10)
    axm.tick_params(colors='#9AA0A6', labelsize=8)

    # --- Panel B: periods (s) ---
    axp.plot(T, PER, color='#4fcf6a', lw=2.4, label='Primary period', zorder=4,
             path_effects=_LINE_OUTLINE)
    axp.plot(T, WSPER, color='#f2892b', lw=1.8, label='Wind-sea period', zorder=3)
    axp.set_ylabel('Period (s)', color=GLASS_ACCENT, fontsize=11, fontweight='bold',
                   path_effects=_TEXT_OUTLINE)
    axp.legend(loc='upper left', facecolor='#20262F', edgecolor=GLASS_ACCENT,
               labelcolor='white', fontsize=9, framealpha=0.85)

    # --- Panel C: primary swell direction (arrows point downstream, coloured by
    # period) — the "where's it coming from / where's it going" strip. ---
    pcmap, pnorm, _pb = _listed(_PERIOD_STOPS)
    u, v = _direction_uv(np.array(DIRP))
    axd.axhline(0, color='#3A4450', lw=0.8)
    q = axd.quiver(T, np.zeros(len(T)), u, v, np.array(PDIR_PER), cmap=pcmap,
                   norm=pnorm, scale=22, width=0.004, headwidth=4, pivot='mid',
                   path_effects=_LINE_OUTLINE)
    axd.set_ylim(-1.4, 1.4)
    axd.set_yticks([])
    axd.set_ylabel('Swell\ndirection', color=GLASS_ACCENT, fontsize=10, fontweight='bold',
                   path_effects=_TEXT_OUTLINE)
    axd.text(0.995, 0.86, 'arrow = travel dir · color = period',
             transform=axd.transAxes, ha='right', va='top', color='#9AA0A6', fontsize=8)
    axd.xaxis.set_major_formatter(mdates.DateFormatter('%a\n%d/%HZ'))
    axd.xaxis.set_major_locator(mdates.AutoDateLocator())

    # --- Title band (glass plate + badge, echoing the maps) ---
    hemi_ns = 'N' if lat >= 0 else 'S'
    hemi_ew = 'E' if lon >= 0 else 'W'
    now_utc = datetime.now(timezone.utc)
    title_main = (f"Point Wave & Swell Forecast — {abs(lat):.2f}°{hemi_ns}, "
                  f"{abs(lon):.2f}°{hemi_ew}\nGFS-Wave {cycle:%Y-%m-%d %HZ} cycle")
    _plotted = (f"Plotted {now_utc:%d/%H%MZ}  ·  "
                f"{len(T)} forecast hours to F{fhrs[-1]:03d}")
    # Everything from here to the byline is the LEGACY header, lifted and
    # replaced by the house one below like every other specialty plot: it
    # was the one GFS-Wave product with no "Chart by Evan J. Lane ·
    # FROSTBYTE" row in the minimal look (Evan, 2026-09-22).
    _hdr_mark = fb_banner.mark(fig)
    fig.text(0.07, 0.955, title_main, fontsize=15, fontweight='bold', color='white',
             va='top', ha='left', path_effects=_TEXT_OUTLINE)
    fig.text(0.07, 0.888, _plotted, fontsize=10,
             fontweight='bold', color=GLASS_ACCENT, va='top', ha='left',
             path_effects=_TEXT_OUTLINE)
    # Box spans below the "Plotted" line (bottom ~0.874) and above the title top
    # (0.955) with margin, so neither cyan line touches the border.
    fig.add_artist(FancyBboxPatch((0.05, 0.862), 0.63, 0.12,
                   boxstyle="round,pad=0,rounding_size=0.01", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.55, edgecolor=GLASS_ACCENT,
                   linewidth=1.6, zorder=-1, mutation_aspect=0.4))
    if draw_frostbyte_icon is not None:
        try:
            draw_frostbyte_icon(fig, 0.95, 0.885, BADGE_SIZE)
        except Exception:                                     # noqa: BLE001
            pass
    fig.text(0.95, 0.875, "created by: Evan J. Lane", ha='right', va='top',
             fontsize=7, color='#9AA0A6')
    _t1, _, _t2 = title_main.partition("\n")
    fb_banner.replace_legacy_header(
        fig, _t1, "   ·   ".join(b for b in (_t2, _plotted) if b),
        marker=_hdr_mark)

    output = output or os.path.join(OUTPUT_DIR, f"gfswave_point_{lat:.1f}_{lon:.1f}.png")
    os.makedirs(os.path.dirname(output) or '.', exist_ok=True)
    base, ext = os.path.splitext(output)
    final = f"{base}_{now_utc:%Y_%m_%d_%H%MZ}{ext or '.png'}"
    plt.savefig(final, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {final}")
    return final


_MAP_PRODUCTS = {
    'htsgw': render_htsgw,
    'swell': render_swell,
    'windsea': render_windsea,
    'swelltrains': render_swelltrains,
}


def main(argv=None):
    p = argparse.ArgumentParser(
        description='FrostByte GFS-Wave (WAVEWATCH III) ocean wave & swell maps.')
    p.add_argument('product', choices=list(_MAP_PRODUCTS) + ['point', 'regions'],
                   help='map product, "point" for a lat/lon forecast, or "regions" to list windows')
    p.add_argument('output', nargs='?', default=None, help='output PNG path (optional)')
    p.add_argument('--region', default='atlantic', choices=list(REGIONS),
                   help='basin/region window (default: atlantic)')
    p.add_argument('--fhr', type=int, default=0, help='forecast hour (0 = analysis)')
    p.add_argument('--lat', type=float, help='point latitude (for "point")')
    p.add_argument('--lon', type=float, help='point longitude (for "point")')
    p.add_argument('--hours', default='0-120/6',
                   help='forecast-hour spec for "point" (e.g. 0-120/6)')
    args = p.parse_args(argv)

    if args.product == 'regions':
        for k, v in REGIONS.items():
            print(f"  {k:9s} {str(v['extent']):28s} {v['name']}")
        return
    if args.product == 'point':
        if args.lat is None or args.lon is None:
            p.error('point forecast needs --lat and --lon')
        render_point(args.lat, args.lon, hours=args.hours, output=args.output)
        return
    _MAP_PRODUCTS[args.product](args.region, fhr=args.fhr, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
