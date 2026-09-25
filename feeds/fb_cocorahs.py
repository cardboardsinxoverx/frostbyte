#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CoCoRaHS daily reports: the rain gauges in people's back yards, as data.

WHY THIS EXISTS
    Every precipitation product in this suite except one is a model, a radar
    estimate or a gridded analysis. The exception is NOHRSC's observed snowfall
    (snow_maps.obsnow*), which does fold CoCoRaHS reports in, but it has already
    gridded them, so a single gauge can no longer be seen, and it only covers
    snow. This module reads the reports themselves: about 14,000 a day across
    the US, Canada, the Bahamas and the territories, each one a 4 inch plastic
    gauge read by a volunteer at about 7 AM local time.

WHAT A REPORT IS
    One morning reading. `pcpn` is the liquid caught in the 24 hours that END
    at the observation time on `date`. So "the 23rd" means roughly 7 AM on
    the 22nd to 7 AM on the 23rd, LOCAL, and it is not a calendar day or a
    UTC day. Snow fields (new snow and its water, depth on the ground and its
    water) come in the same row when the observer measured them; in the warm
    season they are nearly all missing.

    A trace comes back as `pcpn` 0.0 with `trace` True, so sums and colors can
    treat it as zero while a label can still say "T". A field left blank or
    "NA" is None. Missing is not zero, and a map that drew it as a dry dot
    would be inventing an observation.

NO QC COMES WITH IT
    The export carries no quality flag. Most bad reports are typing slips (a
    1.0 keyed as 10.0, a report filed on the wrong morning), and they are loud:
    one 6 inch dot in a field of zeros. `buddy_check` marks those `suspect` so
    a chart can draw them differently and leave them out of its maxima. It
    marks them and keeps them. A real 6 inch cell in a dry county looks just
    like a typo to a neighbor test, and the person reading the chart gets to
    decide which one it was.

MULTI-DAY REPORTS ARE NOT HERE
    An observer back from a trip files one accumulation covering several days
    as a separate report type. Summed into a daily map it would be several
    days of rain drawn as one, so this module asks for Daily reports only.

CACHING
    A report morning keeps filling in all day as observers enter readings late,
    and corrections trickle in for about a week. So the cache expires by the
    AGE OF THE REPORT DATE, the same rule fb_lsr uses for the same reason.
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
import io
import csv
import json
import time
import logging
from datetime import date, datetime, timedelta, timezone

import requests

log = logging.getLogger("fb_cocorahs")

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "cocorahs")
except Exception:                                          # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "cocorahs")

HEADERS = {"User-Agent": "FrostByte-cocorahs/1.0 (weather analysis)"}

EXPORT = "https://data.cocorahs.org/export/exportreports.aspx"

# What every chart that draws these says under its title. CoCoRaHS asks that
# its data be credited to the network by name.
CREDIT = "CoCoRaHS volunteer observers (cocorahs.org)"

# A morning with fewer reports than this has not really started yet: the East
# has reported and the West is still asleep. `latest_day` falls back to the
# day before rather than drawing half a country. At 0.75 a 15Z build took a
# morning at 11,000 of the 14,600 it would reach; the missing gauges were not
# random, they were the late readers and the West.
FULL_FRACTION = 0.85


# ===========================================================================
# CACHE
# ===========================================================================
def _today_us():
    """The report date it is right now across most of the network. CoCoRaHS
    dates by LOCAL morning, and 7 AM Central is 13Z, so the UTC date minus
    six hours is the date the bulk of the gauges are being read under."""
    return (datetime.now(timezone.utc) - timedelta(hours=6)).date()


def _ttl(day):
    """How long a fetch of report date `day` may be reused, in seconds."""
    age_d = (_today_us() - day).days
    if age_d <= 0:
        return 600.0            # this morning's gauges are still being read
    if age_d == 1:
        return 3600.0           # late entries
    if age_d <= 7:
        return 6 * 3600.0       # corrections
    return 30 * 24 * 3600.0     # settled


def _cache_path(day):
    return os.path.join(CACHE_DIR, f"daily_{day:%Y%m%d}.json")


def _cache_read(day):
    path = _cache_path(day)
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return None
    if age > _ttl(day):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _cache_write(day, reps):
    path = _cache_path(day)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(reps, f)
        os.replace(tmp, path)
    except OSError:
        pass                      # a cache that cannot be written is not fatal


# ===========================================================================
# PARSING
# ===========================================================================
def _amount(s):
    """One amount cell -> (inches | None, trace?)."""
    s = (s or "").strip().upper()
    if s == "T":
        return 0.0, True
    if not s or s == "NA":
        return None, False
    try:
        v = float(s)
    except ValueError:
        return None, False
    # The export writes -1 and friends for "not measured" on some rows.
    return (v, False) if v >= 0 else (None, False)


def parse_csv(text):
    """The export's CSV -> report dicts, one per station.

    A station that filed twice for the same morning (a correction entered as a
    new report) keeps the one entered LAST.
    """
    out = {}
    for row in csv.DictReader(io.StringIO(text), skipinitialspace=True):
        try:
            lat = float(row["Latitude"])
            lon = float(row["Longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            continue
        sid = (row.get("StationNumber") or "").strip()
        if not sid:
            continue
        pcpn, trace = _amount(row.get("TotalPrecipAmt"))
        snow, snow_t = _amount(row.get("NewSnowDepth"))
        depth, depth_t = _amount(row.get("TotalSnowDepth"))
        rep = dict(
            id=sid,
            name=(row.get("StationName") or "").strip(),
            lat=round(lat, 4), lon=round(lon, 4),
            date=(row.get("ObservationDate") or "").strip(),
            time=(row.get("ObservationTime") or "").strip(),
            entered=(row.get("EntryDateTime") or "").strip(),
            pcpn=pcpn, trace=trace,
            snow=snow, snow_trace=snow_t,
            snow_swe=_amount(row.get("NewSnowSWE"))[0],
            depth=depth, depth_trace=depth_t,
            depth_swe=_amount(row.get("TotalSnowSWE"))[0],
        )
        prev = out.get(sid)
        if prev is None or rep["entered"] >= prev["entered"]:
            out[sid] = rep
    return list(out.values())


# ===========================================================================
# FETCH
# ===========================================================================
def fetch_day(day=None, force=False, timeout=90):
    """Every Daily report for report date `day` (a date, datetime or
    'YYYY-MM-DD'; default: this morning). A list of report dicts (see
    `parse_csv`), with `suspect` set by `buddy_check`.

    A fetch that fails falls back to whatever the cache holds for that day,
    however old: yesterday's gauges are still yesterday's gauges. With nothing
    cached the error propagates.
    """
    day = _as_date(day)
    if not force:
        hit = _cache_read(day)
        if hit is not None:
            return hit
    params = dict(ReportType="Daily", dtf="1", Format="CSV",
                  ReportDateType="reportdate", Date=f"{day:%m/%d/%Y}",
                  TimesInGMT="False")
    try:
        r = requests.get(EXPORT, params=params, headers=HEADERS,
                         timeout=timeout)
        r.raise_for_status()
        reps = parse_csv(r.text)
    except Exception:                                      # noqa: BLE001
        try:
            with open(_cache_path(day), "r", encoding="utf-8") as f:
                log.warning("CoCoRaHS fetch for %s failed; using the stale "
                            "cache", day)
                return json.load(f)
        except (OSError, ValueError):
            raise
    buddy_check(reps)
    _cache_write(day, reps)
    return reps


def latest_day(force=False):
    """(date, reports) for the newest report morning that is really in.

    This morning once it holds at least FULL_FRACTION of yesterday's count,
    otherwise yesterday. Before about 13Z most of the country has not read
    its gauge yet, and a map of this morning would be a map of the East.
    """
    today = _today_us()
    prev = today - timedelta(days=1)
    try:
        now = fetch_day(today, force=force)
    except Exception:                                      # noqa: BLE001
        now = []
    before = fetch_day(prev, force=force)
    if now and len(now) >= FULL_FRACTION * max(1, len(before)):
        return today, now
    return prev, before


def _as_date(d):
    if d is None:
        return _today_us()
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return datetime.strptime(str(d)[:10], "%Y-%m-%d").date()


# ===========================================================================
# QC
# ===========================================================================
# A report is only called suspect when it is big, it has enough neighbors to
# judge by, and the neighbors disagree by an order of magnitude. Summer
# convection can put 3 inches in one yard and 0.3 a few miles away, so the
# neighborhood is kept tight and the disagreement required is large. At a
# 1 inch floor and 10:1 the test flagged a handful of ordinary Florida
# and Gulf Coast storms every September day, which is the chart arguing with
# the observer about weather it did not see; the typos it exists for are a
# decimal point out of place, so it asks for 20:1.
BUDDY_KM = 25.0
BUDDY_MIN = 3             # neighbors needed before judging at all
BUDDY_FLOOR = 2.00        # inches; smaller reports are never questioned
BUDDY_RATIO = 0.05        # neighbor median below this fraction of the report
BUDDY_BACKUP = 0.15       # ...and no single neighbor at this fraction or more


def buddy_check(reps):
    """Set rep['suspect'] on every report, in place. Returns the count marked.

    Judged on liquid only. Snow depth varies too much with drifting and
    elevation for a neighbor test at this spacing to mean anything.
    """
    for r in reps:
        r["suspect"] = False
    pts = [(i, r) for i, r in enumerate(reps) if r.get("pcpn") is not None]
    if len(pts) < BUDDY_MIN + 1:
        return 0
    import numpy as np
    from scipy.spatial import cKDTree
    lat = np.radians([r["lat"] for _, r in pts])
    lon = np.radians([r["lon"] for _, r in pts])
    xyz = np.column_stack([np.cos(lat) * np.cos(lon),
                           np.cos(lat) * np.sin(lon), np.sin(lat)])
    vals = np.array([r["pcpn"] for _, r in pts])
    tree = cKDTree(xyz)
    chord = 2.0 * np.sin(BUDDY_KM / 6371.0 / 2.0)
    marked = 0
    for k in np.nonzero(vals >= BUDDY_FLOOR)[0]:
        nb = [j for j in tree.query_ball_point(xyz[k], chord) if j != k]
        if len(nb) < BUDDY_MIN:
            continue
        v = vals[nb]
        if (np.median(v) < BUDDY_RATIO * vals[k]
                and not (v >= BUDDY_BACKUP * vals[k]).any()):
            pts[k][1]["suspect"] = True
            marked += 1
    return marked


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="CoCoRaHS daily reports")
    ap.add_argument("date", nargs="?", help="report date YYYY-MM-DD "
                    "(default: the newest morning that is in)")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.date:
        day, reps = _as_date(a.date), fetch_day(a.date, force=a.force)
    else:
        day, reps = latest_day(force=a.force)
    wet = [r for r in reps if r["pcpn"] is not None]
    sus = [r for r in reps if r.get("suspect")]
    print(f"{day}: {len(reps)} reports, {len(wet)} with liquid, "
          f"{sum(r['trace'] for r in reps)} trace, {len(sus)} suspect")
    for r in sorted(wet, key=lambda r: -r["pcpn"])[:10]:
        print(f"  {r['pcpn']:5.2f}  {r['id']:<12} {r['name']}"
              f"{'  SUSPECT' if r.get('suspect') else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
