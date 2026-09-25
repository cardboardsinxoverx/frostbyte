#!/usr/bin/env python3
"""GEFS severe-outlook verification collector + scorer.

WHY THIS EXISTS
    gefs_severe.py turns the 31-member GEFS into day-1..14 hazard probabilities,
    and those probabilities are ENVIRONMENT fractions — the share of members whose
    environment meets a hazard's criteria somewhere in a convective day. That is a
    different, and much larger, quantity than the probability of a severe report
    near a point, which is what a reader actually wants. Nobody knows the mapping
    between them yet, because it has never been measured.

    Measuring it needs paired history: what was forecast, and what happened. This
    banks both, every cycle, as they happen.

      1. The forecast probabilities — the thing under test. They are derived from
         a 31-member, ~400 MB per-cycle member cache that gefs_severe prunes to
         KEEP_CYCLES=2. Miss a cycle and re-deriving it means re-downloading the
         whole GEFS run. THIS is the piece that has to be captured live.
      2. SPC storm reports — the truth. Preliminary when first posted and revised
         for weeks afterwards, so recent days are refetched, exactly like a b-deck.

    Both are deterministic functions of public data, so one machine running this
    captures the complete record — there is nothing user-specific to gather.

    The point of the exercise: fit forecast probability -> observed frequency, so
    the 14-day product can state a calibrated number instead of a member fraction.
    An LLM cannot do this and neither can a hand-tuned threshold; it wants a few
    hundred days of paired data, which is why the banking starts before the
    fitting. Run it as a daily/6-hourly cron (see collect_severe_verify.sh).

WHAT IS AND IS NOT VERIFIABLE
    torn / hail / wind / any  verify against SPC tornado, hail and wind reports.
    thunder                   does NOT. Storm reports are severe-only, so the
                              absence of a report is not the absence of a
                              thunderstorm. It is banked (it costs nothing and a
                              lightning-based truth could be added later) but the
                              scorer refuses to score it rather than pretending.

    Verification is restricted to a CONUS mask. The GEFS crop runs to 57N and out
    over both oceans; SPC collects no reports over the Gulf, over Canada or over
    Mexico, so scoring there would pair every forecast with a guaranteed "no" and
    quietly drag the calibration toward zero.

LAYOUT   (under $FROSTBYTE_VERIFY_DIR/severe, default fb_paths.DATA_DIR/verify/severe)
    fcst/<YYYYMMDDHH>.npz     hazard probabilities (nday, ny, nx) + the
                              ensemble-mean daily-max of each ingredient, and the
                              day-window start dates that pair them to truth
    obs/<YYYYMMDD>.npz        gridded report occurrence for that convective day
    reports/<YYYYMMDD>.csv    the raw SPC filtered CSV (provenance)
    conus_mask.npz            point-in-CONUS mask for this grid (built once)
    manifest.jsonl            one JSON line appended per collection event

    The forecast side does NOT have to be collected only as it happens. The
    operational S3 bucket keeps every cycle back to GEFSv12's first operational
    run (2020-09-23), so `backfill` can re-run past cycles into the bank and
    fit a calibration now rather than after a season of collecting. It costs
    ~4.5 GB per cycle, so it defaults to a dry run.

    (The GEFSv12 REFORECAST is not used, despite being the obvious candidate.
    Its CAPE and CIN are surface-based, not the 180-0 mb mixed layer this
    engine tests, and it is 0.25-deg with 11 members. Fitting on a different
    parcel and applying to this one would bias every curve, and per usable
    member it is not even cheaper than the operational archive, which needs no
    second fetch engine at all.)

USAGE
    python3 severe_verify.py collect                # newest cached cycle + backfill truth
    python3 severe_verify.py collect --cycle 2026072512
    python3 severe_verify.py collect --fetch        # pull the GEFS run if not cached (~4.5 GB)
    python3 severe_verify.py backfill --start 20210301 --months 3 4 5 6 --every 3
    python3 severe_verify.py backfill --start 20210301 --max-cycles 20 --yes
    python3 severe_verify.py obs --days 30          # truth only, no forecast
    python3 severe_verify.py report                 # reliability / Brier / BSS
    python3 severe_verify.py report --hazard torn --csv pairs.csv
    python3 severe_verify.py list                   # what is banked

Exit code (collect): 0 if anything was banked, 1 if nothing.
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
import sys
import json
import time
import logging
import argparse
from datetime import datetime, timedelta, timezone

import numpy as np
import requests

log = logging.getLogger("severe_verify")

try:
    import fb_paths
    _DEFAULT_ROOT = os.path.join(fb_paths.DATA_DIR, "verify")
except Exception:                                     # noqa: BLE001
    _DEFAULT_ROOT = os.path.join(os.getcwd(), "data", "verify")

VERIFY_DIR = os.path.join(
    os.environ.get("FROSTBYTE_VERIFY_DIR") or _DEFAULT_ROOT, "severe")
FCST_DIR = os.path.join(VERIFY_DIR, "fcst")
OBS_DIR = os.path.join(VERIFY_DIR, "obs")
REPORTS_DIR = os.path.join(VERIFY_DIR, "reports")
MANIFEST = os.path.join(VERIFY_DIR, "manifest.jsonl")

HEADERS = {"User-Agent": "FrostByte-severe-verify/1.0 (weather verification)"}
SPC_REPORTS = "https://www.spc.noaa.gov/climo/reports/{ymd}_rpts_filtered.csv"

# SPC verifies outlooks against reports within 25 statute miles of a point. Using
# their radius keeps the fitted calibration comparable to SPC's own numbers.
RADIUS_KM = float(os.environ.get("FROSTBYTE_SEVERE_RADIUS_KM", 40.2))

# How far back `collect` backfills truth, and how long a day stays "young" enough
# to be worth refetching. Storm reports are preliminary for weeks: local offices
# add, remove and relocate them during damage surveys, so a day banked the
# morning after is not the day that will finally be scored.
BACKFILL_DAYS = int(os.environ.get("FROSTBYTE_SEVERE_BACKFILL", 10))
REFETCH_DAYS = int(os.environ.get("FROSTBYTE_SEVERE_REFETCH", 21))

# Report types SPC publishes, keyed by the second column of each section header.
# The sections are concatenated into one CSV and a section with no reports is
# omitted entirely, so they must be detected by header, never by position.
_SECTION_BY_HEADER = {"F_Scale": "torn", "Size": "hail", "Speed": "wind"}
REPORT_TYPES = ("torn", "hail", "wind")

# Forecast hazard -> the observed field that verifies it. None = unverifiable.
HAZARD_OBS = {"torn": "torn", "hail": "hail", "wind": "wind",
              "any": "any", "thunder": None}


# ===========================================================================
# grid + CONUS mask
# ===========================================================================
def grid():
    """(lats, lons) of the gefs_severe CONUS crop. Imported rather than
    re-derived so the two can never drift apart."""
    import gefs_severe as gs
    return np.asarray(gs.LATS, float), np.asarray(gs.LONS, float)


def _mask_path():
    return os.path.join(VERIFY_DIR, "conus_mask.npz")


def conus_mask(lats=None, lons=None, rebuild=False):
    """Boolean (ny, nx): grid points inside the CONUS, where SPC collects reports.

    Built from the Natural Earth admin-1 state polygons already cached by
    cartopy, so this never triggers a download. If they are missing, falls back
    to a coarse bounding box and says so loudly — the fallback still includes
    ocean and southern Canada, which biases every score computed under it.
    """
    if lats is None or lons is None:
        lats, lons = grid()
    path = _mask_path()
    if not rebuild and os.path.exists(path):
        try:
            with np.load(path) as z:
                if (z["lats"].shape == lats.shape and z["lons"].shape == lons.shape
                        and np.allclose(z["lats"], lats)
                        and np.allclose(z["lons"], lons)):
                    return z["mask"]
        except Exception:                             # noqa: BLE001
            pass                                      # rebuild below

    ny, nx = len(lats), len(lons)
    mask = None
    try:
        from cartopy.io import shapereader as shpreader
        import shapely.geometry as sgeom
        from shapely.ops import unary_union
        from shapely.prepared import prep
        shp = shpreader.natural_earth(resolution="10m", category="cultural",
                                      name="admin_1_states_provinces")
        if not os.path.exists(shp):
            raise FileNotFoundError(shp)
        geoms = [
            r.geometry for r in shpreader.Reader(shp).records()
            if (r.attributes.get("admin") == "United States of America"
                # Alaska and Hawaii fall outside this crop anyway; excluding
                # them keeps the union small and the prepared test fast.
                and r.attributes.get("name") not in ("Alaska", "Hawaii"))
        ]
        if geoms:
            poly = prep(unary_union(geoms))
            mask = np.zeros((ny, nx), bool)
            for j, la in enumerate(lats):
                for i, lo in enumerate(lons):
                    mask[j, i] = poly.contains(sgeom.Point(lo, la))
    except Exception as e:                            # noqa: BLE001
        log.warning("CONUS polygons unavailable (%s: %s)", type(e).__name__, e)

    if mask is None or not mask.any():
        log.warning("FALLING BACK to a bounding-box CONUS mask — it includes "
                    "ocean and parts of Canada/Mexico where SPC collects no "
                    "reports, so every score computed under it is biased low")
        LA, LO = np.meshgrid(lats, lons, indexing="ij")
        mask = (LA >= 24.5) & (LA <= 49.5) & (LO >= -125.0) & (LO <= -66.5)

    _ensure_dirs()
    _atomic_npz(path, mask=mask, lats=lats, lons=lons)
    return mask


# ===========================================================================
# filesystem helpers
# ===========================================================================
def _ensure_dirs():
    for d in (VERIFY_DIR, FCST_DIR, OBS_DIR, REPORTS_DIR):
        os.makedirs(d, exist_ok=True)


def _atomic_npz(path, **arrays):
    """Write an .npz via a temp file so a killed cron never leaves a truncated
    archive that reads as a corrupt cycle forever after."""
    tmp = path + ".tmp.npz"                           # savez_compressed appends
    np.savez_compressed(tmp, **arrays)
    os.replace(tmp, path)


def _atomic_text(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _manifest(event):
    _ensure_dirs()
    event = dict(event)
    event.setdefault("stamp", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    with open(MANIFEST, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, default=str) + "\n")


# ===========================================================================
# truth — SPC storm reports
# ===========================================================================
def fetch_reports(day, timeout=30):
    """Raw SPC filtered-report CSV for a convective day, or None.

    `day` is a date; SPC's YYMMDD file covers 12Z that day to 12Z the next,
    which is exactly gefs_severe's day window. An empty day is a legitimate
    result (a real 'no severe reports anywhere'), and returns the header-only
    body rather than None.
    """
    url = SPC_REPORTS.format(ymd=day.strftime("%y%m%d"))
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
    except Exception as e:                            # noqa: BLE001
        log.warning("reports %s fetch failed (%s: %s)", day, type(e).__name__, e)
        return None
    if r.status_code == 404:
        return None                                   # day not posted yet
    if r.status_code != 200:
        log.warning("reports %s HTTP %s", day, r.status_code)
        return None
    text = r.text
    if "Time" not in text[:200]:
        log.warning("reports %s did not look like a report CSV", day)
        return None
    return text


def parse_reports(text):
    """{'torn': [(lat, lon)], 'hail': [...], 'wind': [...]} from the filtered CSV.

    The three sections are concatenated with their own header rows and a section
    with no reports is omitted, so the current section is tracked by header, not
    by order. Rows whose lat/lon will not parse are dropped rather than guessed.
    """
    out = {k: [] for k in REPORT_TYPES}
    if not text:
        return out
    section = None
    for row in csv.reader(io.StringIO(text)):
        if not row or len(row) < 7:
            continue
        if row[0] == "Time":
            section = _SECTION_BY_HEADER.get(row[1].strip())
            continue
        if section is None:
            continue
        try:
            lat, lon = float(row[5]), float(row[6])
        except (ValueError, IndexError):
            continue
        # (0, 0) is SPC's placeholder for an unlocated report.
        if lat == 0.0 and lon == 0.0:
            continue
        out[section].append((lat, lon))
    return out


def grid_reports(reports, lats, lons, radius_km=RADIUS_KM):
    """{hazard: bool (ny, nx)} — was there a report of this type within
    `radius_km` of each grid point, SPC's 25-statute-mile convention.

    Distance is computed with a cos(lat) correction rather than a plain degree
    box: at 45N a degree of longitude is 79 km, so an uncorrected box would
    reach nearly twice as far east-west as north-south.
    """
    ny, nx = len(lats), len(lons)
    out = {k: np.zeros((ny, nx), bool) for k in REPORT_TYPES}
    deg_lat = radius_km / 111.32
    LA, LO = np.meshgrid(lats, lons, indexing="ij")
    coslat = np.cos(np.radians(LA))
    for kind in REPORT_TYPES:
        hit = out[kind]
        for rlat, rlon in reports.get(kind, ()):
            # Cheap latitude prefilter before the full distance test.
            near = np.abs(LA - rlat) <= deg_lat
            if not near.any():
                continue
            dy = (LA - rlat) * 111.32
            dx = (LO - rlon) * 111.32 * coslat
            hit |= (dy * dy + dx * dx) <= (radius_km * radius_km)
    out["any"] = out["torn"] | out["hail"] | out["wind"]
    return out


def bank_obs(day, lats=None, lons=None, force=False):
    """Grid and store one convective day's truth. Returns True if written.

    Days younger than REFETCH_DAYS are refetched even when already banked,
    because storm reports keep changing during damage surveys.
    """
    _ensure_dirs()
    if lats is None or lons is None:
        lats, lons = grid()
    ymd = day.strftime("%Y%m%d")
    path = os.path.join(OBS_DIR, f"{ymd}.npz")
    age_days = (datetime.now(timezone.utc).date() - day).days
    if os.path.exists(path) and not force and age_days > REFETCH_DAYS:
        return False                                  # settled; leave it alone

    text = fetch_reports(day)
    if text is None:
        return False
    _atomic_text(os.path.join(REPORTS_DIR, f"{ymd}.csv"), text)
    reps = parse_reports(text)
    gridded = grid_reports(reps, lats, lons)
    counts = {k: len(reps.get(k, ())) for k in REPORT_TYPES}
    _atomic_npz(path,
                lats=lats, lons=lons, day=ymd,
                counts=json.dumps(counts),
                radius_km=RADIUS_KM,
                **{f"obs_{k}": v for k, v in gridded.items()})
    log.info("obs %s banked: %s", ymd,
             ", ".join(f"{k}={v}" for k, v in counts.items()))
    return True


def backfill_obs(days=BACKFILL_DAYS, lats=None, lons=None):
    """Bank/refresh the last `days` convective days. Returns how many were written.

    Today's convective day is skipped when it has not closed yet (SPC's window
    runs to 12Z tomorrow), because a part-day would be banked as if complete and
    then never revisited once it aged past REFETCH_DAYS.
    """
    if lats is None or lons is None:
        lats, lons = grid()
    now = datetime.now(timezone.utc)
    today = now.date()
    n = 0
    for k in range(days + 1):
        day = today - timedelta(days=k)
        if day == today and now.hour < 12:
            # The 12Z-12Z window that starts today has not begun.
            continue
        if day == today:
            continue                                  # still open; catch it tomorrow
        try:
            if bank_obs(day, lats, lons):
                n += 1
        except Exception as e:                        # noqa: BLE001
            log.warning("obs %s failed (%s: %s)", day, type(e).__name__, e)
    return n


# ===========================================================================
# forecast side
# ===========================================================================
def cached_cycles():
    """GEFS cycles with a member cache on disk, newest first."""
    import gefs_severe as gs
    try:
        names = os.listdir(gs.CACHE_ROOT)
    except OSError:
        return []
    out = []
    for n in names:
        try:
            out.append(datetime.strptime(n, "%Y%m%d%H").replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    return sorted(out, reverse=True)


# Ingredients whose useful daily summary is the MINIMUM, not the maximum.
# cin is stored as a positive inhibition magnitude, so its daily max is the
# most strongly capped hour of the day — the opposite of the diagnostic
# anyone wants. Its daily min is the hour the day came closest to going.
_DAILY_MIN = ("cin",)


def ingredient_summary(cycle, ndays, lats, lons):
    """Ensemble mean of each member's DAILY MAX ingredient, per day (daily MIN
    for the inhibition-like ones — see _DAILY_MIN).

    Why bank this at all: the probabilities are computed against today's
    gefs_severe.CRITERIA, so a banked probability is frozen at the thresholds
    that produced it. If those thresholds ever move, the history cannot be
    re-derived — the 400 MB/cycle member cache that could do it exactly is long
    pruned. This is the affordable middle: enough to see WHICH ingredient was
    biased on a bust, and to sanity-check a proposed threshold change against
    real history, without pretending it can reproduce a member fraction.

    float16 throughout: these are diagnostics, and the storage difference over a
    season is real.
    """
    import gefs_severe as gs
    fhrs = gs.steps_for(cycle, ndays)
    windows = gs.day_windows(cycle, ndays)
    valid = [cycle + timedelta(hours=f) for f in fhrs]
    day_idx = [[i for i, v in enumerate(valid) if w["start"] < v <= w["end"]]
               for w in windows]

    acc, used = {}, 0
    for mem in gs.MEMBERS:
        try:
            ing = gs.load_member(cycle, mem, fhrs)
        except Exception:                             # noqa: BLE001 - stale or
            continue                                  # bad npz must not kill it
        if ing is None:
            continue
        used += 1
        for k, arr in ing.items():
            reduce = np.min if k in _DAILY_MIN else np.max
            daily = np.stack([reduce(arr[idx], axis=0) if idx
                              else np.zeros(arr.shape[1:], arr.dtype)
                              for idx in day_idx])
            acc[k] = daily if k not in acc else acc[k] + daily
    if not used:
        return {}
    return {f"ing_{k}": (v / used).astype(np.float16) for k, v in acc.items()}


def bank_forecast(cycle, ndays=14, with_ingredients=True, force=False):
    """Compute and store one cycle's hazard probabilities. Returns True if written."""
    import gefs_severe as gs
    _ensure_dirs()
    path = os.path.join(FCST_DIR, f"{cycle:%Y%m%d%H}.npz")
    if os.path.exists(path) and not force:
        log.info("cycle %s already banked", f"{cycle:%Y%m%d%H}")
        return False

    hp = gs.hazard_probs(cycle, ndays=ndays)           # raises if too few members
    lats = np.asarray(hp["lat"], float)
    lons = np.asarray(hp["lon"], float)
    windows = hp["windows"]
    # The pairing key. Day k verifies against the SPC report file for the
    # calendar date its 12Z-12Z window STARTS on.
    day_start = np.array([w["start"].strftime("%Y%m%d") for w in windows])
    # TRUE lead, which is NOT the day index. Every day-1 window starts at 12Z of
    # the cycle's own date, so day 1 is +12 h from an 00Z run, +6 h from 06Z,
    # +0 h from 12Z and MINUS 6 h from an 18Z run — that last one is six hours
    # of hindcast being scored as a forecast, which would flatter day-1 skill.
    # Banked so the scorer can filter on it.
    lead_hours = np.array([(w["start"] - cycle).total_seconds() / 3600.0
                           for w in windows], dtype=np.float32)

    arrays = {f"prob_{hz}": p.astype(np.float16) for hz, p in hp["probs"].items()}
    if with_ingredients:
        try:
            arrays.update(ingredient_summary(cycle, ndays, lats, lons))
        except Exception as e:                        # noqa: BLE001
            log.warning("ingredient summary skipped (%s: %s)", type(e).__name__, e)

    # The recipe id is what makes the bank fittable. A probability is only
    # comparable to another one built the same way, so every pair carries the
    # hash of the criteria, ingredients, neighbourhood and smoothing that
    # produced it, and the scorer refuses to pool across different ones.
    rec = hp.get("recipe") or gs.recipe()
    _atomic_npz(path, lats=lats, lons=lons, day_start=day_start,
                lead_hours=lead_hours,
                cycle=f"{cycle:%Y%m%d%H}", ndays=ndays,
                members=json.dumps(list(hp["members"])),
                criteria=json.dumps(gs.CRITERIA, default=str),
                recipe=json.dumps(rec, sort_keys=True),
                recipe_id=str(rec["id"]),
                **arrays)
    log.info("banked forecast %s (%d members, %d days, recipe %s)",
             f"{cycle:%Y%m%d%H}", len(hp["members"]), ndays, rec["id"])
    return True


# ===========================================================================
# commands
# ===========================================================================
def cmd_collect(args):
    _ensure_dirs()
    lats, lons = grid()
    conus_mask(lats, lons)                             # built once, cached

    if args.cycle:
        cycle = datetime.strptime(args.cycle, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    else:
        cached = cached_cycles()
        if cached:
            cycle = cached[0]
        elif args.fetch:
            import gefs_severe as gs
            cycle = gs.resolve_cycle()
        else:
            log.error("no GEFS member cache on disk — run severe_outlook.py "
                      "first, or pass --fetch to pull the run (~4.5 GB)")
            cycle = None

    banked_fcst = False
    if cycle is not None:
        import gefs_severe as gs
        if args.fetch:
            # Only pay the download when explicitly asked: a full cycle is
            # ~4.5 GB and will contend with everything else on the link.
            try:
                gs.fetch_cycle(cycle, ndays=args.days)
            except Exception as e:                    # noqa: BLE001
                log.error("fetch_cycle failed (%s: %s)", type(e).__name__, e)
        try:
            banked_fcst = bank_forecast(cycle, ndays=args.days,
                                        with_ingredients=not args.no_ingredients,
                                        force=args.force)
        except Exception as e:                        # noqa: BLE001
            log.error("banking %s failed (%s: %s)", f"{cycle:%Y%m%d%H}",
                      type(e).__name__, e)

    n_obs = backfill_obs(args.backfill, lats, lons)
    _manifest({"event": "collect",
               "cycle": f"{cycle:%Y%m%d%H}" if cycle else None,
               "forecast_banked": banked_fcst, "obs_days_written": n_obs})
    print(f"forecast banked: {banked_fcst}   observation days written: {n_obs}")
    return 0 if (banked_fcst or n_obs) else 1


# The operational S3 bucket keeps history, which is what makes the calibration
# fittable without waiting a season for the live collector. Two hard floors:
#   * GEFSv12 went operational on this date and the pgrb2ap5 path (and the
#     180-0 mb CAPE/CIN messages gefs_severe wants) does not exist before it.
#     Earlier cycles are GEFSv11 in a different layout - a different model, and
#     not something to quietly pool into one calibration.
#   * SPC's daily filtered report CSVs 404 before 2012, so there is no truth to
#     pair with anyway.
GEFS_V12_START = datetime(2020, 9, 23, tzinfo=timezone.utc)
BYTES_PER_CYCLE = 4.5e9        # measured: 31 members x 6-hourly to f342


def cmd_backfill(args):
    """Re-run past operational cycles into the bank.

    The forecast side is the perishable half (see the module docstring): a cycle
    that was never banked can only be recovered by re-downloading the run. At
    ~4.5 GB each that is a real cost, so this defaults to a DRY RUN and prints
    what it would pull.
    """
    import gefs_severe as gs
    _ensure_dirs()
    lats, lons = grid()
    conus_mask(lats, lons)

    start = datetime.strptime(args.start, "%Y%m%d").replace(tzinfo=timezone.utc)
    end = (datetime.strptime(args.end, "%Y%m%d").replace(tzinfo=timezone.utc)
           if args.end else
           datetime.now(timezone.utc) - timedelta(days=REFETCH_DAYS))
    if start < GEFS_V12_START:
        log.warning("start clamped to %s - GEFSv12's first operational cycle; "
                    "earlier runs are a different model in a different layout",
                    GEFS_V12_START.strftime("%Y-%m-%d"))
        start = GEFS_V12_START

    months = set(args.months) if args.months else None
    hours = sorted(set(args.hours))
    want = []
    day = start
    while day <= end:
        if (months is None or day.month in months) and \
                ((day - start).days % max(args.every, 1) == 0):
            for h in hours:
                cyc = day.replace(hour=h)
                if cyc > end:
                    continue
                if os.path.exists(os.path.join(FCST_DIR, f"{cyc:%Y%m%d%H}.npz")) \
                        and not args.force:
                    continue                          # already banked; resume
                want.append(cyc)
        day += timedelta(days=1)
    if args.max_cycles:
        want = want[:args.max_cycles]

    gb = len(want) * BYTES_PER_CYCLE / 1e9
    print(f"{len(want)} cycle(s) to bank: "
          + (f"{want[0]:%Y%m%d%H} .. {want[-1]:%Y%m%d%H}" if want else "-"))
    print(f"estimated download: {gb:,.0f} GB "
          f"(~{BYTES_PER_CYCLE/1e9:.1f} GB per cycle, bandwidth-bound)")
    if not want:
        return 1
    if not args.yes:
        print("\nDRY RUN. Re-run with --yes to actually fetch. Consider "
              "--months 3 4 5 6 --every 3 to sample the severe season, and "
              "--max-cycles to bound a first batch.")
        return 0

    banked = 0
    for i, cyc in enumerate(want, 1):
        tag = f"{cyc:%Y%m%d%H}"
        print(f"[{i}/{len(want)}] {tag}", flush=True)
        try:
            gs.fetch_cycle(cyc, ndays=args.days, workers=args.workers)
            if bank_forecast(cyc, ndays=args.days,
                             with_ingredients=not args.no_ingredients,
                             force=args.force):
                banked += 1
        except Exception as e:                        # noqa: BLE001 - one dead
            log.error("%s failed (%s: %s)", tag, type(e).__name__, e)
        finally:
            # Non-negotiable: a backfill run would otherwise leave one member
            # cache per cycle on disk and fill the volume within a few dozen
            # cycles. gefs_severe's own pruner deliberately spares anything
            # touched in the last 12 h, which is every directory we just wrote.
            if not args.keep_cache:
                import shutil
                shutil.rmtree(os.path.join(gs.CACHE_ROOT, tag),
                              ignore_errors=True)
        # Truth for the days this cycle forecast. Cheap, and a banked forecast
        # with no obs to pair against is dead weight.
        for k in range(args.days):
            d = (cyc.replace(hour=12) + timedelta(days=k)).date()
            if d >= datetime.now(timezone.utc).date():
                break
            try:
                bank_obs(d, lats, lons)
            except Exception as e:                    # noqa: BLE001
                log.warning("obs %s failed (%s)", d, e)

    _manifest({"event": "backfill", "requested": len(want), "banked": banked})
    print(f"\nbanked {banked}/{len(want)} cycles")
    return 0 if banked else 1


def cmd_obs(args):
    _ensure_dirs()
    lats, lons = grid()
    n = backfill_obs(args.days, lats, lons)
    _manifest({"event": "obs", "obs_days_written": n})
    print(f"observation days written: {n}")
    return 0 if n else 1


def iter_pairs(hazard, mask, leads=None, min_lead_hours=0.0, recipe=None):
    """Yield one dict per banked (cycle, lead-day) that has truth to match it:

        {'cycle','lead','lead_hours','recipe_id','prob','obs'}

    `prob` is a fraction (not %) and `obs` a bool array, both already reduced
    to the CONUS mask. The cycle is carried because any honest cross-validation
    has to split on it: points inside one convective day are enormously
    correlated, so a random split over points leaks the answer across folds and
    reports a skill the product does not have.
    """
    for rec in _load_records(hazard, mask, leads, min_lead_hours, recipe):
        yield rec


def _load_records(hazard, mask, leads, min_lead_hours, recipe):
    obs_field = HAZARD_OBS.get(hazard)
    if obs_field is None:
        return
    for name in sorted(os.listdir(FCST_DIR)) if os.path.isdir(FCST_DIR) else []:
        if not name.endswith(".npz"):
            continue
        try:
            with np.load(os.path.join(FCST_DIR, name), allow_pickle=False) as f:
                key = f"prob_{hazard}"
                if key not in f:
                    continue
                probs = f[key].astype(np.float32)
                day_start = [str(d) for d in f["day_start"]]
                lead_h = f["lead_hours"].tolist() if "lead_hours" in f else None
                rid = str(f["recipe_id"]) if "recipe_id" in f else "legacy"
        except Exception as e:                        # noqa: BLE001
            log.warning("unreadable forecast %s (%s)", name, e)
            continue
        if recipe and rid != recipe:
            continue
        cycle = name[:-4]
        if lead_h is None:
            cyc = datetime.strptime(cycle, "%Y%m%d%H").replace(tzinfo=timezone.utc)
            lead_h = [(datetime.strptime(d, "%Y%m%d").replace(
                hour=12, tzinfo=timezone.utc) - cyc).total_seconds() / 3600.0
                for d in day_start]
        for k, ymd in enumerate(day_start):
            lead = k + 1
            if leads and lead not in leads:
                continue
            if min_lead_hours is not None and lead_h[k] < min_lead_hours:
                continue
            opath = os.path.join(OBS_DIR, f"{ymd}.npz")
            if not os.path.exists(opath):
                continue
            try:
                with np.load(opath, allow_pickle=False) as o:
                    okey = f"obs_{obs_field}"
                    if okey not in o:
                        continue
                    truth = o[okey]
            except Exception:                         # noqa: BLE001
                continue
            yield {"cycle": cycle, "day": ymd, "lead": lead,
                   "lead_hours": float(lead_h[k]), "recipe_id": rid,
                   "prob": probs[k][mask] / 100.0, "obs": truth[mask]}


def _load_pairs(hazard, mask, leads=None, min_lead_hours=0.0, recipe=None):
    """[(lead_day, lead_hours, recipe_id, prob array, obs bool array)] over
    everything banked.

    `min_lead_hours` drops windows that had already begun when the model ran —
    an 18Z cycle's day 1 starts 6 h in the past, and scoring it as a forecast
    inflates day-1 skill. Older banks without the field get it recomputed from
    the 12Z window convention.

    `recipe` restricts to one recipe id. Callers that intend to FIT anything
    must pass one: pooling probabilities built under different criteria or
    neighbourhoods averages two different products into a curve describing
    neither.
    """
    return [(r["lead"], r["lead_hours"], r["recipe_id"], r["prob"], r["obs"])
            for r in _load_records(hazard, mask, leads, min_lead_hours, recipe)]


def _brier(p, o):
    return float(np.mean((p - o) ** 2))


def cmd_report(args):
    if not os.path.isdir(FCST_DIR):
        print("nothing banked yet")
        return 1
    lats, lons = grid()
    mask = conus_mask(lats, lons)
    hazards = [args.hazard] if args.hazard else list(HAZARD_OBS)
    leads = set(args.lead) if args.lead else None

    any_scored = False
    for hz in hazards:
        if HAZARD_OBS.get(hz) is None:
            print(f"\n{hz}: not verifiable against storm reports "
                  f"(reports are severe-only) — skipped")
            continue
        pairs = _load_pairs(hz, mask, leads, args.min_lead_hours, args.recipe)
        if not pairs:
            print(f"\n{hz}: no forecast/observation pairs banked yet")
            continue
        seen = sorted({r for _l, _h, r, _p, _o in pairs})
        if len(seen) > 1 and not args.pool_recipes:
            newest = seen[-1]
            print(f"\n{hz}: {len(seen)} recipes banked ({', '.join(seen)}); "
                  f"scoring only {newest}. These are different products — "
                  f"pass --recipe to pick another, or --pool-recipes to "
                  f"deliberately mix them.")
            pairs = [x for x in pairs if x[2] == newest]
            seen = [newest]
        any_scored = True
        print(f"\n=== {hz} ===   recipe {'+'.join(seen)}")
        print(f"{'day':>4} {'lead h':>7} {'cyc':>4} {'points':>10} {'fcst%':>7} "
              f"{'obs%':>7} {'Brier':>9} {'BSS':>7}")
        by_lead = {}
        for lead, lead_h, _rid, p, o in pairs:
            by_lead.setdefault(lead, []).append((lead_h, p, o))
        allp, allo = [], []
        for lead in sorted(by_lead):
            grp = by_lead[lead]
            ps = np.concatenate([x[1] for x in grp])
            os_ = np.concatenate([x[2] for x in grp]).astype(np.float32)
            allp.append(ps); allo.append(os_)
            clim = float(os_.mean())
            bs = _brier(ps, os_)
            bs_clim = _brier(np.full_like(ps, clim), os_)
            # With no observed events anywhere, climatology is perfect and the
            # skill score is undefined rather than zero. Say so.
            bss = 1.0 - bs / bs_clim if bs_clim > 0 else float("nan")
            mean_h = float(np.mean([x[0] for x in grp]))
            print(f"{lead:>4} {mean_h:>7.0f} {len(grp):>4} {ps.size:>10,} "
                  f"{100*ps.mean():>7.2f} {100*clim:>7.2f} {bs:>9.5f} "
                  + (f"{bss:>7.3f}" if bs_clim > 0 else f"{'n/a':>7}"))

        # Reliability, pooled over leads: the actual calibration curve.
        P = np.concatenate(allp); O = np.concatenate(allo)
        edges = np.array(args.bins, float) / 100.0
        print(f"\n  reliability (pooled over leads) — this is the mapping the "
              f"product needs")
        print(f"  {'forecast bin':>16} {'n':>12} {'mean fcst%':>11} {'observed%':>10}")
        for lo, hi in zip(edges[:-1], edges[1:]):
            sel = (P >= lo) & (P < hi) if hi < 1.0 else (P >= lo) & (P <= 1.0)
            n = int(sel.sum())
            if not n:
                continue
            print(f"  {100*lo:>6.0f}-{100*hi:<9.0f} {n:>12,} "
                  f"{100*P[sel].mean():>11.2f} {100*O[sel].mean():>10.2f}")

        if args.csv:
            out = args.csv if len(hazards) == 1 else \
                args.csv.replace(".csv", f".{hz}.csv")
            with open(out, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["lead_day", "lead_hours", "recipe_id",
                            "forecast_prob", "observed"])
                for lead, lead_h, rid, p, o in pairs:
                    for pv, ov in zip(p, o):
                        w.writerow([lead, f"{lead_h:.0f}", rid,
                                    f"{pv:.4f}", int(ov)])
            print(f"  wrote {out}")
    return 0 if any_scored else 1


def cmd_list(args):
    _ensure_dirs()
    fc = sorted(f for f in os.listdir(FCST_DIR) if f.endswith(".npz"))
    ob = sorted(f for f in os.listdir(OBS_DIR) if f.endswith(".npz"))
    print(f"forecast cycles banked : {len(fc)}")
    if fc:
        print(f"  {fc[0][:-4]} .. {fc[-1][:-4]}")
        rec = {}
        for name in fc:
            try:
                with np.load(os.path.join(FCST_DIR, name), allow_pickle=False) as z:
                    rid = str(z["recipe_id"]) if "recipe_id" in z else "legacy"
            except Exception:                         # noqa: BLE001
                continue
            rec[rid] = rec.get(rid, 0) + 1
        for rid, n in sorted(rec.items(), key=lambda kv: -kv[1]):
            try:
                import gefs_severe as gs
                now = " (current)" if rid == gs.recipe()["id"] else ""
            except Exception:                         # noqa: BLE001
                now = ""
            print(f"  recipe {rid}: {n} cycle(s){now}")
    print(f"observation days banked: {len(ob)}")
    if ob:
        print(f"  {ob[0][:-4]} .. {ob[-1][:-4]}")
        tot = {k: 0 for k in REPORT_TYPES}
        for name in ob:
            try:
                with np.load(os.path.join(OBS_DIR, name), allow_pickle=False) as z:
                    c = json.loads(str(z["counts"]))
                for k in REPORT_TYPES:
                    tot[k] += int(c.get(k, 0))
            except Exception:                         # noqa: BLE001
                continue
        print("  reports: " + ", ".join(f"{k}={v:,}" for k, v in tot.items()))
    try:
        mask = conus_mask()
        print(f"CONUS mask points      : {int(mask.sum()):,} of {mask.size:,}")
    except Exception:                                 # noqa: BLE001
        pass
    sz = 0
    for root, _d, files in os.walk(VERIFY_DIR):
        sz += sum(os.path.getsize(os.path.join(root, f)) for f in files)
    print(f"on disk                : {sz / 1e6:.1f} MB  ({VERIFY_DIR})")
    return 0


# ===========================================================================
def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="bank a cycle's forecast + backfill truth")
    c.add_argument("--cycle", help="YYYYMMDDHH (default: newest cached)")
    c.add_argument("--days", type=int, default=14)
    c.add_argument("--fetch", action="store_true",
                   help="pull the GEFS run if not cached (~4.5 GB)")
    c.add_argument("--backfill", type=int, default=BACKFILL_DAYS)
    c.add_argument("--no-ingredients", action="store_true")
    c.add_argument("--force", action="store_true", help="rebank an existing cycle")
    c.set_defaults(func=cmd_collect)

    b = sub.add_parser("backfill", help="re-run past operational cycles into "
                                        "the bank (dry run unless --yes)")
    b.add_argument("--start", required=True, help="YYYYMMDD (>= 20200923)")
    b.add_argument("--end", help="YYYYMMDD (default: today - REFETCH_DAYS, so "
                                 "the truth has settled)")
    b.add_argument("--hours", type=int, nargs="*", default=[0],
                   choices=[0, 6, 12, 18],
                   help="which cycles per day (default 00Z only)")
    b.add_argument("--every", type=int, default=1, help="day stride")
    b.add_argument("--months", type=int, nargs="*",
                   help="restrict to these months, e.g. 3 4 5 6")
    b.add_argument("--max-cycles", type=int, help="bound a first batch")
    b.add_argument("--days", type=int, default=14)
    b.add_argument("--workers", type=int)
    b.add_argument("--keep-cache", action="store_true",
                   help="keep each cycle's ~GB member cache (default: delete "
                        "it after banking, or the volume fills)")
    b.add_argument("--no-ingredients", action="store_true")
    b.add_argument("--force", action="store_true", help="rebank existing cycles")
    b.add_argument("--yes", action="store_true", help="actually fetch")
    b.set_defaults(func=cmd_backfill)

    o = sub.add_parser("obs", help="backfill storm-report truth only")
    o.add_argument("--days", type=int, default=BACKFILL_DAYS)
    o.set_defaults(func=cmd_obs)

    r = sub.add_parser("report", help="reliability / Brier / BSS")
    r.add_argument("--hazard", choices=sorted(HAZARD_OBS))
    r.add_argument("--lead", type=int, nargs="*")
    r.add_argument("--csv", help="write the raw pairs (the calibration input)")
    r.add_argument("--min-lead-hours", type=float, default=0.0,
                   help="drop windows already underway at cycle time "
                        "(default 0: an 18Z run's day 1 began 6 h earlier and "
                        "is part hindcast). Pass a negative value to keep them.")
    r.add_argument("--bins", type=float, nargs="*",
                   default=[0, 1, 2, 5, 10, 20, 30, 45, 60, 80, 100])
    r.add_argument("--recipe", help="score only this recipe id "
                                    "(see `list` for what is banked)")
    r.add_argument("--pool-recipes", action="store_true",
                   help="score across differing recipes anyway (the pooled "
                        "curve then describes no single product)")
    r.set_defaults(func=cmd_report)

    l = sub.add_parser("list", help="what is banked")
    l.set_defaults(func=cmd_list)

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
