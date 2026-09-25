"""
hafs_moisture.py -- inject HAFS-A storm-nest RH into FBY2's dry-air field
=========================================================================

Why: GFS 0.25 deg RH smooths away the dry-air intrusions that WV imagery clearly
shows wrapping into a storm (e.g. Bavi's north-side dry slot that GFS renders as a
broad 70-90% moist envelope). HAFS-A's storm-following nest (~2 km) resolves them.
This module fetches HAFS nest RH at 600 & 700 mb per forecast hour, regrids onto
FBY2's Environment grid, and overwrites env.rh600 / env.rh700 WHERE HAFS is available
(GFS values kept elsewhere -- e.g. past f126, or if HAFS isn't running this storm).

Everything downstream (the _rh_quadrant_min sampler, the steering, the integration)
is untouched -- it just samples a sharper moisture field. GFS still drives the TRACK;
this only sharpens intensity-relevant moisture.

Efficiency: uses the NOMADS .idx byte offsets to HTTP range-fetch ONLY the RH600/RH700
records (~350 KB each) instead of the full ~hundreds-of-MB nest grib. ~21 taus x 2 x
350 KB ~= 15 MB per run.

Contract:
    apply_hafs_rh(env, storm_id, gfs_cycle_dtg, fhrs) -> int (number of taus overwritten)
    Never raises; on any failure it logs and leaves env untouched (FBY2 falls back to GFS).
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

import io
import re
import tempfile
from datetime import datetime, timedelta, timezone

import numpy as np

_HAFS_BASE = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/prod"
_ATCF_BASIN_TO_HAFS = {'WP': 'w', 'EP': 'e', 'CP': 'c', 'AL': 'l', 'IO': 'a', 'SH': 's'}
_RH_LEVELS = (600, 700)
_HTTP_TIMEOUT = 45
_MAX_LOOKBACK_CYCLES = 6      # HAFS lags; walk back to newest posted cycle carrying the storm


def _hafs_storm_id(storm_id):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None
    basin, num = m.group(1).upper(), m.group(2)
    return f"{num}{_ATCF_BASIN_TO_HAFS.get(basin, 'w')}"      # WP09 -> "09w"


def _floor6(dt):
    dt = dt.replace(minute=0, second=0, microsecond=0)
    return dt.replace(hour=(dt.hour // 6) * 6)


def _find_cycle(sess, hafs_id, prefer_dtg):
    """Newest hfsa cycle whose directory carries this storm, at or before prefer_dtg
    (the GFS cycle FBY2 is using). Returns (cyc_dt, dir_url) or (None, None)."""
    if prefer_dtg:
        try:
            start = _floor6(datetime.strptime(str(prefer_dtg), '%Y%m%d%H').replace(tzinfo=timezone.utc))
        except Exception:
            start = _floor6(datetime.now(timezone.utc) - timedelta(hours=3))
    else:
        start = _floor6(datetime.now(timezone.utc) - timedelta(hours=3))
    cyc = start
    for _ in range(_MAX_LOOKBACK_CYCLES):
        d = f"{_HAFS_BASE}/hfsa.{cyc:%Y%m%d}/{cyc:%H}"
        try:
            r = sess.get(d + "/", timeout=_HTTP_TIMEOUT)
            if r.status_code == 200 and hafs_id in r.text.lower():
                return cyc, d
        except Exception:
            pass
        cyc -= timedelta(hours=6)
    return None, None


def _nest_file(cyc, hafs_id, fhr):
    return f"{hafs_id}.{cyc:%Y%m%d%H}.hfsa.storm.atm.f{fhr:03d}.grb2"


def _idx_ranges(sess, grib_url, want_levels):
    """Parse the .idx and return {level_mb: (byte_start, byte_end_or_None)} for RH records."""
    try:
        r = sess.get(grib_url + ".idx", timeout=_HTTP_TIMEOUT)
        if r.status_code != 200:
            return {}
    except Exception:
        return {}
    lines = [ln.split(':') for ln in r.text.splitlines() if ln.strip()]
    starts = {}
    order = []
    for parts in lines:
        # fields: num:startbyte:date:var:level:fcst:...
        if len(parts) < 5:
            continue
        try:
            b = int(parts[1])
        except ValueError:
            continue
        order.append(b)
        if parts[3] == 'RH':
            m = re.match(r'(\d+)\s*mb', parts[4])
            if m and int(m.group(1)) in want_levels:
                starts[int(m.group(1))] = b
    order = sorted(order)
    ranges = {}
    for lev, b0 in starts.items():
        nxt = next((x for x in order if x > b0), None)
        ranges[lev] = (b0, (nxt - 1) if nxt else None)
    return ranges


def _fetch_grib_slice(sess, grib_url, b0, b1):
    hdr = {'Range': f"bytes={b0}-{b1 if b1 is not None else ''}"}
    r = sess.get(grib_url, headers=hdr, timeout=_HTTP_TIMEOUT)
    if r.status_code not in (200, 206) or len(r.content) < 200 or r.content[:4] != b'GRIB':
        return None
    return r.content


def _decode_rh(grib_bytes):
    """Decode a single-record RH grib slice -> (lat1d_asc, lon1d_asc, rh2d) or None."""
    import cfgrib  # noqa: F401
    import xarray as xr
    tf = tempfile.NamedTemporaryFile(suffix='.grb2', delete=False)
    try:
        tf.write(grib_bytes); tf.flush(); tf.close()
        ds = xr.open_dataset(tf.name, engine='cfgrib',
                             backend_kwargs={'indexpath': ''})
        var = ds['r'] if 'r' in ds else ds[list(ds.data_vars)[0]]
        lat = np.asarray(ds['latitude'].values, float)
        lon = np.asarray(ds['longitude'].values, float)
        rh = np.asarray(var.values, float)
        ds.close()
    except Exception:
        return None
    finally:
        import os
        try: os.unlink(tf.name)
        except Exception: pass
    # normalize to ascending lat, lon in the same convention as the GFS env (0..360)
    if lat.ndim == 1 and lon.ndim == 1:
        if lat[0] > lat[-1]:
            lat = lat[::-1]; rh = rh[::-1, :]
        lon = lon % 360.0
        order = np.argsort(lon)
        lon = lon[order]; rh = rh[:, order]
        return lat, lon, rh
    return None


def _regrid_to_env(lat_h, lon_h, rh_h, env_lat, env_lon):
    """Nearest/bilinear regrid HAFS (lat_h,lon_h,rh_h) onto the env grid. Returns a
    (ny,nx) array on env's grid, NaN where env cells fall outside the HAFS nest."""
    env_lat = np.asarray(env_lat, float); env_lon = np.asarray(env_lon, float) % 360.0
    # env cells outside the HAFS nest footprint -> NaN (keep GFS there)
    lo_min, lo_max = lon_h.min(), lon_h.max()
    la_min, la_max = lat_h.min(), lat_h.max()
    out = np.full((env_lat.size, env_lon.size), np.nan, float)
    # bilinear index into the HAFS grid
    for ii, la in enumerate(env_lat):
        if la < la_min or la > la_max:
            continue
        i = np.clip(np.searchsorted(lat_h, la) - 1, 0, lat_h.size - 2)
        fy = np.clip((la - lat_h[i]) / max(lat_h[i + 1] - lat_h[i], 1e-9), 0, 1)
        for jj, lo in enumerate(env_lon):
            if lo < lo_min or lo > lo_max:
                continue
            j = np.clip(np.searchsorted(lon_h, lo) - 1, 0, lon_h.size - 2)
            fx = np.clip((lo - lon_h[j]) / max(lon_h[j + 1] - lon_h[j], 1e-9), 0, 1)
            out[ii, jj] = (rh_h[i, j] * (1 - fy) * (1 - fx) + rh_h[i + 1, j] * fy * (1 - fx)
                           + rh_h[i, j + 1] * (1 - fy) * fx + rh_h[i + 1, j + 1] * fy * fx)
    return out


def apply_hafs_rh(env, storm_id, gfs_cycle_dtg, fhrs):
    """Overwrite env.rh600 / env.rh700 with HAFS-A storm-nest RH where available.
    Returns the number of forecast hours successfully overwritten (0 = untouched).
    NEVER raises."""
    try:
        import requests
        import cfgrib  # noqa: F401  (fail fast if grib decode unavailable)
    except Exception as e:
        print(f"[DEBUG] HAFS-moisture: deps missing ({e}); FBY2 keeps GFS RH.")
        return 0
    try:
        hafs_id = _hafs_storm_id(storm_id)
        if not hafs_id:
            print(f"[DEBUG] HAFS-moisture: unparseable storm_id {storm_id!r}; skipping.")
            return 0
        rh700_present = getattr(env, 'rh700', None) is not None
        sess = requests.Session()
        sess.headers.update({'User-Agent': 'FrostByte-FBYT-HAFSmoist/1.0'})

        cyc, dirurl = _find_cycle(sess, hafs_id, gfs_cycle_dtg)
        if not cyc:
            print("[DEBUG] HAFS-moisture: no recent hfsa cycle carrying the storm; "
                  "FBY2 keeps GFS RH.")
            return 0

        env_lat, env_lon = env.lat, env.lon
        n_done = 0
        for k, fhr in enumerate(int(f) for f in fhrs):
            if fhr > 126:                      # HAFS nest only runs to f126
                continue
            grib_url = f"{dirurl}/{_nest_file(cyc, hafs_id, fhr)}"
            ranges = _idx_ranges(sess, grib_url, set(_RH_LEVELS))
            if 600 not in ranges:
                continue
            fields = {}
            ok = True
            for lev in (_RH_LEVELS if rh700_present else (600,)):
                if lev not in ranges:
                    ok = (lev != 600)  # 600 required; 700 optional
                    continue
                sl = _fetch_grib_slice(sess, grib_url, *ranges[lev])
                if sl is None:
                    if lev == 600:
                        ok = False
                    continue
                dec = _decode_rh(sl)
                if dec is None:
                    if lev == 600:
                        ok = False
                    continue
                fields[lev] = dec
            if not ok or 600 not in fields:
                continue

            # regrid + overwrite this tau's slice, keeping GFS where HAFS is NaN
            la_h, lo_h, rh6 = fields[600]
            g6 = _regrid_to_env(la_h, lo_h, rh6, env_lat, env_lon)
            m6 = np.isfinite(g6)
            env.rh600[k][m6] = g6[m6]
            if rh700_present and 700 in fields:
                la7, lo7, rh7 = fields[700]
                g7 = _regrid_to_env(la7, lo7, rh7, env_lat, env_lon)
                m7 = np.isfinite(g7)
                env.rh700[k][m7] = g7[m7]
            n_done += 1

        if n_done:
            print(f"[DEBUG] HAFS-moisture: injected HAFS-A nest RH at {n_done} taus "
                  f"(cycle {cyc:%Y%m%d/%Hz}, storm {hafs_id}); FBY2 dry-air now HAFS-driven "
                  f"where the nest covers, GFS elsewhere.")
        else:
            print("[DEBUG] HAFS-moisture: no taus injected (nest slices unavailable); "
                  "FBY2 keeps GFS RH.")
        return n_done
    except Exception as e:
        print(f"[DEBUG] HAFS-moisture failed ({type(e).__name__}: {e}); FBY2 keeps GFS RH.")
        return 0
