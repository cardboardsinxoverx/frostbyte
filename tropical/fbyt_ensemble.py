"""
fbyt_ensemble.py -- FBYT-ens: the FrostByte house aid driven by the GEFS ensemble
==================================================================================

The deterministic FBYT answers "where does this storm go in THE GFS's atmosphere?"
This module answers the better question: "where does it go in each of the GEFS's 31
atmospheres?" -- the control (gec00) plus 30 perturbed members (gep01..gep30), each a
full, self-consistent alternate analysis with its own ridge position, shear, and
steering. FBYT's physics (fbyt.run_model: beta-advection track + LGEM-style intensity)
runs UNCHANGED once per member; the spread of the resulting 31 tracks is genuine
atmospheric uncertainty, not synthetic noise. Emitted as ATCF: members FE00 (control)
and FE01..FE30, plus the ensemble mean FEMN -- so the existing deck machinery gives an
FBYT ensemble chart, a mean line, and archives, for free.

Engineering choices (each with a reason):
- Fields per member: winds + RH ONLY. SST and the land mask are effectively identical
  across GEFS members at these leads, so they're fetched ONCE (one tiny GFS-0.25 f000
  static file) and shared -- roughly halving the download.
- GEFS pgrb2a carries UGRD/VGRD at 850/700/500/250/200 but NOT 300 mb; the 300-mb level
  fbyt.STEER_LEVELS expects is synthesized by pressure-linear interpolation
  (u300 = 0.8*u250 + 0.2*u500), and RH600 is aliased from the pgrb2a 700-mb RH. Both
  are documented approximations that let fbyt.run_model run verbatim.
- Concurrency: member frames are fetched with a small thread pool (default 6 workers,
  NOMADS-polite) under a wall-clock budget; a slow night degrades to FEWER MEMBERS,
  never a hang. A product is emitted only if >= MIN_MEMBERS members completed.
- 12-hourly frames to 120 h (the deterministic FBYT cadence) at GEFS's native 0.5 deg.
- Frames are CACHED on disk per GEFS cycle (cache/fbyt_ens/<cycle>/<box>/). GEFS changes
  every 6 h but the tropical build reruns far more often, and two storms in one basin
  ran two full ensembles side by side -- ~680 NOMADS hits splitting one 2/s budget for
  data they mostly shared. The box is snapped to a 10-degree grid (and widened so the
  storm is still >= HALF_DEG from every edge), and a run reuses any cached box of its
  cycle that covers it: a rebuild, or a neighbor storm, costs no NOMADS hits at all.

Contract mirrors the other fetchers: fetch_fbyt_ens_atcf(storm_id, init) -> ATCF text
or '' and NEVER raises.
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
import math
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import numpy as np

import fb_nomads
from fbyt import Environment, run_model, FCST_HOURS, STEER_LEVELS, _fmt_lon, mpi_coeffs_for_basin

# ------------------------------- knobs -------------------------------------------------
MEMBERS = ['c00'] + [f'p{i:02d}' for i in range(1, 31)]   # gec00 + gep01..gep30
TECH_MEAN = 'FEMN'
GRIB_STEP_H = 12
HALF_DEG = 27.5
SNAP_DEG = 10.0                      # box centers snap to this grid so reruns share a key
KEEP_CYCLES = 2                      # cached GEFS cycles kept (older ones pruned per run)

def _env_num(name, default, cast=float):
    try:
        return cast(os.environ.get(name, '') or default)
    except Exception:
        return cast(default)


# Concurrency: 31 members x 11 frames = ~340 small NOMADS filter requests. The pool
# width and the request RATE are separate knobs on purpose -- workers alone do nothing
# if every thread is queued behind the same pacing. _RateGate holds the aggregate rate
# at REQ_PER_SEC no matter how wide the pool is, and halves it on the first 403/429/5xx,
# so a wide pool degrades into a polite one instead of earning an IP block.
# NOMADS throttles at ~120 hits/min per IP (2 req/s). The old 6 req/s default tripped
# it within seconds EVERY run: a 302 to the holding page on nearly every frame, and
# the block outlasts a 1 req/s retry, so members were lost wholesale. Pacing only this
# run wasn't enough either -- a storm fan lane shares the IP -- so every hit also books
# a slot from fb_nomads, the machine-wide budget. Alone, 340 requests take ~190 s.
MAX_WORKERS = int(_env_num('FB_FBYT_ENS_WORKERS', 10, int))
REQ_PER_SEC = _env_num('FB_FBYT_ENS_RPS', 1.8)   # aggregate ceiling across all workers
MIN_RPS = 1.0              # adaptive backoff floor
COOLDOWN_S = _env_num('FB_FBYT_ENS_COOLDOWN', 30.0)   # whole-pool hold after a throttle
MIN_MEMBERS = 8            # emit nothing below this -- a 3-member "ensemble" misleads
# ~340 hits at 1.8 req/s is ~190 s alone, but the rate is shared machine-wide: with a
# chart lane on NOMADS too the ensemble gets about half, ~380 s. 300 s cut that off at
# 26 members; 600 lets all 31 finish and still bounds a night NOMADS won't answer.
BUDGET_S = _env_num('FB_FBYT_ENS_BUDGET', 600.0)
_GEFS_FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gefs_atmos_0p50a.pl"
_GFS_FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
_GEFS_LEVELS = (850, 700, 500, 250, 200)                  # pgrb2a wind levels we request


def _tech_for(mem):
    return 'FE00' if mem == 'c00' else f"FE{int(mem[1:]):02d}"


# ------------------------------ fetch helpers ------------------------------------------
class _RateGate:
    """Token bucket shared by every worker thread. Workers block HERE rather than the
    submit loop sleeping between submissions -- that old pacing capped throughput at the
    sleep interval and left the pool starved, so widening it changed nothing. With the
    gate, N threads stay saturated up to a fixed aggregate requests/sec. `penalize()`
    halves the rate on a throttle response (floor MIN_RPS): the run backs itself down
    instead of hammering NOMADS into blocking us. Each token then waits its turn in
    fb_nomads' machine-wide budget, and a throttle HOLDS every NOMADS client for
    COOLDOWN_S: a block is a window on the IP, not a per-request verdict, so a retry
    sent a second later just lands in the same block and costs the member."""

    def __init__(self, rps, burst=None):
        self._rps = max(MIN_RPS, float(rps))
        self._burst = float(burst if burst is not None else max(1.0, self._rps))
        self._tokens = self._burst
        self._t = time.monotonic()
        self._lock = threading.Lock()

    @property
    def rps(self):
        with self._lock:
            return self._rps

    def wait(self):
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self._burst, self._tokens + (now - self._t) * self._rps)
                self._t = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    break
                nap = (1.0 - self._tokens) / self._rps
            time.sleep(min(nap, 1.0))
        fb_nomads.acquire()

    def penalize(self):
        """-> (new rps, True if this call started a fresh hold). Throttle answers
        arrive in clusters from the in-flight requests; only the first starts a hold,
        so the rate halves once per block, not once per straggler."""
        fresh = fb_nomads.hold(COOLDOWN_S)
        with self._lock:
            if fresh:
                self._rps = max(MIN_RPS, self._rps * 0.5)
                self._burst = max(1.0, self._rps)
            return self._rps, fresh


def _bounds(center_lat, center_lon, half=HALF_DEG):
    """(lo0, lo1, la0, la1): lon in 0..360 (clamped, no wrap), lat clamped to +-85."""
    lo = center_lon % 360.0
    return (max(0.0, lo - half), min(359.5, lo + half),
            max(-85.0, center_lat - half), min(85.0, center_lat + half))


def _snapped(center_lat, center_lon):
    """The cacheable box: center on the SNAP_DEG grid, half-width grown by half a snap
    so the storm's own HALF_DEG box always fits inside."""
    c_la = round(center_lat / SNAP_DEG) * SNAP_DEG
    c_lo = round((center_lon % 360.0) / SNAP_DEG) * SNAP_DEG
    return _bounds(c_la, c_lo, HALF_DEG + SNAP_DEG / 2.0)


def _contains(outer, inner):
    return (outer[0] <= inner[0] and outer[1] >= inner[1]
            and outer[2] <= inner[2] and outer[3] >= inner[3])


def _box(bounds):
    lo0, lo1, la0, la1 = bounds
    return (f"&subregion=&leftlon={lo0:.2f}&rightlon={lo1:.2f}"
            f"&toplat={la1:.2f}&bottomlat={la0:.2f}")


# ------------------------------- frame cache --------------------------------------------
def _cache_root():
    try:
        import fb_paths
        base = fb_paths.CACHE_DIR
    except Exception:
        base = os.path.join(os.path.expanduser('~'), '.cache', 'frostbyte')
    return os.environ.get('FB_FBYT_ENS_CACHE') or os.path.join(base, 'fbyt_ens')


def _box_key(b):
    return "lo{:.1f}-{:.1f}_la{:.1f}-{:.1f}".format(*b)


def _parse_key(key):
    m = re.fullmatch(r'lo([\d.]+)-([\d.]+)_la(-?[\d.]+)-(-?[\d.]+)', key)
    return tuple(float(g) for g in m.groups()) if m else None


def _pick_box(cyc, need, want):
    """A cached box of this cycle that covers `need` (the fullest one), else `want`."""
    best, best_n = None, 0
    root = os.path.join(_cache_root(), f"{cyc:%Y%m%d%H}")
    try:
        for key in os.listdir(root):
            b = _parse_key(key)
            if b is None or not _contains(b, need):
                continue
            n = sum(1 for f in os.listdir(os.path.join(root, key)) if f.endswith('.grib2'))
            if n > best_n:
                best, best_n = b, n
    except OSError:
        pass
    return best or want


def _frame_path(cyc, box, name):
    return os.path.join(_cache_root(), f"{cyc:%Y%m%d%H}", _box_key(box), name)


def _read_cached(path):
    try:
        with open(path, 'rb') as f:
            data = f.read()
        return data if len(data) >= 3000 and data[:4] == b'GRIB' else None
    except OSError:
        return None


def _write_cached(path, content):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, 'wb') as f:
            f.write(content)
        os.replace(tmp, path)            # readers never see half a file
    except OSError:
        pass


class _FrameLock:
    """Cross-process lock per cached frame: when two storms want the same frame at
    once, the second waits for the first's download and reads it from disk."""

    def __init__(self, path):
        self._path, self._fd = path + '.lock', None

    def __enter__(self):
        try:
            import fcntl
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            self._fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(self._fd, fcntl.LOCK_EX)
        except Exception:                # Windows / odd filesystem: no dedupe, still works
            if self._fd is not None:
                os.close(self._fd)
            self._fd = None
        return self

    def __exit__(self, *exc):
        if self._fd is not None:
            try:
                os.close(self._fd)       # closing releases the flock
            except OSError:
                pass


def _prune_cache(keep=KEEP_CYCLES):
    import shutil
    root = _cache_root()
    try:
        cycles = sorted(d for d in os.listdir(root) if re.fullmatch(r'\d{10}', d))
    except OSError:
        return
    for d in cycles[:-keep] if keep > 0 else cycles:
        shutil.rmtree(os.path.join(root, d), ignore_errors=True)


def _decode_grib(content, want_surface=False):
    """content -> dict of fields via cfgrib (temp file). Raises on failure."""
    import xarray as xr
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.write(content); tf.close()
    try:
        out = {}
        if want_surface:
            dss = xr.open_dataset(tf.name, engine='cfgrib', backend_kwargs=dict(
                indexpath='', filter_by_keys={'typeOfLevel': 'surface'}))
            out['lat'] = dss['latitude'].values
            out['lon'] = dss['longitude'].values
            out['tsfc'] = dss['t'].values
            out['lsm'] = dss['lsm'].values
            dss.close()
            return out
        dsp = xr.open_dataset(tf.name, engine='cfgrib', backend_kwargs=dict(
            indexpath='', filter_by_keys={'typeOfLevel': 'isobaricInhPa'}))
        out['lat'] = dsp['latitude'].values
        out['lon'] = dsp['longitude'].values
        out['u'] = {int(l): dsp['u'].sel(isobaricInhPa=l).values for l in _GEFS_LEVELS}
        out['v'] = {int(l): dsp['v'].sel(isobaricInhPa=l).values for l in _GEFS_LEVELS}
        try:
            out['rh700'] = dsp['r'].sel(isobaricInhPa=700).values
        except Exception:
            out['rh700'] = None
        dsp.close()
        return out
    finally:
        try:
            os.unlink(tf.name)
        except Exception:
            pass


def _fetch_member_frame(cyc, mem, fhr, box, hdrs, gate=None, retries=2, failed=None):
    """One member frame: from the cycle's cache if any run already fetched it, else
    NOMADS (then cached). `box` is a _bounds tuple."""
    path = _frame_path(cyc, box, f"{mem}_f{fhr:03d}.grib2")
    got = _from_cache(path)
    if got is not None:
        return got
    with _FrameLock(path):
        got = _from_cache(path)          # fetched by another run while we waited
        if got is not None:
            return got
        content = _download_member_frame(cyc, mem, fhr, box, hdrs, gate, retries, failed)
        out = _decode_grib(content)
        _write_cached(path, content)
        return out


def _from_cache(path):
    data = _read_cached(path)
    if data is None:
        return None
    try:
        return _decode_grib(data)
    except Exception:
        try:
            os.unlink(path)              # unreadable: fetch it again
        except OSError:
            pass
        return None


def _download_member_frame(cyc, mem, fhr, box, hdrs, gate, retries, failed):
    import requests
    lev_q = "".join(f"&lev_{l}_mb=on" for l in sorted(set(_GEFS_LEVELS) | {700}))
    q = (f"?dir=%2Fgefs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos%2Fpgrb2ap5"
         f"&file=ge{mem}.t{cyc:%H}z.pgrb2a.0p50.f{fhr:03d}"
         f"&var_UGRD=on&var_VGRD=on&var_RH=on{lev_q}{_box(box)}")
    for attempt in range(retries + 1):
        if gate is not None:
            gate.wait()
        else:
            fb_nomads.acquire()
        if failed is not None and mem in failed:
            # One lost frame already dropped this member -- don't spend a NOMADS hit
            # on the rest of it.
            raise RuntimeError("member already dropped")
        # allow_redirects=False: when NOMADS rate-limits, it answers 302 -> an HTML
        # holding page. Followed silently, that reads as a short/HTML body below and the
        # frame gets mislabeled 'not posted' -- and cycles get walked back for nothing.
        r = requests.get(_GEFS_FILTER + q, headers=hdrs, timeout=45,
                         allow_redirects=False)
        if (300 <= r.status_code < 400 or r.status_code in (403, 429)
                or r.status_code >= 500):
            # Throttle/server-side (3xx = the rate-limit holding page), NOT missing.
            # Back the whole pool off, then give this frame one more go through the
            # (now slower) gate -- a wider pool trades a few more transient 5xx for
            # speed, and one member frame lost drops a whole member.
            if gate is not None:
                new_rps, fresh = gate.penalize()
                if attempt < retries:
                    if fresh:
                        print(f"[DEBUG] FBYT-ens: HTTP {r.status_code} on {mem} f{fhr:03d}; "
                              f"holding the pool {COOLDOWN_S:.0f}s, then {new_rps:.1f} req/s.")
                    continue
            else:
                fb_nomads.hold(COOLDOWN_S)
            raise ConnectionError(f"HTTP {r.status_code}")
        if r.status_code != 200 or len(r.content) < 3000 or r.content[:1] == b'<':
            raise RuntimeError(f"{r.status_code}")           # genuinely not posted / malformed
        return r.content


def _fetch_static(gefs_cyc, box, hdrs):
    """One small GFS-0.25 f000 file: surface TMP (SST proxy) + LAND mask, shared by
    every member (GEFS members share the ocean/land boundary at these leads). On the
    run's own box, so it covers every member grid cell; cached beside the frames."""
    import requests
    now = datetime.now(timezone.utc)
    cyc = (now - timedelta(hours=4)).replace(minute=0, second=0, microsecond=0)
    cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
    boxq = _box(box)
    for _ in range(4):
        path = _frame_path(gefs_cyc, box, f"static_gfs{cyc:%Y%m%d%H}.grib2")
        data = _read_cached(path)
        if data is not None:
            try:
                return _decode_grib(data, want_surface=True)
            except Exception:
                pass
        q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
             f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f000"
             f"&var_TMP=on&var_LAND=on&lev_surface=on{boxq}")
        try:
            fb_nomads.acquire()
            r = requests.get(_GFS_FILTER + q, headers=hdrs, timeout=45)
            if r.status_code == 200 and len(r.content) > 3000 and r.content[:1] != b'<':
                d = _decode_grib(r.content, want_surface=True)
                _write_cached(path, r.content)
                print(f"[DEBUG] FBYT-ens: static SST/land from GFS {cyc:%Y%m%d/%Hz} f000.")
                return d
        except Exception as e:
            print(f"[DEBUG] FBYT-ens: static fetch {type(e).__name__} @ {cyc:%Hz}")
        cyc -= timedelta(hours=6)
    return None


# --------------------------- environment assembly --------------------------------------
def _regrid_static(static, lat_g, lon_g):
    """Nearest-neighbour the 0.25-deg static SST/land onto the member's 0.5-deg grid."""
    sl = np.asarray(static['lat'], float)
    so = np.asarray(static['lon'], float)
    iy = np.clip(np.searchsorted(sl if sl[0] < sl[-1] else sl[::-1], lat_g), 0, len(sl) - 1)
    if sl[0] > sl[-1]:
        iy = (len(sl) - 1) - iy
    ix = np.clip(np.searchsorted(so, lon_g % 360.0), 0, len(so) - 1)
    land = (np.asarray(static['lsm'])[np.ix_(iy, ix)] >= 0.5)
    sst = np.asarray(static['tsfc'])[np.ix_(iy, ix)] - 273.15
    return np.where(land, np.nan, sst), land


def build_member_env(frames, fhrs, static):
    """frames: list of _decode_grib dicts (one per fhr, same member). Returns a plain
    fbyt.Environment with the 300-mb level synthesized and rh600 aliased from 700 mb."""
    lat_g = np.asarray(frames[0]['lat'], float)
    lon_g = np.asarray(frames[0]['lon'], float)
    flip = bool(len(lat_g) > 1 and lat_g[0] > lat_g[-1])
    fx = (lambda a: a[::-1]) if flip else (lambda a: a)
    lat_g = fx(lat_g)
    u = {l: np.stack([fx(f['u'][l]) for f in frames]) for l in _GEFS_LEVELS}
    v = {l: np.stack([fx(f['v'][l]) for f in frames]) for l in _GEFS_LEVELS}
    # pgrb2a has no 300 mb: pressure-linear between 250 and 500 -> u300 = 0.8*u250 + 0.2*u500
    u[300] = 0.8 * u[250] + 0.2 * u[500]
    v[300] = 0.8 * v[250] + 0.2 * v[500]
    if frames[0].get('rh700') is not None:
        rh = np.stack([fx(f['rh700']) for f in frames])       # rh600 alias (documented)
    else:
        rh = np.full((len(frames), len(lat_g), len(lon_g)), 55.0)
    sst, land = _regrid_static(static, lat_g, lon_g)
    env = Environment(np.asarray(fhrs, float), lat_g, lon_g,
                      {l: u[l] for l in STEER_LEVELS}, {l: v[l] for l in STEER_LEVELS},
                      rh, sst, land)
    return env


# ------------------------------- ATCF emission -----------------------------------------
def _emit(storm_id, dtg, tech, rec):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return []
    basin2, num = m.group(1).upper(), m.group(2)
    out = []
    for k in range(len(rec['fhr'])):
        la, lo = rec['lat'][k], rec['lon'][k]
        lat_s = f"{abs(la) * 10:.0f}{'N' if la >= 0 else 'S'}"
        lon_e = lo % 360.0
        lon_s = f"{lon_e * 10:.0f}E" if lon_e <= 180 else f"{(360 - lon_e) * 10:.0f}W"
        out.append(f"{basin2}, {num}, {dtg}, 03, {tech}, {rec['fhr'][k]:3d}, "
                   f"{lat_s}, {lon_s}, {rec['vmax'][k]:3d}, {rec['mslp'][k]:4d}, XX")
    return out


def ensemble_mean(recs):
    """nan-aware mean of member tracks per tau. Mean lon in the members' own frame
    (all start at one fix, so no dateline ambiguity inside a forecast)."""
    fhrs = sorted({f for r in recs for f in r['fhr']})
    mean = {'fhr': [], 'lat': [], 'lon': [], 'vmax': [], 'mslp': []}
    for fh in fhrs:
        las, los, vs, ps = [], [], [], []
        for r in recs:
            if fh in r['fhr']:
                i = r['fhr'].index(fh)
                las.append(r['lat'][i]); los.append(r['lon'][i])
                vs.append(r['vmax'][i]); ps.append(r['mslp'][i])
        if len(las) >= max(2, int(0.25 * len(recs))):   # taus where the ensemble thins out end the mean
            mean['fhr'].append(fh)
            mean['lat'].append(float(np.mean(las))); mean['lon'].append(float(np.mean(los)))
            mean['vmax'].append(int(round(np.mean(vs)))); mean['mslp'].append(int(round(np.mean(ps))))
    return mean


# --------------------------------- entry point -----------------------------------------
def fetch_fbyt_ens_atcf(storm_id, init, budget_s=BUDGET_S):
    """Splice-ready. init = {'dtg','lat','lon','vmax',['mslp']}. '' on ANY failure."""
    t0 = time.monotonic()
    try:
        import requests  # noqa: F401  (fail early + clearly if missing)
        if not init or not np.isfinite(init.get('lat', np.nan)):
            print("[DEBUG] FBYT-ens: no usable initial fix; skipping.")
            return ''
        hdrs = {'User-Agent': 'FrostByte-FBYT-ens/1.0'}
        la0, lo0 = float(init['lat']), float(init['lon'])
        need = _bounds(la0, lo0)
        _prune_cache()

        # newest GEFS cycle whose control f120 exists (walk back up to 4 cycles)
        now = datetime.now(timezone.utc)
        cyc = (now - timedelta(hours=5)).replace(minute=0, second=0, microsecond=0)
        cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
        fhrs = list(range(0, FCST_HOURS + 1, GRIB_STEP_H))
        chosen = box = None
        _throttled_once = False
        for _ in range(4):
            try:
                box = _pick_box(cyc, need, _snapped(la0, lo0))
                _fetch_member_frame(cyc, 'c00', FCST_HOURS, box, hdrs)
                chosen = cyc
                break
            except ConnectionError as e:
                # 3xx holding page / 403/429/5xx = NOMADS throttling us, not a missing
                # cycle. Walking older cycles would just hammer the block. One 25s backoff
                # retry, then bow out cleanly -- it self-heals by the next product run.
                if not _throttled_once:
                    _throttled_once = True
                    print(f"[DEBUG] FBYT-ens: NOMADS answering {e} (rate-limited?); "
                          f"backing off 25s and retrying once...")
                    time.sleep(25)
                    continue
                print(f"[DEBUG] FBYT-ens: still throttled ({e}); skipping this cycle. "
                      f"Will self-heal next run.")
                return ''
            except Exception as e:
                print(f"[DEBUG] FBYT-ens: GEFS {cyc:%Y%m%d/%Hz} incomplete ({e}); older...")
                cyc -= timedelta(hours=6)
        if chosen is None:
            print("[DEBUG] FBYT-ens: no complete GEFS cycle reachable.")
            return ''
        static = _fetch_static(chosen, box, hdrs)
        if static is None:
            print("[DEBUG] FBYT-ens: no static SST/land; aborting.")
            return ''
        _dir = os.path.dirname(_frame_path(chosen, box, 'x'))
        try:
            cached = sum(1 for f in os.listdir(_dir) if f[:1] in 'cp' and f.endswith('.grib2'))
        except OSError:
            cached = 0
        total = len(MEMBERS) * len(fhrs)
        print(f"[DEBUG] FBYT-ens: GEFS {chosen:%Y%m%d/%Hz} -- {len(MEMBERS)} members x "
              f"{len(fhrs)} frames; {min(cached, total)} already cached, fetching "
              f"{max(0, total - cached)} ({MAX_WORKERS} workers, <={REQ_PER_SEC:.1f} req/s)...")

        frames = {m: {} for m in MEMBERS}
        failed = set()
        gate = _RateGate(REQ_PER_SEC)
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futs = {}
            for m in MEMBERS:
                for fh in fhrs:
                    futs[pool.submit(_fetch_member_frame, chosen, m, fh,
                                     box, hdrs, gate, failed=failed)] = (m, fh)
            for fut in as_completed(futs):
                m, fh = futs[fut]
                if m in failed:
                    continue
                if time.monotonic() - t0 > budget_s:
                    print("[DEBUG] FBYT-ens: budget reached; finishing with what we have.")
                    # Cancel what hasn't started -- a bare `break` still blocks in the
                    # pool's shutdown(wait=True) on exit, so the budget bought nothing.
                    pool.shutdown(wait=False, cancel_futures=True)
                    break
                try:
                    frames[m][fh] = fut.result()
                except Exception:
                    failed.add(m)     # one missing frame -> drop the whole member

        recs, techs = [], []
        for m in MEMBERS:
            if m in failed or len(frames[m]) != len(fhrs):
                continue
            try:
                env = build_member_env([frames[m][fh] for fh in fhrs], fhrs, static)
                env.cycle = chosen   # enables opt-in env-lag alignment (env_lag_h='auto')
                # follow=False: fbyt.VORTEX_FOLLOW was validated on 0.25-deg GFS fields only,
                # never on GEFS members -- the ensemble stays pure steering for now.
                rec = run_model(env, init, verbose=False,
                                mpi_coeffs=mpi_coeffs_for_basin(storm_id), follow=False,
                                basin=(storm_id or '')[:2])
                recs.append(rec)
                techs.append(_tech_for(m))
            except Exception as e:
                print(f"[DEBUG] FBYT-ens: member {m} integration failed ({e}).")
        if len(recs) < MIN_MEMBERS:
            print(f"[DEBUG] FBYT-ens: only {len(recs)} members completed "
                  f"(< {MIN_MEMBERS}); not emitting.")
            return ''

        dtg = str(init.get('dtg') or f"{chosen:%Y%m%d%H}")
        lines = []
        for tech, rec in zip(techs, recs):
            lines += _emit(storm_id, dtg, tech, rec)
        lines += _emit(storm_id, dtg, TECH_MEAN, ensemble_mean(recs))
        _end = ensemble_mean(recs)
        print(f"[DEBUG] FBYT-ens: {len(recs)} members + mean -> {len(lines)} ATCF lines "
              f"({time.monotonic() - t0:.0f}s); mean end "
              f"{_end['lat'][-1]:.1f}N {_fmt_lon(_end['lon'][-1])} {_end['vmax'][-1]}kt.")
        return "\n".join(lines)
    except Exception as e:
        print(f"[DEBUG] FBYT-ens failed ({type(e).__name__}: {e}); continuing without it.")
        return ''
