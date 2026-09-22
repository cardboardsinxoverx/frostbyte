#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Antarctic SYNOP observations (OGIMET block 89)
==========================================================
Fetches, decodes, and draws real surface observations from the Antarctic WMO
block-89 SYNOP network — the obs layer for the polar/sector MSLP charts. In
mid-winter this returns ~80 reporting sites (vs ~2 usable Antarctic METARs):
every staffed station plus the US/Australian AWS networks, including the deep
interior (Vostok, Concordia, Amundsen-Scott) that no METAR source covers.

WHY SYNOP, AND THE PLATEAU CONVENTION
-------------------------------------
High-altitude stations do NOT report sea-level pressure (the reduction through
2-4 km of ice is fiction — the same reason the charts mask interior MSLP).
Instead they report:
  * 3P0P0P0P0 — STATION-level pressure (validates the charts' blue plateau
    surface-P contours directly), and/or
  * 4a3hhh    — geopotential height of a standard surface (a3=7 → 700 hPa,
    a3=8 → 850 hPa; Vostok reports 700 hPa ≈ 2770-2790 m).
Coastal stations report an honest 4PPPP sea-level pressure that lands right on
the white MSLP isobars.

DATA PATH
---------
OGIMET getsynop CSV (block=89, last N hours), one polite request per chart run,
cached per UTC hour in cache/ (OGIMET rate-limits aggressively; a cached hour
is reused by every product/rerun in that hour). Latest report per station wins.
The decoder is a minimal FM-12 reader: wind (Nddff + the YYGGiw kt/ms flag),
temperature (1sTTT), station pressure (3-group), SLP or geopotential (4-group,
disambiguated by the a3 digit). Everything else is ignored. Section 333+ is
never entered.

Esperanza is WMO 88963 (Argentine block 88) and is deliberately not fetched —
one block keeps the OGIMET load minimal and Marambio covers the Peninsula tip.

Station identities resolve WMO id → name → the coordinates already curated in
antarctica_weather_maps.ANTARCTIC_STATIONS (single source of truth for
positions). Unmatched block-89 ids (mostly unnamed AWS) are skipped.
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
import logging
from datetime import datetime, timedelta, timezone

import numpy as np
import requests
import matplotlib.patheffects as pe
import cartopy.crs as ccrs

OGIMET_URL = ('https://www.ogimet.com/cgi-bin/getsynop'
              '?block=89&begin={begin}&end={end}')
# cwd is the read-only app dir when installed -- ask fb_paths for the writable
# cache tree instead. Resolves in-tree on a dev checkout, so nothing moves.
try:
    from fb_paths import CACHE_DIR
except Exception:                                   # standalone/dev fallback
    CACHE_DIR = os.path.join(os.getcwd(), 'cache')
OBS_COLOR = '#FFC24B'          # gold — obs pop against the white/blue model layers
MAX_AGE_H = 6.0                # ignore reports older than this
DIM_AGE_H = 4.0                # older than this draws dimmed

# WMO block-89 id -> station name as spelled in ANTARCTIC_STATIONS (coords come
# from there — single source of truth). Confident ids only; anything absent is
# skipped and logged once so the registry can grow.
STATION_WMO = {
    '89002': 'Neumayer III',  '89004': 'SANAE IV',      '89009': 'Amundsen-Scott',
    '89022': 'Halley VI',     '89034': 'Belgrano II',   '89050': 'Bellingshausen',
    '89055': 'Marambio',      '89061': 'Palmer',        '89062': 'Rothera',
    '89063': 'Vernadsky',     '89066': 'San Martín',    '89324': 'Byrd',
    '89504': 'Troll',         '89512': 'Novolazarevskaya', '89532': 'Syowa',
    '89564': 'Mawson',        '89571': 'Davis',         '89573': 'Zhongshan',
    '89574': 'Progress',      '89592': 'Mirny',         '89606': 'Vostok',
    '89611': 'Casey',         '89625': 'Concordia',     '89642': "Dumont d'Urville",
    '89664': 'McMurdo',
}
_GEO_SURFACE = {'1': '1000', '2': '925', '5': '500', '7': '700', '8': '850'}


def _tenths_pressure(tok4):
    """'9625'→962.5, '0009'→1000.9 (add 1000 when the tenths value < 500.0)."""
    v = int(tok4) / 10.0
    return v + 1000.0 if v < 500.0 else v


def _geo_height(a3, hhh):
    """4a3hhh geopotential decode for the plateau surfaces (700/850 mainly)."""
    h = int(hhh)
    if a3 == '7':
        return h + (3000 if h < 500 else 2000)
    if a3 == '8':
        return h + 1000
    if a3 == '5':
        return h + (5000 if h < 800 else 4000)
    return h


def fetch_block89(hours_back=6):
    """OGIMET block-89 CSV for the trailing window, cached per UTC hour.
    Returns the raw text or None (never raises — obs must never cost a chart)."""
    now = datetime.now(timezone.utc)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
    except OSError:
        pass                    # unwritable cache costs speed, not the chart
    cache = os.path.join(CACHE_DIR, f"synop89_{now:%Y%m%d%H}.txt")
    if os.path.exists(cache):
        try:
            return open(cache, encoding='utf-8').read()
        except OSError:
            pass
    url = OGIMET_URL.format(begin=f"{now - timedelta(hours=hours_back):%Y%m%d%H%M}",
                            end=f"{now:%Y%m%d%H%M}")
    try:
        r = requests.get(url, timeout=30,
                         headers={'User-Agent': 'FrostByte-wx (polite; cached hourly)'})
        r.raise_for_status()
        text = r.text
        if 'AAXX' not in text:          # OGIMET throttle page, not data
            raise ValueError('no SYNOP payload (throttled?)')
        with open(cache, 'w', encoding='utf-8') as f:
            f.write(text)
        return text
    except Exception as e:
        logging.warning(f"OGIMET SYNOP fetch failed ({e}); trying previous hour's cache.")
        prev = os.path.join(CACHE_DIR, f"synop89_{now - timedelta(hours=1):%Y%m%d%H}.txt")
        try:
            return open(prev, encoding='utf-8').read()
        except OSError:
            return None


def decode_block89(text):
    """CSV lines 'IIiii,YYYY,MM,DD,HH,mm,AAXX ...=' -> {wmo_id: obs dict},
    keeping the LATEST report per station. Obs dict keys: t_c, p_station,
    slp, geo (surface, height_m), wind (dir_deg, spd_kt), obtime (datetime)."""
    latest = {}
    for line in (text or '').splitlines():
        parts = line.strip().split(',', 6)
        if len(parts) < 7 or not parts[0].isdigit():
            continue
        sid = parts[0]
        try:
            obtime = datetime(int(parts[1]), int(parts[2]), int(parts[3]),
                              int(parts[4]), int(parts[5]), tzinfo=timezone.utc)
        except ValueError:
            continue
        if sid in latest and latest[sid]['obtime'] >= obtime:
            continue
        report = parts[6].rstrip('=').strip()
        toks = report.split()
        try:
            i_axx = toks.index('AAXX')
        except ValueError:
            continue
        if len(toks) < i_axx + 4:
            continue
        yygg_iw = toks[i_axx + 1]
        wind_in_kt = yygg_iw[-1] in ('3', '4')
        body = toks[i_axx + 3:]              # after the station id repeat
        if not body:
            continue
        obs = {'obtime': obtime, 't_c': None, 'p_station': None,
               'slp': None, 'geo': None, 'wind': None}
        # body[0] = iRixhVV (skip); body[1] = Nddff
        if len(body) >= 2 and len(body[1]) == 5:
            g = body[1]
            dd, ff = g[1:3], g[3:5]
            if dd.isdigit() and ff.isdigit():
                spd = float(ff)
                if int(dd) <= 36:
                    if not wind_in_kt:
                        spd *= 1.94384
                    obs['wind'] = (int(dd) * 10 % 360, spd)
        for tok in body[2:]:
            if tok == '333':
                break                        # never read the climate section
            if len(tok) != 5 or '/' in tok:
                continue
            tag, rest = tok[0], tok[1:]
            if tag == '1' and rest[0] in '01' and obs['t_c'] is None:
                obs['t_c'] = (-1 if rest[0] == '1' else 1) * int(rest[1:]) / 10.0
            elif tag == '3' and obs['p_station'] is None:
                obs['p_station'] = _tenths_pressure(rest)
            elif tag == '4' and obs['slp'] is None and obs['geo'] is None:
                if rest[0] in '09':
                    obs['slp'] = _tenths_pressure(rest)
                elif rest[0] in _GEO_SURFACE:
                    obs['geo'] = (_GEO_SURFACE[rest[0]], _geo_height(rest[0], rest[1:]))
        latest[sid] = obs
    return latest


def get_antarctic_obs(stations, hours_back=6):
    """Fetch+decode+match: returns {station_name: obs} for stations present in
    both the WMO registry and the `stations` list (name -> lat/lon source)."""
    text = fetch_block89(hours_back)
    if not text:
        return {}
    decoded = decode_block89(text)
    by_name = {s['name']: s for s in stations}
    now = datetime.now(timezone.utc)
    out = {}
    for wmo, obs in decoded.items():
        name = STATION_WMO.get(wmo)
        if not name or name not in by_name:
            continue
        age_h = (now - obs['obtime']).total_seconds() / 3600.0
        if age_h > MAX_AGE_H:
            continue
        obs['age_h'] = age_h
        obs['lat'] = by_name[name]['lat']
        obs['lon'] = by_name[name]['lon']
        out[name] = obs
    logging.info(f"SYNOP obs matched at {len(out)} stations "
                 f"({len(decoded)} block-89 sites reporting).")
    return out


def nudge_field(field, lon2d, lat2d, obs_by_name, key='p_station',
                scale_deg=6.0, cap_hpa=8.0):
    """Poor-man's successive-correction analysis: nudge a MODEL surface field
    toward the OBSERVED station values, so the drawn inland isobars honor the
    real barometers. For each station with `key` (station-level pressure):
    residual = obs − model(nearest grid point), capped at ±cap_hpa (bad-ob
    guard), then spread with a Gaussian distance decay (e-folding scale_deg
    degrees, lon shrunk by cos lat) and normalized IDW-style so the correction
    fades to ZERO away from data instead of extrapolating.

    Returns (adjusted_field, diagnostics) where diagnostics is a list of
    (name, obs, model_at_station, residual) — worth logging: the obs-vs-GFS
    deltas are the quality read on the model's plateau analysis."""
    lon2d = np.asarray(lon2d); lat2d = np.asarray(lat2d)
    f = np.asarray(field, dtype='float64')
    num = np.zeros_like(f)
    den = np.zeros_like(f)
    diags = []
    for name, o in obs_by_name.items():
        val = o.get(key)
        if val is None:
            continue
        # metric-ish degree distance: lon folded across the seam + cos-lat scaled
        dlon = (lon2d - o['lon'] + 180.0) % 360.0 - 180.0
        dist = np.hypot(lat2d - o['lat'],
                        dlon * np.cos(np.deg2rad(o['lat'])))
        iy, ix = np.unravel_index(np.argmin(dist), dist.shape)
        model_here = f[iy, ix]
        if not np.isfinite(model_here):
            continue
        resid = float(np.clip(val - model_here, -cap_hpa, cap_hpa))
        w = np.exp(-(dist / scale_deg) ** 2)
        num += w * resid
        den += w
        diags.append((name, float(val), float(model_here), resid))
    if not diags:
        return f, diags
    # den→0 far from any station: correction fades to zero there (no wild
    # extrapolation); den≈1 near a lone station: full residual applied.
    return f + num / np.maximum(den, 1.0), diags


def draw_obs(ax, obs_by_name, fontsize=7.5, zorder=8.5, temp_unit='C'):
    """Gold station-model mini-plots at each observed station: wind barb (SH
    flip), temperature (upper-left), and the honest pressure for the site —
    SLP for coastal stations (compare to the white isobars), station-level
    pressure for the plateau (compare to the blue surface-P contours), or a
    geopotential when that's all the station sends. Reports older than
    DIM_AGE_H draw dimmed. Never raises."""
    n = 0
    for name, o in obs_by_name.items():
        drew = False
        try:
            alpha = 0.55 if o['age_h'] > DIM_AGE_H else 1.0
            halo = [pe.withStroke(linewidth=2.2, foreground='black')]
            if o.get('wind'):
                # NB: cartopy's GeoAxes.barbs vector transform requires numpy
                # ARRAYS — plain lists raise inside transform_vectors, which is
                # why an early version silently drew only the windless stations.
                wdir, wspd = o['wind']
                th = np.deg2rad(wdir)
                try:
                    ax.barbs(np.array([o['lon']]), np.array([o['lat']]),
                             np.array([-wspd * np.sin(th)]),
                             np.array([-wspd * np.cos(th)]),
                             transform=ccrs.PlateCarree(), length=5.5,
                             color=OBS_COLOR, alpha=alpha, flip_barb=True,
                             zorder=zorder, linewidth=1.1)
                    drew = True
                except Exception as e:
                    logging.debug(f"obs barb skipped for {name}: {e}")
            # T left-below / P right-below the dot: the station NAME owns the
            # space above it, so the obs pair flanks underneath.
            if o.get('t_c') is not None:
                # Explicit unit ALWAYS — the sector family fills in °F while
                # SYNOP is °C, and a bare "-16°" on a °F map misreads badly.
                if temp_unit == 'F':
                    t_txt = f"{o['t_c'] * 9 / 5 + 32:.0f}°F"
                else:
                    t_txt = f"{o['t_c']:.0f}°C"
                ax.annotate(t_txt, xy=(o['lon'], o['lat']),
                            xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                            xytext=(-6, -11), textcoords='offset points',
                            ha='right', va='top', fontsize=fontsize,
                            color=OBS_COLOR, alpha=alpha, fontweight='bold',
                            path_effects=halo, annotation_clip=True, zorder=zorder + 0.1)
                drew = True
            if o.get('slp') is not None:
                ptxt = f"{o['slp']:.1f}"
            elif o.get('p_station') is not None:
                ptxt = f"sfc {o['p_station']:.1f}"
            elif o.get('geo') is not None:
                ptxt = f"{o['geo'][0]}mb {o['geo'][1]}m"
            else:
                ptxt = None
            if ptxt:
                ax.annotate(ptxt, xy=(o['lon'], o['lat']),
                            xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                            xytext=(6, -11), textcoords='offset points',
                            ha='left', va='top', fontsize=fontsize,
                            color=OBS_COLOR, alpha=alpha, fontweight='bold',
                            path_effects=halo, annotation_clip=True, zorder=zorder + 0.1)
                drew = True
            if drew:                 # count stations that actually put ink down
                n += 1
        except Exception as e:
            logging.debug(f"obs draw skipped for {name}: {e}")
    return n
