#!/usr/bin/env python3
"""FBYT model-verification collector + scorer.

WHY THIS EXISTS
    To improve FBYT (FrostByte's house TC aid, ATCF tech id FBYT) we need to score
    its past forecasts against what actually happened. That requires banking three
    things for every active storm, every synoptic cycle, as they happen:

      1. FBYT's own forecast  — the thing under test. FBYT is computed on the fly by
         fbyt.fetch_fbyt_atcf() and spliced into the in-memory deck at render time;
         it is NEVER written to disk. Miss a cycle and that forecast is gone forever,
         so THIS is the piece that has to be captured live.
      2. The official a-deck   — OFCL + every guidance model (a<sid>.dat). The peer
         benchmark: "is FBYT beating OFCL / the consensus at 48 h?"
      3. The b-deck / best track (b<sid>.dat) — the ground truth we score against.
         It gets revised for weeks and finalized post-season, so we keep refetching.

    A-decks, b-decks and FBYT for a given storm+cycle are all DETERMINISTIC functions
    of public data (NHC/JTWC decks + the GFS run), so one machine running this against
    every active storm captures the complete verification record — there is nothing
    user-specific to gather. Run it as a 6-hourly cron (see collect_fbyt_verify.sh).

LAYOUT   (under $FROSTBYTE_VERIFY_DIR, default fb_paths.DATA_DIR/verify)
    adeck/<SID>/a<sid>.<YYYYMMDDHHMM>.dat   per-collection a-deck snapshot
    bdeck/<SID>/b<sid>.<YYYYMMDDHHMM>.dat   per-collection b-deck snapshot
    bdeck/<SID>/b<sid>.latest.dat           newest b-deck (revised truth; overwritten)
    fbyt/<SID>/fbyt.dat                      FBYT+FBY2 rows accumulated across cycles
    manifest.jsonl                           one JSON line appended per collection event

USAGE
    python3 fbyt_verify.py collect                 # auto-discover active storms, all basins
    python3 fbyt_verify.py collect AL092026 EP062026   # explicit ids
    python3 fbyt_verify.py collect --no-fbyt       # archive decks only (skip the GFS/model run)
    python3 fbyt_verify.py report                  # score everything collected so far
    python3 fbyt_verify.py report AL092026 --csv errors.csv
    python3 fbyt_verify.py list                    # what's active right now (no writes)

Exit code (collect): 0 if at least one storm was collected, 1 if none.
"""
import os
import re
import sys
import gzip
import json
import time
import argparse
import warnings
from io import BytesIO
from datetime import datetime, timezone, timedelta

warnings.filterwarnings("ignore")

try:
    import requests
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    sys.exit("[fbyt_verify] 'requests' not available — run with the app interpreter, "
             "e.g.  ./.venv-1/bin/python3 fbyt_verify.py collect")

import numpy as np

# --- archive root (honors fb_paths so it lands in the right place installed OR in-tree) ---
try:
    import fb_paths
    _DEFAULT_ROOT = os.path.join(fb_paths.DATA_DIR, "verify")
except Exception:
    _DEFAULT_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "verify")
VERIFY_DIR = os.environ.get("FROSTBYTE_VERIFY_DIR") or _DEFAULT_ROOT

# A deck whose newest model-run DTG is older than this is a discontinued system; don't
# treat "file still on the mirror" as "storm active". Matches preflight_*.py's gate.
STALE_HOURS = float(os.environ.get("PREFLIGHT_STALE_HOURS", 24))

HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'),
    'Accept': 'text/plain,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Connection': 'keep-alive',
}

# Standard NHC/JTWC verification lead times (hours). BEST fixes are 6-hourly and taus
# are multiples of 6, so forecast valid times land exactly on best-track times — no
# interpolation needed, we just match valid DTGs.
VERIFY_TAUS = (12, 24, 36, 48, 72, 96, 120)
NM_PER_DEG = 60.0
R_EARTH_NM = 3440.065


# ============================ fetching (a-deck / b-deck) ============================
def _deck_urls(sid, kind):
    """Same source chain the plotter and preflight use. kind is 'a' or 'b'."""
    basin, num, year = sid[:2].lower(), sid[2:4], sid[4:]
    if kind == 'a':
        return [
            f"https://ftp.nhc.noaa.gov/atcf/aid_public/a{basin}{num}{year}.dat.gz",
            f"http://hurricanes.ral.ucar.edu/repository/data/adecks_active/a{basin}{num}{year}.dat",
            f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/a{basin}{num}{year}.dat",
            f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/{year}/a{basin}{num}{year}.dat",
            f"https://ftp.nhc.noaa.gov/atcf/archive/{year}/a{basin}{num}{year}.dat.gz",
        ]
    return [
        f"https://ftp.nhc.noaa.gov/atcf/btk/b{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/b{basin}{num}{year}.dat",
        f"https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/b{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/b{basin}{num}{year}.dat",
        f"https://ftp.nhc.noaa.gov/atcf/archive/{year}/b{basin}{num}{year}.dat.gz",
    ]


def _looks_like_deck(text):
    return bool(text) and ('<html' not in text[:200].lower()) and (text.count(',') > 10)


def fetch_deck(sid, kind, timeout=15):
    """Return (url, text) for the first source that yields a real ATCF deck, or (None, None)."""
    for url in _deck_urls(sid, kind):
        try:
            r = requests.get(url, headers=HEADERS, verify=False, timeout=timeout)
        except Exception:
            continue
        if r.status_code != 200:
            continue
        try:
            if url.endswith('.gz'):
                text = gzip.GzipFile(fileobj=BytesIO(r.content)).read().decode('utf-8', 'ignore')
            else:
                text = r.text
        except Exception:
            continue
        if _looks_like_deck(text):
            return url, text
    return None, None


def newest_dtg(text):
    """Newest model-run time = max of ATCF column 3 (YYYYMMDDHH), tz-aware, or None."""
    latest = None
    for line in text.splitlines():
        parts = line.split(',')
        if len(parts) < 3:
            continue
        tok = parts[2].strip()
        if len(tok) != 10 or not tok.isdigit():
            continue
        try:
            dt = datetime.strptime(tok, '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if latest is None or dt > latest:
            latest = dt
    return latest


# ============================ discovery of active storms ============================
def _index_ids(url, timeout=15):
    """Scrape a<bb><nn><yyyy>.dat filenames out of an ATCF directory autoindex page."""
    try:
        r = requests.get(url, headers=HEADERS, verify=False, timeout=timeout)
        if r.status_code != 200:
            return set()
    except Exception:
        return set()
    ids = set()
    for m in re.finditer(r'a([a-z]{2})(\d{2})(\d{4})\.dat', r.text, re.I):
        ids.add((m.group(1) + m.group(2) + m.group(3)).upper())
    return ids


def _probe_newest_dtg(sid, timeout=12):
    """Cheap staleness probe: newest ATCF col-3 DTG WITHOUT pulling whole (multi-MB)
    decks. ATCF rows are chronological, so the file TAIL carries the newest cycle — an
    HTTP Range request for the last 64 KB is enough. Uses RAL's uncompressed adecks_open
    (Range-friendly; the only public index that also carries JTWC WP/IO/SH). Falls back
    to a full fetch (which also handles NHC's gzipped aid_public for AL/EP/CP)."""
    basin, num, year = sid[:2].lower(), sid[2:4], sid[4:]
    for u in (f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/a{basin}{num}{year}.dat",):
        try:
            r = requests.get(u, headers={**HEADERS, 'Range': 'bytes=-65536'},
                             verify=False, timeout=timeout)
        except Exception:
            continue
        if r.status_code in (200, 206) and _looks_like_deck(r.text):
            dt = newest_dtg(r.text)  # partial first line is unparseable -> harmlessly skipped
            if dt:
                return dt
    _u, txt = fetch_deck(sid, 'a', timeout=timeout)
    return newest_dtg(txt) if txt else None


def discover_active(basins=None, stale_hours=STALE_HOURS, verbose=True):
    """Union of NHC aid_public (AL/EP/CP) + RAL adecks_open (all basins, incl JTWC
    WP/IO/SH) indexes, filtered to the current season and to decks whose newest model
    run is within stale_hours (i.e. still live). basins: iterable of 2-letter codes
    (AL/EP/CP/WP/IO/SH) to keep, or None for all."""
    year = datetime.now(timezone.utc).year
    cand = set()
    # aid_public is the freshest AL/EP/CP index; adecks_open is the only public one that
    # also lists JTWC basins (it lingers all season, so the staleness gate does the work).
    for idx in ("https://ftp.nhc.noaa.gov/atcf/aid_public/",
                "http://hurricanes.ral.ucar.edu/repository/data/adecks_open/"):
        cand |= _index_ids(idx)
    # Keep this season only (invest numbers recycle year to year).
    cand = {s for s in cand if s.endswith(str(year))}
    if basins:
        keep = {b.upper() for b in basins}
        cand = {s for s in cand if s[:2] in keep}
    active, now = [], datetime.now(timezone.utc)
    for sid in sorted(cand):
        dtg = _probe_newest_dtg(sid)
        if dtg is None:
            continue
        age_h = (now - dtg).total_seconds() / 3600.0
        if age_h is not None and age_h > stale_hours:
            if verbose:
                print(f"  skip  {sid}: a-deck frozen at {dtg:%Y%m%d%H}Z "
                      f"({age_h:.0f}h > {stale_hours:.0f}h) — discontinued")
            continue
        active.append(sid)
        if verbose:
            print(f"  active {sid}: newest model run {dtg:%Y%m%d%H}Z ({age_h:.0f}h old)")
    return active


# ============================ ATCF parsing ============================
def _coord(s):
    s = str(s).strip()
    try:
        v = float(s[:-1]) / 10.0
        return -v if s[-1] in ('S', 'W') else v
    except Exception:
        return np.nan


def parse_best(text):
    """BEST lines -> {datetime: (lat, lon, vmax, mslp)} (first row per time; radii dup'd)."""
    rows = {}
    for ln in text.splitlines():
        p = [c.strip() for c in ln.split(',')]
        if len(p) < 10 or p[4].upper() != 'BEST':
            continue
        try:
            dt = datetime.strptime(p[2], '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except Exception:
            continue
        la, lo = _coord(p[6]), _coord(p[7])
        if dt in rows or not (np.isfinite(la) and np.isfinite(lo)):
            continue
        try:
            vv = float(p[8])
        except Exception:
            vv = np.nan
        try:
            pp = float(p[9])
        except Exception:
            pp = np.nan
        rows[dt] = (la, lo, vv, pp)
    return rows


def parse_forecasts(text, techs=None):
    """Group forecast rows by (tech, init_dtg) -> {tau: (lat, lon, vmax)} (first per tau).
    techs: set of tech ids to keep (upper), or None for all."""
    out = {}
    for ln in text.splitlines():
        p = [c.strip() for c in ln.split(',')]
        if len(p) < 9:
            continue
        tech = p[4].upper()
        if techs is not None and tech not in techs:
            continue
        try:
            init = datetime.strptime(p[2], '%Y%m%d%H').replace(tzinfo=timezone.utc)
            tau = int(p[5])
        except Exception:
            continue
        la, lo = _coord(p[6]), _coord(p[7])
        if not (np.isfinite(la) and np.isfinite(lo)):
            continue
        try:
            vv = float(p[8])
        except Exception:
            vv = np.nan
        key = (tech, init)
        out.setdefault(key, {})
        out[key].setdefault(tau, (la, lo, vv))
    return out


def _carq_init(text):
    """Initial-condition fix from the a-deck's CARQ aid (tech CARQ, tau 0 = the working
    analysis every ATCF deck carries). Used to seed FBYT when no b-deck fix exists yet —
    notably JTWC systems, where RAL serves the a-deck but not always a best track.
    Returns {dtg,lat,lon,vmax[,mslp]} from the newest CARQ analysis, or None."""
    best_dtg, out = None, None
    for ln in text.splitlines():
        p = [c.strip() for c in ln.split(',')]
        if len(p) < 9 or p[4].upper() != 'CARQ':
            continue
        try:
            if int(p[5]) != 0:            # tau 0 is the analysis; skip -12/-6 history rows
                continue
            dtg = p[2]
            datetime.strptime(dtg, '%Y%m%d%H')
        except Exception:
            continue
        la, lo = _coord(p[6]), _coord(p[7])
        if not (np.isfinite(la) and np.isfinite(lo)):
            continue
        if best_dtg is None or dtg > best_dtg:
            best_dtg = dtg
            try:
                vv = float(p[8])
            except Exception:
                vv = 35.0
            out = {'dtg': dtg, 'lat': float(la), 'lon': float(lo),
                   'vmax': vv if np.isfinite(vv) and vv > 0 else 35.0}
            try:
                pp = float(p[9])
                if np.isfinite(pp) and pp > 0:
                    out['mslp'] = pp
            except Exception:
                pass
    return out


def _fbyt_init_dtgs(path):
    """DTGs (col 3) already present for tech FBYT in an accumulated fbyt.dat — so we
    never re-run the expensive model for a cycle we've already banked."""
    seen = set()
    if not os.path.exists(path):
        return seen
    with open(path, 'r', errors='ignore') as fh:
        for ln in fh:
            p = ln.split(',')
            if len(p) > 5 and p[4].strip().upper() == 'FBYT':
                seen.add(p[2].strip())
    return seen


# ============================ filesystem helpers ============================
def _atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, 'w') as fh:
        fh.write(text if text.endswith('\n') else text + '\n')
    os.replace(tmp, path)


def _append_dedup_fbyt(path, new_text):
    """Append new FBYT/FBY2 rows, dropping any (tech, dtg, tau) already on file."""
    seen = set()
    existing = ''
    if os.path.exists(path):
        with open(path, 'r', errors='ignore') as fh:
            existing = fh.read()
        for ln in existing.splitlines():
            p = ln.split(',')
            if len(p) > 5:
                seen.add((p[4].strip().upper(), p[2].strip(), p[5].strip()))
    added = []
    for ln in new_text.splitlines():
        p = ln.split(',')
        if len(p) > 5:
            k = (p[4].strip().upper(), p[2].strip(), p[5].strip())
            if k in seen:
                continue
            seen.add(k)
        added.append(ln)
    if not added:
        return 0
    os.makedirs(os.path.dirname(path), exist_ok=True)
    body = existing.rstrip('\n')
    with open(path, 'w') as fh:
        if body:
            fh.write(body + '\n')
        fh.write('\n'.join(added) + '\n')
    return len(added)


def _manifest(event):
    path = os.path.join(VERIFY_DIR, "manifest.jsonl")
    os.makedirs(VERIFY_DIR, exist_ok=True)
    with open(path, 'a') as fh:
        fh.write(json.dumps(event, sort_keys=True) + '\n')


# ============================ collect ============================
def collect_storm(sid, stamp, do_fbyt=True, include_fby2=True, fbyt_budget=90.0):
    """Archive a-deck + b-deck snapshots for one storm and (optionally) capture FBYT.
    Returns a summary dict."""
    sid = sid.upper()
    low = sid.lower()
    summ = {'storm': sid, 'stamp': stamp, 'adeck': None, 'bdeck': None,
            'fbyt_lines': 0, 'fbyt_status': 'skipped'}

    # --- a-deck snapshot (the peer benchmark: OFCL + all guidance) ---
    a_url, a_txt = fetch_deck(sid, 'a')
    if a_txt:
        p = os.path.join(VERIFY_DIR, "adeck", sid, f"a{low}.{stamp}.dat")
        _atomic_write(p, a_txt)
        summ['adeck'] = {'url': a_url, 'lines': len(a_txt.splitlines()),
                         'newest': (newest_dtg(a_txt) or '').__str__()}
        print(f"  [{sid}] a-deck  -> {os.path.relpath(p, VERIFY_DIR)} "
              f"({len(a_txt.splitlines())} lines)")
    else:
        print(f"  [{sid}] a-deck  -> none found")

    # --- b-deck snapshot + latest (the truth; keeps getting revised) ---
    b_url, b_txt = fetch_deck(sid, 'b')
    best = {}
    if b_txt:
        best = parse_best(b_txt)
        _atomic_write(os.path.join(VERIFY_DIR, "bdeck", sid, f"b{low}.{stamp}.dat"), b_txt)
        _atomic_write(os.path.join(VERIFY_DIR, "bdeck", sid, f"b{low}.latest.dat"), b_txt)
        summ['bdeck'] = {'url': b_url, 'fixes': len(best)}
        print(f"  [{sid}] b-deck  -> {len(best)} best-track fixes")
    else:
        print(f"  [{sid}] b-deck  -> none yet (no truth to verify against for this storm)")

    # --- FBYT capture: the whole point. Init from the newest BEST fix. ---
    if do_fbyt:
        # Prefer the newest BEST fix; fall back to the a-deck CARQ analysis (JTWC systems
        # often have an a-deck on RAL but no best track yet).
        init = None
        if best:
            t_init = max(best)
            la, lo, vv, pp = best[t_init]
            init = {'dtg': f"{t_init:%Y%m%d%H}", 'lat': float(la), 'lon': float(lo),
                    'vmax': float(vv) if np.isfinite(vv) and vv > 0 else 35.0}
            if np.isfinite(pp) and pp > 0:
                init['mslp'] = float(pp)
        elif a_txt:
            init = _carq_init(a_txt)
            if init:
                print(f"  [{sid}] FBYT    -> no b-deck; initializing from a-deck CARQ analysis")
        if init is None:
            summ['fbyt_status'] = 'no-init-fix'
            print(f"  [{sid}] FBYT    -> skipped (no b-deck or CARQ fix to initialize from)")
        else:
            fbyt_path = os.path.join(VERIFY_DIR, "fbyt", sid, "fbyt.dat")
            if init['dtg'] in _fbyt_init_dtgs(fbyt_path):
                summ['fbyt_status'] = 'already-have-cycle'
                print(f"  [{sid}] FBYT    -> already banked init {init['dtg']} — skipping model run")
            else:
                try:
                    from fbyt import fetch_fbyt_atcf
                    print(f"  [{sid}] FBYT    -> running model (init {init['dtg']} "
                          f"{init['lat']:.1f},{init['lon']:.1f} {init['vmax']:.0f}kt)…")
                    txt = fetch_fbyt_atcf(sid, init, budget_s=fbyt_budget,
                                          include_fby2=include_fby2)
                    if txt.strip():
                        n = _append_dedup_fbyt(fbyt_path, txt)
                        summ['fbyt_lines'] = n
                        summ['fbyt_status'] = 'ok'
                        print(f"  [{sid}] FBYT    -> banked {n} new ATCF rows "
                              f"({os.path.relpath(fbyt_path, VERIFY_DIR)})")
                    else:
                        summ['fbyt_status'] = 'model-empty'
                        print(f"  [{sid}] FBYT    -> model produced no output (GFS fetch failed?)")
                except Exception as e:
                    summ['fbyt_status'] = f'error: {type(e).__name__}'
                    print(f"  [{sid}] FBYT    -> error: {type(e).__name__}: {e}")
    _manifest(summ)
    return summ


def cmd_collect(args):
    os.makedirs(VERIFY_DIR, exist_ok=True)
    # Snapshot filenames key off the SYNOPTIC CYCLE (6-h floor), not wall-clock, so
    # re-running within a cycle overwrites that cycle's snapshot rather than piling up
    # near-identical copies — the decks only update on the synoptic cadence anyway.
    _now = datetime.now(timezone.utc)
    _cyc = _now.replace(hour=(_now.hour // 6) * 6, minute=0, second=0, microsecond=0)
    stamp = f"{_cyc:%Y%m%d%H}"
    print(f"[fbyt_verify] {_now:%Y%m%d%H%M}Z  cycle={stamp}  archive={VERIFY_DIR}")

    ids = [a.upper() for a in args.storms]
    if not ids:
        print("[fbyt_verify] discovering active storms…")
        ids = discover_active(basins=args.basins)
        if not ids:
            print("[fbyt_verify] no active storms found — nothing to collect.")
            return 1
    print(f"[fbyt_verify] collecting: {', '.join(ids)}")

    n_ok = 0
    for sid in ids:
        try:
            s = collect_storm(sid, stamp, do_fbyt=not args.no_fbyt,
                              include_fby2=not args.no_fby2, fbyt_budget=args.fbyt_budget)
            if s['adeck'] or s['bdeck']:
                n_ok += 1
        except Exception as e:
            print(f"  [{sid}] FAILED: {type(e).__name__}: {e}")
    print(f"[fbyt_verify] done — {n_ok}/{len(ids)} storm(s) yielded data.")
    return 0 if n_ok else 1


# ============================ report / scoring ============================
def _haversine_nm(lat1, lon1, lat2, lon2):
    la1, lo1, la2, lo2 = map(np.radians, (lat1, lon1, lat2, lon2))
    dla, dlo = la2 - la1, lo2 - lo1
    a = np.sin(dla / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin(dlo / 2) ** 2
    return 2 * R_EARTH_NM * np.arcsin(np.sqrt(a))


def _score_storm(sid, techs):
    """Return {tech: {tau: [ (track_err_nm, |vmax_err_kt|), ... ]}} for one storm."""
    low = sid.lower()
    bpath = os.path.join(VERIFY_DIR, "bdeck", sid, f"b{low}.latest.dat")
    if not os.path.exists(bpath):
        return {}
    with open(bpath, 'r', errors='ignore') as fh:
        best = parse_best(fh.read())
    if not best:
        return {}

    # FBYT forecasts from our accumulated capture; other techs from newest a-deck snapshot.
    forecasts = {}
    fpath = os.path.join(VERIFY_DIR, "fbyt", sid, "fbyt.dat")
    if os.path.exists(fpath):
        with open(fpath, 'r', errors='ignore') as fh:
            forecasts.update(parse_forecasts(fh.read(), techs={'FBYT', 'FBY2'}))
    adir = os.path.join(VERIFY_DIR, "adeck", sid)
    peer = techs - {'FBYT', 'FBY2'}
    if peer and os.path.isdir(adir):
        snaps = sorted(f for f in os.listdir(adir) if f.endswith('.dat'))
        if snaps:  # newest snapshot carries the fullest accumulated a-deck for this storm
            with open(os.path.join(adir, snaps[-1]), 'r', errors='ignore') as fh:
                forecasts.update(parse_forecasts(fh.read(), techs=peer))

    res = {}
    for (tech, init), taus in forecasts.items():
        if tech not in techs:
            continue
        for tau, (la, lo, vv) in taus.items():
            if tau not in VERIFY_TAUS:
                continue
            valid = init + timedelta(hours=tau)
            truth = best.get(valid)
            if truth is None:
                continue
            bla, blo, bvv, _ = truth
            terr = float(_haversine_nm(la, lo, bla, blo))
            ierr = abs(float(vv) - float(bvv)) if np.isfinite(vv) and np.isfinite(bvv) else np.nan
            res.setdefault(tech, {}).setdefault(tau, []).append((terr, ierr))
    return res


def cmd_report(args):
    techs = {t.upper() for t in (args.techs.split(',') if args.techs else
                                 ['FBYT', 'FBY2', 'OFCL', 'AVNO', 'HWRF', 'HMON', 'OFCI'])}
    if args.storms:
        storms = [s.upper() for s in args.storms]
    else:
        bdir = os.path.join(VERIFY_DIR, "bdeck")
        storms = sorted(os.listdir(bdir)) if os.path.isdir(bdir) else []
    if not storms:
        print(f"[fbyt_verify] no collected storms under {VERIFY_DIR} yet.")
        return 1

    # Pool errors across all requested storms, per tech per tau.
    pool = {}
    for sid in storms:
        for tech, taus in _score_storm(sid, techs).items():
            for tau, pairs in taus.items():
                pool.setdefault(tech, {}).setdefault(tau, []).extend(pairs)

    if not pool:
        print("[fbyt_verify] nothing scoreable yet — need matching forecast valid times "
              "and best-track fixes (storms are probably still too young).")
        return 1

    order = [t for t in ('FBYT', 'FBY2', 'OFCL', 'OFCI', 'AVNO', 'HWRF', 'HMON')
             if t in pool] + [t for t in sorted(pool) if t not in
                              ('FBYT', 'FBY2', 'OFCL', 'OFCI', 'AVNO', 'HWRF', 'HMON')]

    print(f"\n[fbyt_verify] verification over {len(storms)} storm(s): {', '.join(storms)}")
    print("Mean track error (nm) — lower is better:")
    _print_table(pool, order, idx=0)
    print("\nMean intensity error (kt) — lower is better:")
    _print_table(pool, order, idx=1)

    if args.csv:
        _write_csv(args.csv, pool, order)
        print(f"\n[fbyt_verify] wrote per-tech/per-tau means to {args.csv}")
    return 0


def _print_table(pool, order, idx):
    hdr = "  tech  " + "".join(f"{f'f{t:03d}':>9}" for t in VERIFY_TAUS) + f"{'n':>7}"
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    for tech in order:
        row = f"  {tech:<6}"
        ntot = 0
        for tau in VERIFY_TAUS:
            pairs = pool.get(tech, {}).get(tau, [])
            vals = [p[idx] for p in pairs if np.isfinite(p[idx])]
            ntot = max(ntot, len(pairs))
            row += f"{(f'{np.mean(vals):.1f}' if vals else '-'):>9}"
        row += f"{ntot:>7}"
        print(row)


def _write_csv(path, pool, order):
    with open(path, 'w') as fh:
        fh.write("tech,tau,n,mean_track_err_nm,mean_intensity_err_kt\n")
        for tech in order:
            for tau in VERIFY_TAUS:
                pairs = pool.get(tech, {}).get(tau, [])
                if not pairs:
                    continue
                terr = [p[0] for p in pairs if np.isfinite(p[0])]
                ierr = [p[1] for p in pairs if np.isfinite(p[1])]
                t_s = f"{np.mean(terr):.2f}" if terr else ""
                i_s = f"{np.mean(ierr):.2f}" if ierr else ""
                fh.write(f"{tech},{tau},{len(pairs)},{t_s},{i_s}\n")


def cmd_list(args):
    print(f"[fbyt_verify] active storms right now (basins={args.basins or 'all'}):")
    ids = discover_active(basins=args.basins)
    print(f"[fbyt_verify] {len(ids)} active: {', '.join(ids) if ids else '(none)'}")
    return 0 if ids else 1


# ============================ CLI ============================
def main():
    ap = argparse.ArgumentParser(description="FBYT model-verification collector + scorer.")
    sub = ap.add_subparsers(dest='cmd')

    c = sub.add_parser('collect', help="fetch+archive a-deck/b-deck and capture FBYT")
    c.add_argument('storms', nargs='*', help="explicit storm ids (default: auto-discover)")
    c.add_argument('--basins', nargs='*', help="limit discovery to these (AL EP CP WP IO SH)")
    c.add_argument('--no-fbyt', action='store_true', help="archive decks only; skip the model run")
    c.add_argument('--no-fby2', action='store_true', help="capture FBYT but not the FBY2 variant")
    c.add_argument('--fbyt-budget', type=float, default=90.0, help="per-storm FBYT time budget (s)")
    c.set_defaults(func=cmd_collect)

    r = sub.add_parser('report', help="score captured forecasts against best track")
    r.add_argument('storms', nargs='*', help="storm ids (default: all collected)")
    r.add_argument('--techs', help="comma list of tech ids (default: FBYT,FBY2,OFCL,AVNO,HWRF,HMON)")
    r.add_argument('--csv', help="also write per-tech/per-tau means to this CSV")
    r.set_defaults(func=cmd_report)

    l = sub.add_parser('list', help="show active storms (no writes)")
    l.add_argument('--basins', nargs='*', help="limit to these basins")
    l.set_defaults(func=cmd_list)

    args = ap.parse_args()
    if not getattr(args, 'func', None):
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
