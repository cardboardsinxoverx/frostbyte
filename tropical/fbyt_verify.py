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
         It gets revised for weeks and finalized post-season, LONG after the a-deck
         freezes and `collect`'s staleness gate stops seeing the storm. `refresh`
         (below) is what re-pulls it; `collect` alone would leave every finished
         storm scored against its operational fixes forever.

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

    `report` ALSO merges the render-time fb_adeck_archive snapshots
    (DATA_DIR/<AL02>/adeck_<sid>_<N>.dat, first-wins vs the banked rows) — that
    archive is the only place the house aids exist for cycles the cron missed,
    notably the whole invest phase of a later-renumbered storm.

USAGE
    python3 fbyt_verify.py collect                 # auto-discover active storms, all basins
    python3 fbyt_verify.py collect AL092026 EP062026   # explicit ids
    python3 fbyt_verify.py collect --no-fbyt       # archive decks only (skip the GFS/model run)
    python3 fbyt_verify.py refresh                 # re-pull best track for EVERY banked storm
    python3 fbyt_verify.py refresh EP062026        # ...or just one
    python3 fbyt_verify.py report                  # score everything collected so far
    python3 fbyt_verify.py report AL092026 --csv errors.csv --plot errors.png
    python3 fbyt_verify.py report AL092026 --tc-only   # NHC-style: TC-state fixes only
    python3 fbyt_verify.py list                    # what's active right now (no writes)
    python3 fbyt_verify.py calibrate               # refit FBYT's intensity calibration from the bank

Exit code (collect): 0 if at least one storm was collected, 1 if none.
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
import re
import sys
import glob
import gzip
import json
import time
import argparse
import warnings
from io import BytesIO
from datetime import datetime, timezone, timedelta
from collections import namedtuple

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
    _DEFAULT_ROOT = os.path.join(_fb_sources.ROOT, "data", "verify")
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

# FrostByte house aids. These never appear in the public deck — they exist only in
# the cron-banked fbyt.dat and in the render-time fb_adeck_archive snapshots.
HOUSE_TECHS = {'FBYT', 'FBY2', 'FBYE', 'FEMN', 'FBYX', 'FBYR'}

# BEST states that count as "a tropical (or subtropical) cyclone" for the NHC-style
# --tc-only gate. TY/ST cover JTWC WPac decks. DB/LO/EX/WV/MD stay out.
TC_STATES = {'TD', 'TS', 'HU', 'SD', 'SS', 'TY', 'ST'}

# Decks we build from NCEP_TCVITALS -- in practice every WPac/IO system, plus some
# CPac -- carry 'XX' in col 11 for their whole life, typhoon fixes included. Taken
# at face value that put Dolphin's 75-kt fixes in the same bucket as a 20-kt invest:
# --tc-only dropped the entire WPac, and the by-init-phase block turned into a
# basin split (Atlantic + EPac on one row, everything else on "genesis"). So when
# the deck declines to classify, fall back to the one fact it does give us honestly
# -- the wind -- at the standard ATCF thresholds. The floor stays at TS force: a
# 25-kt fix could be a depression or an unclassified disturbance and nothing in an
# XX deck distinguishes them, so it keeps XX and stays out of TC_STATES. That costs
# us the genuine TD phase and cannot see EX at all, which is the conservative
# direction -- it never promotes a disturbance into the TC sample.
TY_BASINS = {'WP', 'IO', 'SH'}


def _infer_state(raw, vmax, basin):
    """BEST col 11, with 'XX'/missing resolved from vmax when the deck won't say."""
    if raw and raw != 'XX':
        return raw
    if not np.isfinite(vmax) or vmax < 34.0:
        return raw
    if vmax >= 64.0:
        return 'TY' if basin in TY_BASINS else 'HU'
    return 'TS'


# One verified (tech, init, tau) forecast. terr/ierr are the classic unsigned
# scores; ibias/ate/xte are the signed decomposition (ibias + = too strong;
# ate + = fast, ahead of the verifying position along observed motion;
# xte + = right of the observed track). phase = BEST state at init time.
Rec = namedtuple('Rec', 'tech init tau terr ierr ibias ate xte phase trend')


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
    """BEST lines -> {datetime: (lat, lon, vmax, mslp, state)} (first row per time;
    radii rows dup'd). state is ATCF col 11 (TD/TS/HU/DB/LO/EX/...), '' if absent,
    with an 'XX' col 11 resolved from vmax -- see _infer_state."""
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
        st = p[10].upper() if len(p) > 10 else ''
        rows[dt] = (la, lo, vv, pp, _infer_state(st, vv, p[0].upper()))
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
        if la == 0.0 and lo == 0.0:
            # ATCF missing-position sentinel: intensity-only aids (IVCN, SHF5, DSHP
            # in some decks) file rows at 0N 0W. Keep the row for its vmax — scoring
            # it as a track lands 5000+ nm out in the Gulf of Guinea.
            la = lo = np.nan
        try:
            vv = float(p[8])
        except Exception:
            vv = np.nan
        if not (np.isfinite(la) and np.isfinite(lo)) and not (np.isfinite(vv) and vv > 0):
            continue  # neither a usable position nor a usable intensity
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


def _archive_snapshot_files(sid):
    """fb_adeck_archive render-time snapshots for one storm, newest first.

    These decks are assembled at render time by the track scripts and carry the
    house aids (FBYT/FBY2/FBYE/FEMN) for every cycle a map was drawn — including
    the whole invest phase, which the 6-hourly cron collector never sees. Layouts
    handled:
      • canonical per-storm folder   <base>/AL02/adeck_al022026_N.dat
      • renumbered storms curated into the invest folder (<base>/AL91/ holding
        BOTH adeck_al912026_* and adeck_al022026_*). Any folder containing this
        sid's snapshots is taken whole: one folder is one physical storm, so the
        co-located invest files are the same system pre-designation.
      • legacy flat snapshots directly in <base>/ (early WPac wiring). Matched by
        exact sid only — the base dir mixes storms.
    """
    base = os.environ.get("FB_ADECK_ARCHIVE_DIR")
    if not base:
        try:
            import fb_paths
            base = fb_paths.DATA_DIR
        except Exception:
            base = os.path.join(_fb_sources.ROOT, "data")
    low = sid.lower()
    files = set(glob.glob(os.path.join(base, f"adeck_{low}_*.dat")))
    try:
        subdirs = [os.path.join(base, d) for d in os.listdir(base)]
    except OSError:
        subdirs = []
    for folder in subdirs:
        if os.path.isdir(folder) and glob.glob(os.path.join(folder, f"adeck_{low}_*.dat")):
            files.update(glob.glob(os.path.join(folder, "adeck_*.dat")))

    def _key(p):  # mtime primary (snapshot counters restart across a renumber)
        try:
            mt = os.path.getmtime(p)
        except OSError:
            mt = 0.0
        m = re.search(r'_(\d+)\.dat$', p)
        return (mt, int(m.group(1)) if m else 0)
    return sorted(files, key=_key, reverse=True)


def _merge_forecasts(dst, src):
    """First-wins merge of parse_forecasts() dicts — never overwrite a banked row."""
    for key, taus in src.items():
        d = dst.setdefault(key, {})
        for tau, v in taus.items():
            d.setdefault(tau, v)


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
            la, lo, vv, pp = best[t_init][:4]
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
                    # bank_raw: also bank FBYR (the raw intensity behind FBYT) and FBYX (the
                    # raw ODE along the vortex-following track) -- what `calibrate` fits on.
                    txt = fetch_fbyt_atcf(sid, init, budget_s=fbyt_budget,
                                          include_fby2=include_fby2, bank_raw=True)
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


def _banked_storms():
    """Every storm id with anything in the bank, live or long dead. This is the set
    `refresh` walks -- deliberately NOT discover_active(), which is the whole point:
    a storm's best track keeps getting revised for weeks AFTER its a-deck freezes and
    discover_active drops it."""
    ids = set()
    for sub in ("bdeck", "adeck", "fbyt"):
        d = os.path.join(VERIFY_DIR, sub)
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if re.fullmatch(r'[A-Z]{2}\d{6}', name) and os.path.isdir(os.path.join(d, name)):
                ids.add(name)
    return sorted(ids)


def refresh_storm(sid, stamp):
    """Re-pull ONE storm's b-deck and re-bank it if NHC/JTWC has revised it.

    Truth only -- no a-deck, no FBYT model run. The a-deck is a record of what the
    guidance said at the time and is immutable once the storm ends; the b-deck is the
    only thing that still changes, so this is a cheap single fetch per storm.

    A stamped snapshot is written only when the content actually moved, so refreshing
    a dead storm nightly costs one HTTP GET and zero disk until the revision lands."""
    sid = sid.upper()
    low = sid.lower()
    summ = {'storm': sid, 'stamp': stamp, 'op': 'refresh',
            'bdeck': None, 'changed': False}

    b_url, b_txt = fetch_deck(sid, 'b')
    if not b_txt:
        print(f"  [{sid}] b-deck  -> unavailable (mirror dropped it?) — banked copy kept")
        summ['bdeck'] = {'status': 'unavailable'}
        _manifest(summ)
        return summ

    latest_p = os.path.join(VERIFY_DIR, "bdeck", sid, f"b{low}.latest.dat")
    old = ''
    if os.path.exists(latest_p):
        with open(latest_p, 'r', errors='ignore') as fh:
            old = fh.read()

    best = parse_best(b_txt)
    n_old = len(parse_best(old)) if old else 0
    changed = b_txt.strip() != old.strip()
    summ['bdeck'] = {'url': b_url, 'fixes': len(best), 'fixes_before': n_old}
    summ['changed'] = changed

    if not changed:
        print(f"  [{sid}] b-deck  -> unchanged ({len(best)} fixes)")
        _manifest(summ)
        return summ

    # Revised. Keep the superseded copy under its own stamp so a re-score can be
    # explained ("the truth moved"), then promote the new text to latest.
    _atomic_write(os.path.join(VERIFY_DIR, "bdeck", sid, f"b{low}.{stamp}.dat"), b_txt)
    _atomic_write(latest_p, b_txt)
    d = len(best) - n_old
    print(f"  [{sid}] b-deck  -> REVISED: {n_old} -> {len(best)} fixes "
          f"({d:+d}); re-score this storm")
    _manifest(summ)
    return summ


def cmd_refresh(args):
    os.makedirs(VERIFY_DIR, exist_ok=True)
    _now = datetime.now(timezone.utc)
    _cyc = _now.replace(hour=(_now.hour // 6) * 6, minute=0, second=0, microsecond=0)
    stamp = f"{_cyc:%Y%m%d%H}"

    ids = [a.upper() for a in args.storms] or _banked_storms()
    if not ids:
        print("[fbyt_verify] nothing banked yet — nothing to refresh.")
        return 1
    if args.basins:
        keep = {b.upper() for b in args.basins}
        ids = [s for s in ids if s[:2] in keep]
    print(f"[fbyt_verify] refreshing best track for {len(ids)} banked storm(s): "
          f"{', '.join(ids)}")

    changed = []
    for sid in ids:
        try:
            s = refresh_storm(sid, stamp)
            if s.get('changed'):
                changed.append(sid)
        except Exception as e:
            print(f"  [{sid}] FAILED: {type(e).__name__}: {e}")
    if changed:
        print(f"[fbyt_verify] {len(changed)} best track(s) revised: {', '.join(changed)}")
        print("[fbyt_verify] re-run `report` for those storms — their scores have moved.")
    else:
        print("[fbyt_verify] no best track revisions this pass.")
    return 0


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


def _dlon(d):
    """Shortest signed longitude difference (dateline-safe for WPac decks)."""
    return (d + 180.0) % 360.0 - 180.0


def _along_cross_nm(best, valid, bla, blo, fla, flo):
    """Signed along-/cross-track components (nm) of one track error, in the frame
    of the OBSERVED storm motion at the valid time. along > 0: forecast position is
    ahead of the verifying fix (fast bias); cross > 0: right of the observed track.
    Motion comes from the best fixes ±6 h (one-sided at the deck ends); returns
    (nan, nan) when the storm is quasi-stationary and the frame is undefined."""
    six = timedelta(hours=6)
    p0 = best.get(valid - six)
    p1 = best.get(valid + six)
    if p0 is None and p1 is None:
        return np.nan, np.nan
    a = p0 if p0 is not None else best[valid]
    b = p1 if p1 is not None else best[valid]
    coslat = float(np.cos(np.radians(bla)))
    mx = _dlon(b[1] - a[1]) * coslat * NM_PER_DEG
    my = (b[0] - a[0]) * NM_PER_DEG
    norm = float(np.hypot(mx, my))
    if norm < 1.0:  # < 1 nm over the sampling window: no meaningful heading
        return np.nan, np.nan
    ux, uy = mx / norm, my / norm
    ex = _dlon(flo - blo) * coslat * NM_PER_DEG
    ey = (fla - bla) * NM_PER_DEG
    return float(ex * ux + ey * uy), float(ex * uy - ey * ux)


def _obs_trend24(best, valid):
    """Observed intensity trend (kt/24h) centered on the valid time, from the best
    track: V(valid+12h) - V(valid-12h). Falls back to the one-sided 12-h change
    (doubled) at the deck ends; NaN when no finite pair exists. This is the
    lifecycle axis for the by-phase bias decomposition — the same storm
    contributes intensifying records early and weakening ones late, so the
    split is per-record, not per-storm."""
    half = timedelta(hours=12)

    def _v(dt):
        fx = best.get(dt)
        return (float(fx[2]) if fx is not None and np.isfinite(fx[2]) and fx[2] > 0
                else None)

    v0, vm, vp = _v(valid), _v(valid - half), _v(valid + half)
    if vm is not None and vp is not None:
        return vp - vm
    if v0 is not None and vp is not None:
        return (vp - v0) * 2.0
    if v0 is not None and vm is not None:
        return (v0 - vm) * 2.0
    return np.nan


def _score_storm(sid, techs, tc_only=False):
    """Score one storm. Returns [(tech, init, tau, track_err_nm, |vmax_err_kt|), ...].

    Forecast sources, first-wins on (tech, init, tau):
      1. the cron-banked house capture            verify/fbyt/<SID>/fbyt.dat
      2. render-time fb_adeck_archive snapshots, newest first — house aids AND
         peers. This is what backfills the invest phase, where the cron never ran.
      3. newest verify a-deck snapshot            (peers at anything still missing)

    tc_only applies the NHC verification convention: score only forecasts launched
    while the system was a TC (init time has a TC-state BEST fix) at valid times
    where it still was one. Genesis disturbances and remnant lows drop out.
    """
    low = sid.lower()
    bpath = os.path.join(VERIFY_DIR, "bdeck", sid, f"b{low}.latest.dat")
    if not os.path.exists(bpath):
        return []
    with open(bpath, 'r', errors='ignore') as fh:
        best = parse_best(fh.read())
    if not best:
        return []

    forecasts = {}
    fdir = os.path.join(VERIFY_DIR, "fbyt", sid)
    if os.path.isdir(fdir):
        # fbyt.dat first (the live capture wins conflicts), then any experiment files —
        # replay.dat from fbyt_replay.py carries the FBXC/XB../XI.. hindcast variants.
        fpaths = sorted(glob.glob(os.path.join(fdir, "*.dat")),
                        key=lambda p: (os.path.basename(p) != 'fbyt.dat', p))
        for p in fpaths:
            try:
                with open(p, 'r', errors='ignore') as fh:
                    _merge_forecasts(forecasts, parse_forecasts(fh.read(), techs=techs))
            except OSError:
                continue
    for p in _archive_snapshot_files(sid):
        try:
            with open(p, 'r', errors='ignore') as fh:
                _merge_forecasts(forecasts, parse_forecasts(fh.read(), techs=techs))
        except OSError:
            continue
    adir = os.path.join(VERIFY_DIR, "adeck", sid)
    peer = techs - HOUSE_TECHS
    if peer and os.path.isdir(adir):
        snaps = sorted(f for f in os.listdir(adir) if f.endswith('.dat'))
        if snaps:  # newest snapshot carries the fullest accumulated a-deck for this storm
            with open(os.path.join(adir, snaps[-1]), 'r', errors='ignore') as fh:
                _merge_forecasts(forecasts, parse_forecasts(fh.read(), techs=peer))

    recs = []
    for (tech, init), taus in forecasts.items():
        if tech not in techs:
            continue
        fix0 = best.get(init)
        phase = fix0[4] if fix0 is not None else ''
        if tc_only and phase not in TC_STATES:
            continue
        for tau, (la, lo, vv) in taus.items():
            if tau not in VERIFY_TAUS:
                continue
            valid = init + timedelta(hours=tau)
            truth = best.get(valid)
            if truth is None:
                continue
            bla, blo, bvv, _bp, bst = truth
            if tc_only and bst not in TC_STATES:
                continue
            if np.isfinite(la) and np.isfinite(lo):
                terr = float(_haversine_nm(la, lo, bla, blo))
                ate, xte = _along_cross_nm(best, valid, bla, blo, la, lo)
            else:
                terr = ate = xte = np.nan
            # vmax <= 0 is the ATCF "missing" convention (track-only aids like CLP5)
            ok_v = np.isfinite(vv) and vv > 0 and np.isfinite(bvv) and bvv > 0
            ierr = abs(float(vv) - float(bvv)) if ok_v else np.nan
            ibias = float(vv) - float(bvv) if ok_v else np.nan
            if np.isfinite(terr) or np.isfinite(ierr):
                recs.append(Rec(tech, init, tau, terr, ierr, ibias, ate, xte, phase,
                                _obs_trend24(best, valid)))
    return recs


DEFAULT_TECHS = ['FBYT', 'FBY2', 'FEMN', 'FBYE', 'OFCL', 'OFCI', 'TVCN', 'IVCN',
                 'AVNO', 'HFSA', 'HFSB', 'HWRF', 'HMON', 'DSHP', 'LGEM', 'CLP5', 'SHF5']

# Aids whose lat/lon rows are just a carrier track (statistical intensity aids ride
# the CLP5/extrap track) — meaningless in track panels. And track-only baselines
# whose vmax is 0/absent — meaningless in intensity panels (the vmax<=0 guard in
# _score_storm already blanks most of these; the sets keep plots uncluttered).
TRACK_CARRIER = {'DSHP', 'LGEM', 'SHF5', 'IVCN'}
TRACK_ONLY = {'CLP5', 'XTRP', 'TABS', 'TABM', 'TABD'}


def cmd_report(args):
    techs = {t.upper() for t in (args.techs.split(',') if args.techs else DEFAULT_TECHS)}
    if args.storms:
        storms = [s.upper() for s in args.storms]
    else:
        bdir = os.path.join(VERIFY_DIR, "bdeck")
        storms = sorted(os.listdir(bdir)) if os.path.isdir(bdir) else []
    if not storms:
        print(f"[fbyt_verify] no collected storms under {VERIFY_DIR} yet.")
        return 1

    # Score each storm; keep per-record keys for the homogeneous comparison and
    # pool per tech/tau for the classic tables.
    allrecs, pool = {}, {}
    for sid in storms:
        recs = _score_storm(sid, techs, tc_only=args.tc_only)
        allrecs[sid] = recs
        for r in recs:
            pool.setdefault(r.tech, {}).setdefault(r.tau, []).append(r)

    if not pool:
        print("[fbyt_verify] nothing scoreable yet — need matching forecast valid times "
              "and best-track fixes (storms are probably still too young).")
        return 1

    pref = [t for t in DEFAULT_TECHS if t in pool]
    order = pref + [t for t in sorted(pool) if t not in pref]

    gate = "  [TC-only: init+valid while TD/TS/HU]" if args.tc_only else ""
    print(f"\n[fbyt_verify] verification over {len(storms)} storm(s): "
          f"{', '.join(storms)}{gate}")
    print("Mean track error (nm) — lower is better:")
    _print_table(pool, order, 'terr')
    print("\nMean intensity error (kt) — lower is better:")
    _print_table(pool, order, 'ierr')
    print("\nMean intensity bias (kt) — signed: + too strong / − too weak:")
    _print_table(pool, order, 'ibias', signed=True)
    print("\nMean along-track bias (nm) — signed: + fast, ahead / − slow, behind:")
    _print_table(pool, order, 'ate', signed=True)
    print("\nMean cross-track bias (nm) — signed: + right of track / − left:")
    _print_table(pool, order, 'xte', signed=True)

    _print_homogeneous(allrecs, order, base='FBYT')
    _print_homog_by_tau(allrecs, base='FBYT', vs='OFCL')
    _print_phase_block(allrecs, tech='FBYT')
    byp = ([t.upper() for t in args.by_phase.split(',')] if args.by_phase
           else ['FBYT'])
    _print_lifecycle_block(allrecs, techs=[t for t in byp if t in pool])

    if args.csv:
        _write_csv(args.csv, pool, order)
        print(f"\n[fbyt_verify] wrote per-tech/per-tau means to {args.csv}")
    if args.plot:
        try:
            _plot_errors(args.plot, pool, order, storms, args.tc_only)
            print(f"[fbyt_verify] wrote error-vs-lead plot to {args.plot}")
        except Exception as e:
            print(f"[fbyt_verify] plot failed: {type(e).__name__}: {e}")
    return 0


def _index_records(allrecs):
    """(storm, init, tau) -> {tech: Rec} across every scored storm."""
    idx = {}
    for sid, recs in allrecs.items():
        for r in recs:
            idx.setdefault((sid, r.init, r.tau), {})[r.tech] = r
    return idx


def _print_homogeneous(allrecs, order, base='FBYT'):
    """Pairwise base-vs-peer restricted to the COMMON (storm, init, tau) sample.

    The pooled tables above mix samples — OFCL only exists once advisories began,
    while the house aids cover the invest phase too — so raw row-vs-row reads are
    unfair. This is the NHC convention: compare only forecasts both aids made and
    that verified. skill% = (peer − base) / peer × 100; positive means base wins.
    """
    idx = _index_records(allrecs)
    if not any(base in m for m in idx.values()):
        print(f"\n(no {base} forecasts scored — homogeneous comparison skipped)")
        return
    print(f"\nHomogeneous vs {base} (common init+tau sample; "
          f"skill% > 0 means {base} wins):")
    hdr = (f"  {'tech':<6}{'n':>5}{base + '-trk':>10}{'peer-trk':>10}{'skill%':>8}"
           f"{'n':>6}{base + '-int':>10}{'peer-int':>10}{'skill%':>8}")
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    for peer in order:
        if peer == base:
            continue
        tt_b, tt_p, ii_b, ii_p = [], [], [], []
        for m in idx.values():
            if base in m and peer in m:
                rb, rp = m[base], m[peer]
                if np.isfinite(rb.terr) and np.isfinite(rp.terr):
                    tt_b.append(rb.terr)
                    tt_p.append(rp.terr)
                if np.isfinite(rb.ierr) and np.isfinite(rp.ierr):
                    ii_b.append(rb.ierr)
                    ii_p.append(rp.ierr)
        if not tt_b and not ii_b:
            continue

        def _blk(b, p):
            if not b:
                return f"{'-':>10}{'-':>10}{'-':>8}"
            mb, mp = np.mean(b), np.mean(p)
            sk = (mp - mb) / mp * 100.0 if mp > 0 else np.nan
            return f"{mb:>10.1f}{mp:>10.1f}{sk:>8.1f}"

        print(f"  {peer:<6}{len(tt_b):>5}" + _blk(tt_b, tt_p)
              + f"{len(ii_b):>6}" + _blk(ii_b, ii_p))


def _print_homog_by_tau(allrecs, base='FBYT', vs='OFCL'):
    """The headline question — 'is FBYT beating OFCL at 48 h?' — needs the
    homogeneous comparison broken out per lead, not pooled across leads."""
    idx = _index_records(allrecs)
    rows = []
    for tau in VERIFY_TAUS:
        tt_b, tt_p, ii_b, ii_p = [], [], [], []
        for (sid, init, t), m in idx.items():
            if t != tau or base not in m or vs not in m:
                continue
            rb, rp = m[base], m[vs]
            if np.isfinite(rb.terr) and np.isfinite(rp.terr):
                tt_b.append(rb.terr)
                tt_p.append(rp.terr)
            if np.isfinite(rb.ierr) and np.isfinite(rp.ierr):
                ii_b.append(rb.ierr)
                ii_p.append(rp.ierr)
        if tt_b or ii_b:
            rows.append((tau, tt_b, tt_p, ii_b, ii_p))
    if not rows:
        return
    print(f"\n{base} vs {vs} by lead (homogeneous):")
    hdr = (f"  {'tau':>5}{'n':>5}{base + '-trk':>10}{vs + '-trk':>10}{'skill%':>8}"
           f"{'n':>6}{base + '-int':>10}{vs + '-int':>10}{'skill%':>8}")
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    for tau, tt_b, tt_p, ii_b, ii_p in rows:

        def _blk(b, p):
            if not b:
                return f"{'-':>10}{'-':>10}{'-':>8}"
            mb, mp = np.mean(b), np.mean(p)
            sk = (mp - mb) / mp * 100.0 if mp > 0 else np.nan
            return f"{mb:>10.1f}{mp:>10.1f}{sk:>8.1f}"

        print(f"  f{tau:03d}{len(tt_b):>6}" + _blk(tt_b, tt_p)
              + f"{len(ii_b):>6}" + _blk(ii_b, ii_p))


def _plot_errors(path, pool, order, storms, tc_only):
    """Four-panel verification chart: unsigned mean errors on top (every tech) and
    the signed bias decomposition below (focus aids only — a 16-line bias panel is
    unreadable). House aids hot, OFCL dashed white."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    BG, FG, GRID = '#101418', '#d7dde3', '#2a3138'
    HOT = {'FBYT': ('#00BFFF', 2.8), 'FBY2': ('#7FDBFF', 1.7), 'FEMN': ('#3FA7D6', 1.7),
           'FBYE': ('#9AD1F5', 1.7), 'OFCL': ('#FFFFFF', 2.2)}
    FOCUS = set(HOT) | {'AVNO'}

    def _series(tech, field):
        xs, ys = [], []
        for tau in VERIFY_TAUS:
            vals = [v for v in (getattr(r, field) for r in pool.get(tech, {}).get(tau, []))
                    if np.isfinite(v)]
            if vals:
                xs.append(tau)
                ys.append(float(np.mean(vals)))
        return xs, ys

    fig, axes = plt.subplots(2, 2, figsize=(13.2, 10.6), facecolor=BG)
    panels = ((axes[0][0], 'terr', 'mean track error (nm)', TRACK_CARRIER, None),
              (axes[0][1], 'ierr', 'mean |Vmax error| (kt)', TRACK_ONLY, None),
              (axes[1][0], 'ibias', 'Vmax bias (kt) — + too strong', TRACK_ONLY, FOCUS),
              (axes[1][1], 'ate', 'along (solid, + fast) / cross (dotted, + right) '
                                  'bias (nm)', TRACK_CARRIER, FOCUS))
    for ax, field, ylab, skip, only in panels:
        ax.set_facecolor(BG)
        for tech in order:
            if tech in skip or (only is not None and tech not in only):
                continue
            xs, ys = _series(tech, field)
            if not xs:
                continue
            col, lw = HOT.get(tech, (None, 1.2))
            ln = ax.plot(xs, ys, marker='o', ms=3.5, lw=lw, color=col,
                         alpha=1.0 if tech in HOT else 0.65, label=tech,
                         ls='--' if tech == 'OFCL' else '-')
            if field == 'ate':  # cross-track rides the same color, dotted
                xs2, ys2 = _series(tech, 'xte')
                if xs2:
                    ax.plot(xs2, ys2, ls=':', lw=max(lw - 0.6, 1.0), marker='o',
                            ms=2.5, color=ln[0].get_color(), alpha=0.9,
                            label='_nolegend_')
        if field in ('ibias', 'ate'):
            ax.axhline(0.0, color=FG, lw=0.8, alpha=0.5)
        ax.set_xticks(VERIFY_TAUS)
        ax.set_xlabel('forecast lead (h)', color='#00BFFF')
        ax.set_ylabel(ylab, color='#00BFFF')
        ax.tick_params(colors=FG)
        ax.grid(color=GRID, lw=0.6)
        for s in ax.spines.values():
            s.set_color(GRID)
        ax.legend(fontsize=7, ncol=2, facecolor=BG, edgecolor=GRID,
                  labelcolor=FG, loc='best')
    nfb = max((len(v) for v in pool.get('FBYT', {}).values()), default=0)
    gate = '  ·  TC-only' if tc_only else ''
    fig.suptitle(f"FBYT verification — {', '.join(storms)}{gate}  ·  "
                 f"n(FBYT) ≤ {nfb}/lead", color=FG, fontsize=11)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(path, dpi=150, facecolor=BG, bbox_inches='tight')
    plt.close(fig)


def _print_table(pool, order, field, signed=False, w=6):
    hdr = "  " + "tech".ljust(w) + "".join(f"{f'f{t:03d}':>9}" for t in VERIFY_TAUS) + f"{'n':>7}"
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    fmt = '+.1f' if signed else '.1f'
    for tech in order:
        row = "  " + tech.ljust(w)
        ntot = 0
        for tau in VERIFY_TAUS:
            recs = pool.get(tech, {}).get(tau, [])
            vals = [v for v in (getattr(r, field) for r in recs) if np.isfinite(v)]
            ntot = max(ntot, len(recs))
            row += f"{(format(np.mean(vals), fmt) if vals else '-'):>9}"
        row += f"{ntot:>7}"
        print(row)


def _print_phase_block(allrecs, tech='FBYT'):
    """Split the house aid's sample by what it was initialized ON — a genesis-stage
    disturbance (DB/LO/WV...) vs an already-classified TC — to localize where the
    intensity balloon and track error actually come from. Skipped when the sample
    is single-phase (e.g. under --tc-only, which drops the genesis class)."""
    pool = {}
    for recs in allrecs.values():
        for r in recs:
            if r.tech != tech:
                continue
            label = f"{tech}/tc-init" if r.phase in TC_STATES else f"{tech}/genesis"
            pool.setdefault(label, {}).setdefault(r.tau, []).append(r)
    if len(pool) < 2:
        return
    order = [l for l in (f"{tech}/genesis", f"{tech}/tc-init") if l in pool]
    print(f"\n{tech} by init phase — track error (nm):")
    _print_table(pool, order, 'terr', w=14)
    print(f"\n{tech} by init phase — intensity bias (kt, + too strong):")
    _print_table(pool, order, 'ibias', signed=True, w=14)


PHASE_INT_KT24 = 10.0   # |observed trend| >= this splits intensifying/weakening from steady


def _print_lifecycle_block(allrecs, techs=('FBYT',)):
    """Signed-bias decomposition by what the storm was OBSERVED doing at the VALID
    time — intensifying / steady / weakening at ±PHASE_INT_KT24 kt/24h from the
    best track. The init-phase block above localizes the genesis balloon; this one
    answers the follow-on question: in which part of the life cycle does the model
    miss, and in which direction. Records with an undefined trend (deck ends,
    missing vmax) drop out, so the phase n's sum to slightly less than the total."""
    for tech in techs:
        pool = {}
        for recs in allrecs.values():
            for r in recs:
                if r.tech != tech or not np.isfinite(r.trend):
                    continue
                cls = ('intensifying' if r.trend >= PHASE_INT_KT24 else
                       'weakening' if r.trend <= -PHASE_INT_KT24 else 'steady')
                pool.setdefault(f"{tech}/{cls}", {}).setdefault(r.tau, []).append(r)
        if not pool:
            continue
        order = [lbl for lbl in (f"{tech}/intensifying", f"{tech}/steady",
                                 f"{tech}/weakening") if lbl in pool]
        print(f"\n{tech} by observed phase at valid time (±{PHASE_INT_KT24:.0f} kt/24h)"
              f" — intensity bias (kt, + too strong):")
        _print_table(pool, order, 'ibias', signed=True, w=18)
        print(f"\n{tech} by observed phase at valid time — intensity error (kt):")
        _print_table(pool, order, 'ierr', w=18)


def _write_csv(path, pool, order):
    cols = (('terr', 'mean_track_err_nm'), ('ierr', 'mean_intensity_err_kt'),
            ('ibias', 'mean_vmax_bias_kt'), ('ate', 'mean_along_bias_nm'),
            ('xte', 'mean_cross_bias_nm'))
    with open(path, 'w') as fh:
        fh.write("tech,tau,n," + ",".join(name for _f, name in cols) + "\n")
        for tech in order:
            for tau in VERIFY_TAUS:
                recs = pool.get(tech, {}).get(tau, [])
                if not recs:
                    continue
                out = [tech, str(tau), str(len(recs))]
                for field, _name in cols:
                    vals = [v for v in (getattr(r, field) for r in recs) if np.isfinite(v)]
                    out.append(f"{np.mean(vals):.2f}" if vals else "")
                fh.write(",".join(out) + "\n")


def cmd_list(args):
    print(f"[fbyt_verify] active storms right now (basins={args.basins or 'all'}):")
    ids = discover_active(basins=args.basins)
    print(f"[fbyt_verify] {len(ids)} active: {', '.join(ids) if ids else '(none)'}")
    return 0 if ids else 1


# ============================ calibrate ============================
CAL_TAUS = tuple(range(6, 121, 6))
CAL_SHOW = (12, 24, 36, 48, 72, 96, 120)


def _cal_gain_at(dtg, tau, v0=None, basin=None):
    """The calibration gain a banked row with this init was EMITTED under (1.0 = raw),
    weak-system factor included when that entry carries one."""
    import fbyt
    a = None
    for entry in fbyt.INTENSITY_CAL_HISTORY:
        if dtg >= entry[0]:
            a = fbyt.intensity_cal_gain(tau, entry[1], entry[2], v0_kt=v0, basin=basin,
                                        weak=entry[3] if len(entry) > 3 else None)
    return 1.0 if a is None else a


def _cal_cases(tech, storms=None):
    """[(sid, tau, v0, raw_change, observed_change)] for one house aid, current intensity
    ODE only. raw_change un-does whichever calibration the row was emitted under, so rows
    banked before and after a change of constants pool into one fit. Rows sitting on the
    intensity floor are censored (the raw value is unrecoverable) and dropped."""
    import fbyt
    bdir = os.path.join(VERIFY_DIR, "bdeck")
    sids = storms or (sorted(os.listdir(bdir)) if os.path.isdir(bdir) else [])
    cases = []
    exact = {'FBYR'} if tech == 'FBYT' else set()      # FBYT's raw twin, banked since 2026-09-18
    for sid in sids:
        bpath = os.path.join(bdir, sid, f"b{sid.lower()}.latest.dat")
        if not os.path.exists(bpath):
            continue
        with open(bpath, 'r', errors='ignore') as fh:
            best = parse_best(fh.read())
        fc = {}
        srcs = [os.path.join(VERIFY_DIR, "fbyt", sid, "fbyt.dat")] + _archive_snapshot_files(sid)
        for src in srcs:            # same first-wins order as _score_storm
            try:
                with open(src, 'r', errors='ignore') as fh:
                    _merge_forecasts(fc, parse_forecasts(fh.read(), techs={tech} | exact))
            except OSError:
                continue
        for (_t, init), taus in fc.items():
            if _t != tech:
                continue
            rawrow = fc.get(('FBYR', init)) if exact else None
            dtg = f"{init:%Y%m%d%H}"
            if dtg < fbyt.INTENSITY_ODE_EPOCH or 0 not in taus:
                continue
            v0 = taus[0][2]
            if not (np.isfinite(v0) and v0 > 0):
                continue
            for tau in CAL_TAUS:
                truth = best.get(init + timedelta(hours=tau))
                if tau not in taus or truth is None:
                    continue
                vf, vo = taus[tau][2], truth[2]
                if not (np.isfinite(vf) and vf > 0 and np.isfinite(vo) and vo > 0):
                    continue
                if rawrow is not None and tau in rawrow and rawrow[tau][2] > 0:
                    vf, g = rawrow[tau][2], 1.0          # the banked raw value itself
                else:
                    g = 1.0 if tech in ('FBYX', 'FBYR') else _cal_gain_at(dtg, tau, v0, sid[:2])
                if g < 1.0 and vf <= fbyt.V_FLOOR_KT:
                    continue
                cases.append((sid, tau, float(v0), (float(vf) - float(v0)) / g,
                              float(vo) - float(v0)))
    return cases


def _cal_fit(d, tau, y):
    """Least squares for y = (a0 + a1*tau/120) * d, through the origin."""
    X = np.c_[d, d * tau / 120.0]
    return np.linalg.lstsq(X, y, rcond=None)[0]


def cmd_calibrate(args):
    """Refit fbyt.INTENSITY_CAL from the bank and say, on held-out storms, what it buys."""
    import fbyt
    storms = [s.upper() for s in args.storms] or None
    cases = _cal_cases(args.tech, storms)
    nst = len({c[0] for c in cases})
    if nst < 8 or len(cases) < 500:
        print(f"[fbyt_verify] calibrate: only {len(cases)} cases / {nst} storms from the "
              f"current intensity ODE (init >= {fbyt.INTENSITY_ODE_EPOCH}) -- too few to fit.")
        return 1
    sid = np.array([c[0] for c in cases])
    tau, v0, d, y = np.array([c[1:] for c in cases], float).T
    a0, a1 = _cal_fit(d, tau, y)
    cur0, cur1 = fbyt.INTENSITY_CAL_A0, fbyt.INTENSITY_CAL_A1

    def _err(g):                       # error of V0 + g*raw_change, floored like the model
        return np.maximum(v0 + g * d, fbyt.V_FLOOR_KT) - (v0 + y)

    held = np.full(len(d), np.nan)     # refit scored leave-one-STORM-out
    for s in sorted(set(sid)):
        te = sid == s
        b0, b1 = _cal_fit(d[~te], tau[~te], y[~te])
        held[te] = _err(np.clip(b0 + b1 * tau / 120.0, 0.0, 1.0))[te]
    rows = [("raw model", _err(np.ones_like(d))),
            ("no change (persistence)", -y),
            (f"live  {cur0:.3f} + {cur1:.3f}*t/120", _err(np.clip(cur0 + cur1 * tau / 120.0, 0, 1))),
            (f"refit {a0:.3f} + {a1:.3f}*t/120  [held-out]", held)]
    if fbyt.INTENSITY_CAL_WEAK:
        wf = np.array([fbyt.intensity_cal_weak_factor(v, s_[:2]) for v, s_ in zip(v0, sid)])
        rows.insert(3, ("live, with the weak-system factor (as run)",
                        _err(np.clip(cur0 + cur1 * tau / 120.0, 0, 1) * wf)))
    print(f"\n[fbyt_verify] {args.tech} intensity calibration: {len(cases)} forecasts, {nst} storms, "
          f"init >= {fbyt.INTENSITY_ODE_EPOCH}")
    print("Mean |intensity error| (kt):")
    print(f"  {'':40s}" + "".join(f"{'f%03d' % t:>7s}" for t in CAL_SHOW) + f"{'all':>8s}")
    for name, e in rows:
        print(f"  {name:40s}" + "".join(f"{np.abs(e[tau == t]).mean():7.1f}" for t in CAL_SHOW)
              + f"{np.abs(e).mean():8.2f}")
    print("Share of the raw forecast change that verified (1.0 = the model is the right size):")
    print(f"  {'':40s}" + "".join(
        f"{(d[tau == t] @ y[tau == t]) / max(d[tau == t] @ d[tau == t], 1e-9):7.2f}"
        for t in CAL_SHOW))

    # --- the weak-system factor: one k per basin group, on top of the LIVE line ---------
    wk = fbyt.INTENSITY_CAL_WEAK or {'v_lo': 30.0, 'v_hi': 40.0, 'k': {}}
    w = 1.0 - np.clip((v0 - wk['v_lo']) / max(wk['v_hi'] - wk['v_lo'], 1e-6), 0.0, 1.0)
    x = np.clip(cur0 + cur1 * tau / 120.0, 0.0, 1.0) * d          # today's line, no factor
    bas = np.array([s[:2] for s in sid])
    print(f"\nWeak-system factor (full below {wk['v_lo']:.0f} kt, gone by {wk['v_hi']:.0f}); "
          f"MAE over the inits it touches, refit scored leave-one-storm-out:")
    print(f"  {'basins':10s} {'storms':>6s} {'n':>6s} {'live k':>7s} {'refit k':>8s} {'folds':>12s} "
          f"{'no factor':>10s} {'live k':>8s} {'refit':>7s} {'no change':>10s}")
    groups = [("AL/EP/CP", np.isin(bas, ['AL', 'EP', 'CP']))] + [
        (b, bas == b) for b in sorted(set(bas)) if b not in ('AL', 'EP', 'CP')]
    for name, grp in groups:
        m = grp & (w > 0)
        if len(set(sid[m])) < 5 or m.sum() < 200:
            continue
        def _k(sel):
            aa, bb = (x * w)[sel], (y - x * (1 - w))[sel]
            return float((aa @ bb) / max(aa @ aa, 1e-9))
        folds, held = [], np.full(len(d), np.nan)
        for s in sorted(set(sid[m])):
            kk = _k(m & (sid != s))
            folds.append(kk)
            te = m & (sid == s)
            held[te] = np.maximum(v0[te] + x[te] * (1 - w[te] * (1 - kk)), fbyt.V_FLOOR_KT) - (v0[te] + y[te])
        livek = [wk['k'].get(b_, 1.0) for b_ in sorted(set(bas[m]))]
        lk = float(np.mean(livek))
        e0 = np.abs(np.maximum(v0[m] + x[m], fbyt.V_FLOOR_KT) - (v0[m] + y[m])).mean()
        e1 = np.abs(np.maximum(v0[m] + x[m] * (1 - w[m] * (1 - lk)), fbyt.V_FLOOR_KT) - (v0[m] + y[m])).mean()
        print(f"  {name:10s} {len(set(sid[m])):6d} {m.sum():6d} {lk:7.2f} {_k(m):8.2f} "
              f"{min(folds):5.2f}..{max(folds):4.2f} {e0:10.2f} {e1:8.2f} {np.nanmean(np.abs(held[m])):7.2f} "
              f"{np.abs(y[m]).mean():10.2f}")
    print("  (adopt a k only where the folds agree and 'refit' beats both 'no factor' and 'no change')")

    for tech in ('FBY2', 'FBYE', 'FEMN'):     # same integrator: does the FBYT line carry?
        oc = _cal_cases(tech, storms)
        if len(oc) < 200:
            continue
        ot, ov0, od, oy = np.array([c[1:] for c in oc], float).T
        raw = np.abs(od - oy).mean()
        g = np.clip(cur0 + cur1 * ot / 120.0, 0.0, 1.0)
        cal = np.abs(np.maximum(ov0 + g * od, fbyt.V_FLOOR_KT) - (ov0 + oy)).mean()
        b0, b1 = _cal_fit(od, ot, oy)
        print(f"  {tech}: raw {raw:.1f} -> {cal:.1f} kt under the live FBYT constants "
              f"(own best line {b0:.3f} + {b1:.3f}*t/120, {len({c[0] for c in oc})} storms)")

    drift = max(abs((a0 + a1 * t / 120.0) - (cur0 + cur1 * t / 120.0)) for t in (24, 72, 120))
    if drift < 0.05:
        print(f"\nRefit agrees with the live constants to within {drift:.2f} at every lead "
              f"-- nothing to change.")
    else:
        nxt = f"{datetime.now(timezone.utc) + timedelta(hours=6):%Y%m%d}"
        print(f"\nRefit differs from the live constants by up to {drift:.2f}. To adopt it, "
              f"APPEND to fbyt.INTENSITY_CAL_HISTORY (never edit an old entry):\n"
              f"    ('{nxt}HH', {a0:.3f}, {a1:.3f}),      # HH = the first synoptic cycle "
              f"that will run the new numbers")
    return 0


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
    r.add_argument('--techs', help=f"comma list of tech ids (default: {','.join(DEFAULT_TECHS)})")
    r.add_argument('--csv', help="also write per-tech/per-tau means to this CSV")
    r.add_argument('--plot', help="write a two-panel error-vs-lead PNG here")
    r.add_argument('--tc-only', action='store_true',
                   help="NHC convention: only score forecasts whose init AND valid "
                        "times fall on TC-state best-track fixes (drops genesis/remnant)")
    r.add_argument('--by-phase',
                   help="comma list of techs for the lifecycle bias decomposition "
                        "(observed intensifying/steady/weakening at valid time; "
                        "default FBYT)")
    r.set_defaults(func=cmd_report)

    f = sub.add_parser('refresh', help="re-pull best track for banked storms (incl. dead ones)")
    f.add_argument('storms', nargs='*', help="storm ids (default: everything in the bank)")
    f.add_argument('--basins', nargs='*', help="limit to these (AL EP CP WP IO SH)")
    f.set_defaults(func=cmd_refresh)

    l = sub.add_parser('list', help="show active storms (no writes)")
    l.add_argument('--basins', nargs='*', help="limit to these basins")
    l.set_defaults(func=cmd_list)

    k = sub.add_parser('calibrate', help="refit fbyt.INTENSITY_CAL from the bank (no writes)")
    k.add_argument('storms', nargs='*', help="storm ids (default: everything in the bank)")
    k.add_argument('--tech', default='FBYT',
                   help="aid to fit (default FBYT). FBYX = the raw ODE along the vortex-following "
                        "track; fit it before moving VORTEX_FOLLOW_INTENSITY to 'follow'.")
    k.set_defaults(func=cmd_calibrate)

    args = ap.parse_args()
    if not getattr(args, 'func', None):
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
