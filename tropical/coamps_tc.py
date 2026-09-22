"""
coamps_tc.py -- COAMPS-TC ATCF splice for the FrostByte WPAC tropical suite.

WHY THIS MODULE EXISTS
----------------------
The public UCAR/RAL "open" a-decks for JTWC basins are RECONSTRUCTED decks: RAL
receives only TCVITALS + CARQ from JTWC's Collaboration Site and adds the models
it can source itself (NCEP feeds etc.). The Navy aids -- COAMPS-TC (CTCX/CTCI)
and the FNMOC operational run (COTC/COTI) -- never make it into that feed, the
same disease already cured for HAFS via the NOMADS splice in tropical_wpac.py.
JTWC's own full a-deck lives behind the login-gated Collaboration Site
(pzal.metoc.navy.mil), and USGODAE carries only the fixed-region COAMPS areas,
not the storm-following COAMPS-TC nests. (All of the above re-verified against
the live sites, Jul 2026.)

What IS public is NRL Monterey's own product tree. After the 2023 outage the
NRL realtime pages moved to https://science.nrlmry.navy.mil/ -- the ATCF
support page (…/atcf/index1.html) and a COAMPS-TC app (…/coampstc) are alive
there today, and the classic per-storm data tree (billy.nrlmry.navy.mil/tcdat)
is linked from the ATCF page again. This module therefore does DISCOVERY, not
hard-coded paths: it walks a short list of plausible NRL roots, follows only
links that look storm- or COAMPS-relevant, and accepts any text file that
actually validates as ATCF lines carrying a COAMPS-family TECH id. Layouts can
shift; discovery + validation survives that. Anything found is returned as raw
a-deck text for tropical_wpac.py to splice, exactly like the HAFS merge.

IF THE DEBUG SHOWS NOTHING FOUND
--------------------------------
Open https://science.nrlmry.navy.mil/coampstc in a browser with DevTools ->
Network tab, click into a storm, and note the URL(s) the page fetches (the
track/intensity data is typically one small text/JSON file per storm/cycle).
Paste those URLs (file OR directory) into COAMPS_HINT_URLS below -- hints are
tried FIRST and a directory hint is crawled. That is a 30-second, one-time fix
whenever NRL rearranges the tree.

Everything here is best-effort: hard wall-clock + request budgets, and any
failure returns '' so the caller's run can never break because of this module.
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

import re
import time
import logging

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------
# User-tunable knobs
# --------------------------------------------------------------------------------------

# Exact URLs harvested from the NRL COAMPS-TC page (DevTools -> Network). Files are
# fetched directly; directories are crawled. Tried before all built-in candidates.
COAMPS_HINT_URLS: list = [
    # e.g. "https://science.nrlmry.navy.mil/coampstc/<whatever>/wp092026/",
]

# COAMPS-TC family tech ids, per the ATCF techlist:
#   CTCX  COAMPS-TC, GFS initial/boundary conditions (the real-time NRL run)
#   CTCI  6-h interpolated ("early") CTCX -- what's usually present at warning time
#   COTC  COAMPS-TC operational at FNMOC (NAVGEM-driven)
#   COTI  interpolated COTC
# The regex also tolerates future single-suffix variants (CTC2, CTCn ensemble tags).
COAMPS_TECH_RE = re.compile(r'^(CTC[A-Z0-9]|COT[CI])$')

REQUEST_TIMEOUT_S = 8          # per HTTP request
DEFAULT_BUDGET_S = 45.0        # whole-call wall clock
MAX_REQUESTS = 40              # absolute request cap per call
MAX_LINK_DEPTH = 3             # listing -> storm dir -> txt dir -> file

_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'),
    'Accept': 'text/plain,text/html,application/json;q=0.9,*/*;q=0.8',
}

_BASIN_LETTER = {'WP': 'w', 'EP': 'e', 'CP': 'c', 'AL': 'l', 'SH': 's', 'IO': 'b'}
# Basin directory names seen on the classic NRL tcdat tree over the years.
_TCDAT_BASIN_DIRS = {'WP': ('WPAC', 'WP'), 'AL': ('ATL', 'AL'), 'EP': ('EPAC', 'EP'),
                     'CP': ('CPAC', 'CP'), 'IO': ('IO',), 'SH': ('SHEM', 'SH')}


# --------------------------------------------------------------------------------------
# ATCF line handling
# --------------------------------------------------------------------------------------

def _looks_like_atcf_line(line: str) -> bool:
    """Cheap structural check: comma CSV, 10-digit DTG in field 3, numeric TAU in field 6."""
    f = [p.strip() for p in line.split(',')]
    if len(f) < 9:
        return False
    if not re.fullmatch(r'\d{10}', f[2] or ''):
        return False
    if not re.fullmatch(r'-?\d{1,3}', f[5] or ''):
        return False
    # lat like 123N / 85S
    return bool(re.fullmatch(r'\d{1,4}[NS]', f[6] or ''))


def filter_coamps_lines(text: str, storm_id: str, techs_re=COAMPS_TECH_RE) -> str:
    """Keep only valid ATCF lines whose TECH is COAMPS-family; normalize basin/number.

    Sources vary in padding/case, and combined trackfiles can carry SEVERAL storms.
    Rules: a line whose basin+number parse to a DIFFERENT storm is dropped (never
    rebranded -- that would poison this storm's deck with another cyclone's track);
    a line whose header fields are blank/garbled but otherwise validates adopts the
    requested storm's ids (raw trackfiles sometimes junk those columns). Output is
    de-duplicated and joined with newlines; '' when nothing qualifies.
    """
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m or not text:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    out, seen = [], set()
    for raw in text.splitlines():
        line = raw.strip().rstrip(',')
        if not line or line.startswith(('#', '<')):
            continue
        if not _looks_like_atcf_line(line):
            continue
        f = [p.strip() for p in line.split(',')]
        tech = f[4].upper()
        if not techs_re.fullmatch(tech):
            continue
        # storm identity gate: mismatch -> drop; unusable header -> adopt target ids
        b_raw, n_raw = f[0].upper(), f[1]
        b_ok = re.fullmatch(r'[A-Z]{2}', b_raw or '')
        n_ok = re.fullmatch(r'\d{1,2}', n_raw or '')
        if b_ok and b_raw != basin2:
            continue
        if n_ok and int(n_raw) != int(num):
            continue
        f[0], f[1], f[4] = basin2, num, tech
        rebuilt = ', '.join(f)
        key = (f[2], tech, f[5], f[11] if len(f) > 11 else '')   # DTG, tech, tau, RAD
        if key in seen:
            continue
        seen.add(key)
        out.append(rebuilt)
    return '\n'.join(out)


# --------------------------------------------------------------------------------------
# Discovery crawler
# --------------------------------------------------------------------------------------

def _extract_links(base_url: str, body: str) -> list:
    """Pull hrefs from HTML listings plus URL-ish strings from JSON blobs."""
    links = re.findall(r'''href\s*=\s*["']([^"'?][^"']*)["']''', body, flags=re.I)
    links += re.findall(r'"((?:https?://|/)[^"\s]{4,200})"', body)
    out, seen = [], set()
    for l in links:
        if l.startswith(('mailto:', 'javascript:', '#')):
            continue
        if l.startswith('http'):
            u = l
        elif l.startswith('/'):
            u = re.match(r'(https?://[^/]+)', base_url).group(1) + l
        else:
            u = base_url.rstrip('/') + '/' + l
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _storm_tokens(storm_id: str):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id)
    basin2, num, year = m.group(1).upper(), m.group(2), m.group(3)
    letter = _BASIN_LETTER.get(basin2, basin2[0].lower())
    return basin2, num, year, [
        f'{basin2.lower()}{num}{year}',      # wp092026
        f'{num}{letter}',                    # 09w
        f'{num}{letter.upper()}',            # 09W (tcdat storm dirs: "09W.BAVI")
        f'{basin2.lower()}{num}',            # wp09
    ]


def _candidate_roots(storm_id: str) -> list:
    """Ordered (url, kind) probes. kind: 'file' = fetch+validate, 'dir' = crawl."""
    basin2, num, year, toks = _storm_tokens(storm_id)
    yy = year[-2:]
    sid8 = f'{basin2.lower()}{num}{year}'
    roots: list = []

    # 0) user hints first -- treat trailing '/' or extensionless as a dir
    for h in COAMPS_HINT_URLS:
        kind = 'file' if re.search(r'\.(dat|txt|json|atcfunix)$', h, re.I) else 'dir'
        roots.append((h, kind))

    # 1) NRL science host: COAMPS-TC app data tree (layout not fixed -> crawl candidates)
    sci = 'https://science.nrlmry.navy.mil'
    for sub in ('coampstc', 'coampstc/data', 'coampstc/products', 'coampstc/tc',
                f'coampstc/{year}', f'coampstc/data/{year}', 'coampstc/atcf',
                'geoips/coampstc'):
        roots.append((f'{sci}/{sub}/', 'dir'))

    # 2) NRL ATCF current_storms: no a-decks as of Jul 2026 (b-decks/warnings only),
    #    but the classic atcf_web served aid decks at times -- two cheap direct probes
    #    keep us future-proof if that behavior returns.
    roots.append((f'{sci}/atcf/docs/current_storms/a{sid8}.dat', 'file'))
    roots.append((f'https://www.nrlmry.navy.mil/atcf_web/docs/current_storms/a{sid8}.dat', 'file'))

    # 3) Classic NRL per-storm data tree (linked "TC Sectors" from the live ATCF page).
    #    Layout: tcdat/tc{yy}/{BASIN}/{NN}{L}.{NAME}/txt/... -- storm dir name needs the
    #    cyclone NAME, so we crawl the basin listing and let the token filter find it.
    for bdir in _TCDAT_BASIN_DIRS.get(basin2, (basin2,)):
        roots.append((f'https://billy.nrlmry.navy.mil/tcdat/tc{yy}/{bdir}/', 'dir'))
        roots.append((f'https://billy.nrlmry.navy.mil/tcdat/tc{year}/{bdir}/', 'dir'))

    return roots


_FILE_HINT_RE = re.compile(r'(trackfile|atcf|adeck|a?\w*\.dat$|\.txt$|\.atcfunix$)', re.I)
_FOLLOW_HINT_RE = re.compile(r'(coamps|ctcx|cotc|trackfile|atcf|/txt/?$)', re.I)


def fetch_coamps_tc_atcf(storm_id: str, budget_s: float = DEFAULT_BUDGET_S) -> str:
    """Discover + fetch COAMPS-TC ATCF lines for one storm from NRL's public trees.

    Returns raw a-deck text (only CTCX/CTCI/COTC/COTI-family lines, normalized to this
    storm) ready to append to the main a-deck, or '' if nothing public is reachable.
    Mirrors the _fetch_hafs_nomads contract: bounded, loud in debug, never raises.
    """
    try:
        import requests, urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except Exception as e:                                    # pragma: no cover
        print(f'[DEBUG] COAMPS-TC: requests unavailable ({e}); skipping.')
        return ''

    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        print(f'[DEBUG] COAMPS-TC: bad storm id {storm_id!r}; skipping.')
        return ''
    _, _, _, tokens = _storm_tokens(storm_id)
    tokens_lc = [t.lower() for t in tokens]

    deadline = time.monotonic() + float(budget_s)
    n_req = 0
    tried, hits = [], []

    def _get(url):
        nonlocal n_req
        if time.monotonic() > deadline or n_req >= MAX_REQUESTS:
            return None
        n_req += 1
        tried.append(url)
        try:
            r = requests.get(url, headers=_HEADERS, verify=False,
                             timeout=REQUEST_TIMEOUT_S, allow_redirects=True)
        except Exception:
            return None
        if r.status_code != 200 or not r.text:
            return None
        return r.text

    def _try_file(url) -> str:
        body = _get(url)
        if not body or '<html' in body[:400].lower():
            return ''
        got = filter_coamps_lines(body, storm_id)
        if got:
            hits.append(url)
        return got

    collected = []

    def _crawl(url, depth):
        if depth > MAX_LINK_DEPTH or time.monotonic() > deadline or n_req >= MAX_REQUESTS:
            return
        body = _get(url)
        if body is None:
            return
        # A "directory" URL that actually returned data lines? Take them.
        if '<html' not in body[:400].lower():
            got = filter_coamps_lines(body, storm_id)
            if got:
                hits.append(url)
                collected.append(got)
                return
        for link in _extract_links(url, body):
            if time.monotonic() > deadline or n_req >= MAX_REQUESTS:
                return
            ll = link.lower()
            if any(d in ll for d in ('parent', '?c=', 'icons/', '.gif', '.png', '.jpg',
                                     '.jpeg', '.kmz', '.pdf', '.mp4', '.gz')):
                continue
            storm_rel = any(t in ll for t in tokens_lc)
            if _FILE_HINT_RE.search(ll) and (storm_rel or 'ctcx' in ll or 'coamps' in ll
                                             or 'cotc' in ll):
                got = _try_file(link)
                if got:
                    collected.append(got)
            elif ll.rstrip('/').endswith(tuple(tokens_lc)) or storm_rel \
                    or _FOLLOW_HINT_RE.search(ll):
                if ll.rstrip('/') != url.rstrip('/').lower():
                    _crawl(link, depth + 1)

    for url, kind in _candidate_roots(storm_id):
        if collected or time.monotonic() > deadline or n_req >= MAX_REQUESTS:
            break
        if kind == 'file':
            got = _try_file(url)
            if got:
                collected.append(got)
        else:
            _crawl(url, 1)

    if not collected:
        print(f'[DEBUG] COAMPS-TC: no public feed found for {storm_id} '
              f'({n_req} URLs probed in {budget_s:.0f}s budget). '
              f'If the NRL page shows COAMPS-TC for this storm, harvest its data URL '
              f'(DevTools -> Network on science.nrlmry.navy.mil/coampstc) into '
              f'COAMPS_HINT_URLS in coamps_tc.py.')
        return ''

    merged = filter_coamps_lines('\n'.join(collected), storm_id)   # global de-dupe
    techs = sorted({l.split(',')[4].strip() for l in merged.splitlines()})
    print(f'[DEBUG] COAMPS-TC: {len(merged.splitlines())} ATCF lines '
          f'({", ".join(techs)}) <- {hits[0] if hits else "?"}'
          + (f' (+{len(hits) - 1} more sources)' if len(hits) > 1 else ''))
    return merged


if __name__ == '__main__':
    import sys
    sid = sys.argv[1] if len(sys.argv) > 1 else 'WP092026'
    txt = fetch_coamps_tc_atcf(sid)
    print(txt or '(nothing found)')
