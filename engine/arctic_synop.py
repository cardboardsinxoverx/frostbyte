#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Arctic SYNOP observations (OGIMET, multi-block)
===========================================================
Fetches, decodes, and draws real surface observations from the Arctic WMO
SYNOP network — the obs layer for the polar/sector MSLP charts. Unlike the
Antarctic parent (a single WMO block 89), the Arctic is split across many
national blocks, so this module sweeps a handful of high-latitude blocks and
merges them:

    01  Norway / Svalbard / Jan Mayen   (Ny-Ålesund, Longyearbyen, Bjørnøya, Hopen)
    04  Greenland / Iceland             (Danmarkshavn, Nord, Nuuk, Tasiilaq, Akureyri)
    20  Russian Arctic (Kara/Barents)   (Dikson, Cape Chelyuskin, Nagurskoye, Novaya Zemlya)
    21  NE Siberia (Laptev/E. Siberian) (Tiksi, Kotelny, Chokurdakh, Wrangel Is.)
    70  Alaska                          (Utqiaġvik, Nome, Kotzebue, Deadhorse)
    71  Canada                          (Alert, Eureka, Resolute, Cambridge Bay, Iqaluit)

WHY SYNOP, AND THE PLATEAU CONVENTION
-------------------------------------
Most Arctic stations sit near sea level (coast / sea ice) and report an honest
4PPPP sea-level pressure that lands right on the white MSLP isobars. The few
high-altitude sites (the Greenland ice-cap interior — Summit at ~3200 m) do NOT
report a meaningful SLP (the reduction through kilometres of ice is fiction, the
same reason the charts mask interior MSLP); they instead report:
  * 3P0P0P0P0 — STATION-level pressure (validates the charts' blue plateau
    surface-P contours directly), and/or
  * 4a3hhh    — geopotential height of a standard surface (a3=7 → 700 hPa,
    a3=8 → 850 hPa).

DATA PATH
---------
OGIMET getsynop CSV, one polite request per block (last N hours), the merged
result cached per UTC hour in cache/ (OGIMET rate-limits aggressively; a cached
hour is reused by every product/rerun in that hour). Latest report per station
wins. The decoder is a minimal FM-12 reader: wind (Nddff + the YYGGiw kt/ms
flag), temperature (1sTTT), station pressure (3-group), SLP or geopotential
(4-group, disambiguated by the a3 digit). Everything else is ignored. Section
333+ is never entered.

Station identities resolve WMO id → name → the coordinates already curated in
arctic_weather_maps.ARCTIC_STATIONS (single source of truth for positions).
Unmatched ids (mostly unnamed AWS / mid-latitude sites in the same blocks) are
skipped; the registry below is best-effort and grows from the "unmatched" log.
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

# WMO blocks swept for the Arctic. 22 (Kola) and 25 (Chukotka) are omitted to
# keep the request count polite — add them here (plus their ids below) if you
# want Murmansk / Pevek.
BLOCKS = ('01', '04', '20', '21', '70', '71')
OGIMET_URL = ('https://www.ogimet.com/cgi-bin/getsynop'
              '?block={block}&begin={begin}&end={end}')
# cwd is the read-only app dir when installed -- ask fb_paths for the writable
# cache tree instead. Resolves in-tree on a dev checkout, so nothing moves.
try:
    from fb_paths import CACHE_DIR
except Exception:                                   # standalone/dev fallback
    CACHE_DIR = os.path.join(os.getcwd(), 'cache')
OBS_COLOR = '#FFC24B'          # gold — obs pop against the white/blue model layers
MAX_AGE_H = 6.0                # ignore reports older than this
DIM_AGE_H = 4.0                # older than this draws dimmed
REQUEST_GAP_S = 1.5            # polite spacing between per-block requests

# WMO id -> station name as spelled in ARCTIC_STATIONS (coords come from there —
# single source of truth). Confident ids only; anything absent is skipped and
# logged once so the registry can grow.
STATION_WMO = {
    # --- 01  Norway / Svalbard / Jan Mayen ---
    '01001': 'Jan Mayen',        '01007': 'Ny-Ålesund',   '01008': 'Longyearbyen',
    '01028': 'Bjørnøya',    '01062': 'Hopen',             '01098': 'Vardø',
    # --- 04  Greenland / Iceland ---
    '04202': 'Pituffik',         '04211': 'Upernavik',     '04231': 'Kangerlussuaq',
    '04250': 'Nuuk',             '04310': 'Nord',          '04320': 'Danmarkshavn',
    '04339': 'Ittoqqortoormiit', '04351': 'Kulusuk',       '04360': 'Tasiilaq',
    '04416': 'Summit',           '04063': 'Akureyri',
    # --- 20  Russian Arctic (Barents / Kara) ---
    '20046': 'Nagurskoye',       '20107': 'Barentsburg',   '20292': 'Cape Chelyuskin',
    '20674': 'Dikson',           '20744': 'Malye Karmakuly', '20891': 'Khatanga',
    # --- 21  NE Siberia (Laptev / East Siberian) ---
    '21432': 'Kotelny',          '21824': 'Tiksi',         '21946': 'Chokurdakh',
    '21982': 'Wrangel Is.',
    # --- 70  Alaska ---
    '70026': 'Utqiaġvik',   '70063': 'Deadhorse',     '70133': 'Kotzebue',
    '70200': 'Nome',
    # --- 71  Canada ---
    '71082': 'Alert',            '71095': 'Pond Inlet',    '71288': 'Cambridge Bay',
    '71909': 'Iqaluit',          '71917': 'Eureka',        '71924': 'Resolute',
    '71957': 'Inuvik',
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


def _fetch_one_block(block, begin, end):
    """One OGIMET getsynop request for a single WMO block. Returns the raw CSV
    text or '' (never raises — obs must never cost a chart)."""
    url = OGIMET_URL.format(block=block, begin=begin, end=end)
    try:
        r = requests.get(url, timeout=30,
                         headers={'User-Agent': 'FrostByte-wx (polite; cached hourly)'})
        r.raise_for_status()
        text = r.text
        if 'AAXX' not in text:          # OGIMET throttle page, not data
            raise ValueError('no SYNOP payload (throttled?)')
        return text
    except Exception as e:
        logging.warning(f"OGIMET block {block} fetch failed ({e}).")
        return ''


def fetch_synop(hours_back=6):
    """Sweep every BLOCK for the trailing window and MERGE the CSVs, cached per
    UTC hour. Returns the combined text or None (never raises)."""
    import time
    now = datetime.now(timezone.utc)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
    except OSError:
        pass                    # unwritable cache costs speed, not the chart
    cache = os.path.join(CACHE_DIR, f"synop_arctic_{now:%Y%m%d%H}.txt")
    if os.path.exists(cache):
        try:
            return open(cache, encoding='utf-8').read()
        except OSError:
            pass
    begin = f"{now - timedelta(hours=hours_back):%Y%m%d%H%M}"
    end = f"{now:%Y%m%d%H%M}"
    chunks = []
    for i, block in enumerate(BLOCKS):
        if i:
            time.sleep(REQUEST_GAP_S)   # polite spacing between blocks
        t = _fetch_one_block(block, begin, end)
        if t:
            chunks.append(t)
    if not chunks:
        # Fall back to the previous hour's merged cache if the whole sweep failed.
        prev = os.path.join(CACHE_DIR, f"synop_arctic_{now - timedelta(hours=1):%Y%m%d%H}.txt")
        try:
            return open(prev, encoding='utf-8').read()
        except OSError:
            return None
    text = '\n'.join(chunks)
    try:
        with open(cache, 'w', encoding='utf-8') as f:
            f.write(text)
    except OSError:
        pass
    return text


def decode_synop(text):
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


def get_arctic_obs(stations, hours_back=6):
    """Fetch+decode+match: returns {station_name: obs} for stations present in
    both the WMO registry and the `stations` list (name -> lat/lon source)."""
    text = fetch_synop(hours_back)
    if not text:
        return {}
    decoded = decode_synop(text)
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
                 f"({len(decoded)} sites reporting across blocks {'/'.join(BLOCKS)}).")
    return out


# Back-compat alias so callers written against the Antarctic name still work.
get_antarctic_obs = get_arctic_obs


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
    deltas are the quality read on the model's surface analysis."""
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
    """Gold station-model mini-plots at each observed station: wind barb (NH
    convention), temperature (upper-left), and the honest pressure for the site
    — SLP for coastal stations (compare to the white isobars), station-level
    pressure for the ice-cap interior (compare to the blue surface-P contours),
    or a geopotential when that's all the station sends. Reports older than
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
                             color=OBS_COLOR, alpha=alpha,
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
