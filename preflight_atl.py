#!/usr/bin/env python3
"""Fast pre-flight: is there anything plottable yet for one or more Atlantic systems?

Hits the SAME a-deck URLs and uses the SAME "is this a real deck?" test as
tropical_atl.py's _fetch_adeck (HTTP 200, not an HTML error page, >10 commas),
but WITHOUT the Tropycal b-deck read. So it answers "is there anything to
make?" in a few seconds instead of running the full routine only to fail.

Scope note: this checks the ATCF a-deck (model guidance), which is the gating
resource for an INVEST — it's what has to appear before a spaghetti plot has
anything to draw. For the Atlantic that's NHC's own aid_public deck (which posts
promptly, including for invests once the models start tracking them).

Exit code: 0 if at least one system is plottable now, 1 if none — so a cron /
scheduled task can gate the full run (or a notification) on `preflight ... && ...`.

Usage:
    python3 preflight_atl.py                    # default watch-list: 90L 91L
    python3 preflight_atl.py AL932026 AL942026  # explicit ids
    python3 preflight_atl.py AL092026           # works for numbered storms too
"""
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


def main():
    ids = [a.upper() for a in sys.argv[1:]] or ['AL902026', 'AL912026']
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%MZ')
    print(f"[preflight] {stamp}  checking a-deck for: {', '.join(ids)}")

    now = datetime.now(timezone.utc)
    ready = []
    for s_id in ids:
        url, text = check(s_id)
        if not text:
            print(f"  waiting  {s_id}: no a-deck posted yet (all sources 404/empty)")
            continue
        dtg = newest_dtg(text)
        age_h = (now - dtg).total_seconds() / 3600 if dtg else None
        # Recency gate: an existing-but-frozen deck means NHC has discontinued the
        # system. Decline it so a watcher stops re-plotting stale data. Fail OPEN on
        # an unparseable DTG (age_h is None) so a format quirk never suppresses a
        # genuinely active storm.
        if age_h is not None and age_h > STALE_HOURS:
            print(f"  STALE    {s_id}: a-deck frozen at {dtg:%Y%m%d%H}Z "
                  f"({age_h:.0f}h old > {STALE_HOURS:.0f}h) — NHC discontinued; "
                  f"not replotting   <- {url}")
            continue
        n_aids, n_taus = summarize(text)
        fresh = f"newest {dtg:%Y%m%d%H}Z, {age_h:.0f}h old" if dtg else "DTG unreadable"
        print(f"  READY    {s_id}: {len(text.splitlines())} lines, "
              f"~{n_aids} aids, {n_taus} forecast hours ({fresh})   <- {url}")
        ready.append(s_id)

    if ready:
        print(f"[preflight] PLOTTABLE NOW: {', '.join(ready)}")
        print(f"[preflight] e.g.  ./.venv-1/bin/python3 tropical_atl.py "
              f"spaghetti_atl {ready[0]} false true")
        return 0
    print("[preflight] nothing plottable yet — skip the full run.")
    return 1


if __name__ == '__main__':
    sys.exit(main())
