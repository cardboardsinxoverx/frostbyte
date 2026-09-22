#!/usr/bin/env python3
"""Fast pre-flight: is there anything plottable yet for one or more Atlantic systems?

Hits the SAME a-deck URLs and uses the SAME "is this a real deck?" test as
tropical_atl.py's _fetch_adeck (HTTP 200, not an HTML error page, >10 commas),
but WITHOUT the Tropycal b-deck read. So it answers "is there anything to
make?" in a few seconds instead of running the full routine only to fail.

Scope note: the a-deck is the gating resource for a BARE INVEST — nothing else
exists yet, so if it is absent there is genuinely nothing to draw. It is NOT the
gating resource for a storm already being advised on. tropical_atl.py splices
HAFS/GFS/COAMPS/FBYT/ECMWF/DeepMind/GenCast straight from their own feeds (they
never touch the aggregated deck), takes the observed track from the b-deck, and
the official forecast from the NHC TCM or the KMZ.

So this probes BOTH: the a-deck (full guidance) and, when that is missing, the
b-deck (is the storm still being tracked?). NHC's aid_public deck posts promptly,
so the fallback fires far less here than in the W-Pac — but the dependency was
wrong in both, and it is the same probe the GUI gates its "will likely produce
nothing" warning on.

Exit code: 0 if at least one system is plottable now — by EITHER route — and 1
only when nothing at all is posted, so a cron / scheduled task can still gate the
full run on `preflight ... && ...`.

Usage:
    python3 preflight_atl.py                    # default watch-list: 90L 91L
    python3 preflight_atl.py AL932026 AL942026  # explicit ids
    python3 preflight_atl.py AL092026           # works for numbered storms too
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
import sys
import gzip
import warnings
from io import BytesIO
from datetime import datetime, timezone

warnings.filterwarnings("ignore")
try:
    import requests
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    sys.exit("[preflight] 'requests' not available — run with the same interpreter "
             "as tropical_atl.py, e.g.  ./.venv-1/bin/python3 preflight_atl.py")

HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'),
    'Accept': 'text/plain,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Connection': 'keep-alive',
}

# A system is "active" only while its a-deck keeps getting fresh model runs. After
# NHC issues its final advisory the a-deck FILE lingers on the mirrors (NHC's own
# aid_public serves the last deck for a while, and RAL keeps adecks_open/ around all
# season) but stops updating — its newest synoptic time (ATCF col 3, the model-run
# DTG) freezes. Without this gate, "file exists" reads as "storm active" forever, so
# any cron watcher would re-plot the same stale snapshot every cycle (this is the WPac
# HAISHEN/97W failure mode, fixed identically in preflight_wpac.py). Treat a deck whose
# newest DTG is older than this as DISCONTINUED. Override with env PREFLIGHT_STALE_HOURS.
import os
STALE_HOURS = float(os.environ.get('PREFLIGHT_STALE_HOURS', 24))

# Kept byte-for-byte in step with tropical_atl.py::_fetch_adeck so a READY here
# means the real run's a-deck fetch will return non-None.
def adeck_urls(s_id):
    basin, num, year = s_id[:2].lower(), s_id[2:4], s_id[4:]
    return [
        f"https://ftp.nhc.noaa.gov/atcf/aid_public/a{basin}{num}{year}.dat.gz",
        f"http://hurricanes.ral.ucar.edu/repository/data/adecks_active/a{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/a{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/{year}/a{basin}{num}{year}.dat",
        f"https://ftp.nhc.noaa.gov/atcf/archive/{year}/a{basin}{num}{year}.dat.gz",
    ]


def bdeck_urls(s_id):
    """NHC's btk best track and RAL's mirror of it — the same source tropical_atl.py
    draws the observed track from."""
    basin, num, year = s_id[:2].lower(), s_id[2:4], s_id[4:]
    ral = "hurricanes.ral.ucar.edu/repository/data/bdecks_open"
    return [
        f"https://ftp.nhc.noaa.gov/atcf/btk/b{basin}{num}{year}.dat",
        f"http://{ral}/{year}/b{basin}{num}{year}.dat",
        f"http://{ral}/b{basin}{num}{year}.dat",
    ]


def looks_like_deck(text):
    """Same predicate the plotter uses to accept an a-deck payload."""
    return ('<html' not in text.lower()) and (text.count(',') > 10)


def summarize(text):
    """Rough model/aid count for an informative READY line (ATCF col 5 = TECH)."""
    techs, taus = set(), set()
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(',')]
        if len(parts) > 5:
            techs.add(parts[4])
            taus.add(parts[5])
    return len(techs), len(taus)


def newest_dtg(text):
    """Latest model-run time in the deck = max of ATCF column 3 (YYYYMMDDHH).

    Returns a tz-aware UTC datetime, or None if nothing parseable is present.
    This is the recency signal: for an active storm it tracks the current synoptic
    cycle; for a discontinued one it stays frozen at NHC's last advisory time.
    (col 3 is the run/advisory DTG; col 6 TAU is the forecast-hour offset, so the
    max over col 3 is the newest initialization, never a forecast valid time.)
    """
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


def check(s_id):
    for url in adeck_urls(s_id):
        try:
            r = requests.get(url, headers=HEADERS, verify=False, timeout=12)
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
        if looks_like_deck(text):
            return url, text
    return None, None


def check_bdeck(s_id):
    """(url, newest_fix_dtg, n_fixes) for the best track, or (None, None, 0).

    The recency signal when no a-deck exists: a deck can be absent because the
    mirror is down, but a b-deck still gaining fixes means the storm is alive and
    the plotter has an observed track to draw."""
    for url in bdeck_urls(s_id):
        try:
            r = requests.get(url, headers=HEADERS, verify=False, timeout=12)
        except Exception:
            continue
        if r.status_code != 200 or not looks_like_deck(r.text):
            continue
        return url, newest_dtg(r.text), len(r.text.splitlines())
    return None, None, 0


def main():
    ids = [a.upper() for a in sys.argv[1:]] or ['AL902026', 'AL912026']
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%MZ')
    print(f"[preflight] {stamp}  checking a-deck for: {', '.join(ids)}")

    now = datetime.now(timezone.utc)
    ready, reduced = [], []

    def _fallback(s_id, why):
        """No usable a-deck -> is the storm still being tracked by some other route?
        A still-growing best track means the full run has plenty to draw; only when
        that is absent or frozen too is there really nothing."""
        b_url, b_dtg, b_lines = check_bdeck(s_id)
        b_age = (now - b_dtg).total_seconds() / 3600 if b_dtg else None
        b_live = b_dtg is not None and (b_age is None or b_age <= STALE_HOURS)
        if b_live:
            print(f"  READY*   {s_id}: {why}, but the b-deck has {b_lines} fixes, "
                  f"newest {b_dtg:%Y%m%d%H}Z ({b_age:.0f}h old) — the run still draws "
                  f"the observed track, the official forecast, the wind radii and the "
                  f"directly-spliced model guidance. Only the aggregated aids are "
                  f"missing.")
            reduced.append(s_id)
            return True
        if b_dtg is not None and b_age is not None:
            print(f"  STALE    {s_id}: {why}, and the b-deck is frozen at "
                  f"{b_dtg:%Y%m%d%H}Z ({b_age:.0f}h old) — discontinued; not "
                  f"replotting")
        else:
            print(f"  waiting  {s_id}: {why}, and no b-deck either — nothing posted "
                  f"for this system yet")
        return False

    for s_id in ids:
        url, text = check(s_id)
        if not text:
            _fallback(s_id, "no a-deck posted (all sources 404/empty)")
            continue
        dtg = newest_dtg(text)
        age_h = (now - dtg).total_seconds() / 3600 if dtg else None
        # Recency gate: an existing-but-frozen deck USUALLY means NHC has
        # discontinued the system, and declining it is what stops a watcher
        # re-plotting stale data forever. But "frozen deck" and "dead storm" are not
        # the same claim -- a mirror can freeze under a storm still being advised on
        # -- so confirm against the b-deck before declining. Fail OPEN on an
        # unparseable DTG.
        if age_h is not None and age_h > STALE_HOURS:
            _fallback(s_id, f"a-deck frozen at {dtg:%Y%m%d%H}Z ({age_h:.0f}h old "
                            f"> {STALE_HOURS:.0f}h)")
            continue
        n_aids, n_taus = summarize(text)
        fresh = f"newest {dtg:%Y%m%d%H}Z, {age_h:.0f}h old" if dtg else "DTG unreadable"
        print(f"  READY    {s_id}: {len(text.splitlines())} lines, "
              f"~{n_aids} aids, {n_taus} forecast hours ({fresh})   <- {url}")
        ready.append(s_id)

    plottable = ready + reduced
    if plottable:
        print(f"[preflight] PLOTTABLE NOW: {', '.join(plottable)}"
              + (f"   (reduced guidance: {', '.join(reduced)})" if reduced else ""))
        print(f"[preflight] e.g.  ./.venv-1/bin/python3 tropical_atl.py "
              f"spaghetti_atl {plottable[0]} false true")
        return 0
    print("[preflight] nothing plottable yet — skip the full run.")
    return 1


if __name__ == '__main__':
    sys.exit(main())
