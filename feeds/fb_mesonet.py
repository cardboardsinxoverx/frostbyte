#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Surface stations that are not METARs, as the surface analysis wants them.

WHY THIS EXISTS
    The surface analysis folds two networks into its grids: METARs over land
    and NDBC buoys over water (weather_maps.ingest_surface_obs). METARs sit at
    airports, and between airports across the Plains, the Intermountain West
    and most of the Southeast there are 50 to 100 km of nothing. The gaps are
    exactly where a sea breeze, an outflow boundary or a cold pool
    lives. Outside the US it is thinner still: the AWC cache carries the
    world's aviation stations, not its synoptic ones.

    IEM's current-conditions table fills a good part of both gaps, in one
    keyless request:

      HADS   NWS Hydrometeorological Automated Data System platforms: river
             and rain gauges, RAWS and other DCP sites that carry an air
             temperature. About 5,000 temperatures an hour across the US.
      RWIS   State DOT road-weather stations, about 2,000. Sited on roads,
             which is what they measure; the QC is there to catch the ones
             reading the pavement instead of the air.
      SYNOP  WMO synoptic stations (IEM's WMO BUFR feed), about 4,000 an
             hour, mostly Europe, with a proper sea-level pressure.
      USCRN, SCAN, ISUSM
             Climate Reference Network, NRCS soil-climate and Iowa State
             ag stations: few, but very well sited.

    What it leaves out, on purpose:
      *_ASOS   the METARs again, already in the analysis from AWC
      *_COOP   once-a-day readings, not current conditions
      school and TV networks (KCCI, KELO, ...): rooftop siting

WHAT COMES BACK
    The engine's obs dict shape (see weather_maps.fetch_metar_obs), so the
    shared QC and Cressman code consume these unchanged:

        id, lat, lon, age_h, atmp_f, dewp_f, pres, wdir, wspd_kt, gust_kt,
        net ('HADS' | 'RWIS' | 'SYNOP' | 'USCRN' | 'SCAN' | 'ISUSM'), name

    `pres` is sea-level pressure in hPa and only SYNOP carries one: the other
    networks report station pressure or none at all, and a reduction made
    here would be a guess the pressure analysis would then contour.

    Wind is carried for SYNOP and RWIS only. Most HADS anemometers are gauge
    or fire-weather masts at whatever height the platform allowed, and a
    field of 0 kt barbs from sheltered sensors would be information the
    viewer reads as calm. Wind is never assimilated in any case; the surface
    blend keeps its model wind, as it does with the METARs.

COST
    The table is the whole of IEM's current conditions: about 47,000 stations
    and 50 MB of JSON, 30 to 60 seconds to arrive. It is fetched at most once
    every CACHE_TTL_S across every process on the machine (a lock serializes
    the lanes, the loser reads what the winner wrote) and kept on disk in the
    compact form below, about 1.5 MB.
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
import json
import time
import logging
import threading
from datetime import datetime, timezone

import requests

log = logging.getLogger("fb_mesonet")

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "mesonet")
except Exception:                                          # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "mesonet")

HEADERS = {"User-Agent": "FrostByte-mesonet/1.0 (weather analysis)"}
IEM_CURRENTS = "https://mesonet.agron.iastate.edu/api/1/currents.json"

CACHE_TTL_S = 1200.0       # the stations report hourly; twenty minutes is fresh
STALE_OK_S = 5400.0        # a failed fetch may fall back this far
FETCH_TIMEOUT_S = 150
# ...and a WALL CLOCK on the whole download. The timeout above is per read:
# a server trickling 50 MB at a megabyte a second passes it every time and
# held a globe build 50 s before the connection broke anyway (2026-10-01,
# twice in a row). Past this many seconds the pass gives up and the stale
# table stands in, as it does for any other failure. FB_MESONET_WALL_S.
FETCH_WALL_S = float(os.environ.get("FB_MESONET_WALL_S", "") or 45.0)
# ...and how long a caller WAITS on a fetch someone else already has in
# flight (the globe's warm-up thread, another lane) before drawing with the
# table on disk. A chart that arrives at the obs pass with the pull still
# crawling used to sit out the whole wall clock behind it (2026-10-01: a
# 48 s globe build, 45 of them waiting on IEM). The pull goes on; whoever
# asks next finds its answer. FB_MESONET_WAIT_S.
WAIT_S = float(os.environ.get("FB_MESONET_WAIT_S", "") or 20.0)

# What each network is called on a chart's source line and in a globe
# station's detail window.
NET_LABEL = {
    "HADS": "NWS HADS platform",
    "RWIS": "DOT road-weather station",
    "SYNOP": "WMO synoptic station",
    "USCRN": "Climate Reference Network",
    "SCAN": "NRCS soil-climate station",
    "ISUSM": "Iowa State ag station",
}
# Preference when two networks put a station on the same spot.
_RANK = {"SYNOP": 0, "USCRN": 1, "SCAN": 2, "ISUSM": 3, "RWIS": 4, "HADS": 5}
_WIND_NETS = ("SYNOP", "RWIS")

# A synoptic station whose station pressure is under this sits above about
# 1000 m, where a sea-level reduction is mostly a statement about the
# reduction formula. Same ceiling the METAR pass applies by elevation.
_MSLP_MIN_STATION_HPA = 900.0

_memo = {"t": 0.0, "recs": None}
_memo_lock = threading.Lock()


def network_of(iem_network):
    """IEM network id -> our class, or None for a network left out."""
    n = str(iem_network or "")
    if n.endswith("_DCP"):
        return "HADS"
    if n.endswith("_RWIS"):
        return "RWIS"
    if n == "WMO_BUFR_SRF":
        return "SYNOP"
    if n in ("USCRN", "SCAN", "ISUSM"):
        return n
    return None


def _num(v, lo, hi):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if lo <= f <= hi and f == f else None


def _epoch(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def compact(rows):
    """IEM rows -> compact records, one per station spot.

    Kept: the networks `network_of` names, with a position, a time, and at
    least a temperature or a dewpoint. Two networks at the same spot (to
    about a kilometer) keep the better-ranked one.
    """
    best = {}
    for x in rows:
        net = network_of(x.get("network"))
        if net is None:
            continue
        lat = _num(x.get("lat"), -90, 90)
        lon = _num(x.get("lon"), -180, 180)
        ts = _epoch(x.get("utc_valid"))
        if lat is None or lon is None or ts is None:
            continue
        t = _num(x.get("tmpf"), -80, 130)
        d = _num(x.get("dwpf"), -90, 90)
        if t is None and d is None:
            continue
        rec = {"id": str(x.get("station") or "")[:16], "net": net,
               "name": str(x.get("name") or "")[:40],
               "lat": round(lat, 4), "lon": round(lon, 4), "ts": ts,
               "t": t, "d": d}
        if net == "SYNOP":
            sp = _num(x.get("pres"), 300, 1090)
            mslp = _num(x.get("mslp"), 870, 1090)
            if mslp is not None and (sp is None or sp >= _MSLP_MIN_STATION_HPA):
                rec["p"] = mslp
        if net in _WIND_NETS:
            rec["wd"] = _num(x.get("drct"), 0, 360)
            # IEM's currents carry knots in `sknt` and `gust` for every
            # network, whatever the station reported in.
            rec["ws"] = _num(x.get("sknt"), 0, 200)
            rec["wg"] = _num(x.get("gust"), 0, 250)
        key = (round(lat, 2), round(lon, 2))
        prev = best.get(key)
        if (prev is None or _RANK[net] < _RANK[prev["net"]]
                or (net == prev["net"] and ts > prev["ts"])):
            best[key] = rec
    return list(best.values())


# ===========================================================================
# CACHE
# ===========================================================================
def _cache_path():
    return os.path.join(CACHE_DIR, "currents.json")


def _read_disk(max_age_s):
    path = _cache_path()
    try:
        if time.time() - os.path.getmtime(path) > max_age_s:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_disk(recs):
    path = _cache_path()
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(recs, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        pass


class _MachineLock:
    """One fetch at a time across processes. Several lanes build surface
    charts in the same minute, and each one pulling 50 MB from IEM would be
    rude to IEM and slow for all of them. Where file locking is unavailable
    this degrades to no lock, which is only wasteful.

    `wait_s` bounds the wait for a holder: past it `held` is False and the
    caller draws with what is on disk rather than sit behind the pull."""

    def __init__(self, wait_s=None):
        self._f = None
        self.held = True
        self._wait = wait_s

    def __enter__(self):
        try:
            import fcntl
            os.makedirs(CACHE_DIR, exist_ok=True)
            self._f = open(os.path.join(CACHE_DIR, ".fetch.lock"), "a+")
            if self._wait is None:
                fcntl.flock(self._f, fcntl.LOCK_EX)
                return self
            deadline = time.time() + float(self._wait)
            while True:
                try:
                    fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except BlockingIOError:
                    if time.time() >= deadline:
                        self.held = False
                        self._f.close()
                        self._f = None
                        return self
                    time.sleep(0.25)
        except Exception:                                  # noqa: BLE001
            self._f = None
        return self

    def __exit__(self, *exc):
        if self._f is not None:
            try:
                import fcntl
                fcntl.flock(self._f, fcntl.LOCK_UN)
                self._f.close()
            except Exception:                              # noqa: BLE001
                pass
        return False


def _download(url, wall_s):
    """The currents table as parsed JSON, or a TimeoutError once `wall_s`
    seconds have gone by -- read in chunks so the clock can be looked at."""
    t0 = time.time()
    buf = bytearray()
    with requests.get(url, headers=HEADERS, stream=True,
                      timeout=(20, FETCH_TIMEOUT_S)) as r:
        r.raise_for_status()
        for chunk in r.iter_content(1 << 16):
            buf += chunk
            if time.time() - t0 > wall_s:
                raise TimeoutError("%.0f MB in %.0f s; giving this pass up"
                                   % (len(buf) / 1e6, wall_s))
    return json.loads(bytes(buf))


def currents(force=False, wait_s=None):
    """Every compact record, fresh within CACHE_TTL_S. [] when IEM cannot be
    reached and nothing usable is cached: the analysis then runs on METARs
    and buoys exactly as before.

    A fetch already in flight -- this process's warm-up thread, or another
    lane holding the machine lock -- is waited on for `wait_s` (WAIT_S),
    then the table on disk stands in for this pass."""
    now = time.time()
    wait_s = WAIT_S if wait_s is None else float(wait_s)
    if not _memo_lock.acquire(timeout=wait_s):
        recs = _read_disk(STALE_OK_S) or []
        log.info("IEM currents: a pull is still in flight after %.0f s; "
                 "%d stations from the cache this pass", wait_s, len(recs))
        return recs
    try:
        if (not force and _memo["recs"] is not None
                and now - _memo["t"] < CACHE_TTL_S):
            return _memo["recs"]
        recs = None if force else _read_disk(CACHE_TTL_S)
        if recs is None:
            with _MachineLock(wait_s) as lock:
                recs = None if force else _read_disk(CACHE_TTL_S)
                if recs is None and not lock.held:
                    recs = _read_disk(STALE_OK_S) or []
                    log.info("IEM currents: another process is pulling the "
                             "table; %d stations from the cache this pass",
                             len(recs))
                    return recs
                if recs is None:
                    try:
                        recs = compact(_download(IEM_CURRENTS, FETCH_WALL_S)
                                       .get("data") or [])
                        _write_disk(recs)
                        log.info("IEM currents: %d non-METAR stations", len(recs))
                    except Exception as e:                 # noqa: BLE001
                        recs = _read_disk(STALE_OK_S) or []
                        log.warning("IEM currents fetch failed (%s); %d "
                                    "stations from the cache", e, len(recs))
        _memo["t"], _memo["recs"] = time.time(), recs
        return recs
    finally:
        _memo_lock.release()


def fetch_obs(extent=None, max_age_h=1.5, nets=None):
    """Mesonet obs inside `extent` (lon_min, lon_max, lat_min, lat_max, the
    engine's order and -180..180 convention), no older than `max_age_h`, in
    the engine's obs dict shape. `nets` limits the networks (default all)."""
    now = time.time()
    out = []
    for r in currents():
        if nets is not None and r["net"] not in nets:
            continue
        if extent is not None:
            w, e, s, n = extent
            if not (w <= r["lon"] <= e and s <= r["lat"] <= n):
                continue
        age_h = (now - r["ts"]) / 3600.0
        if age_h > max_age_h or age_h < -0.5:
            continue
        out.append({
            "id": r["id"], "name": r.get("name") or "", "net": r["net"],
            "lat": r["lat"], "lon": r["lon"], "age_h": age_h,
            "atmp_f": r.get("t"), "dewp_f": r.get("d"), "pres": r.get("p"),
            "wdir": r.get("wd"), "wspd_kt": r.get("ws"),
            "gust_kt": r.get("wg"),
        })
    return out


def drop_near(obs, others, km=3.0):
    """`obs` without any station within `km` of one in `others`: the METAR
    at the same airfield, reporting the same air, must not count twice in the
    analysis or be drawn twice on the map. Returns a new list."""
    if not obs or not others:
        return list(obs or [])
    import numpy as np
    from scipy.spatial import cKDTree

    def xyz(lst):
        la = np.radians([o["lat"] for o in lst])
        lo = np.radians([o["lon"] for o in lst])
        return np.column_stack([np.cos(la) * np.cos(lo),
                                np.cos(la) * np.sin(lo), np.sin(la)])
    tree = cKDTree(xyz(others))
    d, _ = tree.query(xyz(obs), k=1)
    chord = 2.0 * np.sin(km / 6371.0 / 2.0)
    return [o for o, dd in zip(obs, d) if dd > chord]


def main(argv=None):
    import argparse
    import collections
    ap = argparse.ArgumentParser(description="IEM non-METAR surface stations")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--extent", type=float, nargs=4,
                    metavar=("W", "E", "S", "N"))
    a = ap.parse_args(argv)
    if a.force:
        currents(force=True)
    obs = fetch_obs(a.extent)
    c = collections.Counter(o["net"] for o in obs)
    print(f"{len(obs)} stations: " + ", ".join(f"{k} {v}" for k, v in
                                              c.most_common()))
    print(f"  temperature {sum(o['atmp_f'] is not None for o in obs)}, "
          f"dewpoint {sum(o['dewp_f'] is not None for o in obs)}, "
          f"MSLP {sum(o['pres'] is not None for o in obs)}, "
          f"wind {sum(o['wspd_kt'] is not None for o in obs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
