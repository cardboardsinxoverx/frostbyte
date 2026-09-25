"""
fbyt_e.py -- ECMWF Open Data variant of the FBYT house aid  (tech 'FBYE', display 'FBYT-e')
============================================================================================
IDENTICAL model to fbyt.py -- the beta-advection track + LGEM-style intensity in
fbyt.run_model -- but the forecast ENVIRONMENT is sourced from ECMWF IFS 0.25 deg open data
(HRES / 'oper') instead of GFS/NOMADS. Only the loader differs; the Environment class, the
physics, and the ATCF emitter are imported wholesale from fbyt so FBYT and FBYT-e stay in
lockstep (fix the intensity once, both inherit it).

Contract mirrors fbyt.fetch_fbyt_atcf:  fetch_fbyt_e_atcf(storm_id, init) -> ATCF text or ''.

ECMWF open-data specifics (verified live 2026-07-13):
  * Fields FBYT needs are all present: u,v @ 850/700/500/300/250/200; r(RH) @ 600/700/500/300.
  * There is NO 'sst' param -> skin temperature 'skt' is the SST proxy over ocean (like GFS
    tsfc). Land from 'lsm'.
  * Only the 00/12z HRES ('oper') run reaches +120 h; 06/18z is 'scda', capped at +90 h --
    so FBYT-e always uses the newest posted 00/12z cycle.
  * open-data is GLOBAL (no server-side subsetting), so each field is cropped to a box around
    the storm before the Environment is built (global x levels x steps would be GB-scale).
  * Deps:  pip install ecmwf-opendata eccodes  (already required by ecmwf_od.py).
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
import contextlib
import tempfile
import time
import threading
from datetime import datetime, timedelta, timezone

import numpy as np

from fbyt import (Environment, run_model, to_atcf, STEER_LEVELS, FCST_HOURS, _fmt_lon,
                  mpi_coeffs_for_basin)

TECH_ID   = 'FBYE'
STEP_H    = 12                                   # ECMWF fc frame spacing we pull
UV_LEVELS = tuple(STEER_LEVELS)                  # wind levels the beta-advection steering uses
RH_LEVELS = (600, 700, 500, 300)                 # matches fbyt.from_gfs
HALF_DEG  = 27.5                                 # box half-width, same as fbyt.from_gfs
# open-data mirrors, tried in order for EACH request. The AWS/Google buckets are NOT behind
# the portal's 500-simultaneous-connection throttle and (benchmarked 2026-07-23) transfer the
# same bytes at least as fast -- Google actually beat the portal (~4.8s vs ~7.2s/frame) -- so
# we hit the buckets FIRST and keep the ECMWF portal only as a last-resort fallback. This
# makes a portal throttle a non-event we skip rather than a 429 we have to ride out.
SOURCES   = ('google', 'aws', 'ecmwf')
_PER_DL_TIMEOUT_S = 45.0                          # hard wall-clock cap on one retrieve (outer guard)
_READ_TIMEOUT_S   = 20.0                          # socket read timeout -> a stalled transfer raises
_MAX_TRIES        = 2                              # 429/5xx: one retry then give up (client default 500)
_RETRY_AFTER_S    = 3                              # ...with a 3 s pause (client default 120 s)
LOOKBACK_CYCLES = 3                              # walk back this many 00/12z cycles


@contextlib.contextmanager
def _ecmwf_failfast(read_timeout=_READ_TIMEOUT_S, max_tries=_MAX_TRIES, retry_after=_RETRY_AFTER_S):
    """Force the ecmwf-opendata client to FAIL FAST for the duration of the block.

    Out of the box the client retries a 429/5xx up to 500 times, sleeping 120 s between
    attempts (the 'Recovering from HTTP error [429] ... Retrying in 120 seconds' spam in
    the logs). A single throttle event therefore parks the transfer for minutes -- and
    because our retrieves run in a daemon thread that a join()-timeout can't kill, that
    parked download keeps running in the background, re-competing for the same throttled
    portal (you can see an abandoned cycle still downloading concurrently with its
    successor). We patch the two multiurl entry points the client imported -- ``download``
    (the data transfer) and ``robust`` (the index HEAD/GET) -- to retry once after a few
    seconds then raise, and we inject a socket read timeout so a stall can't hang forever.
    Process-global, but scoped to the ``with`` and restored in ``finally``."""
    try:
        from ecmwf.opendata import client as _cm
    except Exception:                             # noqa: BLE001
        yield
        return
    orig_dl, orig_robust = _cm.download, _cm.robust

    def _dl(urls, target=None, **kw):
        kw.setdefault('maximum_retries', max_tries)
        kw.setdefault('retry_after', retry_after)
        kw.setdefault('timeout', read_timeout)
        return orig_dl(urls, target=target, **kw)

    def _robust(call):
        wrapped = orig_robust(call, maximum_tries=max_tries, retry_after=retry_after)

        def _timed(url, *a, **k):
            k.setdefault('timeout', read_timeout)
            return wrapped(url, *a, **k)
        return _timed

    _cm.download, _cm.robust = _dl, _robust
    try:
        yield
    finally:
        _cm.download, _cm.robust = orig_dl, orig_robust


def _safe_unlink(path):
    try:
        if path:
            os.unlink(path)
    except Exception:                             # noqa: BLE001
        pass


def _newest_00_12z(now):
    """Most recent 00 or 12z cycle old enough to be posted on open-data (~7-9 h lag)."""
    c = (now - timedelta(hours=9)).replace(minute=0, second=0, microsecond=0)
    return c.replace(hour=(0 if c.hour < 12 else 12))


def _retrieve(client, cyc, params, step, levelist=None, timeout=_PER_DL_TIMEOUT_S):
    """One open-data retrieve into a temp GRIB, bounded by a hard wall-clock timeout (the
    client will otherwise retry a 429 for hours). Returns the temp path, or None."""
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.close()
    kw = dict(date=f"{cyc:%Y%m%d}", time=cyc.hour, stream='oper', type='fc',
              step=int(step), param=list(params), target=tf.name)
    if levelist is not None:
        kw['levelist'] = list(levelist)
    res = {}

    def _run():
        try:
            client.retrieve(**kw)
            res['ok'] = True
        except Exception as e:                    # noqa: BLE001
            res['err'] = e

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive() or 'err' in res or not os.path.getsize(tf.name):
        try:
            os.unlink(tf.name)
        except Exception:
            pass
        return None
    return tf.name


def _retrieve_any(clients, cyc, params, step, levelist=None):
    """Try each (source_name, client) in turn; return (path, source_name) or (None, None).

    A frame that simply isn't posted yet 404s on EVERY mirror -> (None, None) -> the caller
    steps back to an older cycle. A frame that is throttled on the portal (429) fails fast
    there and the next mirror serves it -- so a busy portal no longer nukes the whole run."""
    for name, client in clients:
        path = _retrieve(client, cyc, params, step, levelist=levelist)
        if path is not None:
            return path, name
    return None, None


def _box(lat, lon, clat, clon):
    """Index arrays for a HALF_DEG box; returns (lat_idx, lon_idx, lat_asc_order)."""
    la_m = np.where((lat >= clat - HALF_DEG) & (lat <= clat + HALF_DEG))[0]
    # Circular lon distance so the crop works whatever frame the ECMWF axis uses
    # (0-360 vs -180..180): a 238.4E storm center must still find its box on a
    # -121.6-style axis. (A box the selection would split across the axis seam
    # can't happen for a contiguous 55-deg window away from the seam ends.)
    dlo = np.abs(((np.asarray(lon, float) - clon) + 180.0) % 360.0 - 180.0)
    lo_m = np.where(dlo <= HALF_DEG)[0]
    if la_m.size < 3 or lo_m.size < 3:
        return None
    # fbyt.Environment._sp uses searchsorted -> lat & lon MUST be ascending.
    asc = lat[la_m][0] < lat[la_m][-1]
    return la_m, lo_m, asc


def _crop(fld2d, la_m, lo_m, asc):
    out = fld2d[np.ix_(la_m, lo_m)]
    return out if asc else out[::-1, :]


def _load_env(clat, clon, t0, budget_s):
    """Build a fbyt.Environment from the newest posted 00/12z ECMWF HRES cycle.

    Downloads only the GRIB messages the model actually consumes -- winds at UV_LEVELS and
    RH at RH_LEVELS, split into two range requests so we don't pull the ~5 unused messages
    the old single u,v,r x (STEER|RH) request dragged along (21 -> 16 fields/frame). ECMWF
    open-data has no server-side area subsetting, so each field is still global and cropped
    to the storm box locally -- that spatial overhead is unavoidable on the open portal."""
    try:
        from ecmwf.opendata import Client
        import xarray as xr
    except Exception as e:                        # noqa: BLE001
        print(f"[DEBUG] FBYT-e: deps missing ({e}); skipping.")
        return None

    # One client per mirror, built once and reused for every frame.
    clients = []
    for source in SOURCES:
        try:
            clients.append((source, Client(source=source, model='ifs', resol='0p25',
                                           infer_stream_keyword=True)))
        except Exception as e:                    # noqa: BLE001
            print(f"[DEBUG] FBYT-e: client({source}) unavailable ({e}); skipping mirror.")
    if not clients:
        print("[DEBUG] FBYT-e: no open-data mirror could be constructed.")
        return None
    src_names = '+'.join(n for n, _ in clients)

    fhrs = list(range(0, FCST_HOURS + 1, STEP_H))
    # Fetch the LAST frame first: if +120 h isn't posted on ANY mirror the cycle is
    # incomplete, and we step back cheaply instead of pulling the earlier frames for nothing.
    order = [FCST_HOURS] + [h for h in fhrs if h != FCST_HOURS]

    _kw = dict(engine='cfgrib', backend_kwargs=dict(
        indexpath='', filter_by_keys={'typeOfLevel': 'isobaricInhPa'}))

    with _ecmwf_failfast():
        cyc = _newest_00_12z(datetime.now(timezone.utc))
        for _ in range(LOOKBACK_CYCLES):
            if time.monotonic() - t0 > budget_s:
                print("[DEBUG] FBYT-e: budget exhausted before a full cycle loaded.")
                return None
            print(f"[DEBUG] FBYT-e: probing ECMWF HRES {cyc:%Y%m%d/%Hz} ({src_names}); "
                  f"pulling {len(fhrs)} frames (uv@{len(UV_LEVELS)}L + rh@{len(RH_LEVELS)}L)...")

            box = None
            la_m = lo_m = lat_asc = lat_axis = lon_asc = None
            frames = {}                            # fh -> {'u': {lvl: 2d}, 'v': {...}, 'r': {...}}
            sst = land = None
            ok = True
            for fh in order:
                if time.monotonic() - t0 > budget_s:
                    print("[DEBUG] FBYT-e: budget hit mid-fetch; abandoning cycle.")
                    ok = False
                    break
                uv, _s = _retrieve_any(clients, cyc, ['u', 'v'], fh, levelist=UV_LEVELS)
                if uv is None:
                    # unposted on every mirror (older cycle) OR throttled out of the budget
                    print(f"[DEBUG] FBYT-e: f{fh:03d} winds unavailable on any mirror; older cycle.")
                    ok = False
                    break
                rr, _s = _retrieve_any(clients, cyc, ['r'], fh, levelist=RH_LEVELS)
                if rr is None:
                    print(f"[DEBUG] FBYT-e: f{fh:03d} rh unavailable; abandoning cycle.")
                    _safe_unlink(uv)
                    ok = False
                    break
                try:
                    du = xr.open_dataset(uv, **_kw)
                    dr = xr.open_dataset(rr, **_kw)
                    if box is None:
                        latv, lonv = du['latitude'].values, du['longitude'].values
                        b = _box(latv, lonv, clat, clon)
                        if b is None:
                            print("[DEBUG] FBYT-e: storm box empty on ECMWF grid.")
                            ok = False
                            du.close(); dr.close()
                            break
                        la_m, lo_m, lat_asc = b
                        lon_asc = lonv[lo_m]
                        lat_axis = latv[la_m]
                        lat_axis = lat_axis if lat_asc else lat_axis[::-1]
                        box = True
                    frames[fh] = {
                        'u': {int(l): _crop(du['u'].sel(isobaricInhPa=l).values, la_m, lo_m, lat_asc) for l in STEER_LEVELS},
                        'v': {int(l): _crop(du['v'].sel(isobaricInhPa=l).values, la_m, lo_m, lat_asc) for l in STEER_LEVELS},
                        'r': {int(l): _crop(dr['r'].sel(isobaricInhPa=l).values, la_m, lo_m, lat_asc) for l in RH_LEVELS},
                    }
                    du.close(); dr.close()
                finally:
                    _safe_unlink(uv); _safe_unlink(rr)
                # surface (skt SST proxy + land) once, from the analysis frame
                if fh == 0:
                    sf, _s = _retrieve_any(clients, cyc, ['skt', 'lsm'], 0)
                    if sf is not None:
                        try:
                            dss = xr.open_dataset(sf, engine='cfgrib', backend_kwargs=dict(
                                indexpath='', filter_by_keys={'typeOfLevel': 'surface'}))
                            _lm = _crop(dss['lsm'].values, la_m, lo_m, lat_asc)
                            _skt = _crop(dss['skt'].values, la_m, lo_m, lat_asc)
                            land = _lm >= 0.5
                            sst = np.where(land, np.nan, _skt - 273.15)
                            dss.close()
                        except Exception:
                            pass
                        finally:
                            _safe_unlink(sf)
                time.sleep(0.3)
            if not ok:
                cyc -= timedelta(hours=12)
                continue
            if sst is None or land is None:
                print("[DEBUG] FBYT-e: surface (skt/lsm) missing; skipping cycle.")
                cyc -= timedelta(hours=12)
                continue

            fhs = sorted(frames)
            U = {l: np.stack([frames[fh]['u'][int(l)] for fh in fhs]) for l in STEER_LEVELS}
            V = {l: np.stack([frames[fh]['v'][int(l)] for fh in fhs]) for l in STEER_LEVELS}
            RH = {l: np.stack([frames[fh]['r'][int(l)] for fh in fhs]) for l in RH_LEVELS}
            env = Environment(np.asarray(fhs, float), lat_axis, lon_asc,
                              U, V, RH[600], sst, land)
            env.rh700, env.rh500, env.rh300 = RH[700], RH[500], RH[300]
            env.cycle = cyc   # enables opt-in env-lag alignment (run_model env_lag_h='auto')
            print(f"[DEBUG] FBYT-e: ECMWF {cyc:%Y%m%d/%Hz} loaded -- {len(fhs)} frames, "
                  f"{lat_axis.size}x{lon_asc.size} box ({src_names}).")
            return env
    return None


def fetch_fbyt_e_atcf(storm_id, init, budget_s=240.0):
    """Splice-ready entry point. init={'dtg','lat','lon','vmax',['mslp']}. '' on ANY failure."""
    t0 = time.monotonic()
    if not init or not np.isfinite(init.get('lat', np.nan)) or not np.isfinite(init.get('lon', np.nan)):
        print("[DEBUG] FBYT-e: no usable initial fix; skipping.")
        return ''
    try:
        env = _load_env(float(init['lat']), float(init['lon']), t0, budget_s)
        if env is None:
            return ''
        dtg = str(init.get('dtg') or f"{datetime.now(timezone.utc):%Y%m%d%H}")
        # follow=False: fbyt.VORTEX_FOLLOW was validated on GFS fields only. FBYT-e stays a
        # pure steering aid until the follower has been scored on ECMWF environments.
        rec = run_model(env, init, verbose=False, mpi_coeffs=mpi_coeffs_for_basin(storm_id),
                        follow=False, basin=(storm_id or '')[:2])
        _elat, _elon = rec['lat'][-1], rec['lon'][-1]
        print(f"[DEBUG] FBYT-e: integrated to {rec['fhr'][-1]}h; "
              f"end {abs(_elat):.1f}{'N' if _elat >= 0 else 'S'} "
              f"{abs(_elon):.1f}{'E' if _elon >= 0 else 'W'} {rec['vmax'][-1]}kt.")
        return to_atcf(storm_id, dtg, rec, tech=TECH_ID)
    except Exception as e:                        # noqa: BLE001
        print(f"[DEBUG] FBYT-e failed ({type(e).__name__}: {e}); continuing without it.")
        return ''


if __name__ == '__main__':
    import sys
    sid = sys.argv[1] if len(sys.argv) > 1 else 'WP972026'
    demo = {'dtg': datetime.now(timezone.utc).strftime('%Y%m%d%H'),
            'lat': float(sys.argv[2]) if len(sys.argv) > 2 else 10.8,
            'lon': float(sys.argv[3]) if len(sys.argv) > 3 else 136.8,
            'vmax': float(sys.argv[4]) if len(sys.argv) > 4 else 25.0}
    print(fetch_fbyt_e_atcf(sid, demo) or '(no output)')
