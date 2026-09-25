#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""The ASOS 24-hour precipitation group, read out of the 12Z METARs.

WHY THIS EXISTS
    CoCoRaHS (fb_cocorahs) is a volunteer reading a plastic gauge at about
    7 AM local. The airports read theirs too, automatically: the 12Z METAR
    from a US ASOS carries the 7RRRR group, the precipitation of the 24 hours
    ending at the observation, in hundredths of an inch. Ending at 12Z is
    6 to 8 AM across the lower 48, the same morning window CoCoRaHS reports,
    so the two networks go on one map without either being stretched to fit
    the other.

WHERE IT COMES FROM
    IEM's ASOS archive (cgi-bin/request/asos.py), one request for every US
    state network, asking for the raw METAR of the reports between 11:45 and
    12:15Z. The routine report nearest 12:00 is the one that carries the group.

READING THE GROUP (FMH-1 12.7.2)
    7RRRR   hundredths of an inch; 70000 is a TRACE
    7////   the amount could not be determined: missing, not zero
    absent  no precipitation in the 24 hours: the group is only coded when
            some fell. Absent is only believed from a station that says it
            could have measured: an AO2 station (an AO1 has no precip sensor)
            without PNO (precipitation sensor not operating) in its remarks.

    A report without the group is therefore 0.00 at an AO2 station, and
    missing everywhere else.

    The airport's gauge can be broken and still code. PAKF (King Cove, AK)
    sent 77371 on 23 Sep 2026: 73.71 inches, beside a 6-hour group of 21.86.
    Anything over GROSS_IN is missing, and the chart runs the same neighbor
    check over these as over the CoCoRaHS reports.

CACHING
    Keyed by the 12Z date. The archive fills in within the hour and then does
    not change, so this morning is cached for twenty minutes and anything
    older for a month.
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
import re
import csv
import json
import time
import logging
from datetime import date, datetime, timedelta, timezone

import requests

log = logging.getLogger("fb_asos24")

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "asos24")
except Exception:                                          # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "asos24")

HEADERS = {"User-Agent": "FrostByte-asos24/1.0 (weather analysis)"}
IEM_ASOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"

CREDIT = "ASOS 24-h precipitation (12Z METAR 7-group, IEM archive)"

# IEM's ASOS networks for the United States: the fifty states' two-letter
# codes, plus the territories that report as US ASOS. IEM files DC under
# VA_ASOS / MD_ASOS, so it needs no network of its own.
STATES = ("AK AL AR AZ CA CO CT DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI "
          "MN MO MS MT NC ND NE NH NJ NM NV NY OH OK OR PA PR RI SC SD TN TX "
          "UT VA VT WA WI WV WY").split()

# Above anything but the wettest days on record (the US 24-hour record is
# 43 inches); a number past this is a sensor, not the weather.
GROSS_IN = 30.0

_GROUP7 = re.compile(r"\s7(\d{4}|////)(?=\s|$)")


def read_24h(metar):
    """One METAR -> (inches | None, trace?). See the module docstring for the
    three cases. Only looks inside the remarks, where the group lives; a
    7-digit visibility or a runway group can never be mistaken for it."""
    text = str(metar or "")
    i = text.find(" RMK ")
    if i < 0:
        return None, False
    rmk = text[i + 4:]
    m = _GROUP7.search(" " + rmk)
    if m:
        g = m.group(1)
        if g == "////":
            return None, False
        v = int(g) / 100.0
        if v > GROSS_IN:
            return None, False
        return (0.0, True) if v == 0 else (v, False)
    words = rmk.split()
    if "AO2" in words and "PNO" not in words:
        return 0.0, False
    return None, False


def _cache_path(day):
    return os.path.join(CACHE_DIR, f"asos24_{day:%Y%m%d}.json")


def _ttl(day):
    age_d = (datetime.now(timezone.utc).date() - day).days
    return 1200.0 if age_d <= 0 else 3600.0 if age_d == 1 else 30 * 86400.0


def _cache_read(day):
    path = _cache_path(day)
    try:
        if time.time() - os.path.getmtime(path) > _ttl(day):
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _cache_write(day, reps):
    path = _cache_path(day)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(reps, f)
        os.replace(tmp, path)
    except OSError:
        pass


def parse_csv(text):
    """IEM's onlycomma CSV (station, valid, lon, lat, metar) -> one report
    per station: the routine report nearest 12:00."""
    best = {}
    for row in csv.DictReader(io.StringIO(text)):
        sid = (row.get("station") or "").strip()
        metar = row.get("metar") or ""
        try:
            lat, lon = float(row["lat"]), float(row["lon"])
            valid = datetime.strptime(row["valid"], "%Y-%m-%d %H:%M")
        except (KeyError, TypeError, ValueError):
            continue
        if not sid or " SPECI " in f" {metar} ":
            continue
        off = abs((valid.hour * 60 + valid.minute) - 12 * 60)
        prev = best.get(sid)
        if prev is None or off < prev[0]:
            best[sid] = (off, sid, lat, lon, metar, valid)
    out = []
    for off, sid, lat, lon, metar, valid in best.values():
        v, trace = read_24h(metar)
        out.append(dict(id=sid, lat=round(lat, 4), lon=round(lon, 4),
                        pcpn=v, trace=trace, time=valid.strftime("%H%MZ")))
    return out


def fetch_day(day=None, force=False, timeout=120):
    """Every US ASOS 24-hour amount ending 12Z on `day` (a date or
    'YYYY-MM-DD'; default today UTC). Reports whose amount cannot be known
    come back with pcpn None, so a chart can leave them out rather than draw
    them dry. A failed fetch falls back to a stale cache, else raises."""
    if day is None:
        day = datetime.now(timezone.utc).date()
    elif isinstance(day, datetime):
        day = day.date()
    elif not isinstance(day, date):
        day = datetime.strptime(str(day)[:10], "%Y-%m-%d").date()
    if not force:
        hit = _cache_read(day)
        if hit is not None:
            return hit
    t = datetime(day.year, day.month, day.day, 12)
    params = [("network", f"{s}_ASOS") for s in STATES] + [
        ("data", "metar"), ("tz", "Etc/UTC"), ("format", "onlycomma"),
        ("latlon", "yes"), ("missing", "M"), ("report_type", "3"),
        ("sts", (t - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%MZ")),
        ("ets", (t + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%MZ"))]
    try:
        r = requests.get(IEM_ASOS, params=params, headers=HEADERS,
                         timeout=timeout)
        r.raise_for_status()
        reps = parse_csv(r.text)
    except Exception:                                      # noqa: BLE001
        try:
            with open(_cache_path(day), "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            raise
    if reps:
        _cache_write(day, reps)
    return reps


def combined(force=False):
    """(report date, reports) for the newest full CoCoRaHS morning with the
    airports' 24 hours to 12Z that same date folded in. Every report carries
    `net` ('cocorahs' | 'asos'), and the neighbor check (fb_cocorahs.
    buddy_check) is run over the two networks together, so an airport can
    vouch for a volunteer and the other way round. ASOS failing leaves the
    CoCoRaHS reports alone: one network is still a map."""
    import fb_cocorahs
    day, reps = fb_cocorahs.latest_day(force=force)
    out = [dict(r, net="cocorahs") for r in reps]
    try:
        out += [dict(r, net="asos", name=r["id"])
                for r in fetch_day(day, force=force)
                if r.get("pcpn") is not None]
    except Exception as e:                                 # noqa: BLE001
        log.warning("ASOS 24-h amounts unavailable (%s); CoCoRaHS only", e)
    fb_cocorahs.buddy_check(out)
    return day, out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="ASOS 24-h precip at 12Z")
    ap.add_argument("date", nargs="?")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    reps = fetch_day(a.date, force=a.force)
    known = [r for r in reps if r["pcpn"] is not None]
    print(f"{len(reps)} stations, {len(known)} with an amount, "
          f"{sum(r['pcpn'] > 0 for r in known)} wet, "
          f"{sum(r['trace'] for r in reps)} trace")
    for r in sorted(known, key=lambda r: -r["pcpn"])[:8]:
        print(f"  {r['pcpn']:5.2f}  {r['id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
