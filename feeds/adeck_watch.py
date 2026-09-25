#!/usr/bin/env python3
"""adeck_watch.py — notify the moment new model guidance actually lands in an a-deck.

The problem this solves: a synoptic cycle rolling over on the wall clock tells you
nothing about whether guidance for that cycle EXISTS. At 06z+5h the NHC public deck
routinely carries only the interpolated aids (AVNI/UKXI/CMCI/AEMI — which are the
PREVIOUS cycle's runs shifted onto the new synoptic time), while the raw ensemble
member sets are still hours out. Anything that keys off `date -u` replots the same
00z members under an 06z header and calls it fresh.

So this watches for the members themselves. A group "lands" when its member count at
a cycle crosses a per-group floor (see GROUPS) — a partial post part-way through the
tracker run doesn't fire.

Dedup is per (storm, group, cycle) in watch_state/adeck_<ID>.json, so a standing
condition notifies once, not every cron fire. The first run for a storm SEEDS that
state silently: without it, cron's first fire dumps every group already on the server.

    ./adeck_watch.py check AL922026 AL932026 --notify
    ./adeck_watch.py check AL922026 --list        # show state, never notify

Exits 0 even when the fetch fails: this runs from cron, where a transient network
blip must not look like a real failure.
"""
from __future__ import annotations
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

import argparse
import gzip
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from io import BytesIO

try:
    from fb_platform import notify as _platform_notify
except Exception:                                     # noqa: BLE001
    def _platform_notify(title, body, urgency="normal"):
        print(f"[notify] {title}: {body}", flush=True)
        return False


STATE_DIR = os.path.join(_fb_sources.ROOT, "watch_state")

# --- what counts as "the models are out" ------------------------------------------
# (display name, tech-ID regex, minimum members before we call it landed).
#
# The floors are deliberately below full strength: EPS ships 51 members but the
# tracker only emits the ones that still HAVE a trackable vortex, so a weak invest
# legitimately posts 38 of 51 (AL92 on 12 Aug 2026 did exactly that). Setting the
# floor at full strength would mean never firing on a sheared system. Set it high
# enough to beat a half-written file, low enough to clear a lossy storm.
GROUPS = [
    ("GEFS",    re.compile(r"^A[PC]\d\d$"),   20),
    ("EPS",     re.compile(r"^E[PE]\d\d$"),   25),
    ("GEPS",    re.compile(r"^C[PC]\d\d$"),   10),
    ("NAVGEM",  re.compile(r"^N[PC]\d\d$"),   10),
    ("FGN",     re.compile(r"^F0[0-4]\d$"),   25),
    ("GenCast", re.compile(r"^G0[0-4]\d$"),   25),
    ("FBYT",    re.compile(r"^FE[0-3]\d$"),   15),
    # Deterministic RAW runs only. The interpolated 'I'/'2' aids are excluded on
    # purpose -- they carry the previous cycle's data and would fire this watcher
    # ~4 h before the run they're derived from is genuinely new.
    ("ECMWF",   re.compile(r"^(ECMF|EMX)$"),   1),
    ("GFS",     re.compile(r"^(AVNO|GFSO)$"),  1),
    ("UKMET",   re.compile(r"^(EGRR|UKX)$"),   1),
    ("CMC",     re.compile(r"^CMC$"),          1),
]

# Source order is BASIN-dependent and not interchangeable: NHC's aid_public only carries
# the NHC basins (al/ep/cp), so a WPac storm must lead with RAL/JTWC or every fetch 404s
# and the watcher reports "no groups landed" for a storm with a perfectly good deck.
# WPac order is kept in step with preflight_wpac.adeck_urls().
_NHC_BASINS = ("al", "ep", "cp")
ADECK_URLS_NHC = [
    "https://ftp.nhc.noaa.gov/atcf/aid_public/a{b}{n}{y}.dat.gz",
    "http://hurricanes.ral.ucar.edu/repository/data/adecks_active/a{b}{n}{y}.dat",
    "http://hurricanes.ral.ucar.edu/repository/data/adecks_open/a{b}{n}{y}.dat",
    "http://hurricanes.ral.ucar.edu/repository/data/adecks_open/{y}/a{b}{n}{y}.dat",
]
ADECK_URLS_JTWC = [
    "http://hurricanes.ral.ucar.edu/repository/data/adecks_active/a{b}{n}{y}.dat",
    "http://hurricanes.ral.ucar.edu/repository/data/adecks_open/a{b}{n}{y}.dat",
    "https://www.metoc.navy.mil/jtwc/products/atcf/{b}/a{b}{n}{y}.dat",
    "https://www.nrlmry.navy.mil/atcf_web/docs/current_storms/a{b}{n}{y}.dat",
    "http://hurricanes.ral.ucar.edu/repository/data/adecks_open/{y}/a{b}{n}{y}.dat",
]


def adeck_urls(storm_id):
    b = storm_id[:2].lower()
    return ADECK_URLS_NHC if b in _NHC_BASINS else ADECK_URLS_JTWC

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")


def fetch_adeck(storm_id):
    """Raw a-deck text for a storm, or None. Mirrors tropical_atl's URL chain."""
    import requests
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    b, n, y = storm_id[:2].lower(), storm_id[2:4], storm_id[4:]
    for tmpl in adeck_urls(storm_id):
        url = tmpl.format(b=b, n=n, y=y)
        try:
            r = requests.get(url, headers={"User-Agent": _UA}, verify=False, timeout=20)
            if r.status_code != 200:
                continue
            if url.endswith(".gz"):
                with gzip.GzipFile(fileobj=BytesIO(r.content)) as gz:
                    text = gz.read().decode("utf-8", errors="ignore")
            else:
                text = r.text
            # A 200 that's an error page or a stub is worse than a miss: it would
            # read as "no members yet" and suppress a notification forever.
            if "<html" in text.lower() or text.count(",") < 10:
                continue
            return text
        except Exception:                             # noqa: BLE001
            continue
    return None


def scan(text):
    """-> {cycle: {tech_id: max_tau}} from raw a-deck text."""
    out = {}
    for line in text.splitlines():
        p = line.split(",")
        if len(p) < 6:
            continue
        cyc, tech, tau = p[2].strip(), p[4].strip(), p[5].strip()
        if len(cyc) != 10 or not cyc.isdigit() or not tech:
            continue
        try:
            tau_i = int(tau)
        except ValueError:
            continue
        slot = out.setdefault(cyc, {})
        if tau_i > slot.get(tech, -1):
            slot[tech] = tau_i
    return out


def landed(by_cycle, floors=None):
    """-> {group: (cycle, n_members, max_tau)} for the NEWEST cycle each group has
    genuinely landed at. A group absent everywhere is simply omitted."""
    res = {}
    for cyc in sorted(by_cycle, reverse=True):
        techs = by_cycle[cyc]
        for name, rx, floor in GROUPS:
            if name in res:
                continue                              # newest wins; keep scanning older
            hits = [t for t in techs if rx.match(t)]
            need = (floors or {}).get(name, floor)
            if len(hits) >= need:
                res[name] = (cyc, len(hits), max(techs[t] for t in hits))
    return res


# --- ECMWF Open Data -----------------------------------------------------------------
# EPS members (EP01-50/EE00) and the real HRES (ECMF) do NOT come from the a-deck --
# tropical_atl merges them from ECMWF's open-data buckets via ecmwf_od.py. Watching only
# aid_public would therefore never fire for the EPS spaghetti, which is exactly the chart
# most worth waiting on. Probe the same tf BUFR that ecmwf_od._download_tf pulls, but with
# HEAD: availability is the whole question here, the 0.25-deg payload is not.
#
# Mirrors + path layout are lifted from ecmwf_od so there's one URL shape to fix, not two.
# If that module's layout changes, this probe goes quiet rather than wrong -- a missing tf
# is indistinguishable from "no active TC in the file", so absence is never a hard signal.
_EC_MIRRORS = (
    "https://storage.googleapis.com/ecmwf-open-data",
    "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com",
)
# Each tf is ONE file at the run's full horizon, and the horizon is what's in the FILENAME
# -- probe the wrong step and you get a 404 that reads as "not posted yet". Steps per
# ecmwf_od's module docstring, which records that probing oper at step 240 was exactly this
# bug. A cycle absent from the map has no tf at all (oper/scda don't run 06/18z) and is
# skipped rather than probed. Note the off-cycle ENS horizon: an 06z EPS stops at 144 h no
# matter how healthy the vortex is -- that cap is structural, not a sheared-storm artifact.
_EC_STREAMS = {"EPS-od": ("enfo", {0: 360, 6: 144, 12: 360, 18: 144}),
               "HRES-od": ("oper", {0: 360, 12: 360})}


def probe_ecmwf_od(back=4, timeout=12):
    """-> {group: cycle_str} for the newest posted ECMWF open-data cycle per stream."""
    import requests
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    now = now.replace(hour=(now.hour // 6) * 6)
    found = {}
    for name, (stream, steps) in _EC_STREAMS.items():
        for k in range(back):
            cyc_h = (now.hour - 6 * k) % 24
            cyc = now.fromtimestamp(now.timestamp() - 6 * 3600 * k, tz=timezone.utc)
            step = steps.get(cyc_h)
            if step is None:
                continue                              # stream doesn't run this cycle
            hit = False
            for base in _EC_MIRRORS:
                url = (f"{base}/{cyc:%Y%m%d}/{cyc:%H}z/ifs/0p25/{stream}/"
                       f"{cyc:%Y%m%d%H}0000-{step}h-{stream}-tf.bufr")
                try:
                    r = requests.head(url, timeout=timeout,
                                      headers={"User-Agent": "FrostByte/1.0 (adeck_watch)"},
                                      allow_redirects=True)
                    if r.status_code == 200:
                        found[name] = f"{cyc:%Y%m%d%H}"
                        hit = True
                        break
                except Exception:                     # noqa: BLE001
                    continue
            if hit:
                break
    return found


def _state_path(storm_id):
    return os.path.join(STATE_DIR, f"adeck_{storm_id}.json")


def _load_state(storm_id):
    try:
        with open(_state_path(storm_id), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:                                 # noqa: BLE001
        return None                                   # None == never seen, seed it


def _save_state(storm_id, state):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = _state_path(storm_id) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
    os.replace(tmp, _state_path(storm_id))            # atomic; cron can kill us mid-write


def _fmt(cyc):
    """2026081206 -> '12/06z'"""
    try:
        d = datetime.strptime(cyc, "%Y%m%d%H")
        return f"{d.day:02d}/{d.hour:02d}z"
    except ValueError:
        return cyc


def check_storm(storm_id, do_notify=False, list_only=False, floors=None):
    """-> list of (group, cycle, n, tau) that are NEWLY landed since last run."""
    text = fetch_adeck(storm_id)
    if not text:
        print(f"  {storm_id}: a-deck fetch failed (all mirrors) — will retry next run")
        return []

    now = landed(scan(text), floors=floors)
    if not now:
        print(f"  {storm_id}: a-deck present but no group has landed yet")
        return []

    prev = _load_state(storm_id)
    seeding = prev is None
    prev = prev or {}

    fresh = []
    for name, (cyc, n, tau) in sorted(now.items()):
        was = (prev.get(name) or {}).get("cycle")
        mark = " "
        if was != cyc:
            mark = "+"
            if not seeding:
                fresh.append((name, cyc, n, tau))
        print(f"  {storm_id} {mark} {name:<8} {_fmt(cyc)}  "
              f"{n:>2} member{'s' if n != 1 else ' '}  f{tau}"
              + (f"   (was {_fmt(was)})" if was and was != cyc else ""))

    if not list_only:
        _save_state(storm_id, {
            name: {"cycle": cyc, "members": n, "max_tau": tau,
                   "seen": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for name, (cyc, n, tau) in now.items()})

    if seeding:
        print(f"  {storm_id}: first run — {'no state written (--list)' if list_only else 'state seeded'}"
              f", no alert ({len(now)} group(s) already posted)")
        return []

    if fresh and do_notify and not list_only:
        # One notification per storm, not per group: a cycle's worth of guidance
        # lands in a burst and N separate toasts is just noise.
        cyc = max(c for _, c, _, _ in fresh)
        body = " · ".join(f"{g} {n}mem f{t}" for g, _, n, t in fresh)
        _platform_notify(f"FrostByte: {storm_id} {_fmt(cyc)} guidance", body)

    return fresh


# Groups that are genuine MEMBER ensembles, i.e. the ones whose arrival means "this
# cycle's guidance is really here". The single-track deterministic entries are excluded:
# AVNO can be spliced from NOMADS hours before any ensemble lands, so gating on it would
# reopen the very window this is meant to close.
ENSEMBLE_GROUPS = ("GEFS", "EPS", "GEPS", "NAVGEM", "FGN", "GenCast", "FBYT")


def gating_cycle(storm_id, groups=None, floors=None):
    """Newest cycle at which ANY of `groups` has landed in this storm's a-deck -> str,
    or None if none have.

    ANY, not ALL, and the distinction is load-bearing in both directions:

      * ALL would never fire off-cycle. GEPS and NAVGEM are 12-hourly -- verified on
        WP122026, where 00z/12z carry 21 members each and 06z/18z carry none at all.
        Waiting for them would silently drop every 06z and 18z replot.
      * ALL would also never fire for groups that are not in this deck AT ALL. The WPac
        deck carries no EPS, FGN or GenCast members -- tropical_wpac splices those from
        ECMWF open data and Weather Lab. Requiring them would freeze the cycle forever.

    ANY, with GEFS as the de-facto heartbeat (31 members, every cycle, both basins), means
    the cycle advances exactly when real members show up and not one minute earlier."""
    text = fetch_adeck(storm_id)
    if not text:
        return None
    want = set(groups or ENSEMBLE_GROUPS)
    hits = {g: c for g, (c, _, _) in landed(scan(text), floors=floors).items() if g in want}
    return max(hits.values()) if hits else None


def check_ecmwf(do_notify=False, list_only=False):
    """ECMWF open-data availability is GLOBAL, not per-storm, so it gets its own state
    file and fires once per cycle rather than once per storm on the watch list."""
    now = probe_ecmwf_od()
    if not now:
        print("  ECMWF-od: no cycle reachable (mirrors down, or layout moved)")
        return []

    prev = _load_state("ecmwf_od")
    seeding = prev is None
    prev = prev or {}

    fresh = []
    for name in sorted(now):
        cyc, was = now[name], (prev.get(name) or {}).get("cycle")
        mark = "+" if was != cyc else " "
        if was != cyc and not seeding:
            fresh.append((name, cyc, 0, 0))
        print(f"  ECMWF-od {mark} {name:<8} {_fmt(cyc)}"
              + (f"   (was {_fmt(was)})" if was and was != cyc else ""))

    if not list_only:
        _save_state("ecmwf_od", {
            n: {"cycle": c, "seen": datetime.now(timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ")} for n, c in now.items()})

    if seeding:
        print(f"  ECMWF-od: first run — {'no state written (--list)' if list_only else 'state seeded'}"
              f", no alert")
        return []

    if fresh and do_notify and not list_only:
        cyc = max(c for _, c, _, _ in fresh)
        _platform_notify(f"FrostByte: ECMWF {_fmt(cyc)} open data",
                         " · ".join(g for g, _, _, _ in fresh) + " posted — EPS spaghetti is live")
    return fresh


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Notify when new model guidance lands in a storm's a-deck.")
    ap.add_argument("command", choices=["check", "cycle"],
                    help="'check' = report/notify; 'cycle' = print the gating cycle for "
                         "ONE storm on stdout (for shell callers) and exit 1 if none")
    ap.add_argument("storms", nargs="+", metavar="STORM_ID",
                    help="ATCF IDs, e.g. AL922026 WP122026")
    ap.add_argument("--groups", metavar="A,B,C",
                    help="restrict 'cycle' to these groups (default: the member ensembles)")
    ap.add_argument("--notify", action="store_true",
                    help="raise a desktop notification on newly-landed guidance")
    ap.add_argument("--list", action="store_true", dest="list_only",
                    help="report current state without notifying or writing state")
    ap.add_argument("--min-members", metavar="GROUP=N", action="append", default=[],
                    help="override a group's member floor (repeatable)")
    ap.add_argument("--no-ecmwf", action="store_true",
                    help="skip the ECMWF open-data probe (a-deck groups only)")
    args = ap.parse_args(argv)

    floors = {}
    for spec in args.min_members:
        try:
            g, n = spec.split("=", 1)
            floors[g] = int(n)
        except ValueError:
            ap.error(f"--min-members wants GROUP=N, got {spec!r}")

    if args.command == "cycle":
        # Shell-consumable: ONLY the cycle goes to stdout, so a caller can do
        # CYC="$(adeck_watch.py cycle "$SID")" without filtering. Diagnostics -> stderr.
        if len(args.storms) != 1:
            ap.error("'cycle' takes exactly one storm id")
        sid = args.storms[0].upper()
        groups = [g.strip() for g in args.groups.split(",")] if args.groups else None
        try:
            cyc = gating_cycle(sid, groups=groups, floors=floors)
        except Exception as e:                        # noqa: BLE001
            print(f"[adeck_watch] {sid}: cycle probe failed ({e})", file=sys.stderr)
            return 1
        if not cyc:
            print(f"[adeck_watch] {sid}: no watched ensemble has landed in the a-deck",
                  file=sys.stderr)
            return 1
        print(cyc)
        return 0

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    print(f"==== {stamp}  a-deck watch  [{' '.join(args.storms)}] ====")

    total = 0
    for sid in args.storms:
        sid = sid.upper()
        if not re.fullmatch(r"[A-Z]{2}\d{6}", sid):
            print(f"  {sid}: not an ATCF ID (want e.g. AL922026) — skipping")
            continue
        try:
            total += len(check_storm(sid, do_notify=args.notify,
                                     list_only=args.list_only, floors=floors))
        except Exception as e:                        # noqa: BLE001
            # Never let one storm's parse blow up the rest of the watch list.
            print(f"  {sid}: check failed ({e})")
        time.sleep(0.5)                               # be polite to the mirrors

    if not args.no_ecmwf:
        try:
            total += len(check_ecmwf(do_notify=args.notify, list_only=args.list_only))
        except Exception as e:                        # noqa: BLE001
            print(f"  ECMWF-od: probe failed ({e})")

    print(f"  {total} newly-landed group(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
