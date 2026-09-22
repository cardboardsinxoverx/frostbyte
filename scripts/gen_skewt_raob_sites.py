"""Build skewt_raob_sites.py — the OBSERVED (radiosonde) network for skewt.py.

skewt.py used to carry a hand-typed STATIONS dict that was mostly major
airports: HOU, LAX, ORD, DFW, MIA... None of those launch a balloon, so the
Skew-T map picker was offering sites that could never answer an observed
request, while the sites that actually do launch (UNR, OKX, MHX, GYX, BMX,
EPZ, DNR...) were missing or filed under the wrong code. This script rebuilds
that table from the identifiers the data sources themselves use.

Identity and coordinates come from SHARPpy's datasources/spc_ua.csv — SPC's own
upper-air station table, which is where skewt.py's primary observed feed
(https://www.spc.noaa.gov/exper/soundings/) gets its file names. Liveness is
then decided from real traffic, because the NWS network has been pruned and
re-timed repeatedly: a site is kept only if it was actually seen in the sample
window on one of

  * SPC's per-cycle sounding pages     (CONUS + a little of Canada/Mexico)
  * IEM's bulk RAOB webservice         (US incl. Alaska/Hawaii/Puerto Rico)
  * the University of Wyoming archive  (global; the only source for the
                                        Pacific, most of Canada and Mexico)

The same sample also records WHICH synoptic cycles each site launched at. That
is no longer 00Z/12Z everywhere — Glasgow, Spokane and Great Falls are on
06Z/18Z, a whole tier of western sites is 00Z/18Z, and a few are once a day —
so the map picker needs it to know what to draw for a given hour. It is only a
fallback: skewt.observed_availability() asks the live feeds first.

Run from anywhere; writes <repo>/skewt_raob_sites.py. Takes a few minutes,
almost all of it waiting on Wyoming.
"""
import csv
import datetime
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import requests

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

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPC_UA = os.path.join(HERE, "SHARPpy", "datasources", "spc_ua.csv")
OUT = _fb_sources.source("skewt_raob_sites")
# Wyoming answers in tens of seconds and has to be asked once per station per
# cycle, so it dominates the runtime — roughly half an hour of the run is spent
# waiting on it, against about three minutes for everything else. Its verdicts
# are also the most stable thing here: they decide whether a station exists at
# all, not what it did this morning. So they are cached, and `--reuse-wyoming`
# skips that phase entirely. Use it when iterating on the OUTPUT (the fields,
# the schedules, the BUFKIT ids); drop it when the question is whether some
# station has come back or gone away.
WYO_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "wyoming_survey_cache.json")

DAYS = 8                       # sample window for the liveness/cycle survey
WYO_DAYS = 3                   # ... shortened for Wyoming, which is slow
CYCLES = (0, 6, 12, 18)
UA = {"User-Agent": "FrostByte/1.0 (gen_skewt_raob_sites)"}

# Sites SPC's table lists that are NOT radiosondes and must never be offered as
# one: LMN is the Lamont 915 MHz profiler, and the ARM-NSA / numeric-only rows
# are duplicate WMO listings of a station already present under its ICAO.
NOT_A_RADIOSONDE = {"LMN"}

# SPC's table stops at North America, but Wyoming's archive is global and
# skewt.py already routes non-US ICAOs to it — the old station list even had a
# Perth entry, under the invented id "XTIH", which no feed has ever answered
# to. These are candidates for the picker's "Rest of world" frame: one anchor
# per continent, keyed by the real ICAO with the WMO number Wyoming actually
# indexes them by. Coordinates and place names come back from Wyoming itself,
# so a candidate that has stopped launching is simply dropped.
INTERNATIONAL = [
    # (icao, wmo, place)
    ("YPPH", "94610", "Perth, AU"),        ("YSSY", "94767", "Sydney, AU"),
    ("YBBN", "94578", "Brisbane, AU"),     ("YMHB", "94975", "Hobart, AU"),
    ("NZNV", "93844", "Invercargill, NZ"), ("NZWP", "93112", "Auckland, NZ"),
    ("EGYM", "03502", "Aberporth, UK"),    ("EGDR", "03808", "Camborne, UK"),
    ("EIDW", "03953", "Valentia, IE"),     ("LFPO", "07145", "Trappes, FR"),
    ("EDZE", "10410", "Essen, DE"),        ("LEMD", "08221", "Madrid, ES"),
    ("LIRE", "16245", "Pratica di Mare, IT"), ("ENBO", "01152", "Bodo, NO"),
    ("BIKF", "04018", "Keflavik, IS"),     ("UUEE", "27612", "Moscow, RU"),
    ("RJTD", "47646", "Tateno, JP"),       ("RJFK", "47827", "Kagoshima, JP"),
    ("ZBAA", "54511", "Beijing, CN"),      ("VHHH", "45004", "Hong Kong, CN"),
    ("VIDP", "42182", "New Delhi, IN"),    ("OTBD", "40430", "Doha, QA"),
    ("FAJS", "68368", "Johannesburg, ZA"), ("DNMM", "65201", "Lagos, NG"),
    ("SBBR", "83378", "Brasilia, BR"),     ("SAEZ", "87576", "Buenos Aires, AR"),
    ("SCEL", "85586", "Santiago, CL"),     ("SPIM", "84628", "Lima, PE"),
]


def _get(url, **kw):
    return requests.get(url, headers=UA, timeout=kw.pop("timeout", 30), **kw)


def sample_cycles():
    now = datetime.datetime.now(datetime.timezone.utc)
    out = []
    for d in range(DAYS):
        day = now - datetime.timedelta(days=d)
        for h in CYCLES:
            t = day.replace(hour=h, minute=0, second=0, microsecond=0)
            if t <= now:
                out.append(t)
    return out


def spc_survey(cycles):
    """{spc id: {hour: count}} from SPC's per-cycle sounding pages. The page
    carries an image map with one <area> per station that has a file, so the
    listing IS the availability."""
    def one(t):
        try:
            r = _get(f"https://www.spc.noaa.gov/exper/soundings/{t:%y%m%d%H}_OBS/")
            return t, set(re.findall(r'show_soundings\("([A-Za-z0-9_]+)"\)', r.text))
        except Exception:                                   # noqa: BLE001
            return t, None

    seen = {}
    with ThreadPoolExecutor(8) as ex:
        for t, ids in ex.map(one, cycles):
            if ids is None:
                print(f"  spc {t:%m-%d %HZ}: FAILED", file=sys.stderr)
                continue
            for i in ids:
                seen.setdefault(i, {}).setdefault(t.hour, 0)
                seen[i][t.hour] += 1
    print(f"  spc: {len(seen)} ids", file=sys.stderr)
    return seen


def iem_survey(cycles):
    """{ICAO: {hour: count}} from IEM's bulk RAOB feed (ts= with no station
    returns every profile it holds for that timestamp). Covers Alaska, Hawaii
    and Puerto Rico, which SPC does not."""
    def one(t):
        try:
            r = _get("https://mesonet.agron.iastate.edu/json/raob.py",
                     params={"ts": f"{t:%Y-%m-%dT%H:%M:%S}Z"}, timeout=120)
            return t, {p["station"] for p in r.json().get("profiles", [])}
        except Exception:                                   # noqa: BLE001
            return t, None

    seen = {}
    with ThreadPoolExecutor(4) as ex:
        for t, ids in ex.map(one, cycles):
            if ids is None:
                print(f"  iem {t:%m-%d %HZ}: FAILED", file=sys.stderr)
                continue
            for i in ids:
                seen.setdefault(i, {}).setdefault(t.hour, 0)
                seen[i][t.hour] += 1
    print(f"  iem: {len(seen)} ICAOs", file=sys.stderr)
    return seen


def wyoming_survey(probes, cycles):
    """{key: {hour: count}} for the stations SPC and IEM never mention.

    One request per station per cycle, and Wyoming is the slowest of the three
    feeds by an order of magnitude, so this runs on a SHORT window (the last
    WYO_DAYS days) over the leftovers only. `probes` is [(key, [ident, ...])]
    — Wyoming answers to the ICAO for some stations and only to the WMO number
    for others, so we walk the alternatives and stop at the first that talks."""
    short = [t for t in cycles
             if t >= max(cycles) - datetime.timedelta(days=WYO_DAYS)]

    def one(rec):
        key, idents = rec
        for ident in idents:
            hits = {}
            for t in short:
                try:
                    r = _get("https://weather.arcc.uwyo.edu/wsgi/sounding",
                             params={"id": ident, "type": "TEXT:LIST",
                                     "datetime": f"{t:%Y-%m-%d %H:%M:%S}"},
                             timeout=30)
                except Exception:                           # noqa: BLE001
                    continue
                if "<pre" in r.text.lower() and re.search(r"\d+\.\d", r.text):
                    hits[t.hour] = hits.get(t.hour, 0) + 1
            if hits:
                return key, hits
        return key, {}

    seen = {}
    with ThreadPoolExecutor(12) as ex:
        for key, hits in ex.map(one, probes):
            if hits:
                seen[key] = hits
    print(f"  wyoming: {len(seen)} of {len(probes)} sites answered over "
          f"{len(short)} cycles", file=sys.stderr)
    return seen, {t.hour: sum(1 for c in short if c.hour == t.hour)
                  for t in short}


def bufkit_ids():
    """The set of BUFKIT file ids on the newest mtarchive cycle that has any,
    unioned over the models. A radiosonde site is not automatically a BUFKIT
    site — KUNR, KOKX and KGYX have no model profile of their own — so skewt.py
    needs to know which ones it can ask for a forecast/analysis sounding
    directly and which have to borrow the nearest site.

    Note the two naming conventions in here: an airport's file is its ICAO
    (KTLH, KATL), but an NWS upper-air office's is the bare three-letter id
    (OUN, FFC, ILX). Guessing one form costs real profiles — the old station
    table asked for KOUN, which IEM answers with a 422, and routed Peachtree
    City to Atlanta's column because it assumed KFFC when the file it wanted
    was sitting there as FFC."""
    now = datetime.datetime.now(datetime.timezone.utc)
    for back in range(30):
        t = now - datetime.timedelta(hours=back)
        base = f"https://mtarchive.geol.iastate.edu/{t:%Y/%m/%d}/bufkit/{t:%H}/"
        got, seen_gfs = set(), False
        for sub, prefix in (("gfs", "gfs3"), ("nam", "nam"), ("nam4km", "nam4km"),
                            ("rap", "rap"), ("hrrr", "hrrr")):
            try:
                r = _get(base + sub + "/")
            except Exception:                               # noqa: BLE001
                continue
            if r.status_code != 200:
                continue
            ids = set(re.findall(rf'href="{prefix}_([^"]+)\.buf"', r.text))
            got |= ids
            seen_gfs |= bool(ids) and sub == "gfs"
        # Insist on the GFS listing, not merely a non-empty one. The RAP and
        # HRRR run hourly and the GFS every six, so an off-hour cycle answers
        # with the CAM sites alone — and the CAMs are CONUS. Accepting that
        # would quietly mark Anchorage, Hilo and San Juan as having no model
        # profile when the GFS writes one for all three.
        if seen_gfs:
            print(f"  bufkit: {len(got)} ids on {base}", file=sys.stderr)
            return {i.upper() for i in got}
    print("  bufkit: no listing answered", file=sys.stderr)
    return set()


def international_survey(cycles):
    """{icao: (lat, lon, place, wmo, cycles)} for the INTERNATIONAL anchors
    that are still launching. Coordinates come out of Wyoming's own reply
    rather than a table, so what lands here is what the feed will hand back."""
    short = [t for t in cycles
             if t >= max(cycles) - datetime.timedelta(days=WYO_DAYS)]
    sampled = {h: sum(1 for c in short if c.hour == h) for h in CYCLES}

    def one(rec):
        icao, wmo, place = rec
        for ident in (icao, wmo):
            hits, ll = {}, None
            for t in short:
                try:
                    r = _get("https://weather.arcc.uwyo.edu/wsgi/sounding",
                             params={"id": ident, "type": "TEXT:LIST",
                                     "datetime": f"{t:%Y-%m-%d %H:%M:%S}"},
                             timeout=30)
                except Exception:                           # noqa: BLE001
                    continue
                if "<pre" not in r.text.lower() or not re.search(r"\d+\.\d", r.text):
                    continue
                hits[t.hour] = hits.get(t.hour, 0) + 1
                m = re.search(r"Latitude:\s*(-?\d+\.?\d*)\s*"
                              r"Longitude:\s*(-?\d+\.?\d*)", r.text, re.I)
                if m and ll is None:
                    ll = (round(float(m.group(1)), 3), round(float(m.group(2)), 3))
            if hits and ll:
                return icao, (ll[0], ll[1], place, wmo, cycle_tag(hits, sampled))
        return icao, None

    out = {}
    with ThreadPoolExecutor(12) as ex:
        for icao, row in ex.map(one, INTERNATIONAL):
            if row:
                out[icao] = row
    print(f"  international: {len(out)} of {len(INTERNATIONAL)} still launching",
          file=sys.stderr)
    return out


def load_wyoming_cache():
    """({icao: {hour: count}}, {hour: samples}) from the last real probe."""
    with open(WYO_CACHE, encoding="utf-8") as f:
        blob = json.load(f)
    hits = {k: {int(h): n for h, n in v.items()} for k, v in blob["hits"].items()}
    return hits, {int(h): n for h, n in blob["sampled"].items()}


def save_wyoming_cache(hits, sampled):
    with open(WYO_CACHE, "w", encoding="utf-8") as f:
        json.dump({"hits": hits, "sampled": sampled,
                   "note": "regenerated by gen_skewt_raob_sites.py; "
                           "--reuse-wyoming reads this instead of re-probing"},
                  f, indent=1, sort_keys=True)
    print(f"  cached {len(hits)} wyoming verdicts -> {WYO_CACHE}", file=sys.stderr)


def international_rows(cycles):
    """The international anchors, from cache under --reuse-wyoming (they are
    Wyoming-only, so they cost the same as the rest of that phase)."""
    if "--reuse-wyoming" in sys.argv:
        with open(WYO_CACHE, encoding="utf-8") as f:
            saved = json.load(f).get("international", {})
        return {k: tuple(v) for k, v in saved.items()}
    got = international_survey(cycles)
    with open(WYO_CACHE, encoding="utf-8") as f:
        blob = json.load(f)
    blob["international"] = {k: list(v) for k, v in got.items()}
    with open(WYO_CACHE, "w", encoding="utf-8") as f:
        json.dump(blob, f, indent=1, sort_keys=True)
    return got


def station_code(icao):
    """skewt.py's key for a site. CONUS keeps the bare 3-letter code so it
    lines up with skewt_fcst_sites.py (whose US codes are the BUFKIT id minus
    its leading K); everything else keys on the full ICAO, because dropping a
    letter off PANC or CYYQ produces a code no feed recognises."""
    return icao[1:] if (len(icao) == 4 and icao.startswith("K")) else icao


def bufkit_for(icao, code, buf):
    """The id BUFKIT files this site under — its ICAO, its bare code, or ''
    for the sites NCEP writes no model profile for at all."""
    for cand in (icao, code):
        if cand in buf:
            return cand
    return ""


def merge_hours(*dicts):
    out = {}
    for d in dicts:
        for h, n in (d or {}).items():
            out[h] = out.get(h, 0) + n
    return out


def cycle_tag(hours, sampled):
    """'00/12', '06/18', ... — the cycles this site actually launched at.
    A cycle counts once it accounts for a quarter of that hour's samples, which
    keeps a one-off special launch from being read as a routine one."""
    keep = [h for h in sorted(CYCLES)
            if hours.get(h, 0) >= max(1, sampled.get(h, 0) / 4)]
    return "/".join(f"{h:02d}" for h in keep)


def main():
    cycles = sample_cycles()
    sampled = {h: sum(1 for t in cycles if t.hour == h) for h in CYCLES}
    print(f"sampling {len(cycles)} cycles back {DAYS} days {sampled}",
          file=sys.stderr)

    rows = [r for r in csv.DictReader(open(SPC_UA, encoding="utf-8"))
            if r["icao"] and r["srcid"] not in NOT_A_RADIOSONDE]
    print(f"{len(rows)} candidate sites in spc_ua.csv", file=sys.stderr)

    spc = spc_survey(cycles)
    iem = iem_survey(cycles)
    buf = bufkit_ids()

    # Whatever neither feed has heard of gets one pass at Wyoming, under the
    # ICAO and then under the WMO number.
    leftovers = [(r["icao"], [r["icao"]] + ([r["synop"]] if r["synop"] else []))
                 for r in rows
                 if not (spc.get(r["srcid"]) or iem.get(r["icao"]))]
    print(f"  {len(leftovers)} sites unheard by SPC/IEM -> wyoming",
          file=sys.stderr)
    if "--reuse-wyoming" in sys.argv:
        wyo, wyo_sampled = load_wyoming_cache()
        print(f"  reusing cached wyoming verdicts for {len(wyo)} sites",
              file=sys.stderr)
    else:
        wyo, wyo_sampled = wyoming_survey(leftovers, cycles)
        save_wyoming_cache(wyo, wyo_sampled)

    out, dropped = {}, []
    for r in rows:
        fast = merge_hours(spc.get(r["srcid"]), iem.get(r["icao"]))
        hours = fast or wyo.get(r["icao"]) or {}
        if not hours:
            dropped.append(f"{r['icao']} ({r['name']})")
            continue
        feeds = ("S" if spc.get(r["srcid"]) else "") \
            + ("I" if iem.get(r["icao"]) else "") \
            + ("W" if not fast else "")
        place = f"{r['name']}, {r['state'] or r['country']}"
        # Only keep an SPC id that SPC was actually seen using. Its table hands
        # every Canadian and Mexican site a three-letter srcid, but it only
        # files a handful of them — and a stale id there is worse than none,
        # because both the fetch (which would burn a 404 on it) and the map's
        # availability check (which reads silence from SPC as "didn't fly")
        # treat having one as a promise that SPC speaks for this station.
        out[station_code(r["icao"])] = (
            round(float(r["lat"]), 3), round(float(r["lon"]), 3), place,
            r["icao"], r["synop"] or "",
            r["srcid"] if spc.get(r["srcid"]) else "",
            cycle_tag(hours, sampled if fast else wyo_sampled),
            bufkit_for(r["icao"], station_code(r["icao"]), buf), feeds)

    # SPC has no id for any of these, and IEM does not carry them, so their
    # observed fetch is Wyoming-only — which is exactly what skewt.py falls
    # through to for a non-US ICAO.
    for icao, (lat, lon, place, wmo, cyc) in international_rows(cycles).items():
        out[icao] = (lat, lon, place, icao, wmo, "", cyc,
                     bufkit_for(icao, icao, buf), "W")

    print(f"kept {len(out)}, dropped {len(dropped)}:", file=sys.stderr)
    for d in sorted(dropped):
        print(f"    {d}", file=sys.stderr)
    write(out)


HEADER = '''"""Radiosonde (observed) sounding sites for skewt.py — {n} of them.

This is the network that actually launches a balloon. It is deliberately
separate from skewt.py's STATIONS dict, which is the union of everything the
module can plot SOMETHING for: STATIONS also carries ~1300 BUFKIT forecast
sites (skewt_fcst_sites.py) and a handful of plain airports kept for model
soundings. Asking any of those for an observed profile correctly comes back
empty, so the GUI's Skew-T map picker draws THIS table when the type is
Observed and the wider one when it is Forecast.

RAOB_SITES maps the station code the GUI/CLI takes ->
    (lat, lon, place, icao, wmo, spc_id, cycles, bufkit, feeds)

  code     the bare 3-letter code for CONUS (matching skewt_fcst_sites.py's
           keying), the full ICAO everywhere else — PANC, TJSJ, CYYQ
  icao     the real ICAO of the LAUNCH SITE, which is often not the airport
           the nearest city is named for: Birmingham launches from KBMX at
           Shelby County, not KBHM, and Rapid City from KUNR, not KRAP
  wmo      the WMO/synop number. Wyoming's archive answers to the ICAO for
           some stations and ONLY to this for others (all of Canada, most of
           Mexico, half of Alaska), so skewt.py tries both
  spc_id   the file name on SPC's sounding pages, or '' when SPC does not
           file this site at all (Alaska, the Pacific, most of Canada and
           Mexico). Usually the ICAO minus its K, but not always — Key West is
           KEYW/KEY, Phoenix is KPSR/74626. An empty one is load-bearing: it
           tells the fetch not to bother and the map's availability check not
           to read SPC's silence as "this station didn't fly"
  cycles   the synoptic hours this site was observed launching at, as a
           fallback for when the live availability check can't reach a feed.
           No longer 00/12 everywhere: Glasgow, Spokane and Great Falls run
           06/18, and a western tier runs 00/18
  bufkit   the BUFKIT id if NCEP also writes a model profile for this exact
           site, else ''. Launching a balloon does not earn you one — KUNR,
           KOKX and KGYX are blank, and an analysis there borrows the nearest
           site that does have a file. Note the two naming conventions: an
           airport files under its ICAO (KTLH), an NWS upper-air office under
           its bare code (OUN, FFC)
  feeds    which listings were seen carrying this site: S=SPC, I=IEM, W=only
           Wyoming answered. This decides whose SILENCE means something. SPC
           and IEM publish a roster per cycle, so if a site they carry is
           missing from one, it did not fly; Wyoming publishes no roster at
           all, so for a W site the live check has nothing to go on and the
           `cycles` timetable is the answer. Without this the whole Alaskan
           and Pacific network reads as permanently grounded

Regenerate with scripts/gen_skewt_raob_sites.py, which surveys SPC, IEM and
Wyoming for who is actually flying. Snapshot: {date}.
"""
'''

BODY = '''

# Framing for the GUI's map picker. Same windows skewt_fcst_sites.MAP_REGIONS
# uses, so the picker frames Observed and Forecast identically.
MAP_REGIONS = {{
    'CONUS':               (-126.0, -66.0, 23.5, 50.0),
    'Alaska':              (-174.0, -128.0, 51.0, 72.0),
    'Hawaii & Pacific':    (-179.0, -153.0, -16.0, 30.0),
    'Canada':              (-142.0, -51.0, 41.0, 84.0),
    'Mexico & Caribbean':  (-119.0, -58.0, 5.0, 33.0),
    'Rest of world':       (-180.0, 180.0, -90.0, 90.0),
}}


def site(code):
    """The RAOB_SITES row for a station code, or None."""
    return RAOB_SITES.get(str(code).strip().upper())


def idents(code):
    """(icao, wmo, spc_id) for a station code — the three names the observed
    feeds key on. Falls back to the old string surgery for a code that isn't a
    radiosonde site: pad a bare 3-letter code to a K-ICAO, strip the K back off
    for SPC. That guess is right for a US airport and wrong for everything
    else, which is exactly why this table exists."""
    sc = str(code).strip().upper()
    row = RAOB_SITES.get(sc)
    if row:
        return row[3], row[4], row[5]
    icao = f"K{{sc}}" if len(sc) == 3 else sc
    if len(sc) == 3:
        spc = sc
    elif sc.startswith("K") and len(sc) == 4:
        spc = sc[1:]
    else:
        spc = ""                      # SPC files North America only
    return icao, "", spc


def scheduled_cycles(code):
    """{{0, 12}} — the synoptic hours this site is known to launch at, or an
    empty set if it isn't a radiosonde site or the survey never pinned it
    down. Static: the live check in skewt.observed_availability() is the
    authority, and this only answers when that can't reach a feed."""
    row = RAOB_SITES.get(str(code).strip().upper())
    if not row or not row[6]:
        return set()
    return {{int(h) for h in row[6].split('/')}}


def by_spc_id():
    """{{spc id: station code}} — for turning SPC's per-cycle listing back into
    our codes."""
    return {{row[5]: code for code, row in RAOB_SITES.items() if row[5]}}


def by_icao():
    """{{ICAO: station code}} — for turning IEM's bulk listing back into ours."""
    return {{row[3]: code for code, row in RAOB_SITES.items()}}


def bufkit_id(code):
    """The BUFKIT id for a radiosonde site that has its own model profile, else
    None. Most of the network has one; the ones that don't sit at a WFO office
    or a university rather than an airport."""
    row = RAOB_SITES.get(str(code).strip().upper())
    return (row[7] or None) if row else None


def cycle_rosters(code):
    """Which per-cycle rosters cover this site, as a subset of {{'S', 'I'}} —
    SPC's sounding page and IEM's raob webservice. Absence from a roster that
    covers the site is evidence it didn't fly; absence from one that doesn't is
    nothing at all. Empty for the Wyoming-only sites (most of Alaska, the
    Pacific, Canada and Mexico), where no feed publishes who went up.

    A set rather than a flag so a caller can tell whether the roster that would
    have known actually answered this time."""
    row = RAOB_SITES.get(str(code).strip().upper())
    return set(row[8]) & {{"S", "I"}} if row else set()
'''


def write(rows):
    lines = [HEADER.format(n=len(rows), date=datetime.date.today().isoformat()),
             "", "RAOB_SITES = {"]
    group = None
    for key in sorted(rows):
        lat, lon, place, icao, wmo, spc, cyc, buf, feeds = rows[key]
        if key[0] != group:
            group = key[0]
            lines.append(f"    # --- {group} ---")
        lines.append(f"    {key!r}: ({lat}, {lon}, {place!r}, {icao!r}, "
                     f"{wmo!r}, {spc!r}, {cyc!r}, {buf!r}, {feeds!r}),")
    lines.append("}")
    lines.append(BODY.format())
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"wrote {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
