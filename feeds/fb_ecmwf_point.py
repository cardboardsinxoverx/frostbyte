#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ECMWF open-data point backend for the forecast meteogram.

Overseas fields (Japan, Europe, ...) have no NDFD grid, so this module fills
the same hourly DataFrame contract fetch_nws_forecast produces, from IFS
0.25-degree HRES open data: index-sidecar byte-range fetches of just the
surface messages a point needs, eccodes nearest-gridpoint extraction, and the
derivations NDFD served pre-made (RH via Bolton, wind direction from u/v,
precip rates by differencing the run-total accumulations).

Honest gaps, by design (phase 1):
  - visibility / ceilingHeight are not in the feed -> left NaN, which the
    finalize step pins to unrestricted, so the IFR/FOG rules score off a
    saturation-derived fog proxy block rather than real vis. Where a field
    has an active TAF, a won tag is then re-coded to the issued group
    (FG, OVC001); the TAF cannot raise the score, only relabel it.
  - probabilityOfPrecipitation needs the ensemble stream -> NaN (the panel
    already renders its unavailable state).
  - probabilityOfThunder is a MUCAPE ramp -- a proxy, not a probability.
  - snowfallAmount converts liquid equivalent to depth at a flat 10:1.
  - wet bulb downstream still assumes 1013.25 hPa (same as the NWS path).

Steps are 3-hourly to F144 and 6-hourly to F360, interpolated to the hourly
axis. Precipitation rates really do cover their whole step gap (run-total
differencing). Gusts do NOT: 10fg is a max over the model's post-processing
interval -- 1 h out to F090 (published every 3 h, so two of every three hours
are unsampled and the trace is a lower bound on the true 3-hourly peak), 3 h
to F144, 6 h beyond -- so each value is painted only over its own interval and
the unsampled hours are bridged by interpolation between the sampled maxima.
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

import json
import logging
import tempfile
import time
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

try:
    import fb_fcst_cache
except Exception:                                        # noqa: BLE001
    fb_fcst_cache = None

log = logging.getLogger(__name__)

# Buckets first, ECMWF portal last: the portal throttles hard (429s), the
# mirrors do not. Same ordering rationale as ecmwf_od.py.
MIRRORS = (
    'https://storage.googleapis.com/ecmwf-open-data',
    'https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com',
    'https://data.ecmwf.int/forecasts',
)

# Surface params a point meteogram needs. Gust shortName varies by step
# (10fg / 10fg3 / 10fg6), so every spelling is requested and the decode takes
# whichever arrived.
PARAMS = ('2t', '2d', '10u', '10v', 'tp', 'sf', 'tcc', 'ptype', 'mucape')
GUST_NAMES = ('10fg', '10fg3', '10fg6', 'fg10')

# GRIB code table 4.201 precipitation type -> NDFD-vocabulary weather kinds
# (NDFD says 'sleet', never 'ice_pellets'). Code 7 is a rain/snow mixture and
# emits BOTH tokens -- fb_wxicons draws the mix symbol only when a liquid and
# a frozen token share the hour.
PTYPE_KIND = {1: ('rain',), 2: ('thunderstorms', 'rain'),
              3: ('freezing_rain',), 4: ('sleet',), 5: ('snow',),
              6: ('snow',), 7: ('rain', 'snow'), 8: ('sleet',),
              12: ('freezing_drizzle',)}
FREEZING_PTYPES = (3, 12)


def _retry(fn, what, tries=3):
    last = None
    for k in range(tries):
        try:
            return fn()
        except Exception as e:                           # noqa: BLE001
            last = e
            if k < tries - 1:
                log.warning(f"{what} hiccup ({str(e)[:100]}); retrying...")
                time.sleep(1.5 * (k + 1))
    raise last


def _get_ok(url, **kw):
    """GET whose HTTP status counts as a failure the retry wrapper can see."""
    r = requests.get(url, **kw)
    r.raise_for_status()
    return r


def _mirror_order(base):
    return (base,) + tuple(m for m in MIRRORS if m != base)


def _url(base, run, fhr):
    return (f"{base}/{run:%Y%m%d}/{run:%H}z/ifs/0p25/oper/"
            f"{run:%Y%m%d%H}0000-{fhr}h-oper-fc.grib2")


def _index_url(url):
    # The sidecar REPLACES '.grib2'; 'url + .index' 404s (see forecast_maps).
    return (url[:-len('.grib2')] if url.endswith('.grib2') else url) + '.index'


def _legal_steps():
    return list(range(0, 145, 3)) + list(range(150, 361, 6))


def resolve_run(now=None):
    """Newest 00z/12z cycle whose step-0 index answers on any mirror.
    Posting latency is ~7-9 h. Returns (mirror_base, run_dt)."""
    now = now or datetime.now(timezone.utc)
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in (12, 0):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=7):
                continue
            for base in MIRRORS:
                try:
                    r = requests.head(_index_url(_url(base, run, 0)),
                                      timeout=20, allow_redirects=True)
                    if r.status_code == 200:
                        log.info(f"ECMWF IFS cycle {run:%Y-%m-%d %HZ} via "
                                 f"{base.split('/')[2]}")
                        return base, run
                except Exception:                        # noqa: BLE001
                    continue
    raise RuntimeError("No recent ECMWF open-data cycle reachable on any mirror.")


def _coalesce(spans, gap=600_000):
    """Merge byte ranges closer than `gap` so nearby messages ride one GET."""
    out = []
    for off, ln in sorted(spans):
        if out and off - (out[-1][0] + out[-1][1]) <= gap:
            out[-1] = (out[-1][0], off + ln - out[-1][0])
        else:
            out.append((off, ln))
    return out


def _fetch_from(base, run, fhr):
    """The surface messages for one step from one mirror, as concatenated
    GRIB bytes. Raises on any failure; the caller rotates mirrors."""
    url = _url(base, run, fhr)
    idx = _retry(lambda: _get_ok(_index_url(url), timeout=60), 'ECMWF index')
    wanted = set(PARAMS) | set(GUST_NAMES)
    spans = []
    for line in idx.text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get('levtype') == 'sfc' and str(e.get('param', '')) in wanted:
            spans.append((int(e['_offset']), int(e['_length'])))
    if not spans:
        raise RuntimeError(f"No surface params matched in {_index_url(url)}")

    blob = b''
    for off, ln in _coalesce(spans):
        def _part(off=off, ln=ln):
            return _get_ok(url, timeout=180,
                           headers={'Range': f'bytes={off}-{off + ln - 1}'}).content
        blob += _retry(_part, f'ECMWF F{fhr:03d} bytes')
    return blob


def _fetch_step_blob(base, run, fhr):
    """One step's surface messages, disk-cached per (cycle, step, param set)
    and failing over across mirrors -- the resolved mirror first."""
    ck = None
    if fb_fcst_cache is not None:
        try:
            ck = fb_fcst_cache.key('ecmwf', f'{run:%Y%m%d%H}', 'pointsfc',
                                   [f'{fhr:03d}', sorted(PARAMS + GUST_NAMES)],
                                   'grib2')
            hit = fb_fcst_cache.lookup(ck, min_bytes=1000)
            if hit:
                return hit
        except Exception:                                # noqa: BLE001
            ck = None

    last = None
    for mirror in _mirror_order(base):
        try:
            blob = _fetch_from(mirror, run, fhr)
            break
        except Exception as e:                           # noqa: BLE001
            last = e
            log.warning(f"ECMWF F{fhr:03d} failed on {mirror.split('/')[2]} "
                        f"({str(e)[:80]}); next mirror...")
    else:
        raise last

    if ck is not None:
        try:
            fb_fcst_cache.store(ck, blob, min_bytes=1000)
        except Exception:                                # noqa: BLE001
            pass
    return blob


def _point_values(blob, lat, lon):
    """{shortName: value} at the nearest grid point, via eccodes. Coalesced
    ranges may carry hitchhiker messages; only wanted names are kept, and the
    gust spellings collapse onto '10fg'."""
    import eccodes as ec
    out = {}
    with tempfile.NamedTemporaryFile(suffix='.grib2', delete=False) as tf:
        tf.write(blob)
        path = tf.name
    try:
        with open(path, 'rb') as f:
            while True:
                gid = ec.codes_grib_new_from_file(f)
                if gid is None:
                    break
                try:
                    sn = ec.codes_get(gid, 'shortName')
                    if sn in GUST_NAMES:
                        sn = '10fg'
                        # The gust's real max window: 1 h below F090, 3 h to
                        # F144, 6 h beyond. shortName alone can't tell (F150+
                        # is plain '10fg' again), so read the step bounds.
                        try:
                            out['_fgwin'] = (int(ec.codes_get(gid, 'endStep'))
                                             - int(ec.codes_get(gid, 'startStep')))
                        except Exception:                # noqa: BLE001
                            out['_fgwin'] = None
                    elif sn not in PARAMS:
                        continue
                    near = ec.codes_grib_find_nearest(gid, lat, lon)[0]
                    val = float(near.value)
                    if abs(val) > 1e15:
                        val = np.nan
                    out[sn] = val
                finally:
                    ec.codes_release(gid)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return out


def _hourly_from_steps(step_times, values, hourly, kind, windows=None):
    """Step series -> hourly numpy array. 'inst' linearly interpolates (ends
    held). 'window' assigns each step's value to every hour of the window it
    covers: the full step gap by default (correct for differenced rates), or
    the per-step `windows` hours when given (gust maxes have their own
    post-processing interval); hours no window covers are bridged by
    interpolation between the sampled values."""
    st = np.array([t.timestamp() for t in step_times])
    hv = np.array([t.timestamp() for t in hourly])
    vals = np.asarray(values, dtype=float)
    ok = ~np.isnan(vals)
    if not ok.any():
        return np.full(len(hourly), np.nan)
    if windows is not None:
        win = np.asarray([w if w else 3 for w in windows], dtype=float)[ok]
    st, vals = st[ok], vals[ok]
    if kind == 'inst':
        return np.interp(hv, st, vals)
    if windows is not None:
        out = np.interp(hv, st, vals)
        for t, v, w in zip(st, vals, win):
            m = (hv > t - w * 3600.0) & (hv <= t)
            out[m] = v
        return out
    idx = np.searchsorted(st, hv, side='left')
    idx = np.clip(idx, 0, len(vals) - 1)
    return vals[idx]


def fetch_ecmwf_point_frame(lat, lon, hours_forward):
    """The meteogram's raw hourly frame from IFS open data.
    Returns (DataFrame, run_dt); the caller runs the shared finalize step."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    base, run = resolve_run(now)
    t_end = now + timedelta(hours=hours_forward)

    steps = [s for s in _legal_steps()
             if now - timedelta(hours=6) <= run + timedelta(hours=s)
             <= t_end + timedelta(hours=6)]
    if len(steps) < 2:
        raise RuntimeError("Requested window falls outside the IFS step range.")

    log.info(f"Fetching {len(steps)} IFS steps (F{steps[0]:03d}-F{steps[-1]:03d}) "
             f"for {lat}, {lon}...")
    # Instantaneous fields the whole frame derives from: a step decoded
    # without them means the open-data naming or message set drifted, and a
    # blank temperature panel must be an error, not a product.
    essential = ('2t', '2d', '10u', '10v')
    recs = []
    for s in steps:
        blob = _fetch_step_blob(base, run, s)
        vals = _point_values(blob, lat, lon)
        missing = [p for p in essential
                   if p not in vals or not np.isfinite(vals[p])]
        if missing:
            raise RuntimeError(
                f"IFS F{s:03d} decoded without {', '.join(missing)} -- the "
                f"open-data param naming or posted message set changed.")
        vals['_valid'] = run + timedelta(hours=s)
        vals['_step'] = s
        recs.append(vals)

    times = [r['_valid'] for r in recs]
    col = lambda n: [r.get(n, np.nan) for r in recs]
    hourly = [now + timedelta(hours=i) for i in range(hours_forward)]

    # Clip to the run's own horizon: held-flat hours past F360 would read as
    # forecast when they are nothing at all.
    last_valid = run + timedelta(hours=steps[-1])
    if hourly[-1] > last_valid:
        hourly = [t for t in hourly if t <= last_valid]
        log.warning(f"IFS {run:%d/%HZ} run reaches F{steps[-1]:03d}; trimming "
                    f"to {len(hourly)} h of the {hours_forward} h requested.")

    t_k = _hourly_from_steps(times, col('2t'), hourly, 'inst')
    td_k = _hourly_from_steps(times, col('2d'), hourly, 'inst')
    u = _hourly_from_steps(times, col('10u'), hourly, 'inst')
    v = _hourly_from_steps(times, col('10v'), hourly, 'inst')
    tcc = _hourly_from_steps(times, col('tcc'), hourly, 'inst')
    cape = _hourly_from_steps(times, col('mucape'), hourly, 'inst')
    gust = _hourly_from_steps(times, col('10fg'), hourly, 'window',
                              windows=[r.get('_fgwin') for r in recs])
    ptype = _hourly_from_steps(times, col('ptype'), hourly, 'window')

    # Run-total accumulations (metres) -> per-window hourly rate in mm.
    def rate_mm(name):
        tot = np.asarray(col(name), dtype=float)
        stp = np.asarray([r['_step'] for r in recs], dtype=float)
        d = np.diff(tot) * 1000.0
        gaps = np.diff(stp)
        r = np.where(gaps > 0, np.maximum(d, 0.0) / gaps, 0.0)
        return _hourly_from_steps(times[1:], r, hourly, 'window')

    tp_rate = rate_mm('tp')
    sf_rate = rate_mm('sf')

    # Bolton 1980, same derivation forecast_maps uses for RH.
    es = 6.112 * np.exp(17.67 * (t_k - 273.15) / (t_k - 29.65))
    e = 6.112 * np.exp(17.67 * (td_k - 273.15) / (td_k - 29.65))
    rh = np.clip(100.0 * e / np.maximum(es, 1e-6), 0.0, 100.0)

    ws_ms = np.hypot(u, v)
    wdir = (np.degrees(np.arctan2(-u, -v))) % 360.0

    sky = tcc * 100.0 if np.nanmax(tcc) <= 1.01 else tcc
    thunder = np.interp(np.nan_to_num(cape), [200, 800, 2000, 3500],
                        [0.0, 15.0, 45.0, 70.0])
    ice_rate = np.where(np.isin(np.nan_to_num(ptype), FREEZING_PTYPES),
                        tp_rate, 0.0)

    # Present-weather blocks in the NDFD shape, from ptype + rate, so the icon
    # ribbon and the impacts band read this frame exactly like an NWS one.
    weather = []
    for i in range(len(hourly)):
        blocks = []
        kinds = PTYPE_KIND.get(int(ptype[i]) if not np.isnan(ptype[i]) else 0, ())
        if kinds and tp_rate[i] > 0.05:
            inten = ('light' if tp_rate[i] < 2.5 else
                     'moderate' if tp_rate[i] <= 7.6 else 'heavy')
            for kind in kinds:
                blocks.append({'coverage': 'definite', 'weather': kind,
                               'intensity': inten})
        # MUCAPE is a capacity, not an event: the tropics carry 2000 J/kg
        # under a clear sky. The ramp still rides probabilityOfThunder, but a
        # present-weather block (which draws the icon) only earns its place
        # when the model is actually raining at this point in this window.
        if thunder[i] >= 40 and tp_rate[i] > 0.05:
            blocks.append({'coverage': 'likely' if thunder[i] >= 60 else 'chance',
                           'weather': 'thunderstorms', 'intensity': None})
        # No vis/cig in the feed, so 2 m saturation is the only fog signal the
        # frame can carry -- the same weather-block backstop fb_impacts leans
        # on at vis-silent WFOs. A proxy, like the MUCAPE thunder ramp.
        dpd = t_k[i] - td_k[i]
        if dpd <= 0.6 and ws_ms[i] < 4.0 and sky[i] >= 80:
            blocks.append({
                'coverage': 'definite' if dpd <= 0.3 else 'likely',
                'weather': 'freezing_fog' if t_k[i] < 273.15 else 'fog',
                'intensity': None})
        # Empty list, not None: the shared finalize ffills the frame, and a
        # None here would inherit the previous hour's weather.
        weather.append(blocks)

    df = pd.DataFrame({
        'time': hourly,
        'temperature': t_k - 273.15,
        'dewpoint': td_k - 273.15,
        'relativeHumidity': rh,
        'windDirection': wdir,
        'windSpeed': ws_ms * 3.6,
        'windGust': np.nan_to_num(gust) * 3.6,
        'probabilityOfPrecipitation': np.nan,
        'skyCover': sky,
        'quantitativePrecipitation': tp_rate,
        'snowfallAmount': sf_rate * 10.0,
        'iceAccumulation': ice_rate,
        'probabilityOfThunder': thunder,
        'visibility': np.nan,
        'ceilingHeight': np.nan,
        'weather': weather,
    })
    return df, run
