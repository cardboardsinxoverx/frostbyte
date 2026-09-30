#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — HF Radio Propagation (global nowcast maps)
======================================================
Global PlateCarree nowcast maps for HF (shortwave) operators, rendered in
the FrostByte house style (dark frost base, glass header, ghost watermark)
by reusing ``weather_maps``'s map helpers. Unlike the model-derived tropo
product these are single global nowcasts off keyless public feeds — there
is no forecast hour or region catalog, so they live in their own standalone
module (the same shape as ``space_wx.py``'s aurora disc).

Products
--------
    muf       MUF(3000 km) — highest frequency that refracts off the F2
              layer on a ~3000 km hop (the skywave DX ceiling).
    fof2      foF2 — F2-layer vertical critical frequency (the NVIS
              ceiling, and the foundation of the MUF calc).
    drap      D-RAP — D-Region Absorption Prediction: the sunlit HF
              radio-blackout footprint after a flare / proton event
              (Highest Affected Frequency, MHz).
    grayline  Day/night terminator with the twilight gray-line band where
              low-band (160/80/40 m) long-path DX peaks.

DATA (all keyless, verified 2026-07)
------------------------------------
    muf/fof2  prop.kc2g.com GeoJSON MUF/foF2 contours (GIRO ionosondes
              assimilated into IRI-2020). No embedded grid — the filled
              field is reconstructed from the contour vertices.
    drap      services.swpc.noaa.gov/text/drap_global_frequencies.txt
    grayline  self-computed solar geometry (no fetch).

USAGE
-----
    python radio_hf.py muf
    python radio_hf.py fof2
    python radio_hf.py drap
    python radio_hf.py grayline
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
import io
import sys
import json
import time
import logging
import argparse
from datetime import datetime, timezone

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
from scipy.interpolate import griddata
from scipy.ndimage import gaussian_filter
from matplotlib.colors import LinearSegmentedColormap
import requests

import weather_maps as wm
# FrostByte anti-tamper dynamic background (guarded; never fatal).
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')

_UA = {'User-Agent': 'FrostByte weather graphics (usmclane92@gmail.com)'}
KC2G_URL = 'https://prop.kc2g.com/renders/current/{stem}-normal-now.geojson'
DRAP_URL = 'https://services.swpc.noaa.gov/text/drap_global_frequencies.txt'

# Computed, not created: every writer below makes the folder before it saves,
# and a module that is merely imported (a lane, the GUI) must not leave an
# empty <script>/<today>/ in the output tree. See fb_paths.output_dir.
OUTPUT_DIR = fb_paths.output_dir(create=False)
CACHE_DIR = fb_paths.CACHE_DIR          # cwd is the read-only app dir when installed
CACHE_MAX_AGE_S = 3 * 3600     # reuse a cached feed at most this long

# The whole globe — these are inherently world nowcasts.
WORLD = [-180.0, 180.0, -90.0, 90.0]


# ====================================================================
# SOLAR GEOMETRY (self-contained; mirrors space_wx._solar_altitude so the
# two radio modules stay decoupled — same NOAA/Spencer 1971 series, good
# to ~0.1°, plenty for a terminator).
# ====================================================================
def _solar_altitude(lat_deg, lon_deg, when_utc):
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


def _subsolar(when_utc):
    """Sub-solar (lon, lat) for the given instant — marks local solar noon."""
    t = when_utc.utctimetuple()
    fh = t.tm_hour + t.tm_min / 60.0 + t.tm_sec / 3600.0
    g = 2.0 * np.pi / 365.0 * (t.tm_yday - 1 + (fh - 12.0) / 24.0)
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g)
                    - 0.014615 * np.cos(2 * g) - 0.040849 * np.sin(2 * g))
    decl = np.rad2deg(0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g)
                      - 0.006758 * np.cos(2 * g) + 0.000907 * np.sin(2 * g)
                      - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    lon = -(fh - 12.0) * 15.0 - eqt / 4.0
    lon = ((lon + 180.0) % 360.0) - 180.0
    return lon, float(decl)


# ====================================================================
# CACHE (validate-before-write, like space_wx.fetch_ovation)
# ====================================================================
def _cache_path(tag):
    return os.path.join(CACHE_DIR, f'radio_{tag}.cache')


def _cache_write(tag, text):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(tag) + '.tmp'
        with open(tmp, 'w') as f:
            f.write(text)
        os.replace(tmp, _cache_path(tag))
    except Exception as e:
        logging.warning(f"{tag} cache write skipped: {e}")


def _cache_read(tag):
    """Return (text, age_minutes) if a fresh-enough cache exists, else None."""
    try:
        age = time.time() - os.path.getmtime(_cache_path(tag))
        if age > CACHE_MAX_AGE_S:
            logging.error(f"{tag} cache is {age / 60:.0f} min old — too stale.")
            return None
        with open(_cache_path(tag)) as f:
            return f.read(), age / 60.0
    except OSError:
        return None


# ====================================================================
# KC2G MUF / foF2  (contour GeoJSON -> reconstructed filled field)
# ====================================================================
def _fetch_kc2g(stem):
    """Fetch a kc2g contour GeoJSON, returning (features, stale). Validates
    the body before refreshing the cache so a bad 200 can't clobber the last
    good render."""
    tag = f'kc2g_{stem}'
    try:
        r = requests.get(KC2G_URL.format(stem=stem), headers=_UA, timeout=30)
        r.raise_for_status()
        j = r.json()
        feats = j['features']
        if not feats or 'level-value' not in feats[0]['properties']:
            raise ValueError("kc2g body missing contour features")
        _cache_write(tag, r.text)
        return feats, False
    except Exception as e:
        logging.warning(f"kc2g {stem} fetch failed ({e}); trying cache...")
    cached = _cache_read(tag)
    if cached is None:
        return None, False
    text, age = cached
    logging.warning(f"using cached kc2g {stem} ({age:.0f} min old)")
    return json.loads(text)['features'], True


def _kc2g_field(features, smooth=1.3):
    """Reconstruct a smooth global (lon,lat)->MHz field from the contour
    LineString vertices. Vertices are tiled at lon±360 so the fill closes
    across the antimeridian; linear griddata interpolates between the iso-
    contours, a nearest pass fills the small out-of-hull remainder, and a
    light gaussian irons out the residual scallop."""
    lon, lat, val = [], [], []
    for f in features:
        v = f['properties']['level-value']
        for x, y in f['geometry']['coordinates']:
            lon.append(x); lat.append(y); val.append(v)
    lon = np.asarray(lon); lat = np.asarray(lat); val = np.asarray(val)
    L = np.concatenate([lon - 360.0, lon, lon + 360.0])
    A = np.concatenate([lat, lat, lat])
    V = np.concatenate([val, val, val])
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 1.0),
                         np.arange(-90.0, 90.1, 1.0))
    fld = griddata((L, A), V, (gx, gy), method='linear')
    nan = np.isnan(fld)
    if nan.any():
        fld[nan] = griddata((L, A), V, (gx[nan], gy[nan]), method='nearest')
    if smooth:
        fld = gaussian_filter(fld, smooth, mode='nearest')
    return gx, gy, fld


# ====================================================================
# SWPC D-RAP  (ASCII HAF grid)
# ====================================================================
def _fetch_drap():
    """Parse the D-RAP Highest-Affected-Frequency ASCII grid. Returns
    dict(grid (nlat,nlon) MHz, lons, lats, valid_dt, xray) or None."""
    tag = 'drap'
    stale = False
    try:
        r = requests.get(DRAP_URL, headers=_UA, timeout=30)
        r.raise_for_status()
        text = r.text
        _parse_drap(text)                 # validate before caching
        _cache_write(tag, text)
    except Exception as e:
        logging.warning(f"D-RAP fetch failed ({e}); trying cache...")
        cached = _cache_read(tag)
        if cached is None:
            return None
        text, age = cached
        logging.warning(f"using cached D-RAP ({age:.0f} min old)")
        stale = True
    out = _parse_drap(text)
    out['stale'] = stale
    return out


def _parse_drap(text):
    valid_dt, xray = None, 'Normal X-ray Background'
    for ln in text.splitlines():
        if 'Product Valid At' in ln:
            try:
                s = ln.split(':', 1)[1].strip()
                valid_dt = datetime.strptime(s, '%Y-%m-%d %H:%M UTC').replace(
                    tzinfo=timezone.utc)
            except Exception:
                pass
        elif 'X-RAY Message' in ln:
            v = ln.split(':', 1)[1].strip()
            if v:
                xray = v
    body = [l for l in text.splitlines() if l and not l.startswith('#')]
    hdr = next(l for l in body if '|' not in l and '---' not in l)
    lons = np.asarray([float(x) for x in hdr.split()])
    lats, rows = [], []
    for l in body:
        if '|' not in l:
            continue
        a, b = l.split('|')
        lats.append(float(a))
        rows.append([float(x) for x in b.split()])
    grid = np.asarray(rows)
    if grid.ndim != 2 or grid.shape[1] != lons.size:
        raise ValueError(f"unexpected D-RAP grid {grid.shape} vs {lons.size} lons")
    return {'grid': grid, 'lons': lons, 'lats': np.asarray(lats),
            'valid_dt': valid_dt or datetime.now(timezone.utc), 'xray': xray}


# ====================================================================
# COLORMAPS
# ====================================================================
def get_hf_cmap():
    """HF-band ramp: dead-band violet/blue (low MUF) up through the open-
    band greens and yellows into the high-band oranges/magenta — distinct
    from the tropo, CAPE and shear ramps so the family reads on its own."""
    anchors = [
        (0.00, '#3a2a6e'), (0.16, '#2b4a9b'), (0.32, '#1f7fb0'),
        (0.48, '#20a58a'), (0.62, '#5fc84d'), (0.74, '#e8f75a'),
        (0.85, '#ffb020'), (0.94, '#ff6a1a'), (1.00, '#ff2a72'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_hf', anchors, N=256)


def get_drap_cmap():
    """Blackout ramp: transparent-dark baseline into absorbing reds and a
    hot white cap — reads as 'HF being eaten', unlike the propagation ramp."""
    anchors = [
        (0.00, '#20304a'), (0.18, '#2a5a86'), (0.36, '#3f8f7a'),
        (0.52, '#c8c848'), (0.68, '#ff9a2a'), (0.84, '#ff3a1a'),
        (1.00, '#ffd0e8'),
    ]
    return LinearSegmentedColormap.from_list('frostbyte_drap', anchors, N=256)


# ====================================================================
# SHARED OVERLAYS + RENDER CORE
# ====================================================================
def _draw_terminator(ax, when, full=False):
    """Overlay the day/night terminator. `full` shades the night side in
    twilight bands (the gray-line product); otherwise just the terminator
    line + a thin gray-line band for day/night context on a data map."""
    lon = np.arange(-180.0, 180.1, 1.0)
    lat = np.arange(-90.0, 90.1, 1.0)
    gx, gy = np.meshgrid(lon, lat)
    alt = _solar_altitude(gy, gx, when)
    if full:
        ax.contourf(gx, gy, alt, levels=[-90.0, -18.0, -12.0, -6.0, 0.0],
                    colors=[(0, 0, 0.02, 0.62), (0, 0, 0.03, 0.50),
                            (0, 0.01, 0.05, 0.36), (0.01, 0.02, 0.08, 0.20)],
                    transform=ccrs.PlateCarree(), zorder=3.0)
        # Gray-line enhancement band (civil twilight, sun -6..+6°).
        ax.contourf(gx, gy, alt, levels=[-6.0, 6.0],
                    colors=[(1.0, 0.75, 0.35, 0.22)],
                    transform=ccrs.PlateCarree(), zorder=3.1)
    else:
        ax.contourf(gx, gy, alt, levels=[-90.0, 0.0],
                    colors=[(0, 0, 0.02, 0.16)],
                    transform=ccrs.PlateCarree(), zorder=3.0)
    tl = ax.contour(gx, gy, alt, levels=[0.0], colors='#ffd27f',
                    linewidths=1.7, linestyles='--',
                    transform=ccrs.PlateCarree(), zorder=3.4)
    tl.set_path_effects([pe.Stroke(linewidth=3.0, foreground='black'),
                         pe.Normal()])
    slon, slat = _subsolar(when)
    ax.plot(slon, slat, marker='o', ms=11, mfc='#fff2b0', mec='black',
            mew=1.4, transform=ccrs.PlateCarree(), zorder=3.6)
    ax.plot(slon, slat, marker='o', ms=4, mfc='#ff9a2a', mec='none',
            transform=ccrs.PlateCarree(), zorder=3.7)


def _render_global(gx, gy, fld, *, cmap, levels, label, title, subtitle,
                   file_tag, when, band_edges=None, mask=None, extend='max',
                   terminator=True, night=False, note=None, footer=None,
                   legend=None):
    """House-style global filled-field renderer (frames to the world),
    cloned from weather_maps.render_tropo_chart's chokepoints so the header,
    colorbar and ghost watermark all match the rest of the suite."""
    wm.EXTENT[:] = list(WORLD)
    show = np.asarray(fld, dtype='float64')
    if mask is not None:
        show = np.where(show >= mask, show, np.nan)

    fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.035, 0.13, 0.93, 0.78], projection=ccrs.PlateCarree())
    ax.set_extent(WORLD, crs=ccrs.PlateCarree())
    wm.draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.35, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE; gl.ylabel_style = wm.LABEL_STYLE
    _tray = wm.add_map_glass_tray(fig, ax)

    cf = None
    if levels is not None:
        cf = ax.contourf(gx, gy, show, levels=levels, cmap=cmap,
                         transform=ccrs.PlateCarree(), extend=extend,
                         alpha=0.86, zorder=1.5)
        try:
            cf.set_edgecolor('face')
        except Exception:
            pass
        if band_edges:
            cl = ax.contour(gx, gy, show, levels=band_edges, colors='black',
                            linewidths=0.9, alpha=0.55,
                            transform=ccrs.PlateCarree(), zorder=2.0)
            lbls = ax.clabel(cl, fmt='%g', fontsize=wm.CONTOUR_LABEL_FS,
                             inline=True)
            for t in lbls:
                t.set_color('white'); t.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
                t.set_path_effects([pe.Stroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                              foreground='black'),
                                    pe.Normal()])

    if terminator:
        _draw_terminator(ax, when, full=night)

    if legend:
        ax.text(0.992, 0.014, legend, transform=ax.transAxes, fontsize=9,
                color='white', fontweight='bold', va='bottom', ha='right',
                zorder=10, path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                                         pe.Normal()],
                bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.3', alpha=0.85))
    if note:
        # Top-left, not bottom-left: the header chokepoint stamps the ghost
        # watermark in the bottom-left corner (corner='bl'), so a bottom-left
        # note box would sit on top of it.
        ax.text(0.008, 0.978, note, transform=ax.transAxes, fontsize=8.5,
                color='white', fontweight='bold', va='top', ha='left',
                zorder=10, path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                                         pe.Normal()],
                bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.35', alpha=0.85))
    if footer:
        # Sits below the colorbar label (which add_clean_colorbar centers at
        # ~y=0.072); kept low-left so the two never collide.
        fig.text(0.035, 0.026, footer, ha='left', va='bottom', fontsize=7.5,
                 color='#bcd4e8', fontweight='bold',
                 path_effects=[pe.Stroke(linewidth=2.0, foreground='black'),
                               pe.Normal()])

    wm.draw_glass_map_header(fig, title, subtitle, x0=0.035, width=0.93,
                             tray=_tray, badge_text="FROSTBYTE", ax=ax)
    if cf is not None:
        wm.add_clean_colorbar(fig, ax, cf, label)

    buf = io.BytesIO()
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(buf, format='png', facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out = os.path.join(OUTPUT_DIR, wm.sector_filename(
        f"{file_tag}_{when.strftime('%Y%m%d_%H%MZ')}.png"))
    wm.save_map_buf(buf, out)
    logging.info(f"✅ Saved: {out}")
    print(f"✅ Saved: {out}", flush=True)
    return out


# ====================================================================
# PRODUCTS
# ====================================================================
KC2G_SPEC = {
    'muf': dict(stem='mufd',
                title='HF Maximum Usable Frequency — MUF(3000 km)',
                label='MUF(3000 km)  (MHz)',
                levels=[2, 3, 4, 5, 7, 9, 11, 14, 17, 21, 25, 28, 32, 40],
                band_edges=[7, 14, 21, 28],
                legend='labeled contours: 40 / 20 / 15 / 10 m band edges',
                blurb='F2 skywave ceiling for a ~3000 km hop'),
    'fof2': dict(stem='fof2',
                 title='Ionospheric foF2 — F2-Layer Critical Frequency',
                 label='foF2  (MHz)',
                 levels=[1, 1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 14],
                 band_edges=[3.5, 5, 7, 10],
                 legend='labeled contours: 80 / 60 / 40 / 30 m NVIS edges',
                 blurb='NVIS ceiling (near-vertical incidence skywave)'),
}


def render_kc2g(kind):
    spec = KC2G_SPEC[kind]
    print(f"PROGRESS 0.10 Fetching kc2g {kind} grid...", flush=True)
    feats, stale = _fetch_kc2g(spec['stem'])
    if feats is None:
        logging.error(f"No kc2g {kind} data — nothing to render.")
        return None
    print(f"PROGRESS 0.45 Reconstructing {kind} field...", flush=True)
    gx, gy, fld = _kc2g_field(feats)
    now = datetime.now(timezone.utc)
    sub = now.strftime('%d %B %Y %H:%MZ') + ' — nowcast'
    if stale:
        sub += ' (CACHED)'
    print(f"PROGRESS 0.70 Rendering {kind} map...", flush=True)
    return _render_global(
        gx, gy, fld, cmap=get_hf_cmap(), levels=spec['levels'],
        label=spec['label'], title=spec['title'], subtitle=sub,
        file_tag=kind, when=now, band_edges=spec['band_edges'],
        legend=spec['legend'],
        note=f"{spec['blurb']}   |   higher = more bands open",
        footer="Data: prop.kc2g.com — GIRO ionosondes assimilated into "
               "IRI-2020 (A. Rodland KC2G).  gold dash: day/night terminator")


def render_drap():
    print("PROGRESS 0.10 Fetching SWPC D-RAP grid...", flush=True)
    d = _fetch_drap()
    if d is None:
        logging.error("No D-RAP data — nothing to render.")
        return None
    gx, gy = np.meshgrid(d['lons'], d['lats'])
    when = d['valid_dt']
    quiet = 'normal' in d['xray'].lower()
    sub = when.strftime('%d %B %Y %H:%MZ') + f" — {d['xray']}"
    if d.get('stale'):
        sub += ' (CACHED)'
    print("PROGRESS 0.60 Rendering D-RAP map...", flush=True)
    return _render_global(
        gx, gy, d['grid'], cmap=get_drap_cmap(),
        levels=[1, 1.5, 2, 3, 4, 5, 7, 10, 15, 20, 25, 30], mask=1.0,
        label='Highest Affected Frequency (MHz)',
        title='HF Radio Blackout — D-Region Absorption (D-RAP)',
        subtitle=sub, file_tag='drap', when=when, band_edges=[5, 15],
        legend='shaded: HF absorbed up to this frequency (sunlit side)',
        note=("quiet: dayside D-region baseline only" if quiet else
              "ELEVATED — flare/proton absorption in progress"),
        footer="Data: NOAA SWPC D-Region Absorption Prediction (DRAP2).  "
               "gold dash: day/night terminator (absorption is a dayside effect)")


def render_grayline():
    now = datetime.now(timezone.utc)
    slon, slat = _subsolar(now)
    print("PROGRESS 0.40 Computing terminator...", flush=True)
    # No data field — a bare frost base map with the twilight shading.
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 1.0),
                         np.arange(-90.0, 90.1, 1.0))
    dummy = np.full(gx.shape, np.nan)
    return _render_global(
        gx, gy, dummy, cmap=None, levels=None, label=None,
        title='Gray Line / Terminator — HF DX Enhancement Band',
        subtitle=now.strftime('%d %B %Y %H:%MZ') + ' — nowcast',
        file_tag='grayline', when=now, terminator=True, night=True,
        legend='amber band: gray line (civil twilight) — low-band DX peaks here',
        note=f"sub-solar point {abs(slat):.0f}°{'N' if slat >= 0 else 'S'}  "
             f"{abs(slon):.0f}°{'E' if slon >= 0 else 'W'}",
        footer="Gray line: the dawn/dusk band where D-region absorption fades "
               "but the F-layer persists — 160/80/40 m long-path DX window.")


PRODUCTS = {
    'muf': lambda: render_kc2g('muf'),
    'fof2': lambda: render_kc2g('fof2'),
    'drap': render_drap,
    'grayline': render_grayline,
}

# The product was spelled the British way until 2026-07. Saved GUI state, cron
# lines and shell history still carry it, so it resolves rather than errors.
ALIASES = {'greyline': 'grayline'}


def main():
    p = argparse.ArgumentParser(
        description="FROSTBYTE HF radio propagation (global nowcast maps)")
    p.add_argument('product', nargs='?', default='muf',
                   choices=list(PRODUCTS.keys()) + list(ALIASES),
                   help="muf | fof2 | drap | grayline")
    args = p.parse_args()
    args.product = ALIASES.get(args.product, args.product)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    print("PROGRESS 0.03 Starting...", flush=True)
    try:
        out = PRODUCTS[args.product]()
    except Exception as e:
        logging.error(f"{args.product} failed: {e}", exc_info=True)
        out = None
    if not out:
        # Nonzero exit so the GUI reports a real failure instead of the
        # 'Success.'-with-no-product quirk.
        logging.error(f"No {args.product} product rendered.")
        sys.exit(1)
    print("PROGRESS 1.0 Done.", flush=True)


if __name__ == "__main__":
    main()
