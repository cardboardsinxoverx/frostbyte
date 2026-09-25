"""FrostByte — CFSv2 seasonal-forecast data layer (shared).

The fetch/ensemble/climatology plumbing behind the CFS products in the Climate
tab. cfs_maps.py draws the maps and the Hovmoller off this; cfs_plume.py draws
the Niño-3.4 plume and the point seasonal meteogram. Nothing here renders.

WHAT CFS IS HERE. NCEP's Climate Forecast System v2 runs four members a day at
each of 00/06/12/18Z, out to nine months. NOMADS carries each member's MONTHLY
MEANS as one GRIB2 file per target month:

    cfs.YYYYMMDD/HH/monthly_grib_MM/{flxf,pgbf,ocnf}.MM.YYYYMMDDHH.YYYYMM.avrg.grib.grb2

`flxf` is the surface/flux file (2-m T, PRATE, surface T = SST over water),
`pgbf` the pressure levels (500-hPa height), `ocnf` the ocean. Only the 00Z
member 01 runs the full nine months; the other members and cycles stop earlier,
so the usable ensemble SHRINKS with lead. Every fetch here walks back over
cycles collecting whatever exists and reports how many members it actually got,
rather than assuming a fixed count (see `fetch_ensemble`).

BYTE RANGES, NOT FILES. Each monthly file is 5-24 MB and we want one or two
records out of it, so every fetch is driven by the `.idx` sidecar: parse it,
find the record, and range-GET just those bytes. A 2-m temperature field costs
~65 KB instead of 5.3 MB, which is what makes a 16-member ensemble a few
seconds rather than a coffee break. Extracted records are cached under
CACHE_DIR/cfs, keyed by (init, member, target, field) — a monthly mean never
changes once posted, so the cache never needs invalidating.

THE CLIMATOLOGY IS THE MODEL'S OWN. This is the part that makes the anomalies
mean something. A seasonal model carries a real systematic drift — CFSv2 runs
its Niño-3.4 box more than a degree cold, and its 2-m T bias over land is
comparable to the anomalies being plotted — so differencing a CFS forecast
against a REANALYSIS normal reports mostly model bias. CPC therefore publishes
CFSv2's own 1992-2019 hindcast climatology, per initialization month and lead:

    ftp.cpc.ncep.noaa.gov/NMME/clim/CFSv2.{tmp2m,prate,tmpsfc}.MM.mon.clim.nc

1° global grids, `clim(target, lat, lon)` with target index 0 = the
initialization month itself. Differencing forecast against the model's own
climatology at the SAME init month and SAME lead cancels the drift, which is
the only way a seasonal anomaly is honest. Anomalies are formed PER MEMBER
against that member's own init-month/lead climatology and then averaged, so an
ensemble that straddles a month boundary is still matched correctly.

500-hPa height has no CPC-published CFSv2 climatology, so it falls back to the
NCEP 1991-2020 monthly long-term mean on PSL — the same normals asset
anomaly_maps.py uses, and the same cross-system caveat, which the height charts
carry on their method chip. Height bias is small; the fallback is honest for
z500 and would not be for 2-m T.

USAGE: this module is a library. See cfs_maps.py / cfs_plume.py for the CLIs.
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
import fb_nomads
import os
import time
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

# fb_paths BEFORE xarray/cfgrib so eccodes finds the bundled grib definitions in
# an installed app (no `conda activate` there to set the path).
try:
    import fb_paths                        # noqa: F401  (side effect: eccodes path)
except Exception:                                             # noqa: BLE001
    fb_paths = None

import numpy as np
import requests
import xarray as xr

log = logging.getLogger("cfs")

try:
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "cfs")
except Exception:                                             # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "cfs")

_HDRS = {'User-Agent': 'FrostByte-CFS/1.0'}
CFS_ROOT = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/cfs/prod"
NMME_CLIM = "https://ftp.cpc.ncep.noaa.gov/NMME/clim"
# NCEP 1991-2020 monthly long-term means (the z500 fallback normal).
PSL_LTM_HGT = ("https://psl.noaa.gov/thredds/fileServer/Datasets/"
               "ncep.reanalysis.derived/pressure/hgt.mon.ltm.1991-2020.nc")

MAX_MEMBER = 4          # members per cycle on NOMADS (monthly_grib_01..04)
MAX_LEAD = 8            # target months past the init month that CFS publishes
CLIM_YEARS = "1992–2019"

# Per-field record spec. `kind` picks the GRIB family, `match` is the
# (variable, level) pair as the .idx spells it, `nmme` is the CPC climatology
# variable that field is differenced against (None = no model climatology, use
# the reanalysis fallback), and `scale`/`unit` put the GRIB into plot units.
FIELDS = {
    't2m':   dict(kind='flxf', match=('TMP', '2 m above ground'), nmme='tmp2m',
                  unit='°C', to_plot=lambda a: a - 273.15, clim_offset=-273.15),
    'prate': dict(kind='flxf', match=('PRATE', 'surface'), nmme='prate',
                  unit='mm/day', to_plot=lambda a: a * 86400.0, clim_offset=0.0),
    'sst':   dict(kind='flxf', match=('TMP', 'surface'), nmme='tmpsfc',
                  unit='°C', to_plot=lambda a: a - 273.15, clim_offset=-273.15),
    'z500':  dict(kind='pgbf', match=('HGT', '500 mb'), nmme=None,
                  unit='m', to_plot=lambda a: a, clim_offset=0.0),
}
# The land/sea flag lives in the same flux file; SST maps and the Niño box use
# it to drop land, where "surface temperature" is a skin temperature and has no
# business in an SST field.
LAND_MATCH = ('LAND', 'surface')

# A Hovmöller column has to be at least this much open water (as a fraction of
# the band's cosine weight) before it is drawn. Below it the column is one or
# two cells squeezed between islands and is noise, not a longitude's SST.
BAND_MIN_WATER = 0.30

# Niño index boxes (lat_s, lat_n, lon_w, lon_e) in the 0-360 frame.
NINO_BOXES = {
    '3.4': (-5.0, 5.0, 190.0, 240.0),
    '3':   (-5.0, 5.0, 210.0, 270.0),
    '4':   (-5.0, 5.0, 160.0, 210.0),
    '1+2': (-10.0, 0.0, 270.0, 280.0),
}


# ===========================================================================
# HTTP  (session + retry, mirroring gefs_severe's plumbing)
# ===========================================================================
_SESSION = None
_SESSION_LOCK = threading.Lock()

# NOMADS throttles per IP (their guidance is on the order of 120 hits/minute)
# and answers 403 to EVERYTHING once tripped — including the site root, which is
# how _blocked() tells a throttle apart from a member that simply doesn't exist.
# A cold 12-member Niño plume is ~200 requests, which sails past that limit if
# fired as fast as the pool allows, so every request goes through this token
# gate. First runs are paced; the idx and record caches make re-runs nearly free.
# NOMADS hits book their slot in fb_nomads' machine-wide budget (other FrostByte
# processes share the IP); the other hosts keep this process-local spacing.
MAX_RPS = 1.8
_RATE_LOCK = threading.Lock()
_last_req = [0.0]


def _throttle(url=''):
    """Space requests out to MAX_RPS across every worker thread."""
    if 'nomads.ncep.noaa.gov' in url:
        fb_nomads.acquire()
        return
    with _RATE_LOCK:
        gap = 1.0 / MAX_RPS
        wait = _last_req[0] + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_req[0] = time.monotonic()


def _blocked():
    """True when NOMADS is refusing this IP outright rather than reporting one
    missing file. Checked only after a fetch pass came up empty, so the normal
    path never pays for it."""
    try:
        r = requests.head("https://nomads.ncep.noaa.gov/", headers=_HDRS,
                          timeout=20)
        return r.status_code == 403
    except Exception:                                         # noqa: BLE001
        return False


class NomadsThrottled(RuntimeError):
    """NOMADS is rate-limiting this IP. Cached products still render."""


def _session():
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            s = requests.Session()
            a = requests.adapters.HTTPAdapter(pool_connections=16,
                                              pool_maxsize=16, max_retries=0)
            s.mount("https://", a)
            _SESSION = s
    return _SESSION


def _get(url, headers=None, tries=3, timeout=90):
    """GET (or ranged GET) with retries. 403/404 raise FileNotFoundError right
    away — on NOMADS a missing member or a lead this run doesn't reach answers
    404 (and a missing member DIRECTORY answers 403), and both are normal
    ensemble attrition, not an error worth three round-trips."""
    hdrs = dict(_HDRS)
    hdrs.update(headers or {})
    last = None
    for i in range(tries):
        try:
            _throttle(url)
            r = _session().get(url, headers=hdrs, timeout=timeout)
            if r.status_code in (200, 206):
                return r.content
            if r.status_code in (403, 404):
                raise FileNotFoundError(f"{r.status_code} {url}")
            last = RuntimeError(f"HTTP {r.status_code} {url}")
        except FileNotFoundError:
            raise
        except Exception as e:                                # noqa: BLE001
            last = e
        time.sleep(1.2 * (i + 1))
    raise last


# ===========================================================================
# MONTH ARITHMETIC
# ===========================================================================
def add_months(ym, k):
    """'YYYYMM' + k months -> 'YYYYMM'."""
    y, m = int(str(ym)[:4]), int(str(ym)[4:6])
    t = (y * 12 + (m - 1)) + int(k)
    return f"{t // 12:04d}{t % 12 + 1:02d}"


def month_diff(ym_a, ym_b):
    """Months from ym_a to ym_b (b - a)."""
    ya, ma = int(str(ym_a)[:4]), int(str(ym_a)[4:6])
    yb, mb = int(str(ym_b)[:4]), int(str(ym_b)[4:6])
    return (yb * 12 + mb) - (ya * 12 + ma)


def month_label(ym):
    return datetime(int(str(ym)[:4]), int(str(ym)[4:6]), 1).strftime("%b %Y")


def season_label(yms):
    """['202609','202610','202611'] -> 'SON 2026' (the 3-letter season code the
    seasonal-outlook world speaks), or a plain range for other spans."""
    if len(yms) == 3:
        first = int(str(yms[0])[4:6])
        code = "JFMAMJJASONDJF"[first - 1:first + 2]
        return f"{code} {str(yms[-1])[:4]}"
    return f"{month_label(yms[0])}–{month_label(yms[-1])}"


# ===========================================================================
# GRIB INDEX + BYTE-RANGE EXTRACTION
# ===========================================================================
def _monthly_url(init, member, target_ym, kind):
    return (f"{CFS_ROOT}/cfs.{init:%Y%m%d}/{init:%H}/monthly_grib_{member:02d}/"
            f"{kind}.{member:02d}.{init:%Y%m%d%H}.{target_ym}.avrg.grib.grb2")


def _timeseries_url(init, member, var):
    return (f"{CFS_ROOT}/cfs.{init:%Y%m%d}/{init:%H}/time_grib_{member:02d}/"
            f"{var}.{member:02d}.{init:%Y%m%d%H}.daily.grb2")


def parse_idx(text):
    """.idx lines 'n:offset:d=YYYYMMDDHH:VAR:LEVEL:timerange:' -> list of
    (offset, var, level, timerange, end) in file order. `end` is the byte before
    the next record's offset, or None for the last one (an open-ended range)."""
    rows = []
    for line in text.strip().splitlines():
        p = line.split(':')
        if len(p) < 6:
            continue
        try:
            rows.append([int(p[1]), p[3], p[4], p[5]])
        except ValueError:
            continue
    out = []
    for i, (off, var, lev, tr) in enumerate(rows):
        # Sub-messages (36.1/36.2 in the flux idx) share one offset; the next
        # DIFFERENT offset is the true end, so scan forward past duplicates.
        end = None
        for nxt in rows[i + 1:]:
            if nxt[0] > off:
                end = nxt[0] - 1
                break
        out.append((off, var, lev, tr, end))
    return out


MISS_TTL_H = 12          # how long a "this file does not exist" answer is kept
MISS_MIN_AGE_H = 4       # never record a miss against a cycle still uploading


def _miss_path(tag):
    return os.path.join(CACHE_DIR, 'idx', tag + ".miss")


def _miss_fresh(tag):
    p = _miss_path(tag)
    if not os.path.exists(p):
        return False
    if (time.time() - os.path.getmtime(p)) / 3600.0 > MISS_TTL_H:
        return False
    return True


def _mark_miss(tag, init):
    """Record that a member/lead isn't published, so the next run doesn't pay a
    throttled round-trip to rediscover it.

    Only for cycles old enough to have finished uploading — a file missing from
    the run that posted twenty minutes ago may simply not have landed yet, and
    caching THAT would freeze a member out of the ensemble for half a day."""
    try:
        age_h = (datetime.now(timezone.utc) - init).total_seconds() / 3600.0
    except Exception:                                         # noqa: BLE001
        age_h = 99
    if age_h < MISS_MIN_AGE_H:
        return
    try:
        os.makedirs(os.path.join(CACHE_DIR, 'idx'), exist_ok=True)
        open(_miss_path(tag), 'w').close()
    except OSError:
        pass


def _idx_text(url, init=None):
    """The .idx for `url`, cached on disk once the run that owns it has finished
    uploading.

    The index GROWS WITH THE FILE — a run still posting advertises only the
    records written so far, and a partial index is indistinguishable from a
    complete one by inspection. Caching that would freeze the partial view in
    place for good, so an index belonging to a cycle younger than
    MISS_MIN_AGE_H is re-fetched every run and never written to disk. It is 75 KB;
    correctness is worth the round-trip."""
    os.makedirs(os.path.join(CACHE_DIR, 'idx'), exist_ok=True)
    tag = url.rsplit('/', 1)[-1] + ".idx"
    cache = os.path.join(CACHE_DIR, 'idx', tag)
    fresh_run = False
    if init is not None:
        try:
            age_h = (datetime.now(timezone.utc) - init).total_seconds() / 3600.0
            fresh_run = age_h < MISS_MIN_AGE_H
        except Exception:                                     # noqa: BLE001
            fresh_run = False
    if not fresh_run and os.path.exists(cache) and os.path.getsize(cache) > 20:
        return open(cache, encoding='utf-8', errors='replace').read()
    if _miss_fresh(tag):
        raise FileNotFoundError(f"cached miss: {url}")
    txt = _get(url + ".idx", timeout=45).decode('utf-8', 'replace')
    if not fresh_run:
        tmp = cache + ".part"
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(txt)
        os.replace(tmp, cache)
    return txt


def idx_max_step(text):
    """Highest forecast hour the index reaches — how far the run has actually
    been uploaded. The timerange field reads '6 hour fcst' / '7176 hour fcst'."""
    best = 0
    for line in text.strip().splitlines():
        p = line.split(':')
        if len(p) < 6:
            continue
        head = p[5].split()
        if len(head) >= 2 and head[1].startswith('hour'):
            try:
                best = max(best, int(head[0]))
            except ValueError:
                continue
    return best


def extract_record(url, match, cache_name, init=None):
    """Range-GET the one GRIB record matching `match` = (var, level) out of
    `url`, cache it, and return the local path. Raises FileNotFoundError if the
    source file isn't there (missing member / lead past this run's end)."""
    os.makedirs(os.path.join(CACHE_DIR, 'rec'), exist_ok=True)
    cache = os.path.join(CACHE_DIR, 'rec', cache_name)
    if os.path.exists(cache) and os.path.getsize(cache) > 200:
        return cache
    var, lev = match
    hit = None
    for off, v, lv, _tr, end in parse_idx(_idx_text(url, init=init)):
        if v == var and lv == lev:
            hit = (off, end)
            break
    if hit is None:
        raise FileNotFoundError(f"{var}:{lev} not in idx for {url}")
    off, end = hit
    rng = f"bytes={off}-{end}" if end is not None else f"bytes={off}-"
    blob = _get(url, headers={'Range': rng}, timeout=90)
    tmp = cache + ".part"
    with open(tmp, 'wb') as f:
        f.write(blob)
    os.replace(tmp, cache)
    return cache


def open_record(path):
    """One-message GRIB file -> DataArray[latitude, longitude], south-up and
    0-360, whatever cfgrib decided to call the variable. Monthly means come out
    as avg_2t / avg_prate / avg_gh depending on the field, so the variable is
    taken positionally rather than by name."""
    ds = xr.open_dataset(path, engine='cfgrib',
                         backend_kwargs={'indexpath': ''})
    try:
        name = next(iter(ds.data_vars))
        da = ds[name].squeeze().load()
    finally:
        ds.close()
    return da.sortby('latitude').sortby('longitude')


# ===========================================================================
# CYCLES + ENSEMBLE ASSEMBLY
# ===========================================================================
def resolve_cycle(pin=None, lookback=16):
    """Newest CFS cycle whose member-01 monthly means have posted.

    Probed against the init month's own file (lead 0), which is the first one
    written — the later leads follow over the next hour or so, and a member that
    is missing a long lead is handled downstream as ordinary attrition rather
    than by holding the whole product back."""
    if pin:
        return datetime.strptime(str(pin), "%Y%m%d%H").replace(tzinfo=timezone.utc)
    cyc = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
    for _ in range(lookback):
        url = _monthly_url(cyc, 1, f"{cyc:%Y%m}", 'flxf')
        # Probed by FETCHING the index rather than by a bare HEAD. NOMADS
        # intermittently answers a 302 with an interstitial body, and a single
        # unretried HEAD reads that as "this cycle isn't posted" — so a run
        # sitting right there on the server sent the walk back through every
        # candidate and out the other side as "no cycle found". _idx_text goes
        # through _get's retries, distinguishes a real 403/404, and caches the
        # index the rest of the run is about to want anyway.
        try:
            if ':d=' in _idx_text(url, init=cyc):
                return cyc
        except FileNotFoundError:
            pass                                  # genuinely not posted yet
        except Exception as e:                    # noqa: BLE001 — transient
            log.info("cycle probe %s: %s", f"{cyc:%Y%m%d %HZ}", type(e).__name__)
        cyc -= timedelta(hours=6)
    if _blocked():
        raise NomadsThrottled(
            "NOMADS is rate-limiting this address (403 on every request, "
            "including the site root). It clears on its own — wait a few "
            "minutes and re-run. Products whose fields are already cached "
            "still render.")
    raise RuntimeError("No posted CFS cycle found on NOMADS (walked back 4 days)")


def member_slots(cycle, max_cycles=8):
    """(init, member) pairs newest-first, walking back 6-hourly from `cycle`.

    Order matters: all four members of a cycle before stepping back, so a small
    ensemble is a snapshot of one initialization rather than a smear across
    days, and a large one grows backward in time the way a lagged ensemble
    should."""
    for k in range(max_cycles):
        init = cycle - timedelta(hours=6 * k)
        for mem in range(1, MAX_MEMBER + 1):
            yield init, mem


def _fetch_one(field, init, mem, target_ym):
    """One member's monthly mean, or None if it isn't published. Thread-safe:
    every cache write lands on a .part file and is renamed into place."""
    spec = FIELDS[field]
    url = _monthly_url(init, mem, target_ym, spec['kind'])
    tag = f"{init:%Y%m%d%H}_{mem:02d}_{target_ym}_{field}.grb2"
    try:
        da = open_record(extract_record(url, spec['match'], tag, init=init))
    except FileNotFoundError:
        _mark_miss(url.rsplit('/', 1)[-1] + ".idx", init)
        return None
    except Exception as e:                                    # noqa: BLE001
        log.info("CFS %s m%02d %s: %s", f"{init:%Y%m%d%H}", mem, target_ym,
                 type(e).__name__)
        return None
    return dict(init=init, member=mem,
                lead=month_diff(f"{init:%Y%m}", target_ym),
                data=spec['to_plot'](da))


def fetch_ensemble(field, target_ym, want=16, cycle=None, max_cycles=8,
                   with_land=False, workers=4):
    """Ensemble of monthly-mean fields for `field` valid over `target_ym`.

    Returns (members, meta) where `members` is a list of dicts
    {init, member, lead, data} — `data` a DataArray in the field's plot units —
    and `meta` carries the newest cycle, how many members were actually found,
    and the land mask when asked for.

    Attrition is expected and silent: only the 00Z member 01 runs nine months,
    so a lead-8 request collects a handful of members while a lead-1 request
    fills its quota out of the newest cycle or two. Because a miss is a 403/404
    that costs a round-trip either way, candidates are fetched in parallel a
    batch at a time and the walk only steps further back if the batch came up
    short — a full 16-member lead-1 pull is one batch, and a lead-8 pull walks
    back through cycles that mostly answer 404 without paying for them serially."""
    cycle = cycle or resolve_cycle()
    cands = [(init, mem) for init, mem in member_slots(cycle, max_cycles=max_cycles)
             if 0 <= month_diff(f"{init:%Y%m}", target_ym) <= MAX_LEAD]
    members, land, i = [], None, 0
    while i < len(cands) and len(members) < want:
        batch = cands[i:i + max(want - len(members), 1) * 2]
        i += len(batch)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            got = list(ex.map(lambda c: _fetch_one(field, c[0], c[1], target_ym),
                              batch))
        members.extend([m for m in got if m is not None][:want - len(members)])
    if with_land and members:
        m0 = members[0]
        try:
            land = open_record(extract_record(
                _monthly_url(m0['init'], m0['member'], target_ym, 'flxf'),
                LAND_MATCH,
                f"{m0['init']:%Y%m%d%H}_{m0['member']:02d}_{target_ym}_land.grb2",
                init=m0['init']))
        except Exception:                                     # noqa: BLE001
            land = None
    if not members:
        if _blocked():
            raise NomadsThrottled(
                "NOMADS is rate-limiting this address (403 on every request). "
                "It clears on its own — wait a few minutes and re-run.")
        raise RuntimeError(
            f"No CFS member reached target {target_ym} (lead "
            f"{month_diff(f'{cycle:%Y%m}', target_ym)}); CFS publishes "
            f"{MAX_LEAD} months past the initialization month.")
    meta = dict(cycle=cycle, n=len(members), want=want, land=land,
                inits=sorted({m['init'] for m in members}),
                leads=sorted({m['lead'] for m in members}))
    log.info("CFS %s %s: %d/%d members, lead %s, newest init %s", field,
             target_ym, len(members), want,
             "/".join(str(x) for x in meta['leads']), f"{cycle:%Y%m%d %HZ}")
    return members, meta


# ===========================================================================
# CLIMATOLOGY
# ===========================================================================
def _cached_download(url, name, max_age_days=None):
    """Fetch `url` to CACHE_DIR/clim/name once. The CFSv2 hindcast climatology
    was computed in 2021 and never changes, so there is no age check by default."""
    os.makedirs(os.path.join(CACHE_DIR, 'clim'), exist_ok=True)
    path = os.path.join(CACHE_DIR, 'clim', name)
    if os.path.exists(path) and os.path.getsize(path) > 1000:
        if max_age_days is None:
            return path
        age_d = (time.time() - os.path.getmtime(path)) / 86400.0
        if age_d < max_age_days:
            return path
    blob = _get(url, timeout=180)
    tmp = path + ".part"
    with open(tmp, 'wb') as f:
        f.write(blob)
    os.replace(tmp, path)
    return path


def cfs_climatology(field, init_month, lead):
    """CFSv2's OWN 1992-2019 hindcast climatology for `field`, at this
    initialization month and lead, on the CPC 1° grid — in the field's plot
    units, south-up, 0-360, so it lines up with a decoded forecast record.

    Returns None for a field CPC doesn't publish (z500), which sends the caller
    to the reanalysis fallback."""
    spec = FIELDS[field]
    if not spec['nmme']:
        return None
    var = spec['nmme']
    name = f"CFSv2.{var}.{init_month:02d}.mon.clim.nc"
    path = _cached_download(f"{NMME_CLIM}/{name}", name)
    ds = xr.open_dataset(path, decode_times=False)
    try:
        # target index 0 IS the initialization month (the file's own
        # `initial_time` equals `target[0]`), so lead indexes straight in.
        clim = ds['clim'].isel(target=int(np.clip(lead, 0, ds.sizes['target'] - 1)))
        clim = clim.load()
    finally:
        ds.close()
    clim = clim.rename({c: 'latitude' for c in clim.dims if c.lower().startswith('lat')})
    clim = clim.rename({c: 'longitude' for c in clim.dims if c.lower().startswith('lon')})
    clim = clim.sortby('latitude').sortby('longitude')
    # tmp2m/tmpsfc are Kelvin, prate is already mm/day.
    return clim + spec['clim_offset'] if spec['clim_offset'] else clim


def psl_monthly_ltm(field, target_ym):
    """NCEP 1991-2020 monthly normal for the fields CPC has no CFSv2
    climatology for (z500 only, today). Returns (DataArray, native_dlat) — the
    native spacing is what the forecast has to be low-passed to before the two
    can honestly be differenced (anomaly_maps.py's MATCHING RULE 2)."""
    if field != 'z500':
        raise ValueError(f"no reanalysis fallback wired for {field}")
    path = _cached_download(PSL_LTM_HGT, "hgt.mon.ltm.1991-2020.nc",
                            max_age_days=180)
    ds = xr.open_dataset(path, decode_times=False)
    try:
        var = next(v for v in ds.data_vars
                   if v not in ('climatology_bounds', 'time_bnds', 'valid_yr_count'))
        clim = ds[var]
        if 'level' in clim.dims:
            clim = clim.sel(level=500)
        # 12 monthly means + (in some builds) a 13th annual record; month index
        # is 0-based from January either way.
        clim = clim.isel(time=int(str(target_ym)[4:6]) - 1).load()
    finally:
        ds.close()
    clim = clim.rename({c: 'latitude' for c in clim.dims if c.lower().startswith('lat')})
    clim = clim.rename({c: 'longitude' for c in clim.dims if c.lower().startswith('lon')})
    clim = clim.sortby('latitude').sortby('longitude')
    dlat = float(np.median(np.abs(np.diff(clim.latitude.values))))
    return clim, dlat


def _wrap_lon(da):
    """Repeat the first longitude column at +360 so an interp onto a finer grid
    doesn't NaN the strip between the last source longitude and 360."""
    lon = da.longitude.values
    step = float(np.median(np.diff(lon)))
    if abs((float(lon[-1]) - float(lon[0])) + step - 360.0) > 1.5:
        return da
    wrap = da.isel(longitude=0).assign_coords(longitude=float(lon[0]) + 360.0)
    return xr.concat([da, wrap], dim='longitude')


def regrid_to(da, target):
    """Bilinear interpolation of `da` onto `target`'s lat/lon, wrap-safe."""
    src = _wrap_lon(da.sortby('latitude').sortby('longitude'))
    return src.interp(latitude=target.latitude, longitude=target.longitude,
                      kwargs={'fill_value': None})


# ===========================================================================
# ANOMALY
# ===========================================================================
def _bare(da):
    """Strip every non-dimension coordinate (time, step, valid_time, surface …).

    GRIB records arrive carrying their own scalar timestamps, and those turn
    into a trap in two places. A land MASK dragging a `time` along makes
    `anom.where(mask)` drop `time` from any member whose init differs from the
    mask's — xarray discards conflicting scalar coords — so an ensemble
    spanning two initialization days ends up half with `time` and half without,
    and the concat that follows fails with a coordinate error. And an ensemble
    MEAN has no business inheriting one arbitrary member's timestamp anyway.
    Both problems disappear if the metadata is dropped before the arithmetic."""
    return da.reset_coords(drop=True)


def member_anomaly(field, m, land=None):
    """One member's departure from the model's own climatology at ITS init
    month and lead, on the 1° climatology grid.

    Per member, not per ensemble: an ensemble assembled across a month boundary
    holds members whose init month (and therefore whose correct climatology and
    lead index) differ, and matching each one to its own normal before averaging
    is what keeps that from smearing a spurious step into the anomaly."""
    clim = cfs_climatology(field, m['init'].month, m['lead'])
    if clim is None:
        raise ValueError(f"{field} has no CFSv2 climatology; use anomaly_ltm")
    fc = regrid_to(m['data'], clim)
    anom = fc - clim
    if land is not None:
        anom = anom.where(_bare(regrid_to(land, clim)) < 0.5)
    return _bare(anom)


def anomaly_ltm(field, m, smooth=True):
    """Reanalysis-normal fallback (z500): member − NCEP 1991-2020 monthly mean,
    with the forecast low-passed to the normal's own 2.5° scale first so the
    difference is only what the normal can actually represent. Returns
    (anomaly, native_dlat)."""
    from anomaly_maps import _smooth_ll                      # house low-pass
    target_ym = add_months(f"{m['init']:%Y%m}", m['lead'])
    clim, dlat = psl_monthly_ltm(field, target_ym)
    fc = m['data']
    if smooth:
        fc_dlat = float(np.median(np.abs(np.diff(fc.latitude.values))))
        fc = _smooth_ll(fc, 0.5 * dlat / max(fc_dlat, 1e-6))
    return regrid_to(fc, clim) - clim, dlat


def ensemble_anomaly(field, target_yms, want=16, cycle=None, mask_land=None):
    """Ensemble-mean anomaly over one or more target months.

    `target_yms` is a list: one entry is a monthly outlook, three consecutive
    entries a seasonal (3-month) one, which is how seasonal outlooks are
    normally issued. Each month is fetched and differenced separately and the
    months are then averaged, so a season is a mean of anomalies rather than an
    anomaly of a mean straddling three different climatologies.

    Returns (anomaly DataArray, meta). `mask_land` defaults to on for SST."""
    field_spec = FIELDS[field]
    if mask_land is None:
        mask_land = (field == 'sst')
    cycle = cycle or resolve_cycle()
    per_month, metas = [], []
    for ym in target_yms:
        members, meta = fetch_ensemble(field, ym, want=want, cycle=cycle,
                                       with_land=mask_land)
        land = meta.get('land') if mask_land else None
        anoms, dlat = [], None
        for m in members:
            if field_spec['nmme']:
                anoms.append(member_anomaly(field, m, land=land))
            else:
                a, dlat = anomaly_ltm(field, m)
                if land is not None:
                    a = a.where(_bare(regrid_to(land, a)) < 0.5)
                anoms.append(_bare(a))
        stack = xr.concat(anoms, dim='_mem')
        per_month.append(stack.mean('_mem', skipna=True))
        meta['clim_dlat'] = dlat
        metas.append(meta)
    anom = (per_month[0] if len(per_month) == 1
            else xr.concat(per_month, dim='_mon').mean('_mon', skipna=True))
    meta = dict(cycle=cycle,
                n=min(m['n'] for m in metas),
                n_max=max(m['n'] for m in metas),
                leads=sorted({l for m in metas for l in m['leads']}),
                clim_dlat=metas[0].get('clim_dlat'),
                clim_source=('CFSv2 own %s hindcast climatology' % CLIM_YEARS
                             if field_spec['nmme']
                             else 'NCEP 1991–2020 monthly normal'),
                targets=list(target_yms))
    return anom, meta


# ===========================================================================
# BOX AVERAGES  (Niño indices and any other area mean)
# ===========================================================================
def box_mean(da, box, land=None):
    """Cosine-latitude-weighted mean of `da` over (lat_s, lat_n, lon_w, lon_e)
    in the 0-360 frame. Land is dropped when a mask is supplied, which is what
    keeps a coastal box from averaging skin temperature into an SST index."""
    lat_s, lat_n, lon_w, lon_e = box
    sub = da.sel(latitude=slice(lat_s, lat_n), longitude=slice(lon_w, lon_e))
    if land is not None:
        lmask = _bare(regrid_to(land, da)).sel(latitude=slice(lat_s, lat_n),
                                               longitude=slice(lon_w, lon_e))
        sub = sub.where(lmask < 0.5)
    w = np.cos(np.radians(sub.latitude))
    return float(sub.weighted(w.fillna(0)).mean(('latitude', 'longitude'),
                                                skipna=True))


def nino_series(box='3.4', want=16, cycle=None, leads=None):
    """Per-member Niño-index anomaly by target month — the ENSO plume's data.

    Returns (targets, series, meta): `targets` the 'YYYYMM' list, `series` a
    dict {(init, member): {target: anomaly}}, so a member that only runs three
    months simply stops contributing rather than being padded. Anomalies are
    against CFSv2's own climatology, which for this index is not optional: the
    model's Niño-3.4 mean state is more than a degree off the observed one, so a
    plume built against an observed SST normal would sit permanently in La Niña
    territory."""
    cycle = cycle or resolve_cycle()
    leads = list(range(0, MAX_LEAD + 1)) if leads is None else list(leads)
    targets = [add_months(f"{cycle:%Y%m}", k) for k in leads]
    series, land, n_seen = {}, None, 0
    for ym in targets:
        members, meta = fetch_ensemble('sst', ym, want=want, cycle=cycle,
                                       with_land=True)
        land = land if land is not None else meta.get('land')
        clim_cache = {}
        for m in members:
            key = (m['init'].month, m['lead'])
            if key not in clim_cache:
                clim_cache[key] = cfs_climatology('sst', *key)
            clim = clim_cache[key]
            fc = regrid_to(m['data'], clim)
            anom = _bare(fc - clim)
            val = box_mean(anom, NINO_BOXES[box], land=land)
            series.setdefault((m['init'], m['member']), {})[ym] = val
        n_seen = max(n_seen, meta['n'])
    meta = dict(cycle=cycle, n=len(series), n_first=n_seen, targets=targets,
                box=box, clim=f"CFSv2 own {CLIM_YEARS} hindcast climatology")
    return targets, series, meta


# ===========================================================================
# POINT EXTRACTION  (the seasonal meteogram)
# ===========================================================================
def point_series(field, lat, lon, want=16, cycle=None, leads=None):
    """Per-member monthly anomaly AND absolute value at one point.

    Returns (targets, series, meta) with series[(init, member)][target] =
    (anomaly, absolute). Sampled from the 1° climatology grid rather than the
    model's own gaussian grid, because the anomaly is only defined where the
    climatology is."""
    cycle = cycle or resolve_cycle()
    leads = list(range(0, MAX_LEAD + 1)) if leads is None else list(leads)
    targets = [add_months(f"{cycle:%Y%m}", k) for k in leads]
    lon360 = float(lon) % 360.0
    series = {}
    for ym in targets:
        try:
            members, _meta = fetch_ensemble(field, ym, want=want, cycle=cycle)
        except RuntimeError:
            continue
        clim_cache = {}
        for m in members:
            key = (m['init'].month, m['lead'])
            if key not in clim_cache:
                clim_cache[key] = cfs_climatology(field, *key)
            clim = clim_cache[key]
            fc = regrid_to(m['data'], clim)
            pt_f = float(fc.sel(latitude=lat, longitude=lon360, method='nearest'))
            pt_c = float(clim.sel(latitude=lat, longitude=lon360, method='nearest'))
            series.setdefault((m['init'], m['member']), {})[ym] = (pt_f - pt_c, pt_f)
    if not series:
        raise RuntimeError("No CFS members reached this point/lead range.")
    meta = dict(cycle=cycle, n=len(series), targets=targets, lat=lat, lon=lon,
                clim=f"CFSv2 own {CLIM_YEARS} hindcast climatology")
    return targets, series, meta


# ===========================================================================
# 6-HOURLY TIME SERIES  (the weekly Hovmoller)
# ===========================================================================
TS_VARS = {'sst': 'tmpsfc', 't2m': 'tmp2m', 'prate': 'prate', 'z500': 'z500'}


def fetch_timeseries_band(field, lat_s, lat_n, member=1, cycle=None,
                          weeks=None, progress=None, mask_land=None):
    """Weekly means of `field` over a latitude band, from one member's 6-hourly
    time-series file — the data behind the weekly Hovmoller.

    This is the one expensive path in the module: the time-series files carry
    every 6-hourly global field for nine months in a single ~50-100 MB GRIB, and
    a band mean needs every message in it (there is no spatial subsetting on
    NOMADS, and sampling one message per day would alias the diurnal cycle into
    a weekly mean). So it downloads the file once, caches it, and streams the
    messages through eccodes accumulating only the band — RAM stays flat.

    Returns (week_starts, lons, grid, cycle_used) with grid[week, lon] in
    plot units; `cycle_used` may be older than the one requested."""
    import eccodes
    cycle = cycle or resolve_cycle()
    var = TS_VARS[field]
    need_h = int((weeks or 26) * 168)

    # A time-series file is uploaded over roughly an hour, and its .idx GROWS
    # WITH IT — the newest cycle can advertise a perfectly well-formed index
    # that only reaches six weeks. Taking that at face value silently produced a
    # six-week "26-week" Hovmöller, so the run is chosen by how far its index
    # actually reaches, walking back until one covers the request.
    chosen, idx_txt = None, None
    for k in range(6):
        cand = cycle - timedelta(hours=6 * k)
        try:
            txt = _idx_text(_timeseries_url(cand, member, var), init=cand)
        except FileNotFoundError:
            continue
        reach = idx_max_step(txt)
        if reach >= need_h or (chosen is None and reach >= 168 * 4):
            chosen, idx_txt = cand, txt
            if reach >= need_h:
                break
            log.info("CFS %s: newest complete run reaches %d weeks",
                     var, reach // 168)
    if chosen is None:
        raise RuntimeError(f"No CFS {var} time series is far enough along yet.")
    cycle, reach_h = chosen, idx_max_step(idx_txt)
    url = _timeseries_url(cycle, member, var)
    expect = int(parse_idx(idx_txt)[-1][0])       # last record's offset

    os.makedirs(os.path.join(CACHE_DIR, 'ts'), exist_ok=True)
    path = os.path.join(CACHE_DIR, 'ts',
                        f"{cycle:%Y%m%d%H}_{member:02d}_{var}.grb2")
    if not (os.path.exists(path) and os.path.getsize(path) >= expect):
        if progress:
            progress(f"downloading CFS {var} time series (member {member:02d}) …")
        log.info("CFS time series %s m%02d %s — one-time ~%d MB download "
                 "(reaches %d weeks)", var, member, f"{cycle:%Y%m%d %HZ}",
                 expect // 1_000_000, reach_h // 168)
        blob = _get(url, timeout=1800)
        # Never cache a short read: a truncated GRIB decodes cleanly for as far
        # as it got, so the failure would show up as a quietly shorter chart
        # rather than as an error.
        if len(blob) < expect:
            raise RuntimeError(
                f"CFS {var} download returned {len(blob) / 1e6:.0f} MB of an "
                f"expected {expect / 1e6:.0f} MB — the run is still uploading; "
                f"re-run in a few minutes.")
        tmp = path + ".part"
        with open(tmp, 'wb') as f:
            f.write(blob)
        os.replace(tmp, path)
    # Land mask, on the model's own gaussian grid so it lines up cell-for-cell
    # with the time series. The equatorial band crosses South America and the
    # Maritime Continent, and averaging a land SKIN temperature into a strip
    # labelled "sea-surface temperature" would put a fictional signal at both
    # ends of the Hovmöller.
    if mask_land is None:
        mask_land = (field == 'sst')
    land_arr = None
    if mask_land:
        try:
            land_arr = open_record(extract_record(
                _monthly_url(cycle, member, f"{cycle:%Y%m}", 'flxf'),
                LAND_MATCH,
                f"{cycle:%Y%m%d%H}_{member:02d}_{cycle:%Y%m}_land.grb2",
                init=cycle)).sortby('latitude', ascending=False).values
        except Exception as e:                                # noqa: BLE001
            log.info("land mask unavailable for the weekly band (%s)",
                     type(e).__name__)

    to_plot = FIELDS[field]['to_plot']
    acc, cnt, lons, rows, wgt = {}, {}, None, 0, None
    with open(path, 'rb') as f:
        while True:
            gid = eccodes.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                step = int(eccodes.codes_get(gid, 'step'))          # hours
                if weeks is not None and step > weeks * 168:
                    continue
                if lons is None:
                    lats = np.asarray(eccodes.codes_get_array(gid, 'distinctLatitudes'),
                                      dtype='float64')
                    lons = np.asarray(eccodes.codes_get_array(gid, 'distinctLongitudes'),
                                      dtype='float64')
                    band = np.where((lats >= lat_s) & (lats <= lat_n))[0]
                    w = np.cos(np.radians(lats[band]))
                    # Per-column weights: cosine latitude, zeroed over land.
                    wgt = np.repeat(w[:, None], lons.size, axis=1)
                    if land_arr is not None and land_arr.shape == (lats.size,
                                                                   lons.size):
                        wgt = np.where(land_arr[band, :] < 0.5, wgt, 0.0)
                vals = np.asarray(eccodes.codes_get_array(gid, 'values'),
                                  dtype='float64').reshape(len(lats), len(lons))
                wsum = wgt.sum(axis=0)
                # Columns that are almost all land are dropped rather than
                # averaged: through the Maritime Continent a single surviving
                # water cell would otherwise carry a whole longitude, drawing a
                # one-pixel-wide ±6 °C stripe that reads as a real feature.
                ok = wsum >= BAND_MIN_WATER * w.sum()
                strip = np.where(ok,
                                 (vals[band, :] * wgt).sum(axis=0)
                                 / np.where(wsum > 0, wsum, 1.0), np.nan)
                wk = max(0, (step - 1) // 168)                      # 168 h weeks
                acc[wk] = acc.get(wk, 0.0) + strip
                cnt[wk] = cnt.get(wk, 0) + 1
                rows += 1
            finally:
                eccodes.codes_release(gid)
    if not acc:
        raise RuntimeError(f"No messages decoded from {os.path.basename(path)}")
    wks = sorted(acc)
    grid = np.vstack([to_plot(acc[w] / cnt[w]) for w in wks])
    starts = [cycle + timedelta(days=7 * w) for w in wks]
    log.info("CFS weekly band: %d messages -> %d weeks", rows, len(wks))
    # The cycle is returned because it may NOT be the one asked for — a run
    # still uploading is skipped above, and the chart has to be stamped with the
    # run the data actually came from.
    return starts, lons, grid, cycle


def climatology_band(field, lat_s, lat_n, init_month, n_lead):
    """Monthly model climatology averaged over the same latitude band, on the
    1° grid — the normal the weekly Hovmoller is drawn against. Returned as
    (leads, lons, grid); the caller interpolates it onto its own week axis."""
    rows, lons = [], None
    for lead in range(n_lead):
        clim = cfs_climatology(field, init_month, lead)
        sub = clim.sel(latitude=slice(lat_s, lat_n))
        w = np.cos(np.radians(sub.latitude))
        rows.append(sub.weighted(w).mean('latitude').values)
        lons = clim.longitude.values
    return np.arange(n_lead), lons, np.vstack(rows)
