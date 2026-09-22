"""NOAA's air-quality model (AQM: the UFS coupled to CMAQ chemistry), read
for the two things the EPA's index is made of: fine particulates and ozone.

    pm25     hourly PM2.5, ug/m3          bias-corrected, 72 messages
    ozone    hourly ozone, ppb            bias-corrected, 72 messages
    pm25day  24-hour average PM2.5        three local days
    o3max8   daily max 8-hour ozone       three local days

The last two are the averages the AQI is DEFINED on, so a chart of them in
the index's six colors is the forecast the index would give. The hourly pair
wear the same colors and say so: an hour is not a day's average, and a smoke
plume that reads purple for an hour is not a purple day.

THE FILES CARRY NO INDEX. Every other NOMADS product here is read a record at
a time off its .idx; the AQM posts 68 MB files and no .idx beside them. But a
GRIB2 message opens with its own length (section 0, octets 9-16), so sixteen
bytes at a time walk the whole file, and the walk -- a fifth of a second a
message, once per run -- is kept in the cache. After that an hour costs one
ranged request of under a megabyte.

Runs are 06Z and 12Z, out to 72 hours. No engine import and no matplotlib.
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
import os
import struct
from datetime import datetime, timedelta, timezone

import numpy as np

try:
    import fb_paths
    _CACHE = os.path.join(fb_paths.CACHE_DIR, "aqm")
except Exception:                                   # standalone / test import
    _CACHE = os.path.join(_fb_sources.ROOT,
                          "cache", "aqm")

PUB = ("https://nomads.ncep.noaa.gov/pub/data/nccf/com/aqm/prod/"
       "aqm.{ymd}/{hh:02d}/")
CYCLES = (6, 12)
MAX_FHR = 72
_UA = {"User-Agent": "FrostByte/1.0"}
CREDIT = "NOAA/NWS Air Quality Model (UFS-CMAQ), bias-corrected"

# kind -> (file stem, hourly?, units, what it is)
KINDS = {
    "pm25":    ("ave_1hr_pm25_bc", True, "µg/m³", "Hourly PM2.5"),
    "ozone":   ("ave_1hr_o3_bc", True, "ppb", "Hourly Ozone"),
    "pm25day": ("ave_24hr_pm25_bc", False, "µg/m³", "24-Hour Average PM2.5"),
    "o3max8":  ("max_8hr_o3_bc", False, "ppb", "Daily Max 8-Hour Ozone"),
}

# THE INDEX'S OWN BREAKPOINTS (EPA, 40 CFR 58 App. G; PM2.5 as revised 2024):
# the top of Good, Moderate, USG, Unhealthy, Very Unhealthy. Above the last
# is Hazardous.
AQI_NAMES = ("Good", "Moderate", "Unhealthy for\nSensitive Groups",
             "Unhealthy", "Very Unhealthy", "Hazardous")
AQI_COLORS = ("#00e400", "#ffff00", "#ff7e00", "#ff0000", "#8f3f97",
              "#7e0023")
AQI_BREAKS = {"pm25": (9.0, 35.4, 55.4, 125.4, 225.4),
              "ozone": (54.0, 70.0, 85.0, 105.0, 200.0)}


def pollutant(kind):
    return "pm25" if kind.startswith("pm25") else "ozone"


def file_url(kind, run, grid=227):
    return (PUB.format(ymd=run.strftime("%Y%m%d"), hh=run.hour)
            + f"aqm.t{run.hour:02d}z.{KINDS[kind][0]}.{grid}.grib2")


def candidate_runs(now=None, back=6):
    """The cycles that could be posted, newest first."""
    now = now or datetime.now(timezone.utc)
    day = now.replace(minute=0, second=0, microsecond=0)
    out = []
    for d in range(0, 4):
        for hh in sorted(CYCLES, reverse=True):
            run = (day - timedelta(days=d)).replace(hour=hh)
            if run <= now:
                out.append(run)
    return out[:back]


def _session():
    import requests
    return requests


def walk(url, get=None, head=None):
    """[(offset, length)] of every GRIB2 message in a remote file, read off
    each message's own section 0. `get(url, a, b)` -> bytes and `head(url)` ->
    size are injectable for the tests."""
    if head is None:
        def head(u):
            r = _session().head(u, headers=_UA, timeout=25)
            if r.status_code != 200:
                return None
            return int(r.headers.get("content-length") or 0)
    if get is None:
        def get(u, a, b):
            r = _session().get(u, headers={**_UA, "Range": f"bytes={a}-{b}"},
                               timeout=40)
            r.raise_for_status()
            return r.content
    size = head(url)
    if not size:
        return None
    out, off = [], 0
    while off < size and len(out) < 400:
        h = get(url, off, off + 15)
        if len(h) < 16 or h[:4] != b"GRIB":
            logging.error(f"AQM: no GRIB header at byte {off} of {url}")
            return None
        n = struct.unpack(">Q", h[8:16])[0]
        if n <= 16:
            return None
        out.append((off, n))
        off += n
    return out if off == size else None     # a file still being written


def message_index(kind, run, grid=227):
    """walk(), kept per (kind, run, grid) in the cache."""
    path = os.path.join(_CACHE, f"{run:%Y%m%d%H}_{KINDS[kind][0]}_{grid}.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            ix = json.load(f)
        if ix:
            return [tuple(p) for p in ix]
    except (OSError, ValueError):
        pass
    ix = walk(file_url(kind, run, grid))
    if not ix:
        return None
    try:
        os.makedirs(_CACHE, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ix, f)
        os.replace(tmp, path)
        _sweep()
    except OSError:
        pass
    return ix


def _sweep(keep_days=3):
    cut = datetime.now(timezone.utc).timestamp() - keep_days * 86400
    try:
        for n in os.listdir(_CACHE):
            p = os.path.join(_CACHE, n)
            if os.path.getmtime(p) < cut:
                os.unlink(p)
    except OSError:
        pass


def resolve_run(kind, need=None, now=None, grid=227):
    """The newest posted run -- and, given `need` (a valid time), the newest
    whose 72 hours still reach it. -> (run, index) or (None, None)."""
    for run in candidate_runs(now):
        if need is not None and not (run < need <= run
                                     + timedelta(hours=MAX_FHR)):
            continue
        ix = message_index(kind, run, grid)
        if ix:
            return run, ix
    return None, None


def decode(blob):
    """One GRIB2 message -> dict(vals, lat2d, lon2d, end). Cells
    outside the model's domain are coded 9999 and come back NaN."""
    import eccodes as ec
    gid = ec.codes_new_from_message(blob)
    try:
        ni, nj = ec.codes_get(gid, "Ni"), ec.codes_get(gid, "Nj")
        v = np.asarray(ec.codes_get_array(gid, "values"),
                       dtype="float64").reshape(nj, ni)
        v[(v >= 9000.0) | (v < 0.0)] = np.nan
        la = ec.codes_get_array(gid, "latitudes").reshape(nj, ni)
        lo = ec.codes_get_array(gid, "longitudes").reshape(nj, ni)
        lo = np.where(lo > 180.0, lo - 360.0, lo)
        # The END of the window, as a date: the step keys cannot be trusted
        # here. A daily message whose window opens before the run codes a
        # negative hour, which eccodes reads back as minus two billion.
        G = lambda k: int(ec.codes_get(gid, k))
        end = datetime(G("yearOfEndOfOverallTimeInterval"),
                       G("monthOfEndOfOverallTimeInterval"),
                       G("dayOfEndOfOverallTimeInterval"),
                       G("hourOfEndOfOverallTimeInterval"),
                       tzinfo=timezone.utc)
    finally:
        ec.codes_release(gid)
    return dict(vals=v, lat2d=la, lon2d=lo, end=end)


def _fetch_message(kind, run, n, ix, grid=227):
    off, size = ix[n]
    r = _session().get(file_url(kind, run, grid),
                       headers={**_UA, "Range": f"bytes={off}-{off + size - 1}"},
                       timeout=120)
    r.raise_for_status()
    return decode(r.content)


def hourly(kind, valid=None, now=None, grid=227):
    """The hour ENDING at `valid` (default: the hour now under way, so the
    message ending at the next whole hour). -> dict with run, valid, fhr and
    the field, or None with the reason logged."""
    now = now or datetime.now(timezone.utc)
    if valid is None:
        valid = now.replace(minute=0, second=0, microsecond=0) \
            + timedelta(hours=1)
    valid = valid.replace(minute=0, second=0, microsecond=0)
    run, ix = resolve_run(kind, need=valid, now=now, grid=grid)
    if run is None:
        logging.error(
            f"NOAA's air-quality model runs at 06Z and 12Z out to "
            f"{MAX_FHR} hours, and no posted run reaches {valid:%d %b %HZ}.")
        return None
    fhr = int((valid - run).total_seconds() // 3600)
    if not 1 <= fhr <= len(ix):
        return None
    f = _fetch_message(kind, run, fhr - 1, ix, grid)
    if f["end"] != valid:
        logging.error(f"AQM: message {fhr} ends {f['end']:%d %b %HZ}, not "
                      f"{valid:%d %b %HZ}; the file is not laid out an hour "
                      f"a message. Skipped.")
        return None
    f.update(run=run, valid=valid, fhr=fhr, kind=kind)
    return f


def daily(kind, day=1, now=None, grid=227):
    """Day 1, 2 or 3 of the newest run's daily product."""
    run, ix = resolve_run(kind, now=now, grid=grid)
    if run is None:
        logging.error("No posted run of NOAA's air-quality model was found.")
        return None
    if not 1 <= day <= len(ix):
        logging.error(f"The AQM's {KINDS[kind][3]} carries {len(ix)} days.")
        return None
    f = _fetch_message(kind, run, day - 1, ix, grid)
    # Both daily products are 24-hour windows: the PM2.5 average a local day
    # (it ends at 04Z, midnight Eastern), the ozone maximum 12Z to 12Z.
    f.update(run=run, start=f["end"] - timedelta(hours=24), day=day, kind=kind)
    return f
