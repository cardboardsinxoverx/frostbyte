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
import os
import tempfile
import time
import threading
from datetime import datetime, timedelta, timezone

import numpy as np

from fbyt import (Environment, run_model, to_atcf, STEER_LEVELS, FCST_HOURS, _fmt_lon,
                  mpi_coeffs_for_basin)

TECH_ID   = 'FBYE'
STEP_H    = 12                                   # ECMWF fc frame spacing we pull
RH_LEVELS = (600, 700, 500, 300)                 # matches fbyt.from_gfs
PL_LEVELS = sorted(set(STEER_LEVELS) | set(RH_LEVELS), reverse=True)   # one pl request
HALF_DEG  = 27.5                                 # box half-width, same as fbyt.from_gfs
SOURCES   = ('ecmwf', 'aws')                     # portal first, AWS mirror fallback
_PER_DL_TIMEOUT_S = 50.0
LOOKBACK_CYCLES = 3                              # walk back this many 00/12z cycles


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
    """Build a fbyt.Environment from the newest posted 00/12z ECMWF HRES cycle."""
    try:
        from ecmwf.opendata import Client
        import xarray as xr
    except Exception as e:                        # noqa: BLE001
        print(f"[DEBUG] FBYT-e: deps missing ({e}); skipping.")
        return None

    fhrs = list(range(0, FCST_HOURS + 1, STEP_H))
    for source in SOURCES:
        try:
            client = Client(source=source, model='ifs', resol='0p25',
                            infer_stream_keyword=True)
        except Exception as e:                    # noqa: BLE001
            print(f"[DEBUG] FBYT-e: client({source}) failed ({e}).")
            continue
        cyc = _newest_00_12z(datetime.now(timezone.utc))
        for _ in range(LOOKBACK_CYCLES):
            if time.monotonic() - t0 > budget_s:
                print("[DEBUG] FBYT-e: budget exhausted before a full cycle loaded.")
                return None
            print(f"[DEBUG] FBYT-e: probing ECMWF HRES {cyc:%Y%m%d/%Hz} "
                  f"({source}); pulling {len(fhrs)} frames...")
            # completeness probe: the +120 h wind file must exist for this cycle
            probe = _retrieve(client, cyc, ['u', 'v'], FCST_HOURS, levelist=[500])
            if probe is None:
                print(f"[DEBUG] FBYT-e: {cyc:%Y%m%d/%Hz} f{FCST_HOURS} not posted; older.")
                cyc -= timedelta(hours=12)
                continue
            try:
                os.unlink(probe)
            except Exception:
                pass

            box = None
            u = {int(l): [] for l in STEER_LEVELS}
            v = {int(l): [] for l in STEER_LEVELS}
            rh = {int(l): [] for l in RH_LEVELS}
            sst = land = lat_asc = lon_asc = None
            ok = True
            for fh in fhrs:
                if time.monotonic() - t0 > budget_s:
                    print("[DEBUG] FBYT-e: budget hit mid-fetch; abandoning cycle.")
                    ok = False
                    break
                pl = _retrieve(client, cyc, ['u', 'v', 'r'], fh, levelist=PL_LEVELS)
                if pl is None:
                    print(f"[DEBUG] FBYT-e: f{fh:03d} pl unavailable; abandoning cycle.")
                    ok = False
                    break
                try:
                    dp = xr.open_dataset(pl, engine='cfgrib', backend_kwargs=dict(
                        indexpath='', filter_by_keys={'typeOfLevel': 'isobaricInhPa'}))
                    if box is None:
                        latv, lonv = dp['latitude'].values, dp['longitude'].values
                        b = _box(latv, lonv, clat, clon)
                        if b is None:
                            print("[DEBUG] FBYT-e: storm box empty on ECMWF grid.")
                            ok = False
                            dp.close()
                            break
                        la_m, lo_m, lat_asc = b
                        lon_asc = lonv[lo_m]
                        lat_axis = latv[la_m]
                        lat_axis = lat_axis if lat_asc else lat_axis[::-1]
                        box = (la_m, lo_m, lat_asc)
                    for l in STEER_LEVELS:
                        u[int(l)].append(_crop(dp['u'].sel(isobaricInhPa=l).values, la_m, lo_m, lat_asc))
                        v[int(l)].append(_crop(dp['v'].sel(isobaricInhPa=l).values, la_m, lo_m, lat_asc))
                    for l in RH_LEVELS:
                        rh[int(l)].append(_crop(dp['r'].sel(isobaricInhPa=l).values, la_m, lo_m, lat_asc))
                    dp.close()
                finally:
                    try:
                        os.unlink(pl)
                    except Exception:
                        pass
                # surface (skt SST proxy + land) once, from the analysis frame
                if fh == 0:
                    sf = _retrieve(client, cyc, ['skt', 'lsm'], 0)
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
                            try:
                                os.unlink(sf)
                            except Exception:
                                pass
                time.sleep(0.3)
            if not ok:
                cyc -= timedelta(hours=12)
                continue
            if sst is None or land is None:
                print("[DEBUG] FBYT-e: surface (skt/lsm) missing; skipping cycle.")
                cyc -= timedelta(hours=12)
                continue

            U = {l: np.stack(u[l]) for l in u}
            V = {l: np.stack(v[l]) for l in v}
            RH = {l: np.stack(rh[l]) for l in rh}
            env = Environment(np.asarray(fhrs, float), lat_axis, lon_asc,
                              U, V, RH[600], sst, land)
            env.rh700, env.rh500, env.rh300 = RH[700], RH[500], RH[300]
            print(f"[DEBUG] FBYT-e: ECMWF {cyc:%Y%m%d/%Hz} loaded -- {len(fhrs)} frames, "
                  f"{lat_axis.size}x{lon_asc.size} box ({source}).")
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
        rec = run_model(env, init, verbose=False, mpi_coeffs=mpi_coeffs_for_basin(storm_id))
        print(f"[DEBUG] FBYT-e: integrated to {rec['fhr'][-1]}h; "
              f"end {rec['lat'][-1]:.1f}N {rec['lon'][-1]:.1f}E {rec['vmax'][-1]}kt.")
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
