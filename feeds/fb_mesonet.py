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
    IEM's whole current-conditions table is about 47,000 stations and 54 MB
    of JSON, served uncompressed at well under a megabyte a second: 30 s on
    a good day and, on 2026-10-01, 45 s to get 22 MB of it before the pass
    gave up -- for every surface chart, all afternoon, with nothing to show.
    A request for ONE network answers in under a second, so the table is
    pulled a network at a time (pull: the DCP and RWIS network of each
    state, province and country, plus the fixed few; a few side by side)
    and published as it grows. A network that fails keeps its last answer
    while that answer is young enough to draw with.

    NO CHART WAITS FOR IT. The pull runs in a process of its own
    (`fb_mesonet.py --pull`, started by whichever chart first finds the
    table older than CACHE_TTL_S and held to one at a time by a machine
    lock); the chart draws with the table on disk, and the next chart finds
    the fresh one. Only a chart that finds NOTHING usable on disk waits, up
    to WAIT_S, for the pull to publish its first networks.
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
import sys
import json
import time
import logging
import threading
import subprocess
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
STALE_OK_S = 5400.0        # a table (or one network's answer) may stand in this far
MEMO_S = 60.0              # how long a process trusts its own last read of the table
FETCH_TIMEOUT_S = 150      # per read, inside one request
# A WALL CLOCK on the whole pull, and one on each network's request. The pull
# is a background process now, so the wall is generous: it is there so a
# server that trickles cannot hold the lock for ever. FB_MESONET_WALL_S.
FETCH_WALL_S = float(os.environ.get("FB_MESONET_WALL_S", "") or 240.0)
NET_WALL_S = 60.0          # one network (WMO_BUFR_SRF is the big one, ~6 MB)
PULL_THREADS = 4           # requests side by side
RECENT_MIN = 120           # IEM leaves older obs out; fetch_obs keeps 90 min
KICK_MIN_S = 90.0          # a new background pull at most this often
# ...and how long a caller that finds NOTHING usable on disk waits for the
# pull it just started (or someone else's) to publish something. A caller
# with a table on disk never waits. FB_MESONET_WAIT_S.
WAIT_S = float(os.environ.get("FB_MESONET_WAIT_S", "") or 20.0)
NETWORKS_URL = "https://mesonet.agron.iastate.edu/api/1/networks.json"
NETWORKS_TTL_S = 86400.0   # the list of networks, kept a day
FIXED_NETWORKS = ("WMO_BUFR_SRF", "USCRN", "SCAN", "ISUSM")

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
    return _dedupe(_records(rows))


def _records(rows):
    """IEM rows -> compact records, every one kept (see compact)."""
    out = []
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
        out.append(rec)
    return out


def _dedupe(recs):
    """One record per station spot (to about a kilometer): the better-ranked
    network, else the newer report."""
    best = {}
    for rec in recs:
        key = (round(rec["lat"], 2), round(rec["lon"], 2))
        prev = best.get(key)
        net, ts = rec["net"], rec["ts"]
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
    """One request's JSON, or a TimeoutError once `wall_s` seconds have gone
    by -- read in chunks so the clock can be looked at."""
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


# ===========================================================================
# THE PULL: a network at a time, in a process of its own
# ===========================================================================
def _networks_path():
    return os.path.join(CACHE_DIR, "networks.json")


def _by_network_path():
    return os.path.join(CACHE_DIR, "by_network.json")


def _status_path():
    return os.path.join(CACHE_DIR, "last_pull.json")


def network_ids(force=False):
    """Every IEM network this feed pulls: the DCP (HADS) and RWIS network of
    each state, province and country, plus FIXED_NETWORKS -- from IEM's
    network list, kept a day. The last list on disk when IEM will not give
    one; FIXED_NETWORKS alone when there has never been one."""
    path = _networks_path()
    ids = None
    try:
        if not force and time.time() - os.path.getmtime(path) < NETWORKS_TTL_S:
            with open(path, "r", encoding="utf-8") as f:
                ids = json.load(f)
    except (OSError, ValueError):
        ids = None
    if isinstance(ids, list) and ids:
        return [str(i) for i in ids]
    try:
        r = requests.get(NETWORKS_URL, headers=HEADERS, timeout=(20, 60))
        r.raise_for_status()
        rows = (r.json() or {}).get("data") or []
        ids = sorted({str(x.get("id")) for x in rows
                      if network_of(x.get("id")) is not None}
                     | set(FIXED_NETWORKS))
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            tmp = path + ".%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ids, f)
            os.replace(tmp, path)
        except OSError:
            pass
        return ids
    except Exception as e:                                 # noqa: BLE001
        log.warning("IEM networks list not fetched (%s)", e)
    try:
        with open(path, "r", encoding="utf-8") as f:
            ids = json.load(f)
        if isinstance(ids, list) and ids:
            return [str(i) for i in ids]
    except (OSError, ValueError):
        pass
    return list(FIXED_NETWORKS)


def _network_url(net):
    return "%s?network=%s&minutes=%d" % (IEM_CURRENTS, net, RECENT_MIN)


def _pull_network(net, wall_s=None):
    """One network's current obs as compact records."""
    rows = _download(_network_url(net),
                     NET_WALL_S if wall_s is None else wall_s).get("data") or []
    return _records(rows)


def _read_by_network():
    try:
        with open(_by_network_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _publish(table):
    """Write the per-network table and the deduplicated union the readers
    use (currents.json)."""
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _by_network_path()
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(table, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        pass
    recs = []
    for v in table.values():
        recs.extend(v.get("recs") or [])
    _write_disk(_dedupe(recs))


def pull(nets=None, threads=None, wall_s=None, publish_every_s=3.0):
    """Pull every network, a few side by side, and publish the union as it
    grows so a chart waiting on an empty cache gets something early. A
    network that fails keeps its previous answer while that is younger than
    STALE_OK_S. Returns (pulled, failed). The caller holds the machine
    lock."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    nets = list(nets if nets is not None else network_ids())
    # The big one first, so it rides under the small ones.
    nets.sort(key=lambda n: (n != "WMO_BUFR_SRF", n))
    wall_s = FETCH_WALL_S if wall_s is None else float(wall_s)
    t0 = time.time()
    table = {k: v for k, v in _read_by_network().items()
             if t0 - float((v or {}).get("t", 0)) < STALE_OK_S}
    pulled = failed = 0
    last_pub = 0.0

    def one(net):
        left = wall_s - (time.time() - t0)
        if left <= 0:
            raise TimeoutError("the pull's wall clock ran out")
        return _pull_network(net, min(NET_WALL_S, left))

    with ThreadPoolExecutor(max_workers=int(threads or PULL_THREADS)) as ex:
        futs = {ex.submit(one, n): n for n in nets}
        for fut in as_completed(futs):
            net = futs[fut]
            try:
                table[net] = {"t": time.time(), "recs": fut.result()}
                pulled += 1
            except Exception as e:                         # noqa: BLE001
                failed += 1
                log.info("IEM currents: %s not pulled (%s)", net, e)
            if time.time() - last_pub > publish_every_s:
                _publish(table)
                last_pub = time.time()
    _publish(table)
    n = sum(len(v.get("recs") or []) for v in table.values())
    secs = time.time() - t0
    log.info("IEM currents: %d of %d networks pulled in %.0f s; %d stations",
             pulled, len(nets), secs, n)
    try:
        with open(_status_path(), "w", encoding="utf-8") as f:
            json.dump({"at": time.time(), "pulled": pulled, "failed": failed,
                       "networks": len(nets), "secs": round(secs, 1),
                       "stations": n}, f)
    except OSError:
        pass
    return pulled, failed


def _kick_path():
    return os.path.join(CACHE_DIR, ".kicked")


def _kicked_recently():
    try:
        return time.time() - os.path.getmtime(_kick_path()) < KICK_MIN_S
    except OSError:
        return False


def _kick(force=False):
    """Start a background pull (`fb_mesonet.py --pull`) unless one was started
    within KICK_MIN_S. The pull takes the machine lock itself and leaves at
    once if another holds it. Never under pytest. True when started."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    if not force and _kicked_recently():
        return False
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(_kick_path(), "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    try:
        kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True}
        if os.name == "nt":
            kw["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                   | getattr(subprocess,
                                             "CREATE_NEW_PROCESS_GROUP", 0))
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "--pull"],
                         **kw)
        log.info("IEM currents: refreshing the table in the background")
        return True
    except Exception as e:                                 # noqa: BLE001
        log.warning("IEM currents: background pull not started (%s)", e)
        return False


def _wait_for_table(wait_s):
    """The table on disk, polled for up to `wait_s`; None when none came."""
    deadline = time.time() + max(0.0, float(wait_s))
    while True:
        recs = _read_disk(STALE_OK_S)
        if recs is not None or time.time() >= deadline:
            return recs
        time.sleep(0.5)


def currents(force=False, wait_s=None):
    """Every compact record from the table on disk. [] when IEM cannot be
    reached and nothing usable is cached: the analysis then runs on METARs
    and buoys exactly as before.

    A table older than CACHE_TTL_S is handed back as it is and refreshed in
    the background (_kick); the next caller finds the fresh one. A caller
    that finds NOTHING younger than STALE_OK_S waits up to `wait_s` (WAIT_S)
    for the pull to publish its first networks. `force` pulls here and now,
    in this process (the CLI's --force)."""
    now = time.time()
    wait_s = WAIT_S if wait_s is None else float(wait_s)
    if not _memo_lock.acquire(timeout=wait_s):
        recs = _read_disk(STALE_OK_S) or []
        log.info("IEM currents: a pull is still in flight after %.0f s; "
                 "%d stations from the cache this pass", wait_s, len(recs))
        return recs
    try:
        if (not force and _memo["recs"] is not None
                and now - _memo["t"] < MEMO_S):
            return _memo["recs"]
        recs = None if force else _read_disk(CACHE_TTL_S)
        if recs is None and force:
            with _MachineLock(wait_s) as lock:
                if lock.held:
                    pull()
                else:
                    log.info("IEM currents: another process is pulling the "
                             "table; reading what it has published")
            recs = _read_disk(STALE_OK_S) or []
        elif recs is None:
            recs = _read_disk(STALE_OK_S)
            if recs is not None:
                try:
                    age = (now - os.path.getmtime(_cache_path())) / 60.0
                except OSError:
                    age = 0.0
                if _kick():
                    log.info("IEM currents: the table is %.0f min old; "
                             "%d stations from it this pass", age, len(recs))
            else:
                _kick()
                recs = _wait_for_table(wait_s)
                if recs is None:
                    recs = []
                    log.warning("IEM currents: nothing usable on disk and "
                                "no pull landed in %.0f s; this pass runs "
                                "without mesonets", wait_s)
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
    ap.add_argument("--force", action="store_true",
                    help="pull the table here and now, then report")
    ap.add_argument("--pull", action="store_true",
                    help="the background pull: take the machine lock, pull "
                         "every network, publish, exit (silent)")
    ap.add_argument("--extent", type=float, nargs=4,
                    metavar=("W", "E", "S", "N"))
    a = ap.parse_args(argv)
    if a.pull:
        with _MachineLock(wait_s=0) as lock:
            if not lock.held:
                return 0
            pulled, _failed = pull()
        return 0 if pulled else 1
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
