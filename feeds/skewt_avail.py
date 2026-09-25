"""Which radiosonde sites actually have a sounding at a given synoptic cycle.

This used to be a question nobody had to ask. The whole US network went up at
00Z and 12Z, so a map of the network WAS a map of what you could plot. It is
not any more. Over a sampled week:

    Glasgow, Spokane, Great Falls        06Z and 18Z only
    Albuquerque, Amarillo, Rapid City,   00Z and 18Z
      Omaha, Salt Lake, Boise, Elko,
      Grand Junction, Midland, Medford
    Jacksonville, Las Vegas              12Z and 18Z
    Cape Canaveral                       00Z only
    the classic tier (Norman, Peachtree  00Z and 12Z
      City, Birmingham, Buffalo...)

Draw all ~130 dots for every hour and most of them are a dead click. So the
Skew-T map picker asks this module what flew, and dims the rest.

The two listings below are the same feeds skewt.py fetches profiles from,
asked what they HAVE rather than for a profile:

  * SPC's per-cycle sounding page embeds an image map with one entry per
    station that has a file, so the page listing IS the availability. ~9 KB.
  * IEM's raob webservice returns every profile it holds for a timestamp when
    you omit the station. Fatter, but it is the only one of the two that files
    Alaska, Hawaii and Puerto Rico.

One request each answers for the whole network, which is what makes this cheap
enough to run when a dialog opens.

This is a separate module from skewt.py on purpose: sector_map.py needs it, and
importing skewt.py drags in matplotlib, MetPy and SHARPpy for what is three
HTTP calls and a set intersection.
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
import datetime
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

try:
    import skewt_raob_sites
    RAOB_SITES = skewt_raob_sites.RAOB_SITES
except Exception as _e:                                   # noqa: BLE001
    skewt_raob_sites = None
    RAOB_SITES = {}

logger = logging.getLogger(__name__)

UA = {"User-Agent": "FrostByte/1.0 (skewt)"}
TTL = 1800.0                   # seconds; a past cycle's roster stops changing
_LOCK = threading.Lock()
_CACHE = {}                    # 'YYYYmmddHH' -> (fetched_at, frozenset, source)


def resolve_cycle(hour, now=None):
    """The most recent synoptic cycle at `hour` (an int, or '12Z'), as an aware
    UTC datetime: today's if it has already happened, yesterday's if not.

    The same rule skewt.generate_skewt_plot applies to an observed request,
    kept in one place so the picker and the plot can't disagree about which
    balloon "12Z" means at 07Z in the morning."""
    if isinstance(hour, str):
        hour = int(hour.strip().upper().rstrip("Z") or 0)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cycle = now.replace(hour=int(hour) % 24, minute=0, second=0, microsecond=0)
    if cycle > now:
        cycle -= datetime.timedelta(days=1)
    return cycle


def spc_cycle_listing(cycle):
    """The SPC ids with a sounding filed at `cycle`."""
    resp = requests.get(
        f"https://www.spc.noaa.gov/exper/soundings/{cycle:%y%m%d%H}_OBS/",
        headers=UA, timeout=15)
    resp.raise_for_status()
    return set(re.findall(r'show_soundings\("([A-Za-z0-9_]+)"\)', resp.text))


def iem_cycle_listing(cycle):
    """The ICAOs IEM holds a profile for at `cycle`."""
    resp = requests.get(
        "https://mesonet.agron.iastate.edu/json/raob.py",
        params={"ts": f"{cycle:%Y-%m-%dT%H:%M:%S}Z"}, headers=UA, timeout=45)
    resp.raise_for_status()
    return {p.get("station") for p in (resp.json() or {}).get("profiles", [])
            if p.get("station")}


def scheduled_availability(cycle):
    """Station codes whose SURVEYED launch schedule includes this cycle's hour.

    The offline answer: a snapshot of who was flying when skewt_raob_sites.py
    was last regenerated, not what is on the wire now. Right about the shape of
    the network, capable of being wrong about one particular balloon."""
    hour = cycle.hour if hasattr(cycle, "hour") else int(cycle)
    return {code for code, row in RAOB_SITES.items()
            if row[6] and hour in {int(h) for h in row[6].split("/")}}


def _rosters(code):
    """The cycle rosters that carry this site: a subset of {'S', 'I'}.

    Empty for the Wyoming-only sites, which is most of Alaska, the Pacific,
    Canada and Mexico — Wyoming publishes no roster at all, so nothing here can
    tell whether Hilo went up and the surveyed timetable has to answer. The
    table records this per site rather than guessing from the ICAO: a prefix
    test looks right (K and P are the US blocks) and quietly marks the entire
    Alaskan and Pacific network as permanently grounded, because IEM's RAOB
    ingest carries only a handful of it."""
    return (skewt_raob_sites.cycle_rosters(code)
            if skewt_raob_sites is not None else set())


def observed_availability(cycle, use_cache=True):
    """(codes, source) — the radiosonde sites with a sounding at `cycle`.

    `source` is 'live' when a feed answered and 'schedule' when none did and
    the surveyed timetable had to stand in. Anything showing this to a user
    should say which, because the second can be wrong about a specific balloon
    in a way the first cannot.

    Both feeds are asked at once and their answers unioned — SPC is the fast
    one and carries a little of Canada and Mexico, IEM is the one that files
    Alaska, Hawaii and Puerto Rico. Sites neither can see fall back to their
    schedule rather than being reported as grounded."""
    if not RAOB_SITES:
        return set(), "schedule"
    key = f"{cycle:%Y%m%d%H}"
    if use_cache:
        with _LOCK:
            hit = _CACHE.get(key)
        if hit and (time.time() - hit[0]) < TTL:
            return set(hit[1]), hit[2]

    lookups = ((spc_cycle_listing, "S", skewt_raob_sites.by_spc_id()),
               (iem_cycle_listing, "I", skewt_raob_sites.by_icao()))
    codes, answered = set(), set()
    with ThreadPoolExecutor(2) as pool:
        jobs = [(pool.submit(fn, cycle), name, table)
                for fn, name, table in lookups]
        for job, name, table in jobs:
            try:
                ids = job.result()
            except Exception as e:                        # noqa: BLE001
                logger.info(f"availability: {name} {cycle:%Y-%m-%d %HZ} "
                            f"unavailable ({type(e).__name__}: {e})")
                continue
            answered.add(name)
            codes |= {table[i] for i in ids if i in table}

    if not answered:
        return scheduled_availability(cycle), "schedule"

    # A site is only reported as grounded by a roster that both covers it and
    # actually replied. If IEM is down, Alaska reverts to its timetable instead
    # of vanishing off the map on the strength of SPC's silence about a region
    # SPC has never carried.
    codes |= {c for c in scheduled_availability(cycle)
              if not (_rosters(c) & answered)}
    logger.info(f"availability: {len(codes)} sites at {cycle:%Y-%m-%d %HZ}")
    with _LOCK:
        _CACHE[key] = (time.time(), frozenset(codes), "live")
    return codes, "live"


if __name__ == "__main__":
    import sys
    hours = sys.argv[1:] or ["00", "06", "12", "18"]
    for h in hours:
        c = resolve_cycle(h)
        got, src = observed_availability(c)
        sched = scheduled_availability(c)
        print(f"{c:%Y-%m-%d %HZ}  {len(got)} sites ({src})")
        print("   " + " ".join(sorted(got)))
        if src == "live":
            missed = sorted(sched - got)
            extra = sorted(got - sched)
            if missed:
                print(f"   scheduled but silent: {' '.join(missed)}")
            if extra:
                print(f"   flew off-schedule:    {' '.join(extra)}")
