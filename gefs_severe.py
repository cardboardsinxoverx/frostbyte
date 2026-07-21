#!/usr/bin/env python
"""GEFS ensemble severe-weather environment engine (the data half of the
14-day severe outlook — severe_outlook.py renders it).

Pulls the 31-member GEFS (gec00 + gep01..gep30) from the NOAA Open Data
S3 bucket by BYTE RANGE: each pgrb2a file's .idx sidecar is parsed and
only the ~15 wanted messages are ranged-GET'd (the ECMWF open-data .index
trick from forecast_maps.py, minus the trailing-suffix gotcha — GEFS idx
files really are url + '.idx'). No NOMADS grib-filter involved, so no
CGI politeness budget: S3 tolerates the ~10k small parallel GETs a full
14-day/31-member pull needs (~4.5 GB, one time per cycle, then cached).

Per member and 6-hourly step the engine derives the severe INGREDIENTS on
a 0.5-deg CONUS crop:
    cape    180-0 mb layer CAPE (J/kg)
    precip  6-h APCP bucket ending at the step (mm)
    shr6    |V500 - V10m|  (m/s)  - deep-shear proxy
    shr1    |V925 - V10m|  (m/s)  - low-level-shear proxy
    lcl     125*(T2m - Td2m) (m)  - Espy LCL height
    lr85    (T850-T500)/dz (K/km) - 850-500 lapse rate
    wind10  |V10m| (m/s)
cached one .npz per member per cycle. Hazard probabilities are then the
fraction of members whose environment meets a hazard's criteria at ANY
step of a convective day (12Z-12Z window), lightly smoothed. The member
fraction is an ENVIRONMENT probability - a different (larger) quantity
than SPC's within-25-mi event probabilities; severe_outlook.py overlays
the official SPC areas as outlines for exactly that reason.

created for the FrostByte suite (data engine - no rendering here).
"""

import io
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import numpy as np
import requests

log = logging.getLogger(__name__)

S3_BASE = "https://noaa-gefs-pds.s3.amazonaws.com"
MEMBERS = ["gec00"] + [f"gep{i:02d}" for i in range(1, 31)]
MIN_MEMBERS = 12          # below this an ensemble probability is meaningless
MAX_MISSING_STEPS = 4     # a member may lose this many frames before it's dropped
CACHE_ROOT = os.path.join(os.getcwd(), "cache", "gefs_severe")
KEEP_CYCLES = 2           # cache prune depth (never prune the cycle in use)

# 0.5-deg global grid facts (pgrb2a): lat 90..-90 step -0.5, lon 0..359.5.
_NI, _NJ = 720, 361
# CONUS crop with contouring margin around wm.EXTENT [-125, -66.5, 20, 50].
_LAT_N, _LAT_S = 57.0, 17.0           # rows 66..146 inclusive
_LON_W, _LON_E = 228.0, 300.0         # cols 456..600 inclusive (0-360 frame)
_R0, _R1 = int((90.0 - _LAT_N) * 2), int((90.0 - _LAT_S) * 2)
_C0, _C1 = int(_LON_W * 2), int(_LON_E * 2)
LATS = 90.0 - 0.5 * np.arange(_R0, _R1 + 1)          # 57 .. 17 descending
LONS = 0.5 * np.arange(_C0, _C1 + 1) - 360.0         # -132 .. -60 (the wrap
# to the -180..180 frame happens HERE, once - the recurring FrostByte
# 0-360 bug family never gets a chance downstream)

# idx-line match keys -> ingredient source fields. The idx var/level text is
# stable across every step (verified f006/f009/f012/f342, 2026-07-20); the
# APCP bucket window rides the level-free trailing field so plain
# 'APCP:surface' matches every accumulation flavor.
_WANT = {
    ("CAPE", "180-0 mb above ground"): "cape",
    ("CIN", "180-0 mb above ground"): "cin",
    ("APCP", "surface"): "apcp",
    ("UGRD", "10 m above ground"): "u10",
    ("VGRD", "10 m above ground"): "v10",
    ("TMP", "2 m above ground"): "t2m",
    ("RH", "2 m above ground"): "rh2m",
    ("HGT", "500 mb"): "z500",
    ("TMP", "500 mb"): "t500",
    ("UGRD", "500 mb"): "u500",
    ("VGRD", "500 mb"): "v500",
    ("HGT", "850 mb"): "z850",
    ("TMP", "850 mb"): "t850",
    ("UGRD", "925 mb"): "u925",
    ("VGRD", "925 mb"): "v925",
}
INGREDIENTS = ("cape", "precip", "shr6", "shr1", "lcl", "lr85", "wind10")

KT = 1.94384

# --- Hazard criteria (member environment tests, all must hold at one step) ---
# Thresholds are deliberately modest: 0.5-deg ensemble CAPE undershoots
# mesoscale peaks, and these are day-8-plus signals, not warning polygons.
# Each entry: field -> (op, value). 'capeshear' is cape*shr6 (m3/s3-ish,
# the Craven-Brooks significant-severe flavor).
CRITERIA = {
    "thunder": {"cape": (">=", 300.0), "precip": (">=", 0.5)},
    "any":     {"cape": (">=", 500.0), "shr6": (">=", 25.0 / KT),
                "capeshear": (">=", 8000.0), "precip": (">=", 0.5)},
    "wind":    {"cape": (">=", 750.0), "shr6": (">=", 30.0 / KT),
                "capeshear": (">=", 15000.0), "precip": (">=", 0.5)},
    "hail":    {"cape": (">=", 1000.0), "shr6": (">=", 30.0 / KT),
                "lr85": (">=", 6.5), "precip": (">=", 0.5)},
    "torn":    {"cape": (">=", 500.0), "shr6": (">=", 35.0 / KT),
                "shr1": (">=", 15.0 / KT), "lcl": ("<=", 1500.0),
                "precip": (">=", 0.5)},
}
HAZARDS = tuple(CRITERIA)

_SESSION = None
_SESSION_LOCK = threading.Lock()


def _session():
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            s = requests.Session()
            a = requests.adapters.HTTPAdapter(pool_connections=24,
                                              pool_maxsize=24, max_retries=0)
            s.mount("https://", a)
            _SESSION = s
    return _SESSION


def _get(url, headers=None, tries=3, timeout=60):
    last = None
    for i in range(tries):
        try:
            r = _session().get(url, headers=headers or {}, timeout=timeout)
            if r.status_code in (200, 206):
                return r.content
            if r.status_code in (403, 404):
                raise FileNotFoundError(f"{r.status_code} {url}")
            last = RuntimeError(f"HTTP {r.status_code} {url}")
        except FileNotFoundError:
            raise
        except Exception as e:          # noqa: BLE001 - network zoo
            last = e
        time.sleep(1.5 * (i + 1))
    raise last


# ---------------------------------------------------------------- cycles ---

def _url(cycle, mem, fhr):
    return (f"{S3_BASE}/gefs.{cycle:%Y%m%d}/{cycle:%H}/atmos/pgrb2ap5/"
            f"{mem}.t{cycle:%H}z.pgrb2a.0p50.f{fhr:03d}")


def resolve_cycle(pin=None):
    """Newest GEFS cycle whose FINAL perturbed-member file is posted (the
    members upload in parallel but f384 lands last, so gep30 f384 existing
    means the whole cycle is byte-range-safe). `pin` = 'YYYYMMDDHH'."""
    if pin:
        return datetime.strptime(pin, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    cyc = now.replace(minute=0, second=0, microsecond=0)
    cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
    for _ in range(10):
        for attempt in range(2):    # one transient blip must not cost 6 h
            try:
                r = _session().head(_url(cyc, "gep30", 384) + ".idx",
                                    timeout=20)
                if r.status_code == 200:
                    return cyc
                if r.status_code in (403, 404):
                    break               # genuinely not posted yet
            except Exception:           # noqa: BLE001
                if attempt == 0:
                    time.sleep(2.0)
        cyc -= timedelta(hours=6)
    raise RuntimeError("No complete GEFS cycle found on S3 (walked back 10)")


def day_windows(cycle, ndays=14):
    """Convective-day (12Z-12Z) windows for a cycle. Day 1 starts at 12Z of
    the cycle's calendar date - matching how SPC counts days - so an 18Z run's
    day 1 is already 6 h old (its early steps just don't exist; fine)."""
    d1 = cycle.replace(hour=12, minute=0, second=0, microsecond=0)
    out = []
    for k in range(ndays):
        start = d1 + timedelta(days=k)
        out.append({"start": start, "end": start + timedelta(days=1)})
    return out


def steps_for(cycle, ndays=14):
    """6-hourly forecast hours covering all day windows (APCP buckets are
    clean 6-h accumulations at these steps; f000 has no APCP, skip it)."""
    last = day_windows(cycle, ndays)[-1]["end"]
    max_fhr = min(384, int((last - cycle).total_seconds() // 3600))
    return [f for f in range(6, max_fhr + 1, 6)]


# ----------------------------------------------------------------- fetch ---

def _parse_idx(text):
    """idx lines 'n:offset:d=..:VAR:LEVEL:range:ENS=..' -> ordered list of
    (msg_no, offset, var, level). Lengths come from the next line's offset."""
    rows = []
    for line in text.strip().splitlines():
        p = line.split(":")
        if len(p) < 5:
            continue
        rows.append((int(p[0]), int(p[1]), p[3], p[4]))
    return rows


def _wanted_rows(rows, size_hint=None):
    """Match _WANT against idx rows -> list of (offset, length, field) in file
    order. Length of the last message runs to the next row's offset (or None
    = to EOF, which HTTP ranges express as 'offset-')."""
    out = []
    for i, (_no, off, var, level) in enumerate(rows):
        field = _WANT.get((var, level))
        if not field:
            continue
        end = rows[i + 1][1] - 1 if i + 1 < len(rows) else size_hint
        out.append((off, end, field))
    return out


def _coalesce(spans, gap=600_000):
    """Merge (start, end, field) spans whose gaps are small enough that one
    ranged GET beats two round-trips. Returns [(start, end, [fields...])];
    end None = open-ended (last message)."""
    merged = []
    for start, end, field in sorted(spans, key=lambda s: s[0]):
        if merged and end is not None and merged[-1][1] is not None \
                and start - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], end, merged[-1][2] + [field])
        elif merged and merged[-1][1] is not None \
                and start - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], None, merged[-1][2] + [field])
        else:
            merged.append((start, end, [field]))
    return [(s, e, f) for s, e, f in merged]


def _decode_blob(blob, expect):
    """Decode a concatenated-GRIB blob with eccodes, mapping messages to the
    `expect` list POSITIONALLY - the byte ranges were built from the idx, so
    message order is known exactly (no shortName-table roulette). Entries of
    None mark in-between messages the coalescer ranged over but nobody wants;
    those decode-and-drop."""
    import eccodes
    out = {}
    fields = list(expect)
    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tf:
        tf.write(blob)
        path = tf.name
    try:
        with open(path, "rb") as f:
            while True:
                gid = eccodes.codes_grib_new_from_file(f)
                if gid is None:
                    break
                try:
                    if not fields:
                        raise RuntimeError("more GRIB messages than expected")
                    name = fields.pop(0)
                    if name is None:
                        continue
                    ni = eccodes.codes_get(gid, "Ni")
                    nj = eccodes.codes_get(gid, "Nj")
                    if ni != _NI or nj != _NJ:
                        raise ValueError(f"unexpected grid {ni}x{nj}")
                    vals = eccodes.codes_get_values(gid).reshape(nj, ni)
                    miss = eccodes.codes_get(gid, "missingValue")
                    vals = np.where((vals == miss) | (np.abs(vals) > 1e15),
                                    np.nan, vals)
                    out[name] = \
                        vals[_R0:_R1 + 1, _C0:_C1 + 1].astype(np.float32)
                finally:
                    eccodes.codes_release(gid)
    finally:
        os.unlink(path)
    if any(f is not None for f in fields):
        raise RuntimeError(f"short GRIB blob - missing {[f for f in fields if f]}")
    return out


def _fetch_member_step(cycle, mem, fhr):
    """All wanted fields for one member/step via idx-driven ranged GETs."""
    url = _url(cycle, mem, fhr)
    rows = _parse_idx(_get(url + ".idx", timeout=30).decode())
    spans = _wanted_rows(rows)
    if len(spans) < len(_WANT):
        have = {f for _s, _e, f in spans}
        raise RuntimeError(f"{mem} f{fhr}: idx missing {set(_WANT.values()) - have}")
    fields = {}
    for start, end, _names in _coalesce(spans):
        rng = f"bytes={start}-" if end is None else f"bytes={start}-{end}"
        blob = _get(url, headers={"Range": rng})
        # Positional expectation: every idx message whose offset falls inside
        # this range, in file order; unwanted in-betweens ride as None.
        expect = [_WANT.get((v, l)) for (_n, o, v, l) in rows
                  if o >= start and (end is None or o <= end)]
        fields.update(_decode_blob(blob, expect))
    return fields


def _derive(fields):
    """Raw member-step fields -> the ingredient set (float32 grids)."""
    t2c = fields["t2m"] - 273.15
    rh = np.clip(fields["rh2m"], 1.0, 100.0)
    gamma = np.log(rh / 100.0) + 17.625 * t2c / (243.04 + t2c)
    tdc = 243.04 * gamma / (17.625 - gamma)
    dz_km = np.maximum((fields["z500"] - fields["z850"]) / 1000.0, 0.1)
    return {
        "cape": fields["cape"],
        "precip": np.maximum(fields["apcp"], 0.0),
        "shr6": np.hypot(fields["u500"] - fields["u10"],
                         fields["v500"] - fields["v10"]),
        "shr1": np.hypot(fields["u925"] - fields["u10"],
                         fields["v925"] - fields["v10"]),
        "lcl": np.maximum(125.0 * (t2c - tdc), 0.0),
        "lr85": (fields["t850"] - fields["t500"]) / dz_km,
        "wind10": np.hypot(fields["u10"], fields["v10"]),
    }


def _member_cache(cycle, mem):
    return os.path.join(CACHE_ROOT, cycle.strftime("%Y%m%d%H"), f"{mem}.npz")


def _save_member(path, fhrs, good, stacks):
    """Atomic npz publish. The tmp name must be UNIQUE per process — two GUI
    jobs on a fresh cycle fetch the same members concurrently, and a shared
    tmp path would interleave their zip streams (np.savez truncates)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".npz", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            np.savez_compressed(f, fhrs=np.array(fhrs), good=good,
                                lats=LATS, lons=LONS, **stacks)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _fetch_member(cycle, mem, fhrs, progress=None):
    """Fetch+derive every step of one member -> cached npz. Steps that fail
    repeatedly become NaN frames (up to MAX_MISSING_STEPS, else the member
    is abandoned). A cached npz with bad frames is HEALED, not trusted —
    a transient S3 blip or a members-still-uploading race must not deflate
    day-13/14 probabilities for the cycle's whole cache lifetime. Returns
    the npz path or None."""
    path = _member_cache(cycle, mem)
    stacks = None
    good = None
    if os.path.exists(path):
        try:
            with np.load(path) as z:
                if list(z["fhrs"]) == list(fhrs):
                    good = (z["good"] if "good" in z.files else
                            np.ones(len(fhrs), bool))
                    if good.all():
                        return path
                    stacks = {k: z[k].copy() for k in INGREDIENTS}
        except Exception:               # noqa: BLE001 - corrupt cache
            try:
                os.unlink(path)
            except OSError:
                pass
            stacks = None
            good = None
    ny, nx = LATS.size, LONS.size
    if stacks is None:
        stacks = {k: np.full((len(fhrs), ny, nx), np.nan, np.float32)
                  for k in INGREDIENTS}
        good = np.zeros(len(fhrs), bool)
    missing = 0
    for i, fhr in enumerate(fhrs):
        if good[i]:
            continue
        try:
            stacks_i = _derive(_fetch_member_step(cycle, mem, fhr))
            for k in INGREDIENTS:
                stacks[k][i] = stacks_i[k]
            good[i] = True
        except Exception as e:          # noqa: BLE001
            missing += 1
            log.warning("%s f%03d failed (%s) [%d missing]", mem, fhr, e, missing)
            if missing > MAX_MISSING_STEPS:
                log.error("%s dropped - too many missing steps", mem)
                return None
        if progress:
            progress(mem, i + 1, len(fhrs))
    _save_member(path, fhrs, good, stacks)
    return path


def _prune_cache(active_cycle):
    """Keep the KEEP_CYCLES newest cycle dirs (plus the one in use). Only
    dirs untouched for 12+ h are eligible — a concurrent job rendering a
    PINNED old cycle keeps its dir's mtime fresh, and deleting under its
    hazard_probs pass would abort that run."""
    try:
        dirs = sorted(d for d in os.listdir(CACHE_ROOT)
                      if re.fullmatch(r"\d{10}", d))
    except FileNotFoundError:
        return
    keep = set(dirs[-KEEP_CYCLES:]) | {active_cycle.strftime("%Y%m%d%H")}
    for d in dirs:
        if d in keep:
            continue
        full = os.path.join(CACHE_ROOT, d)
        try:
            if time.time() - os.path.getmtime(full) < 12 * 3600:
                continue
        except OSError:
            continue
        shutil.rmtree(full, ignore_errors=True)


def fetch_cycle(cycle, members=None, ndays=14, workers=None, progress=None):
    """Populate the member cache for a cycle. `members` caps the count (test
    runs); `progress(frac, label)` mirrors the GUI PROGRESS protocol. Returns
    the list of member names that made it."""
    mems = MEMBERS[:members] if members else MEMBERS
    fhrs = steps_for(cycle, ndays)
    workers = workers or max(4, min(12, (os.cpu_count() or 8)))
    done_steps = {}
    total = len(mems) * len(fhrs)
    lock = threading.Lock()

    def _tick(mem, i, n):
        with lock:
            done_steps[mem] = i
            if progress:
                progress(sum(done_steps.values()) / total, f"GEFS {mem}")

    ok = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_fetch_member, cycle, m, fhrs, _tick): m
                for m in mems}
        for fut in as_completed(futs):
            mem = futs[fut]
            try:
                if fut.result():
                    ok.append(mem)
            except Exception as e:      # noqa: BLE001
                log.error("member %s failed outright: %s", mem, e)
    _prune_cache(cycle)
    if len(ok) < min(MIN_MEMBERS, len(mems)):
        raise RuntimeError(f"Only {len(ok)}/{len(mems)} GEFS members usable "
                           f"- ensemble probabilities would be junk")
    return sorted(ok)


# ----------------------------------------------------------- probability ---

def _apply_criteria(ing, crit):
    """Boolean (nstep, ny, nx) stack: does this member's environment meet the
    hazard criteria at each step? Precip counts if EITHER the bucket ending
    at the step or the NEXT one is wet - CAPE peaks precede the rain."""
    precip = ing["precip"]
    wet_next = np.vstack([precip[1:], precip[-1:]])
    ok = np.ones_like(precip, dtype=bool)
    with np.errstate(invalid="ignore"):     # NaN frames compare False, quietly
        for field, (op, val) in crit.items():
            if field == "precip":
                ok &= (precip >= val) | (wet_next >= val)
            else:
                data = (ing["cape"] * ing["shr6"]) if field == "capeshear" \
                    else ing[field]
                ok &= (data >= val) if op == ">=" else (data <= val)
    return ok


def hazard_probs(cycle, ndays=14, members=None, smooth_sigma=1.0):
    """The product: {'lat','lon','cycle','members',
    'windows': [{'start','end'}...],
    'probs': {hazard: (ndays, ny, nx) float %}}. Reads only the member
    cache - call fetch_cycle first."""
    from scipy.ndimage import gaussian_filter
    mems = MEMBERS[:members] if members else MEMBERS
    fhrs = steps_for(cycle, ndays)
    windows = day_windows(cycle, ndays)
    valid = [cycle + timedelta(hours=f) for f in fhrs]
    day_idx = [[i for i, v in enumerate(valid)
                if w["start"] < v <= w["end"]] for w in windows]

    flags = {hz: [] for hz in HAZARDS}   # per member: (ndays, ny, nx) bool
    used = []
    for mem in mems:
        path = _member_cache(cycle, mem)
        if not os.path.exists(path):
            continue
        try:
            with np.load(path) as z:
                if list(z["fhrs"]) != list(fhrs):
                    continue
                ing = {k: z[k] for k in INGREDIENTS}
        except Exception as e:          # noqa: BLE001 - one bad npz must not
            log.warning("%s cache unreadable (%s) - skipped", mem, e)
            continue                    # kill a 30-member ensemble
        used.append(mem)
        for hz in HAZARDS:
            ok = _apply_criteria(ing, CRITERIA[hz])
            flags[hz].append(np.stack(
                [ok[idx].any(axis=0) if idx else
                 np.zeros(ok.shape[1:], bool) for idx in day_idx]))
    if len(used) < min(MIN_MEMBERS, len(mems)):
        raise RuntimeError(f"Only {len(used)} cached members for "
                           f"{cycle:%Y%m%d%H} - run fetch_cycle first")
    probs = {}
    for hz in HAZARDS:
        p = np.mean(np.stack(flags[hz]), axis=0) * 100.0
        if smooth_sigma:
            p = np.stack([gaussian_filter(d, smooth_sigma) for d in p])
        probs[hz] = p.astype(np.float32)
    return {"lat": LATS, "lon": LONS, "cycle": cycle, "members": used,
            "windows": windows, "probs": probs}


def describe_criteria(hazard):
    """One footer-ready line, e.g. 'CAPE>=500, 0-6km shear>=25kt, ...'."""
    # shr6/shr1 are PRESSURE-LEVEL proxies (|V500-V10m|, |V925-V10m|), not
    # true AGL-depth shear — label them as what they are.
    names = {"cape": "CAPE", "precip": "precip", "shr6": "sfc-500mb shear",
             "shr1": "sfc-925mb shear", "lcl": "LCL", "lr85": "850-500 lapse",
             "capeshear": "CAPE*shear"}
    units = {"cape": " J/kg", "precip": " mm/6h", "shr6": " kt",
             "shr1": " kt", "lcl": " m", "lr85": " K/km", "capeshear": ""}
    parts = []
    for field, (op, val) in CRITERIA[hazard].items():
        v = val * KT if field in ("shr6", "shr1") else val
        num = f"{v:g}" if field != "capeshear" else f"{v:,.0f}"
        parts.append(f"{names[field]}{op.replace('=', '')}={num}{units[field]}"
                     .replace(">=", "≥").replace("<=", "≤"))
    return ", ".join(parts)


# ------------------------------------------------------------------- CLI ---

if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(description="GEFS severe ingredient fetch test")
    p.add_argument("--cycle", help="YYYYMMDDHH pin")
    p.add_argument("--members", type=int, help="member cap (test runs)")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--workers", type=int)
    a = p.parse_args()
    cyc = resolve_cycle(a.cycle)
    print(f"cycle {cyc:%Y%m%d %HZ}, steps {steps_for(cyc, a.days)[0]}-"
          f"{steps_for(cyc, a.days)[-1]}")
    t0 = time.time()
    ok = fetch_cycle(cyc, members=a.members, ndays=a.days, workers=a.workers,
                     progress=lambda f, l: print(f"PROGRESS {f:.3f} {l}",
                                                 flush=True))
    print(f"fetched {len(ok)} members in {time.time() - t0:.0f}s")
    res = hazard_probs(cyc, ndays=a.days, members=a.members)
    for hz in HAZARDS:
        pk = res["probs"][hz]
        print(f"{hz:8s} day-max %: " +
              " ".join(f"{pk[d].max():5.1f}" for d in range(pk.shape[0])))
