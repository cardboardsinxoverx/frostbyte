"""FrostByte — TC Discussion (AI-written tropical cyclone forecast reasoning).

Turns the raw guidance for one tropical cyclone into a written forecast
discussion: what the storm is doing now, where the models agree and disagree on
track, what the intensity guidance supports, and where the confidence is.

WHY THIS EXISTS: the cone map shows you WHAT the forecast is. It cannot show you
WHY, or how much the guidance is fighting. That reasoning currently lives only
in the forecaster's head (or NHC's own discussion). This assembles the same
inputs a forecaster reasons over — official track, the model spread at each
tau, the intensity aids, recent trends from the b-deck — and has Claude write
the reasoning out.

Deliberately does NOT read NHC's own Forecast Discussion (TCD): the point is a
discussion derived from the guidance, not a paraphrase of someone else's.

REQUIRES AN AI ENGINE — either the bundled local model or an Anthropic API key
(see fb_llm; a keyless install uses the local one). Unlike auto_briefing there
is no template fallback — the value here is the reasoning, and a template can
only restate numbers you can already read off the cone.

DATA (all public, no credentials):
  * NHC CurrentStorms.json  — the active-storm list (Atlantic / EPac / CPac)
  * ATCF b-deck             — observed track: past positions, intensity, motion,
                              and the core's size (RMW, eye, wind radii)
  * ATCF a-deck             — model guidance + the official (OFCL) forecast
  * NHC public advisory     — watches/warnings text
  * NRL tcweb (sat_tcweb)   — passive-microwave imagery, read by a small vision
                              call for eyewall structure. Optional in every
                              sense: needs a vision engine (Claude, or the
                              local Qwen3-VL), intermittent, and skipped
                              entirely with --no-microwave.

OUTPUT — one run writes four files off the same stem:
  <stem>.png              the discussion card
  <stem>.txt              the discussion as editable text, section by section
  <stem>_bundle.json      {payload, discussion} — the inputs, kept for re-renders
  <stem>_x_pack.txt       the copy-paste X post pack, lengths verified

EDITING: the card is a PNG, so the text file is how you change a word without
another API call. Edit <stem>.txt, then `--from-text <stem>.txt` re-renders the
card, the pack and the bundle from your prose. It reads the sibling bundle for
the storm and cycle the header needs, so keep the two together.

USAGE:
  python3 tc_discussion.py --list
  python3 tc_discussion.py <storm-id|name> [out.png] [--model ID] [--json]
  python3 tc_discussion.py <storm-id|name> --no-microwave
  python3 tc_discussion.py --from-text <stem>.txt   # re-render your edits
  python3 tc_discussion.py --preflight     # can this interpreter decode GRIB?

INTERPRETER: the environmental diagnostics decode GFS GRIB through cfgrib, so
run this with FrostByte's own venv (./.venv-1/bin/python3), not a bare system
python. `--preflight` answers that question in a second and exits 0/1; a normal
run warns up front and then proceeds without those fields.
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
import math
import time
import gzip
import json
import html
import base64
import textwrap
import logging
import argparse
from io import BytesIO
from datetime import datetime, timezone, timedelta

import numpy as np
import requests
import urllib3
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
log = logging.getLogger("tc_discussion")
# Run narration — see fb_progress. Every step()/note() below lands in the GUI
# job card's terminal whether this runs as a subprocess or in-process under the
# review loop, which is the only way a two-minute gather is distinguishable
# from a hang.
import fb_progress as P
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
except Exception:
    OUTPUT_DIR = "output"
try:
    import fb_ai
except Exception:
    fb_ai = None
try:
    import fb_llm
except Exception:
    fb_llm = None

_HDRS = {'User-Agent': 'Mozilla/5.0 (FrostByte TC discussion)'}
_CURRENT_STORMS = "https://www.nhc.noaa.gov/CurrentStorms.json"

# The taus a discussion actually reasons about. NHC forecasts to 120 h; beyond
# that the guidance is too loose to write about responsibly.
TAUS = (12, 24, 36, 48, 72, 96, 120)

# Track guidance worth naming, ATCF tech -> what a reader calls it. The `I`
# suffix is the interpolated (shifted-to-current-position) variant, which is
# what aid_public carries at the newest cycle; both spellings map to one name so
# whichever the deck has, the discussion reads the same.
TRACK_MODELS = {
    'AVNO': 'GFS', 'AVNI': 'GFS',
    'EMX': 'ECMWF', 'EMXI': 'ECMWF', 'ECM2': 'ECMWF',
    'CMC': 'Canadian', 'CMC2': 'Canadian', 'CMCI': 'Canadian',
    'EGRR': 'UKMet', 'UKX': 'UKMet', 'UKX2': 'UKMet', 'UKXI': 'UKMet',
    'NVGM': 'Navy NAVGEM', 'NVGI': 'Navy NAVGEM',
    'HWRF': 'HWRF', 'HWFI': 'HWRF',
    'HMON': 'HMON', 'HMNI': 'HMON',
    'HAFA': 'HAFS-A', 'HFAI': 'HAFS-A',
    'HAFB': 'HAFS-B', 'HFBI': 'HAFS-B',
    'GDMN': 'DeepMind GraphCast', 'GDMI': 'DeepMind GraphCast',
    'COTC': 'COAMPS-TC', 'CTCI': 'COAMPS-TC',
    'TVCN': 'TVCN consensus', 'HCCA': 'HCCA consensus',
    'AEMN': 'GEFS mean', 'AEMI': 'GEFS mean',
    # JTWC-basin spellings. The public WP/IO/SH decks omit the NHC majors
    # (no AVNO/ECMWF/HAFS — see tropical_wpac's source audit): UKMet is
    # 'UKM', NAVGEM is 'NGX', and the GFS is only present as its ensemble
    # control AC00. Individual ensemble members (APnn/CPnn/NPnn) stay out —
    # 70 members would drown the deterministic spread; the CC00/NC00
    # controls stay out because their deterministic parents ARE listed.
    'UKM': 'UKMet', 'UKMI': 'UKMet',
    'NGX': 'Navy NAVGEM', 'NGXI': 'Navy NAVGEM',
    'AC00': 'GFS (ens control)',
    'CEMN': 'Canadian ens mean', 'NEMN': 'NAVGEM ens mean',
    # Tech ids as FrostByte's OWN spliced deck spells them (see spliced_adeck).
    # These differ from the public-feed spellings above and were absent, so even
    # with the deck in hand the spread counted only AVNO/HWRF/GDMN out of eight:
    # ECMWF ships as ECMF (not EMX), HAFS-A as HFSA (not HAFA), and the house
    # aids had no entry at all.
    'ECMF': 'ECMWF', 'HFSA': 'HAFS-A', 'HFSB': 'HAFS-B',
    'GNCM': 'GenCast', 'CTCX': 'COAMPS-TC',
    'FBYT': 'FBYT (house)', 'FBYE': 'FBYT-e (house)', 'FBY2': 'FBYT-dry (house)',
}
# Consensus aids are summaries of the others — useful to quote, but including
# them in the spread would double-count the members they average.
CONSENSUS_TECHS = {'TVCN', 'HCCA', 'AEMN', 'AEMI', 'TVCA', 'IVCN', 'RVCN',
                   'GFEX', 'CEMN', 'NEMN', 'CONW',
                   # Ensemble means carried by the spliced deck. Same reason as
                   # the rest: averaging members that are themselves in the deck
                   # would double-count them in the spread.
                   'FEMN', 'EEMN', 'EE00'}

INTENSITY_MODELS = {
    'DSHP': 'SHIPS (decay)', 'SHIP': 'SHIPS', 'LGEM': 'LGEM',
    'HWFI': 'HWRF', 'HMNI': 'HMON', 'HFAI': 'HAFS-A', 'HFBI': 'HAFS-B',
    'CTCI': 'COAMPS-TC', 'IVCN': 'IVCN consensus', 'HCCA': 'HCCA consensus',
    'GDMI': 'DeepMind GraphCast',
    # JTWC basins: CHIPS is the intensity aid the WP decks actually carry.
    'CHIP': 'CHIPS',
    # Raw spellings carried by FrostByte's assembled deck. Everything above is
    # the INTERPOLATED aid id (HFAI, CTCI, GDMI...), which a JTWC deck never
    # carries -- so "no mapped intensity aids in this deck" fired on a deck that
    # had four models with vmax at every tau.
    'HFSA': 'HAFS-A', 'HFSB': 'HAFS-B', 'CTCX': 'COAMPS-TC',
    'GDMN': 'DeepMind GraphCast',
    'FBYT': 'FBYT (house)', 'FBYE': 'FBYT-e (house)', 'FBY2': 'FBYT-dry (house)',
    # GNCM (GenCast) is deliberately ABSENT, matching the intensity chart's
    # _INTENSITY_EXCLUDE_NAMES in tropical_wpac.py -- "track-only aid (weak
    # intensity)". It was briefly listed here, which left the chart and the
    # discussion quoting different intensity suites for the same storm at the
    # same cycle. Two products disagreeing about which models count is worse
    # than either choice, and the chart's exclusion is the deliberate one.
    # GraphCast stays for the same reason the chart keeps its DeepMind line.
    # To reinstate it, add it back here AND drop 'GenCast' from that set.
    #
    # The coarse globals ARE included, against the convention of leaving them out
    # of an intensity consensus, and labelled so. The payload names every
    # model with its own number, so a reader can discount a global directly; a
    # silently narrowed range gives them nothing to discount.
    'ECMF': 'ECMWF (global)', 'AVNO': 'GFS (global)',
}

# Named in the payload so a low global vmax is not read as a real intensity
# forecast. Resolution bias here is large and one-sided.
_GLOBAL_INTENSITY_MODELS = ('ECMWF (global)', 'GFS (global)',
                            'DeepMind GraphCast')

# The CHIPS family as it appears in a JTWC a-deck. CHIP is the deterministic
# run; CHP2..CHP7 are its ensemble members and are deliberately NOT in
# INTENSITY_MODELS — counting them there would fake a 7-model consensus out of
# one model. They are summarized separately by chips_ensemble(), because their
# spread is the one honest intensity-uncertainty number the WPac deck gives.
CHIPS_TECHS = ('CHIP', 'CHP2', 'CHP3', 'CHP4', 'CHP5', 'CHP6', 'CHP7')

SECTIONS = [
    ("headline", "Headline"),
    ("current_state", "Current Intensity and Motion"),
    ("track", "Track Forecast"),
    ("intensity", "Intensity Forecast"),
    # The guidance argument used to live inside track and intensity, which made
    # both of them fight two jobs at once: the atmosphere and the scoreboard.
    # Split out, the forecast paragraphs stay prognostic reasoning and the model
    # comparison gets the room to be an argument about which aid to believe.
    ("model_discussion", "Model Discussion"),
    ("hazards", "Hazards"),
    ("confidence", "Confidence and Key Uncertainties"),
]

# The copy-paste post pack that ships beside the card, same shape city_discussion
# writes. NOT part of SECTIONS: those drive the card layout and the GUI review
# dialog, and the pack is neither — it is a separate .txt next to the PNG.
X_POST_CHARS = 280
X_ALT_CHARS = 1000


# ===========================================================================
# ACTIVE STORMS
# ===========================================================================
def list_active_storms(timeout=20):
    """Every storm NHC currently has advisories out on (AL / EP / CP)."""
    try:
        r = requests.get(_CURRENT_STORMS, headers=_HDRS, timeout=timeout)
        r.raise_for_status()
        storms = r.json().get("activeStorms", []) or []
    except Exception as e:                            # noqa: BLE001
        log.warning("active-storm list failed (%s: %s)", type(e).__name__, e)
        return []
    out = []
    for s in storms:
        try:
            out.append({
                'id': str(s.get('id', '')).upper(),   # ep072026 -> EP072026
                'name': s.get('name', ''),
                'classification': s.get('classification', ''),
                'lat': s.get('latitudeNumeric'), 'lon': s.get('longitudeNumeric'),
                'vmax_kt': _num(s.get('intensity')),
                'mslp_mb': _num(s.get('pressure')),
                'movement_dir': s.get('movementDir'),
                'movement_kt': s.get('movementSpeed'),
                'last_update': s.get('lastUpdate', ''),
                'advisory': (s.get('publicAdvisory') or {}).get('advNum', ''),
                'advisory_url': (s.get('publicAdvisory') or {}).get('url', ''),
                'discussion_url': (s.get('forecastDiscussion') or {}).get('url', ''),
            })
        except Exception:
            continue
    return out


def list_active_storms_worldwide(timeout=20):
    """NHC's storms plus the JTWC-basin systems (WP / IO / SH) from the NRL
    tcweb feed, in the same dict shape.

    JTWC entries carry agency='JTWC' and no advisory metadata — their current
    state is backfilled from the b-deck in gather(). Invests (numbers >= 90)
    are excluded: JTWC only issues warnings (and we only have an official
    forecast to reason about) for numbered cyclones. NHC duplicates win."""
    storms = list_active_storms(timeout=timeout)
    for s in storms:
        s['agency'] = 'NHC'
    seen = {s['id'] for s in storms}
    try:
        import sat_tcweb
        for s in sat_tcweb.active_storms():
            m = re.match(r'^([a-z]{2})(\d{2})(\d{4})',
                         str(s.get('id') or '').lower())
            if not m:
                continue
            sid = ''.join(m.groups()).upper()
            if sid in seen or int(m.group(2)) >= 90:
                continue
            seen.add(sid)
            storms.append({
                'id': sid, 'name': (s.get('name') or '').upper(),
                'classification': s.get('type') or '',
                'lat': s.get('lat'), 'lon': s.get('lon'),
                'vmax_kt': _num(s.get('vmax')), 'mslp_mb': None,
                'movement_dir': None, 'movement_kt': None,
                'last_update': '', 'advisory': '', 'advisory_url': '',
                'discussion_url': '', 'agency': 'JTWC',
            })
    except Exception as e:                            # noqa: BLE001
        log.warning("worldwide storm list: tcweb feed failed (%s: %s)",
                    type(e).__name__, e)
    return storms


def resolve_storm(token, storms=None):
    """Accept a storm id (EP072026 / ep07 / WP12) or a name ('genevieve'),
    resolved against every agency's active storms (NHC + JTWC basins)."""
    storms = storms if storms is not None else list_active_storms_worldwide()
    t = (token or "").strip().upper()
    if not t:
        return None
    for s in storms:
        if s['id'] == t or s['id'].startswith(t) or s['name'].upper() == t:
            return s
    for s in storms:                                   # last resort: substring
        if t in s['name'].upper():
            return s
    return None


def _num(v):
    try:
        return int(float(str(v).strip()))
    except Exception:
        return None


# ===========================================================================
# ATCF DECKS
# ===========================================================================
def _get_deck(urls, timeout=25):
    """First URL that returns something deck-shaped. Mirrors the fallback chain
    tropical_atl uses: NHC is authoritative, RAL mirrors cover gaps, and the
    per-season archive covers storms that have already ended."""
    for u in urls:
        try:
            r = requests.get(u, headers=_HDRS, verify=False, timeout=timeout)
            if r.status_code != 200:
                continue
            txt = (gzip.GzipFile(fileobj=BytesIO(r.content)).read()
                   .decode('utf-8', 'ignore') if u.endswith('.gz') else r.text)
            if txt.count(',') > 10 and '<html' not in txt[:200].lower():
                return txt
        except Exception:
            continue
    return None


def _split_id(storm_id):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None
    return m.group(1).lower(), m.group(2), m.group(3)


_RAL = "http://hurricanes.ral.ucar.edu/repository/data"


def fetch_bdeck(storm_id):
    """Any basin: NHC's interagency ATCF ftp carries JTWC's btk files too;
    RAL's open repo is the fallback. SHEM season years can live under the
    previous CALENDAR year's directory (see tropical_wpac)."""
    p = _split_id(storm_id)
    if not p:
        return None
    b, n, y = p
    urls = [
        f"https://ftp.nhc.noaa.gov/atcf/btk/b{b}{n}{y}.dat",
        f"{_RAL}/bdecks_open/{y}/b{b}{n}{y}.dat",
        f"{_RAL}/bdecks_open/b{b}{n}{y}.dat",
    ]
    if b == 'sh':
        urls.append(f"{_RAL}/bdecks_open/{int(y) - 1}/b{b}{n}{y}.dat")
    urls.append(f"https://ftp.nhc.noaa.gov/atcf/archive/{y}/b{b}{n}{y}.dat.gz")
    return _get_deck(urls)


def fetch_adeck(storm_id):
    """Any basin. Chain follows tropical_wpac's 2026-07-13 source audit:
    RAL adecks_active/ is dead (dir 404s) so it's gone; adecks_open (both
    layouts) covers the JTWC basins; the metoc path is authoritative-JTWC
    but usually S3-denied — kept because it fails fast and may return."""
    p = _split_id(storm_id)
    if not p:
        return None
    b, n, y = p
    urls = [
        f"https://ftp.nhc.noaa.gov/atcf/aid_public/a{b}{n}{y}.dat.gz",
        f"{_RAL}/adecks_open/a{b}{n}{y}.dat",
        f"{_RAL}/adecks_open/{y}/a{b}{n}{y}.dat",
    ]
    if b == 'sh':
        urls.append(f"{_RAL}/adecks_open/{int(y) - 1}/a{b}{n}{y}.dat")
    urls += [
        f"https://www.metoc.navy.mil/jtwc/products/atcf/{b}/a{b}{n}{y}.dat",
        f"https://ftp.nhc.noaa.gov/atcf/archive/{y}/a{b}{n}{y}.dat.gz",
    ]
    return _get_deck(urls, timeout=40)


def spliced_adeck(storm_id):
    """The FULL deck the track plotters assemble, or (None, None, None).

    Returns (text, age_hours, path). tropical_{atl,epac,wpac} do not depend on
    the aggregated public a-deck for their guidance: they splice HAFS, the GFS/
    AVNO tracker, COAMPS-TC, ECMWF, DeepMind, GenCast and the FBYT house aids
    straight from their own feeds, then archive the assembled result via
    fb_adeck_archive (whose docstring calls it "the peer benchmark -- OFCL plus
    every guidance model"). This function reads that archive.

    Without it the discussion sees only `fetch_adeck`'s aggregated feed, which
    for a JTWC storm is routinely empty -- RAL served a 0-byte 200 for WP122026
    across 2026-08-04/05, so the discussion reported "no usable track spread"
    while the plotters had EIGHT deterministic aids for the same storm at the
    same moment. Reading the archive closes that gap without duplicating a few
    thousand lines of splice machinery.

    No age cutoff is applied here: a stale spread is still worth reporting as
    long as it is LABELLED, and the caller states the guidance cycle and its lag
    behind the current fix. Silently swapping in old guidance would be worse
    than the gap it fixes.
    """
    try:
        import fb_adeck_archive
        d = fb_adeck_archive.archive_dir(storm_id)
    except Exception:                                         # noqa: BLE001
        return None, None, None
    cands = []
    try:
        cands = glob.glob(os.path.join(d, f"adeck_{storm_id.lower()}_*.dat"))
    except Exception:                                         # noqa: BLE001
        pass
    if not cands:
        return None, None, None
    # Newest by mtime, not by snapshot number: a re-run that was byte-identical
    # reuses its file rather than rolling a new number.
    path = max(cands, key=lambda p: os.path.getmtime(p))
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except Exception:                                         # noqa: BLE001
        return None, None, None
    if not text.strip():
        return None, None, None
    age_h = (time.time() - os.path.getmtime(path)) / 3600.0
    return text, age_h, path


def _coord(tok):
    """ATCF coordinate: '177N' -> 17.7, '1157W' -> -115.7."""
    tok = (tok or "").strip()
    if not tok or not tok[-1].isalpha():
        return None
    try:
        v = float(tok[:-1]) / 10.0
    except ValueError:
        return None
    return -v if tok[-1].upper() in ('S', 'W') else v


def _col(f, i):
    """Column `i` as a positive number, or None. ATCF pads unanalyzed numeric
    fields with 0, so a zero here means "not measured", not "zero nautical
    miles" — collapsing both to None keeps a missing radius out of the trends."""
    return (_num(f[i]) or None) if len(f) > i else None


def parse_atcf(text):
    """ATCF rows -> dicts. Only the leading fixed columns are read, because the
    trailing ones drift between producers and we don't need them.

    The one exception is the structure block (wind radii, radius of maximum
    wind, eye diameter). Those DO sit past the stable prefix, so every one is
    best-effort and may come back None — but NHC and JTWC agree on their
    placement in a b-deck BEST line, and they are the only public record of how
    big the core is. Without them there is no way to see an eyewall replacement.
    """
    rows = []
    for line in (text or "").splitlines():
        f = [x.strip() for x in line.split(',')]
        if len(f) < 9:
            continue
        try:
            cycle = datetime.strptime(f[2], "%Y%m%d%H").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        lat, lon = _coord(f[6]), _coord(f[7])
        if lat is None or lon is None:
            continue
        rows.append({
            'cycle': cycle, 'tech': f[4], 'tau': _num(f[5]) or 0,
            'lat': lat, 'lon': lon, 'vmax': _num(f[8]),
            'mslp': _num(f[9]) if len(f) > 9 else None,
            'type': f[10] if len(f) > 10 else '',
            # Structure. `rad` is which wind threshold this row's quadrant radii
            # describe (34 / 50 / 64 kt) — the reason a b-deck repeats each fix.
            'rad': _col(f, 11),
            'quads': [_col(f, i) for i in (13, 14, 15, 16)] if len(f) > 16 else [],
            'rmw': _col(f, 19),
            'eye': _col(f, 21),
        })
    return rows


# ===========================================================================
# DERIVED QUANTITIES
# ===========================================================================
def _haversine_nm(lat1, lon1, lat2, lon2):
    from math import radians, sin, cos, asin, sqrt
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = (sin(dlat / 2) ** 2
         + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2)
    return 2 * asin(min(1.0, sqrt(a))) * 3440.065      # earth radius in nm


def _bearing(lat1, lon1, lat2, lon2):
    from math import radians, degrees, sin, cos, atan2
    dlon = radians(lon2 - lon1)
    y = sin(dlon) * cos(radians(lat2))
    x = (cos(radians(lat1)) * sin(radians(lat2))
         - sin(radians(lat1)) * cos(radians(lat2)) * cos(dlon))
    return (degrees(atan2(y, x)) + 360.0) % 360.0


def _compass(deg):
    if deg is None:
        return None
    pts = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW",
           "WSW", "W", "WNW", "NW", "NNW")
    return pts[int((deg % 360) / 22.5 + 0.5) % 16]


def category(vmax, basin='AL'):
    """Saffir-Simpson-equivalent label in the basin's own vocabulary:
    hurricane (AL/EP/CP), typhoon + super typhoon >= 130 kt (WP, JTWC's
    threshold), tropical cyclone (IO/SH)."""
    if vmax is None:
        return "unknown"
    if vmax < 34:
        return "tropical depression"
    if vmax < 64:
        return "tropical storm"
    n = next(c for lim, c in ((83, 1), (96, 2), (113, 3), (137, 4), (9999, 5))
             if vmax < lim)
    if basin == 'WP':
        return (f"super typhoon (category {n} equivalent)" if vmax >= 130
                else f"category {n} typhoon")
    if basin in ('IO', 'SH'):
        return f"tropical cyclone (category {n} equivalent)"
    return f"category {n} hurricane"


def observed_history(bdeck_rows, hours=48):
    """Recent BEST-track fixes, newest last, plus the trends over `hours`."""
    # A b-deck carries one row per wind-radii threshold (34/50/64 kt), so every
    # fix appears up to three times with identical position and intensity —
    # dedupe on the cycle or the history reads as a stalled storm.
    by_cycle = {}
    for r in bdeck_rows:
        if r['tech'] in ('BEST', 'CARQ') and r['tau'] == 0:
            by_cycle.setdefault(r['cycle'], r)
    best = [by_cycle[c] for c in sorted(by_cycle)]
    if not best:
        return None
    now = best[-1]
    cutoff = now['cycle'] - timedelta(hours=hours)
    recent = [r for r in best if r['cycle'] >= cutoff]
    out = {
        'valid': now['cycle'], 'lat': now['lat'], 'lon': now['lon'],
        'vmax_kt': now['vmax'], 'mslp_mb': now['mslp'],
        'category': category(now['vmax']),
        'fixes': [{'time': r['cycle'].strftime("%d/%H%MZ"), 'lat': r['lat'],
                   'lon': r['lon'], 'vmax_kt': r['vmax'], 'mslp_mb': r['mslp']}
                  for r in recent],
    }
    # 24-hour intensity change is the number that decides whether this is an
    # RI case (>= 30 kt in 24 h is the operational threshold).
    prior = [r for r in best if r['cycle'] <= now['cycle'] - timedelta(hours=24)]
    if prior and prior[-1]['vmax'] is not None and now['vmax'] is not None:
        out['change_24h_kt'] = now['vmax'] - prior[-1]['vmax']
        # State the threshold in the payload rather than trusting the model to
        # recall it — asked to justify the RI/RW call from memory, it will
        # confidently quote a number that is not the operational one.
        out['ri_rw_threshold_kt_per_24h'] = 30
        out['rapid_intensification'] = out['change_24h_kt'] >= 30
        out['rapid_weakening'] = out['change_24h_kt'] <= -30
    if len(recent) >= 2:
        p = recent[-2]
        dt_h = (now['cycle'] - p['cycle']).total_seconds() / 3600.0 or 6.0
        d_nm = _haversine_nm(p['lat'], p['lon'], now['lat'], now['lon'])
        brg = _bearing(p['lat'], p['lon'], now['lat'], now['lon'])
        out['motion'] = {'toward': _compass(brg), 'bearing_deg': round(brg),
                         'speed_kt': round(d_nm / dt_h, 1)}
    return out


def core_structure(bdeck_rows, hours=36):
    """How the core's SIZE has evolved — the b-deck's record of storm structure.

    Intensity alone cannot distinguish an eyewall replacement from plain
    environmental weakening: both show a falling peak wind. The difference is in
    the size fields, and an eyewall replacement writes a specific fingerprint
    across them — the radius of maximum wind jumps outward as an outer
    convective ring takes over from the collapsing inner eyewall, the peak wind
    falls while the 34- and 50-kt radii EXPAND (the wind field broadens even as
    it flattens), and the peak recovers once the new eyewall contracts. Ordinary
    shear- or SST-driven weakening decays the wind field instead of growing it.

    Returns None when the deck carries no structure at all, which is normal for
    a weak or newly numbered system.
    """
    # One fix per cycle per wind threshold. RMW and eye repeat identically on
    # all three rows of a fix; the quadrant radii are what differ.
    fixes = {}
    for r in bdeck_rows:
        if r['tech'] not in ('BEST', 'CARQ') or r['tau'] != 0:
            continue
        fx = fixes.setdefault(r['cycle'], {'vmax': r['vmax'], 'rmw': None,
                                           'eye': None, 'rad': {}})
        fx['rmw'] = fx['rmw'] or r.get('rmw')
        fx['eye'] = fx['eye'] or r.get('eye')
        quads = [q for q in (r.get('quads') or [])]
        if r.get('rad') in (34, 50, 64) and any(q for q in quads):
            # Mean over all four quadrants is the conventional "mean radius" —
            # a quadrant with no winds at this threshold is a real zero, not a
            # gap, so it belongs in the average. Max carries the asymmetry.
            vals = [q or 0 for q in quads]
            fx['rad'][r['rad']] = {'mean': round(sum(vals) / 4.0),
                                   'max': max(vals)}

    if not fixes:
        return None
    times = sorted(fixes)
    cutoff = times[-1] - timedelta(hours=hours)
    recent = [t for t in times if t >= cutoff]

    def _snap(t):
        fx = fixes[t]
        out = {'time': t.strftime("%d/%H%MZ"), 'vmax_kt': fx['vmax'],
               'rmw_nm': fx['rmw'], 'eye_diameter_nm': fx['eye']}
        for thr in (34, 50, 64):
            got = fx['rad'].get(thr)
            out[f'r{thr}_mean_nm'] = got['mean'] if got else None
            out[f'r{thr}_max_nm'] = got['max'] if got else None
        return out

    series = [_snap(t) for t in recent]
    if not any(s['rmw_nm'] or s['r34_mean_nm'] for s in series):
        return None

    def _delta(back_h):
        """Change from the fix nearest `back_h` hours ago to the newest one."""
        target = times[-1] - timedelta(hours=back_h)
        prior = [t for t in times if t <= target]
        if not prior:
            return None
        a, b = _snap(prior[-1]), series[-1]
        keys = ('vmax_kt', 'rmw_nm', 'r34_mean_nm', 'r50_mean_nm', 'r64_mean_nm')
        d = {k: (b[k] - a[k]) for k in keys
             if a.get(k) is not None and b.get(k) is not None}
        return {'from': a['time'], **d} if len(d) > 1 else None

    vmaxes = [s['vmax_kt'] for s in series if s['vmax_kt'] is not None]
    return {
        'fixes': series,
        'change_12h': _delta(12),
        'change_24h': _delta(24),
        'peak_vmax_kt_in_window': max(vmaxes) if vmaxes else None,
        'window_hours': hours,
        # Reference facts, stated rather than left to recall — the same reason
        # observed_history ships the RI threshold in the payload. These are
        # inputs to an inference, NOT a finding: nothing here says a cycle is
        # underway, only what the literature says the numbers would look like.
        'structure_reference': {
            'rmw_nm': "radius of maximum wind — the distance from the center to "
                      "the eyewall. Analyzed, often from aircraft or microwave; "
                      "absent when nobody measured it.",
            'eye_diameter_nm': "analyzed eye diameter. Rarely populated in a "
                               "b-deck — treat its absence as no information.",
            'r34_r50_r64_nm': "mean and maximum radius of 34-, 50- and 64-kt "
                              "winds — the size of the wind field, independent "
                              "of the peak wind at the center.",
            'eyewall_replacement_climatology': (
                "Concentric eyewall cycles are essentially confined to intense "
                "cyclones: they are rare below about 100 kt and most common "
                "above 115 kt. A cycle typically runs 12-36 h and costs 10-25 kt "
                "at the peak while broadening the wind field, and the storm "
                "often re-intensifies afterward with a larger eye."),
        },
    }


def official_forecast(adeck_rows, cycle):
    """The OFCL track at this cycle, tau -> position/intensity.

    OFCL and OFCI are NOT interchangeable. OFCL is the forecast the office just
    published -- the one in the advisory, on the cone, in the TCM. OFCI is that
    forecast INTERPOLATED: the PREVIOUS cycle's OFCL shifted onto this synoptic
    hour and nudged to the current intensity, carried so the consensus aids have
    an official member to average. It is machinery, never a published forecast.

    Pooling the two and keeping whichever row the a-deck listed first handed OFCI
    every tau past 12 h -- NHC writes it above OFCL in the file, and a sort on tau
    alone is stable, so file order decided it. The globe drew a six-hour-old
    forecast under the current advisory's name: Lowell's day-5 point came out
    93 kt at 21.4N (a Cat 2) where advisory 29 said 100 kt at 22.7N (a Cat 3).

    So OFCL wins outright wherever the cycle carries it, and the whole track comes
    from one tech rather than splicing two forecasts tau by tau. OFCI remains the
    fallback for the gap just after a synoptic hour, when the aids have landed and
    the official forecast has not -- there it is the best official line there is.
    """
    rows = [r for r in adeck_rows
            if r['tech'] in ('OFCL', 'OFCI') and r['cycle'] == cycle]
    ofcl = [r for r in rows if r['tech'] == 'OFCL'] or rows
    seen, out = set(), []
    for r in sorted(ofcl, key=lambda r: r['tau']):
        if r['tau'] in seen or r['tau'] > max(TAUS):
            continue
        seen.add(r['tau'])
        out.append({'tau_h': r['tau'], 'lat': r['lat'], 'lon': r['lon'],
                    'vmax_kt': r['vmax'], 'category': category(r['vmax']),
                    # the office's storm type at this tau (TS, HU, PT, EX, LO...)
                    'type': (r.get('type') or '').strip().upper()})
    return out


def guidance_spread(adeck_rows, cycle, ofcl, tau_offset_h=0):
    """How far apart the track models are at each tau, and who the outliers are.

    Spread is measured as distance from the OFCL position (falling back to the
    member centroid when there is no official track), which is what a forecaster
    actually cares about: not "how wide is the envelope" in the abstract, but
    "how far off the official line could this end up".

    Consensus aids are excluded from the spread — they are averages of the same
    members, so counting them shrinks the apparent disagreement.

    `tau_offset_h` aligns VALID TIMES when the guidance run is older than the
    analysis the official track is based on: a deck row at tau T from a run
    `offset` hours back is valid at the same moment as official tau T-offset. So
    official tau `tau` is compared against deck tau `tau + offset`, never against
    the same tau number from a different run. Zero for a current deck, which is
    the ordinary case and leaves this identical to matching on tau directly.
    Taus that run past the deck's horizon simply drop out — the comparison thins
    with age instead of silently going wrong.
    """
    ofcl_at = {f['tau_h']: f for f in ofcl}
    out = []
    for tau in TAUS:
        members = {}
        deck_tau = tau + tau_offset_h
        for r in adeck_rows:
            if r['cycle'] != cycle or r['tau'] != deck_tau:
                continue
            name = TRACK_MODELS.get(r['tech'])
            if not name or r['tech'] in CONSENSUS_TECHS:
                continue
            members.setdefault(name, r)          # first spelling wins
        if len(members) < 2:
            continue
        ref = ofcl_at.get(tau)
        if ref is None:
            ref = {'lat': sum(m['lat'] for m in members.values()) / len(members),
                   'lon': sum(m['lon'] for m in members.values()) / len(members)}
        dists = {n: _haversine_nm(ref['lat'], ref['lon'], m['lat'], m['lon'])
                 for n, m in members.items()}
        # Left/right of the official track, in the storm's own frame of motion.
        # The previous point comes from the official track's own taus (which
        # include tau 0), not from TAUS — otherwise the first tau has nothing to
        # take a heading from and every member comes back with side=None.
        heading = None
        earlier = [t for t in ofcl_at if t < tau]
        if earlier and tau in ofcl_at:
            prev = ofcl_at[max(earlier)]
            heading = _bearing(prev['lat'], prev['lon'], ref['lat'], ref['lon'])
        sides = {}
        for n, m in members.items():
            b = _bearing(ref['lat'], ref['lon'], m['lat'], m['lon'])
            if heading is None:
                sides[n] = None
            else:
                rel = (b - heading + 360) % 360
                sides[n] = 'right' if rel < 180 else 'left'
        far = max(dists, key=dists.get)
        entry = {
            'tau_h': tau, 'n_models': len(members),
            'spread_nm': round(max(dists.values())),
            'mean_offset_nm': round(sum(dists.values()) / len(dists)),
            'furthest': {'model': far, 'nm': round(dists[far]),
                         'side': sides.get(far)},
            'members': {n: {'nm_from_official': round(d), 'side': sides.get(n)}
                        for n, d in sorted(dists.items(), key=lambda kv: kv[1])},
        }
        if heading is not None:
            entry['left_of_official'] = sorted(n for n, s in sides.items()
                                               if s == 'left')
            entry['right_of_official'] = sorted(n for n, s in sides.items()
                                                if s == 'right')
        out.append(entry)
    return out


def intensity_guidance(adeck_rows, cycle, min_models=2, tau_offset_h=0):
    """Intensity aids by tau: the range the guidance supports.

    min_models=1 is the JTWC-basin fallback — the public WP decks often
    carry a single mapped intensity aid (CHIPS), and quoting one aid beats
    reporting none; the n_models field keeps the count honest.

    `tau_offset_h` aligns valid times against an older guidance run; see
    guidance_spread."""
    out = []
    for tau in TAUS:
        vals = {}
        deck_tau = tau + tau_offset_h
        for r in adeck_rows:
            if r['cycle'] != cycle or r['tau'] != deck_tau or not r['vmax']:
                continue
            name = INTENSITY_MODELS.get(r['tech'])
            if name:
                vals.setdefault(name, r['vmax'])
        if len(vals) < min_models:
            continue
        lo, hi = min(vals.values()), max(vals.values())
        out.append({'tau_h': tau, 'n_models': len(vals),
                    'range_kt': [lo, hi], 'spread_kt': hi - lo,
                    'highest': max(vals, key=vals.get),
                    'lowest': min(vals, key=vals.get),
                    'models_kt': dict(sorted(vals.items(), key=lambda kv: -kv[1]))})
    return out


def chips_ensemble(adeck_rows, cycle, tau_offset_h=0):
    """The CHIPS ensemble envelope at each tau, or None.

    CHIPS (Emanuel) is a coupled atmosphere-ocean intensity model, so unlike a
    purely statistical aid its solution already contains the ocean's response
    to the storm — upwelling and mixing under a slow, strong cyclone included.
    That makes the ENVELOPE across its members the closest thing the JTWC
    basins have to an intensity-uncertainty estimate, and makes a CHIPS-vs-
    environment disagreement physically interesting rather than just noise.

    Reported per tau: every member's wind, the deterministic CHIP run, and the
    min/median/max. Member roles are NOT asserted here — the numbers are given
    as they come, and the spread speaks for itself."""
    out = []
    for tau in (0,) + TAUS:
        vals = {}
        deck_tau = tau + tau_offset_h        # valid-time alignment; see guidance_spread
        for r in adeck_rows:
            if (r['cycle'] == cycle and r['tau'] == deck_tau
                    and r['tech'] in CHIPS_TECHS and r['vmax']):
                vals.setdefault(r['tech'], r['vmax'])
        if len(vals) < 2:
            continue
        v = sorted(vals.values())
        med = (v[len(v) // 2] if len(v) % 2
               else round((v[len(v) // 2 - 1] + v[len(v) // 2]) / 2))
        out.append({
            'tau_h': tau,
            'n_members': len(vals),
            'deterministic_kt': vals.get('CHIP'),
            'range_kt': [v[0], v[-1]],
            'spread_kt': v[-1] - v[0],
            'median_kt': med,
            'members_kt': dict(sorted(vals.items())),
        })
    return out or None


# SHIPS diagnostic rows worth reasoning from, ATCF label -> (key, unit note).
# This is the physics substrate: without it a discussion can only do guidance
# bookkeeping ("the models disagree by 168 nm"); with it the discussion can say
# WHY ("SST falls from 28.7 to 25.7 C by 48 h, and potential intensity falls
# with it"). Order here is the order the model sees them.
_SHIPS_ROWS = [
    ('SST (C)',           'sst_c'),
    ('HEAT CONTENT',      'ocean_heat_content'),
    ('POT. INT. (KT)',    'potential_intensity_kt'),
    ('SHEAR (KT)',        'shear_kt'),
    ('SHEAR DIR',         'shear_dir_deg'),
    ('700-500 MB RH',     'midlevel_rh_pct'),
    ('200 MB DIV',        'upper_divergence'),
    ('700-850 TADV',      'temp_advection_700_850'),
    ('850 MB ENV VOR',    'env_vorticity_850'),
    ('LAND (KM)',         'distance_to_land_km'),
    ('STM SPEED (KT)',    'storm_speed_kt'),
    ('V (KT) NO LAND',    'ships_vmax_kt'),
    ('V (KT) LGEM',       'lgem_vmax_kt'),
]


def fetch_ships(storm_id, cycle, back=4, timeout=25):
    """SHIPS intensity diagnostics for this storm, at or just before `cycle`.

    NHC posts one file per storm per synoptic cycle under /atcf/stext/, named
    {YYMMDDHH}{BASIN}{NN}{YY}_ships.txt — note the two-digit year appears TWICE,
    once at the front of the timestamp and once after the storm number. Walks
    back up to `back` cycles because SHIPS lands a little after the a-deck.
    """
    p = _split_id(storm_id)
    if not p:
        return None
    basin, num, year = p[0].upper(), p[1], p[2]
    yy = year[2:]
    for k in range(back + 1):
        c = cycle - timedelta(hours=6 * k)
        name = f"{c:%y%m%d%H}{basin}{num}{yy}_ships.txt"
        try:
            r = requests.get(f"https://ftp.nhc.noaa.gov/atcf/stext/{name}",
                             headers=_HDRS, verify=False, timeout=timeout)
            if r.status_code == 200 and 'TIME (HR)' in r.text:
                return parse_ships(r.text, c)
        except Exception:
            continue
    return None


def parse_ships(text, cycle):
    """SHIPS text -> {'cycle', 'taus', 'diagnostics': {key: {tau: value}}, ...}.

    Rows are label + one value per tau. Parsed by taking the TRAILING len(taus)
    tokens as the values, so a label containing digits or parentheses
    ('700-500 MB RH', '200 MB T (C)') can't be mistaken for data.
    """
    lines = text.splitlines()
    hdr = next((l for l in lines if l.strip().startswith('TIME (HR)')), None)
    if not hdr:
        return None
    taus = [int(t) for t in hdr.split()[2:] if t.lstrip('-').isdigit()]
    if not taus:
        return None
    diags = {}
    for line in lines:
        for lbl, key in _SHIPS_ROWS:
            if not line.startswith(lbl):
                continue
            toks = line.split()
            if len(toks) < len(taus):
                continue
            vals = toks[-len(taus):]
            series = {}
            for tau, v in zip(taus, vals):
                # SHIPS pads unavailable values with x's ('xx.x', 'xxx.x').
                if 'x' in v.lower():
                    continue
                try:
                    series[tau] = float(v) if '.' in v else int(v)
                except ValueError:
                    continue
            if series:
                diags[key] = series
            break
    if not diags:
        return None
    out = {'cycle': cycle.strftime("%Y-%m-%d %HZ"), 'taus': taus,
           'diagnostics': diags}
    m = re.search(r'PRESSURE OF STEERING LEVEL \(MB\):\s*(\d+)', text)
    if m:
        out['steering_level_mb'] = int(m.group(1))
    m = re.search(r'INITIAL HEADING/SPEED \(DEG/KT\):\s*(\d+)/\s*(\d+)', text)
    if m:
        out['initial_heading_deg'] = int(m.group(1))
        out['initial_speed_kt'] = int(m.group(2))
    m = re.search(r'% GOES IR PIXELS WITH T < -20 C.*?:\s*([\d.]+)\s*\(MEAN=\s*([\d.]+)\)',
                  text)
    if m:
        out['goes_ir_cold_pixel_pct'] = float(m.group(1))
        out['goes_ir_cold_pixel_climo_pct'] = float(m.group(2))
    return out


def _trim_ships(ships, taus):
    """Keep only the taus the discussion covers — SHIPS runs to 168 h."""
    if not ships:
        return None
    keep = set(taus) | {0}
    out = dict(ships)
    out['taus'] = [t for t in ships['taus'] if t in keep]
    out['diagnostics'] = {k: {t: v for t, v in s.items() if t in keep}
                          for k, s in ships['diagnostics'].items()}
    return out


# ===========================================================================
# DERIVED ENVIRONMENT (any basin)
# ===========================================================================
# SHIPS text exists only for the NHC basins; JTWC's STIPS output never reaches
# the public feeds (same Navy withdrawal as COAMPS-TC). So FrostByte derives
# the same class of diagnostics itself, from GFS fields sampled along the
# OFFICIAL track at each tau: deep-layer shear, mid-level RH, water-only SST,
# and — beyond what the SHIPS text carries — the 850-300 steering flow, which
# is what lets the discussion talk about ridges and recurvature with numbers
# behind it. Pattern follows tc_diagnostics (grib-filter subset -> cfgrib ->
# 3-7 degree annulus means, which largely excludes the vortex itself).
# How old the assembled deck's NEWEST cycle may be and still be merged.
#
# This was 12 h because an older deck used to drag the GFS environment and the
# official-track rebase back with it — the guidance cycle and the analysis cycle
# were the same variable. They are now separate, and the spread is aligned by
# valid time, so age is no longer a correctness problem and this is purely a
# usefulness threshold: past a day the run is too far behind the current
# analysis to be worth quoting, and the long taus have dropped off the deck's
# horizon anyway. Override with FB_SPLICED_MAX_CYCLE_AGE_H.
SPLICED_MAX_CYCLE_AGE_H = float(
    os.environ.get("FB_SPLICED_MAX_CYCLE_AGE_H", "24"))

NOMADS_FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
_ENV_UV_LEVS = (200, 300, 500, 850)
_ENV_RH_LEVS = (500, 700)


def env_preflight():
    """(ok, why-not) for the derived-environment path's dependencies.

    Checked the way it actually fails: xarray resolves `engine="cfgrib"`
    through its plugin registry at open_dataset time, so a missing cfgrib is a
    ValueError deep inside the sampling loop rather than an ImportError this
    module would notice. Asking the registry directly is the same question
    _gfs_env_box asks, just early and without a 113 KB download first.

    Deliberately NOT fatal anywhere it is used. A discussion without the
    environment is degraded, not wrong — it reasons from the guidance and the
    b-deck and says the fields were unavailable. This exists so that a
    two-minute run tells you at the start, not at the end.
    """
    try:
        import xarray
    except Exception as e:                                # noqa: BLE001
        return False, f"xarray is not available ({type(e).__name__}: {e})"
    try:
        if "cfgrib" in set(xarray.backends.list_engines()):
            return True, ""
    except Exception:                                     # noqa: BLE001
        pass                                  # fall through to the import test
    try:
        import cfgrib                                     # noqa: F401
    except Exception as e:                                # noqa: BLE001
        return False, f"cfgrib is not available ({type(e).__name__}: {e})"
    return False, "cfgrib is installed but xarray has not registered its engine"


# NOMADS answers "come back in a moment" several ways: a 302 to its holding page
# (no Location, so requests will not follow it), 429, a 5xx, or a timeout. None
# of those says anything about whether the file exists.
_NOMADS_RETRY_STATUS = (302, 429, 500, 502, 503, 504)
_NOMADS_THROTTLE_HOLD_S = 20


def _nomads_get(q, timeout, attempts=3, errs=None, tag=""):
    """GET NOMADS_FILTER + q, riding out throttles and transient failures.

    Returns the final Response (any status the server settled on, 404 included)
    or None when every attempt failed transiently; each failure's reason is
    appended to `errs`. A throttle answer also holds every NOMADS client on the
    machine (fb_nomads.hold), since the IP as a whole is what is over the limit.
    """
    for attempt in range(attempts):
        if attempt:
            time.sleep(1.5 * attempt)                     # 1.5 s, then 3 s
        try:
            r = requests.get(NOMADS_FILTER + q, headers=_HDRS, timeout=timeout)
        except Exception as e:                            # noqa: BLE001
            if errs is not None:
                errs.append(f"{tag}{type(e).__name__}: {e} "
                            f"(attempt {attempt + 1})")
            continue
        if r.status_code in _NOMADS_RETRY_STATUS:
            if errs is not None:
                errs.append(f"{tag}HTTP {r.status_code}"
                            + (" (NOMADS throttle)" if r.status_code in (302, 429)
                               else "") + f" (attempt {attempt + 1})")
            if r.status_code in (302, 429):
                try:
                    import fb_nomads
                    fb_nomads.hold(_NOMADS_THROTTLE_HOLD_S)
                except Exception:                         # noqa: BLE001
                    pass
            continue
        return r
    return None


def _latest_posted_gfs_cycle(want, max_back=4, timeout=20, need_fhr=0,
                             errs=None):
    """The newest GFS run at or before `want` that NOMADS has POSTED far enough.

    Returns (cycle, offset_h) -- offset_h being how far `want` sits ahead of that
    run -- or (None, None) if nothing within `max_back` 6-h steps is up.

    GFS finishes roughly 3.5-5 h after its cycle time, but a best-track fix for
    the same synoptic hour is posted within minutes of that hour. So a guidance
    cycle derived from the b-deck (which is what happens when there is no a-deck)
    routinely names a run NOMADS has not published yet: every tau then 404s and
    the ENTIRE environment block is lost, which is the single most damaging silent
    failure in this module. Observed live on 2026-08-05 at 0848Z -- guidance cycle
    05/06Z, GFS 06Z not yet posted, 0 of 8 taus sampled.

    The caller shifts its forecast hours by offset_h, which leaves VALID TIMES
    untouched: the 00Z run at f006 is the same moment as the 06Z run at f000. So
    this costs a little forecast lead time, never correctness of the valid time.

    `need_fhr` is the DEEPEST forecast hour the caller will ask this run for, and
    that is what gets probed -- not f000. A GFS cycle posts over ~40 minutes, so
    early in that window f000 is up while f048 and f120 are not: probing f000
    accepted a half-written run and then lost every deep tau to 404. Observed
    live at 0805/0950Z -- 06Z had f000 and f012 but not f048 or f120, and the
    environment came back 2 of 8. Probing the deepest hour rejects a partial
    cycle outright and falls back to the older COMPLETE one.

    Only a clean "not there" (404 / HTML page) counts as unposted. A throttle or
    timeout is retried, and if a candidate stays unreachable its reason goes to
    `errs` -- otherwise a NOMADS hiccup during these probes read as "no GFS run
    posted in 24 h" and cost the whole block (2026-09-24 12Z, EP17: 06Z was
    fully up, the card showed no cause).
    """
    for k in range(max_back + 1):
        cyc = want - timedelta(hours=6 * k)
        # The deepest hour THIS candidate would have to serve: the caller's taus
        # are shifted by however far back this run is.
        probe_f = int(need_fhr) + 6 * k
        # One variable, one level, a small box: the cheapest question that still
        # distinguishes "posted" from "not there" (a 404 comes back as HTML).
        q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
             f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f{probe_f:03d}"
             f"&var_UGRD=on&lev_200_mb=on"
             f"&subregion=&leftlon=0.00&rightlon=10.00"
             f"&toplat=10.00&bottomlat=0.00")
        r = _nomads_get(q, timeout, errs=errs,
                        tag=f"probe {cyc:%d/%HZ} f{probe_f:03d}: ")
        if r is None:
            # Unreachable, not unposted -- and an older run sits behind the same
            # throttle, so walking back would only spend minutes on holds.
            break
        if r.status_code == 200 and len(r.content) > 200 and r.content[:1] != b"<":
            return cyc, int(round((want - cyc).total_seconds() / 3600.0))
    return None, None


def _gfs_env_box(clat, clon, cyc, fhr, timeout=60, errs=None):
    """One GFS forecast subset around (clat, clon) at hour `fhr`: u/v at
    200/300/500/850, RH at 700/500, skin temperature + land mask. Returns
    {lat, lon, u{lev}, v{lev}, rh{lev}, sst_k, lsm} or None.

    Every failure is non-fatal by design — a tau NOMADS has not posted yet is
    routine. But the reason is appended to `errs` when one is given, because
    "returned None" covers both that routine gap and a broken install, and the
    caller is the only place with enough context to tell them apart.
    """
    half = 8.0
    lev_q = "".join(f"&lev_{l}_mb=on" for l in
                    sorted(set(_ENV_UV_LEVS) | set(_ENV_RH_LEVS)))
    lev_q += "&lev_surface=on"
    var_q = "&var_UGRD=on&var_VGRD=on&var_RH=on&var_TMP=on&var_LAND=on"
    lo0 = max(0.0, (clon % 360.0) - half)
    lo1 = min(359.75, (clon % 360.0) + half)
    la0, la1 = max(-85.0, clat - half), min(85.0, clat + half)
    box = (f"&subregion=&leftlon={lo0:.2f}&rightlon={lo1:.2f}"
           f"&toplat={la1:.2f}&bottomlat={la0:.2f}")
    q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
         f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f{fhr:03d}{var_q}{lev_q}{box}")
    def _fail(msg):
        if errs is not None:
            errs.append(msg)
        log.debug("env box f%03d: %s", fhr, msg)
        return None

    # NOMADS throttles. fetch_env_derived fires one of these per tau back to
    # back, and a burst of eight can come back 302 — a redirect requests will
    # not follow because the throttler sends no Location — or 429/5xx. All of
    # those are "come back in a moment", not "this tau does not exist", and
    # losing three of them costs the whole environment block. Observed live:
    # 5 of 7 taus lost to HTTP 302 on a single run.
    r = _nomads_get(q, timeout, errs=errs, tag="fetch: ")
    if r is None:
        return _fail("fetch: no response after 3 attempts")
    if r.status_code != 200 or len(r.content) < 1500 or r.content[:1] == b"<":
        return _fail(f"fetch: HTTP {r.status_code}, {len(r.content)} bytes")
    import tempfile
    import xarray as xr
    tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
    tf.write(r.content)
    tf.close()
    out = None
    try:
        dsp = xr.open_dataset(tf.name, engine="cfgrib", backend_kwargs=dict(
            indexpath="", filter_by_keys={"typeOfLevel": "isobaricInhPa"}))
        lat = dsp["latitude"].values
        lon = dsp["longitude"].values
        u = {l: dsp["u"].sel(isobaricInhPa=l).values for l in _ENV_UV_LEVS}
        v = {l: dsp["v"].sel(isobaricInhPa=l).values for l in _ENV_UV_LEVS}
        rh = {l: dsp["r"].sel(isobaricInhPa=l).values for l in _ENV_RH_LEVS}
        dsp.close()
        dss = xr.open_dataset(tf.name, engine="cfgrib", backend_kwargs=dict(
            indexpath="", filter_by_keys={"typeOfLevel": "surface"}))
        sst_k = dss["t"].values
        lsm = dss["lsm"].values
        dss.close()
        if len(lat) > 1 and lat[0] > lat[-1]:          # GRIB lats run N->S
            lat = lat[::-1]
            u = {l: a[::-1] for l, a in u.items()}
            v = {l: a[::-1] for l, a in v.items()}
            rh = {l: a[::-1] for l, a in rh.items()}
            sst_k, lsm = sst_k[::-1], lsm[::-1]
        out = {"lat": lat, "lon": lon, "u": u, "v": v, "rh": rh,
               "sst_k": sst_k, "lsm": lsm}
    except Exception as e:                                # noqa: BLE001
        # This is where a missing cfgrib lands, and it looked identical to a
        # NOMADS gap until the reason was carried out of here: xarray raises
        # ValueError("unrecognized engine 'cfgrib'") from open_dataset rather
        # than ImportError at import time, so nothing upstream notices.
        out = _fail(f"decode: {type(e).__name__}: {e}")
    finally:
        try:
            os.unlink(tf.name)
        except Exception:
            pass
    return out


def _ring_samples(la, lo, r0_nm, r1_nm, naz=24, nr=4):
    r = np.linspace(r0_nm, r1_nm, nr)[:, None]
    az = np.linspace(0, 2 * math.pi, naz, endpoint=False)[None, :]
    dla = (r / 60.0) * np.cos(az)
    dlo = (r / 60.0) * np.sin(az) / max(0.2, math.cos(math.radians(la)))
    return (la + dla).ravel(), (lo + dlo).ravel()


def _bilin(fld, lat_g, lon_g, las, los):
    """Bilinear samples of a 2-D grid at scattered points (arrays)."""
    i = np.clip(np.searchsorted(lat_g, las) - 1, 0, len(lat_g) - 2)
    j = np.clip(np.searchsorted(lon_g, los % 360.0) - 1, 0, len(lon_g) - 2)
    fy = np.clip((las - lat_g[i]) / np.maximum(lat_g[i + 1] - lat_g[i], 1e-9), 0, 1)
    fx = np.clip((los % 360.0 - lon_g[j])
                 / np.maximum(lon_g[j + 1] - lon_g[j], 1e-9), 0, 1)
    return (fld[i, j] * (1 - fy) * (1 - fx) + fld[i + 1, j] * fy * (1 - fx)
            + fld[i, j + 1] * (1 - fy) * fx + fld[i + 1, j + 1] * fy * fx)


def _annulus_mean(fld, box, la, lo, r0_nm=180.0, r1_nm=420.0):
    las, los = _ring_samples(la, lo % 360.0, r0_nm, r1_nm)
    return float(np.nanmean(_bilin(fld, box["lat"], box["lon"], las, los)))


# Natural Earth 10m land, loaded once. cartopy caches the download, so the
# first call may fetch and every later one is local.
_LAND_TREE = None


def _land_tree():
    """(STRtree, polygons) over Natural Earth 10m land, or (None, None).

    WHY VECTOR COASTLINE AND NOT THE GFS MASK. The mask was already in hand —
    _gfs_env_box downloads it to mask SST — but a 0.25-degree cell is ~750
    square miles, so every small island in the Pacific is invisible to it.
    Marcus Island sat 343 nm from Typhoon Dolphin and the mask returned open
    water. Natural Earth 10m carries Marcus as its own 0.000117 deg^2 polygon
    (about 1.4 km^2, against its true 1.5), and 6,837 polygons index into an
    STRtree that answers a query in about a millisecond.
    """
    global _LAND_TREE
    if _LAND_TREE is not None:
        return _LAND_TREE
    _LAND_TREE = (None, None)
    try:
        import warnings
        import cartopy.io.shapereader as shpreader
        from shapely import STRtree
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")   # cartopy's first-run DownloadWarning
            path = shpreader.natural_earth(resolution='10m',
                                           category='physical', name='land')
        # The layer is a handful of MultiPolygons; the tree wants the parts.
        polys = [q for g in shpreader.Reader(path).geometries()
                 for q in (g.geoms if g.geom_type == 'MultiPolygon' else [g])]
        if polys:
            _LAND_TREE = (STRtree(polys), polys)
    except Exception as e:                                # noqa: BLE001
        log.warning("Natural Earth land unavailable, falling back to the GFS "
                    "mask (%s: %s)", type(e).__name__, e)
    return _LAND_TREE


_LAND_NAMES = None


def _land_names():
    """[(geometry, name)] for ISLAND-SCALE named features, or [].

    Natural Earth's land layer carries no names at all, and the layer that does
    is NESTED — island, island group and region all sit in it together. Around
    Hawaii it offers Hawai'i (0.9 deg^2), HAWAIIAN ISLANDS (72) and POLYNESIA
    (2907); around Luzon, LUZON (8.7), PHILIPPINES (98) and MALAY ARCHIPELAGO
    (318). Everything is kept here and the choice is made at match time, because
    no fixed area cap can both admit LUZON and exclude PHILIPPINES.
    """
    global _LAND_NAMES
    if _LAND_NAMES is not None:
        return _LAND_NAMES
    _LAND_NAMES = []
    try:
        import warnings
        import cartopy.io.shapereader as shpreader
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for layer, field in (('geography_regions_polys', 'NAME'),
                                 ('geography_regions_points', 'name')):
                path = shpreader.natural_earth(resolution='10m',
                                               category='physical', name=layer)
                for r in shpreader.Reader(path).records():
                    nm = (r.attributes.get(field) or "").strip()
                    g = r.geometry
                    if not nm or g is None or g.is_empty:
                        continue
                    _LAND_NAMES.append((g, nm))
    except Exception as e:                                # noqa: BLE001
        log.warning("Natural Earth island names unavailable (%s: %s)",
                    type(e).__name__, e)
    return _LAND_NAMES


def _name_for_land(poly):
    """What the nearest-land polygon is called, or None.

    Two steps, because the name layer is nested. First take the MOST SPECIFIC
    name in range — the smallest-area feature — which picks Hawai'i over
    HAWAIIAN ISLANDS and LUZON over PHILIPPINES. Then sanity-check even that
    against the island it claims to name, because sometimes the most specific
    name available is still an archipelago: the only thing Natural Earth offers
    for Minami-Iwo Jima is NAMPO-SHOTO, 21.8 deg^2 of Nanpo island chain
    against a 0.000194 deg^2 island, and a hazards line naming that would be
    700 nm wrong.

    None is a normal and frequent answer, and it must stay None rather than
    degrade to the archipelago — the discussion is told never to name a
    landmass the data has not named, and this is that rule enforced in code.
    """
    cands = []
    for g, nm in _land_names():
        try:
            if g.distance(poly) < 0.15:    # ~9 nm: the name must be OF this land
                cands.append((g.area, nm))
        except Exception:                                 # noqa: BLE001
            continue
    if not cands:
        return None
    area, nm = min(cands)                  # most specific name in range
    # A name may be generous about its island's extent — Natural Earth draws
    # "Iwo Jima" ~10x the island — but not thousands of times. The floor keeps
    # tiny islands from being rejected by their own smallness.
    return nm if area <= max(0.02, poly.area * 50.0) else None


def _dist_to_land_nm(la, lo, box=None):
    """(nautical miles to the nearest land, source) — (None, None) if neither
    source works.

    Natural Earth first: a true global nearest-coastline distance with no
    search radius and islands down to about a square kilometer. The GFS mask
    is the fallback, and it is a much weaker answer — 0.25-degree resolution,
    and only inside the +/-8 degree box the subset covers — so the source is
    returned alongside the number and published in the payload.
    """
    tree, polys = _land_tree()
    if tree is not None:
        from shapely.geometry import Point
        from shapely.ops import nearest_points
        lon = ((lo + 180.0) % 360.0) - 180.0          # NE land is -180..180

        def _true_nm(poly, pt):
            q = nearest_points(poly, pt)[0]
            return _haversine_nm(la, lo, q.y, q.x)

        best, best_poly = None, None
        # Evaluate the point shifted a full turn either way as well, so a
        # cyclone at 179E and an island at 179.5W are 1.5 degrees apart rather
        # than 358.5 — the planar index knows nothing about the antimeridian.
        for shift in (0.0, -360.0, 360.0):
            pt = Point(lon + shift, la)
            try:
                cand = polys[tree.nearest(pt)]
            except Exception:                         # noqa: BLE001
                continue
            d, dp = _true_nm(cand, pt), cand
            # The index is planar and the answer is geodesic, so re-check every
            # polygon inside a generous ring around the planar winner.
            deg = max(0.5, (d / 60.0) * 1.3)
            for i in tree.query(pt.buffer(deg)):
                dq = _true_nm(polys[i], pt)
                if dq < d:
                    d, dp = dq, polys[i]
            if best is None or d < best:
                best, best_poly = d, dp
        if best is not None:
            return (round(best), "Natural Earth 10m coastline",
                    _name_for_land(best_poly))

    if box is None:
        return None, None, None
    land = np.asarray(box["lsm"]) >= 0.5
    if not land.any():
        return None, None, None
    la_g = np.asarray(box["lat"], dtype=float)
    lo_g = np.asarray(box["lon"], dtype=float)
    LA, LO = np.meshgrid(la_g, lo_g, indexing="ij")
    dlat = np.radians(LA - la)
    # Both sides are on the 0-360 grid the GRIB subset uses; wrap the
    # difference so a box straddling the prime meridian cannot read as 350 deg.
    dlon = np.radians((LO - (lo % 360.0) + 180.0) % 360.0 - 180.0)
    a = (np.sin(dlat / 2) ** 2
         + np.cos(np.radians(la)) * np.cos(np.radians(LA))
         * np.sin(dlon / 2) ** 2)
    d = 2 * np.arcsin(np.minimum(1.0, np.sqrt(a))) * 3440.065
    # The fallback mask is a grid, not geometry — there is nothing to name.
    return round(float(d[land].min())), "GFS 0.25-degree land mask", None


def fetch_env_derived(ofcl, cycle, progress=None, why=None):
    """FrostByte-derived environmental diagnostics along the official track.

    Per tau (where the official track has a point): 200-850 hPa shear
    magnitude + heading, 700-500 RH, water-only SST within ~150 nm, and the
    850/500/300 steering flow. All means over the 3-7 degree annulus except
    SST (10-150 nm disc, land masked). Non-fatal: None when fewer than three
    taus could be sampled (NOMADS holds ~10 days of GFS).

    Requires cfgrib in the running interpreter — FrostByte's own .venv has it,
    but a bare `python3 tc_discussion.py` on a system Python may not, and the
    symptom is this returning None with every environmental field missing from
    the discussion. That case now logs the cause at warning level instead of
    reading as "NOMADS had nothing".

    `why`, when a list, receives one short line naming the cause of a None so
    the caller can put it on the job card -- log.warning never reaches it.
    """
    def _why(msg):
        if why is not None:
            why.append(msg)

    if not ofcl:
        _why("no official track to sample along")
        return None
    diags = {k: {} for k in ("shear_kt", "shear_dir_deg", "midlevel_rh_pct",
                             "sst_c", "steering_kt", "steering_toward",
                             "dist_to_land_nm", "nearest_land_name")}
    taus, errs, land_src = [], [], None
    # Sample the newest GFS run NOMADS has actually posted, not whatever run the
    # guidance cycle happens to name -- and shift the forecast hours to match, so
    # every sample keeps its original VALID time. Without this the whole block is
    # lost whenever the cycle is younger than GFS's ~4 h posting latency.
    _need = max((int(f["tau_h"]) for f in ofcl), default=0)
    probe_errs = []
    gfs_cyc, off_h = _latest_posted_gfs_cycle(cycle, need_fhr=_need,
                                              errs=probe_errs)
    if gfs_cyc is None:
        if probe_errs:
            # Something answered with a throttle or not at all -- that is NOAA
            # being unreachable, not the runs being missing.
            cause = f"NOMADS unreachable while finding a posted GFS run ({probe_errs[-1]})"
        else:
            cause = (f"no GFS run posted through f{_need:03d} at or before "
                     f"{cycle:%d/%HZ} (checked back 24 h)")
        log.warning("derived environment unavailable — %s", cause)
        _why(cause)
        return None
    if off_h:
        log.info("GFS %s not posted yet; sampling the %s run at +%dh so the "
                 "valid times are unchanged",
                 cycle.strftime("%d/%HZ"), gfs_cyc.strftime("%d/%HZ"), off_h)
    for f in ofcl:
        tau, la, lo = f["tau_h"], f["lat"], f["lon"]
        box = _gfs_env_box(la, lo, gfs_cyc, tau + off_h, errs=errs)
        if box is None:
            continue
        if progress:
            progress(tau)
        um = {l: _annulus_mean(box["u"][l], box, la, lo) for l in _ENV_UV_LEVS}
        vm = {l: _annulus_mean(box["v"][l], box, la, lo) for l in _ENV_UV_LEVS}
        du, dv = um[200] - um[850], vm[200] - vm[850]
        diags["shear_kt"][tau] = round(math.hypot(du, dv) * 1.94384, 1)
        diags["shear_dir_deg"][tau] = round(
            (math.degrees(math.atan2(du, dv)) + 360) % 360)
        su = (um[850] + um[500] + um[300]) / 3.0
        sv = (vm[850] + vm[500] + vm[300]) / 3.0
        diags["steering_kt"][tau] = round(math.hypot(su, sv) * 1.94384, 1)
        diags["steering_toward"][tau] = _compass(
            (math.degrees(math.atan2(su, sv)) + 360) % 360)
        diags["midlevel_rh_pct"][tau] = round(sum(
            _annulus_mean(box["rh"][l], box, la, lo)
            for l in _ENV_RH_LEVS) / len(_ENV_RH_LEVS))
        las, los = _ring_samples(la, lo % 360.0, 10.0, 150.0)
        sst = _bilin(box["sst_k"], box["lat"], box["lon"], las, los)
        wet = _bilin(box["lsm"], box["lat"], box["lon"], las, los) < 0.5
        if wet.sum() >= 8:
            diags["sst_c"][tau] = round(float(np.nanmean(sst[wet])) - 273.15, 1)
        dtl, dtl_src, dtl_name = _dist_to_land_nm(la, lo, box=box)
        if dtl is not None:
            diags["dist_to_land_nm"][tau] = dtl
            land_src = dtl_src
            if dtl_name:
                diags["nearest_land_name"][tau] = dtl_name
        taus.append(tau)
    if len(taus) < 3:
        # Losing the whole environment block is the single most damaging silent
        # failure in this module — the discussion still writes, it just argues
        # without any physics and says the fields were unavailable. Name the
        # cause loudly enough to be actionable. One line per distinct reason:
        # every tau failing identically is a configuration problem, a scatter
        # of different ones is genuinely missing data.
        cause = f"{len(taus)} of {len(ofcl)} forecast hours sampled"
        if errs:
            uniq = sorted(set(errs))
            cause += (f" — {uniq[0]}" + ("" if len(uniq) == 1
                      else f" (+{len(uniq) - 1} other reason(s))"))
        log.warning("derived environment unavailable — %s", cause)
        _why(cause)
        return None
    return {
        # The run actually sampled, which is not always the guidance cycle.
        "cycle": gfs_cyc.strftime("%Y-%m-%d %HZ"),
        "taus": taus,
        **({"cycle_note": (
            f"the {cycle:%d/%HZ} run was not posted yet, so these fields come "
            f"from the {gfs_cyc:%d/%HZ} GFS run sampled {off_h} h further out. "
            f"Valid times are identical to the forecast taus; only the model "
            f"lead time is longer.")} if off_h else {}),
        "method": ("FrostByte-derived from GFS 0.25-deg forecast fields "
                   "sampled along the OFFICIAL track — not SHIPS/STIPS "
                   "output. Shear, RH and steering are 3-7 deg annulus means "
                   "(the vortex itself is largely excluded); steering is the "
                   "mean 850/500/300 flow and its heading; SST is water-only "
                   "skin temperature within 150 nm."),
        # State the search limit, because the absence of a number here is a
        # real statement ("nothing within ~450 nm") and must not be mistaken
        # for a missing field.
        "dist_to_land_note": (
            "dist_to_land_nm is the great-circle distance from each forecast "
            "position to the nearest land, measured against the "
            f"{land_src or 'unavailable'} — see `dist_to_land_source`. "
            + ("With the Natural Earth coastline there is NO search radius: "
               "the value is a true global nearest-land distance, and islands "
               "down to about a square kilometer are included, so a large "
               "number really does mean open ocean. Resolution is the "
               "coastline itself, not a grid. "
               if land_src and land_src.startswith("Natural Earth") else
               "This is the GFS fallback: 0.25-degree resolution, searched "
               "only inside the +/-8 degree box around each position (roughly "
               "450-480 nm). Small islands and atolls are smaller than one "
               "grid cell and are ABSENT from it, so an open-ocean reading "
               "does not rule out a nearby island, and a tau with no entry "
               "only means nothing was found inside that box. ")
            + "Each value belongs to the forecast position at ITS OWN tau. "
              "Treat it as an approach distance to a coastline, never as a "
              "landfall forecast."),
        "dist_to_land_source": land_src,
        "diagnostics": diags,
    }


# ===========================================================================
# MICROWAVE STRUCTURE (vision pre-pass)
# ===========================================================================
# The b-deck says how big the core is; only passive microwave says how many
# eyewalls it has. 85-91 GHz sees the ice scattering of the eyewall THROUGH the
# cirrus canopy that blinds infrared, so a concentric pair — inner ring, clear
# moat, outer ring — is directly visible where IR shows one featureless shield.
#
# This is deliberately a SEPARATE, small call rather than an image attached to
# the discussion itself. Not every engine can see (the text-only local models
# cannot), and folding the image into the main request would tie the whole
# discussion to whichever engine can. Instead the image is
# read here, and its finding enters the discussion as one more data field that
# either backend can reason over — absent, like SHIPS or the derived fields,
# whenever it cannot be had.
# Eyewall detector, in preference order. The color/PCT composites first: they
# come off the conical imagers (AMSR2, GMI, SSMIS) at ~5-15 km and resolve an
# eyewall properly. 89V/89H are the ATMS cross-track channels, added because
# tcweb's DMSP republish routinely runs half a day behind while a NOAA-20/21
# pass sits there hours fresher -- on WP122026 the newest composite was 14.7 h
# old against a 7.0 h ATMS pass.
#
# ATMS 89 GHz is a ~16 km footprint, which against a 12 nm RMW is barely one
# sample across the eye: good enough to say whether a secondary ring exists, not
# good enough to call moat width or eyewall geometry from.
#
# Order here only breaks ties BETWEEN PRODUCTS SHARING A TIMESTAMP -- _mw_pick
# dedupes on product_date and then sorts by age, so a fresher ATMS pair beats an
# older composite pair outright. That is the intended trade for an ERC question,
# where "is a secondary ring there NOW" beats resolving its geometry half a day
# late, but it does mean the read can get coarser as well as newer. The
# `resolution` note in the payload is what tells the discussion which it got.
_MW_HIGH = ('color89', 'color91', '89pct', '91pct', '89V', '89H')
# Cross-track sounders: 89V/89H also come off conical imagers (MWI), at several
# times the resolution, so the sensor -- not the product name -- says which.
_MW_SOUNDERS = ('atms', 'mhs')
# How much older a clean matched pair may be than the freshest clean imager
# pass and still win. Past this, the fresh frame leads on its own.
_MW_PAIR_SLACK_H = 3.0
_MW_LOW = ('color37', '37pct')                          # low-level ring

_MW_SYS = (
    "You are reading a passive-microwave image of a tropical cyclone to report "
    "its CONVECTIVE STRUCTURE. Report only what the image shows.\n\n"
    "The 85-99 GHz products (89 GHz, 91 GHz, PCT) map ice scattering: deep "
    "convection is the red/orange, and an eyewall appears as a ring of it "
    "around a warm (cyan/blue) eye. The 37 GHz color product maps low-level "
    "liquid water, where a closed cyan ring marks a consolidated inner core.\n\n"
    "What matters most: how many convective rings are there? ONE ring around "
    "the eye is a single eyewall. TWO roughly concentric rings separated by a "
    "gap of suppressed convection — a moat — is a concentric (double) eyewall, "
    "the structure of an eyewall replacement cycle. An outer band that spirals "
    "rather than closes is NOT a concentric eyewall; say so if that is what you "
    "see. Use the latitude/longitude grid drawn on the image to estimate radii "
    "in nautical miles (1 degree of latitude = 60 nm).\n\n"
    "SECOND AND SEPARATE QUESTION: what SHAPE is the eyewall? Count the rings "
    "first, then judge the shape of the innermost one — these are independent "
    "axes and answering one does not answer the other. A ring can be circular, "
    "stretched into an ellipse, or drawn out into straight segments meeting at "
    "corners, which is a POLYGONAL eyewall: three segments is triangular, four "
    "is square, and five or six sided cases occur. Report the shape of the "
    "inner eyewall, not of the outer ring or the overall cloud pattern.\n"
    "  A polygonal eyewall is NOT a concentric eyewall and is NOT evidence of "
    "an eyewall replacement cycle — it is a single ring with a non-circular "
    "shape. Do not let straight edges or corners push you toward reporting two "
    "rings. Only report `concentric (double) eyewall` when you can actually see "
    "two separate rings with a gap between them.\n"
    "  Judge shape only when the eye is clearly resolved and near the middle of "
    "the swath. Near the edge of the scan the geometry stretches and a circular "
    "eye can look elongated; a small eye a few pixels across cannot support a "
    "shape call at all. Answer `indeterminate` in those cases.\n"
    "BOTH PASSES ARE THE SAME SCALE — storm-centered at one fixed resolution "
    "— so a size difference between them is real and not a rescaling artifact. "
    "The geography underneath shifts because the frame follows the cyclone.\n"
    "WHEN YOU ARE GIVEN TWO PASSES, THE CHANGE BETWEEN THEM IS THE MOST "
    "IMPORTANT THING IN THE IMAGES. They are the same storm at two times, "
    "oldest first, hours apart — the user message gives both times. Describe "
    "`eyewall_structure`, `eyewall_shape`, the radii and the moat from the "
    "NEWEST frame, and use `change_since_previous` for what moved between "
    "them.\n"
    "  An eyewall replacement is a PROCESS and neither frame shows it alone. "
    "What identifies one is an inner eyewall losing its convection while a "
    "ring outside it closes up and brightens — the inner ring fading, the "
    "outer one consolidating, across the two images. If instead an outer ring "
    "has appeared but the inner eyewall is still solid, the cycle is beginning "
    "rather than underway. Say which. On a single frame, or when the two are "
    "not comparable, `change_since_previous` is `indeterminate` — do not infer "
    "a trend from one picture.\n"
    "  READ THE COLORED SWATH ONLY. These frames are composites: the colored "
    "region is the microwave overpass, and the GRAYSCALE area around it is "
    "geostationary infrared filling the rest of the scene. Infrared shows cloud "
    "TOPS, not the eyewall, so an apparent eye or ring in the gray area is a "
    "cirrus feature and cannot support any of your answers. If the center falls "
    "outside the colored swath, every field here is `indeterminate` — that is "
    "the correct answer for a pass that missed, not a reason to fall back on "
    "the infrared.\n\n"
    "Do not forecast, do not estimate intensity, and do not infer anything the "
    "image does not show. If the pass clips the center, the swath edge cuts the "
    "core, or the structure is genuinely ambiguous, say 'indeterminate' and "
    "explain why — an honest non-answer is worth more here than a guess."
)

_MW_SCHEMA = {
    "type": "object",
    "properties": {
        "eyewall_structure": {
            "type": "string",
            "enum": ["single closed eyewall", "concentric (double) eyewall",
                     "open or partial eyewall", "no eyewall", "indeterminate"]},
        # Shape is a SEPARATE axis from ring count, and the enum labels carry
        # the azimuthal wavenumber because that is the physical quantity — a
        # polygonal eyewall is the wavenumber-N breakdown of the vorticity ring.
        "eyewall_shape": {
            "type": "string",
            "enum": ["circular", "elliptical (wavenumber 2)",
                     "triangular (wavenumber 3)",
                     "square or higher-order polygonal (wavenumber 4+)",
                     "irregular or asymmetric", "no closed eyewall",
                     "indeterminate"]},
        "moat_present": {"type": "boolean"},
        "inner_eyewall_radius_nm": {"type": "string"},
        "outer_ring_radius_nm": {"type": "string"},
        # What CHANGED between the passes. A replacement is a process, so this
        # is the field that actually diagnoses one; the others describe a
        # moment. "indeterminate" is correct and expected on a single frame.
        "change_since_previous": {
            "type": "string",
            "enum": ["inner eyewall eroding while an outer ring consolidates",
                     "an outer ring has formed outside an intact inner eyewall",
                     "the eyewall has contracted or tightened",
                     "the eyewall has broadened, opened or decayed",
                     "little or no structural change",
                     "indeterminate"]},
        "description": {"type": "string"},
        "confidence": {"type": "string",
                       "enum": ["high", "moderate", "low"]},
    },
    "required": ["eyewall_structure", "eyewall_shape", "moat_present",
                 "inner_eyewall_radius_nm", "outer_ring_radius_nm",
                 "change_since_previous", "description", "confidence"],
    "additionalProperties": False,
}


def _mw_encode(pil_img, max_px=1024):
    """PIL image -> {'media_type','data'} for fb_llm, downscaled. Full-size NRL
    frames are ~1500 px square; past ~1024 the extra pixels cost tokens without
    resolving anything a ring-versus-no-ring read needs."""
    im = pil_img
    if max(im.size) > max_px:
        scale = max_px / float(max(im.size))
        im = im.resize((max(1, int(im.size[0] * scale)),
                        max(1, int(im.size[1] * scale))))
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return {"media_type": "image/jpeg",
            "data": base64.b64encode(buf.getvalue()).decode("ascii")}


def _mw_pick(tcw, tid, max_age_h, back=6):
    """The two most recent DISTINCT high-frequency overpasses, oldest first.
    Returns (records, newest_age_h, gap_h) — gap None when only one was found.

    TWO PASSES, NOT ONE, AND THIS IS THE WHOLE POINT. An eyewall replacement is
    a process, and neither frame of it is diagnostic alone: what identifies one
    is the inner eyewall eroding WHILE an outer ring consolidates. JTWC called
    Dolphin's replacement off exactly this comparison — 91 GHz at 311931Z
    against 312118Z — and both of those passes were sitting in tcweb while this
    function was handing the model a single frame and getting "indeterminate".

    Distinct is doing work: the same overpass is published under several
    product names (color89, 89pct, ...), so passes are deduplicated on their
    timestamp before the newest two are taken.

    Freshest is also not the same as best. The newest pass may clip the core —
    Dolphin's did — and a clipped frame alone yields nothing. Carrying the
    previous pass alongside it means a bad newest frame degrades the answer
    instead of destroying it.
    """
    now = datetime.now(timezone.utc)

    def _age(rec):
        d = (rec or {}).get('product_date') or ''
        try:
            return (now - datetime.fromisoformat(d).replace(
                tzinfo=timezone.utc)).total_seconds() / 3600.0
        except ValueError:
            return None

    # Sweep offsets across every high-frequency product; keep one record per
    # timestamp, preferring the earlier product name in _MW_HIGH.
    by_time = {}
    for prod in _MW_HIGH:
        for off in range(back):
            rec = tcw.latest_product(tid, prod, offset=off)
            age = _age(rec)
            if age is None or age > max_age_h:
                break                      # older still, no point walking on
            by_time.setdefault(rec['product_date'], dict(rec, product=prod,
                                                         _age=age))
    if not by_time:
        return None, None, None
    passes = sorted(by_time.values(), key=lambda r: r['_age'])
    newest = passes[0]

    def _fam(rec):
        # Same PRODUCT and same instrument class. Frequency alone let GPM's
        # color89 (GMI, ~5 km) pair with Suomi-NPP's 89V (ATMS, ~16 km, a
        # single-channel Tb scale) on EP172026 at Cat 5: the coarse newer frame
        # cannot resolve the eye, so the pair read as an eye that vanished.
        sounder = (rec.get('sensor') or '').lower() in _MW_SOUNDERS
        return (rec['product'], 'sounder' if sounder else 'imager')

    # SAME FREQUENCY FIRST, and accept an older pair to get it. 89 GHz (AMSR2,
    # GMI) and 91 GHz (SSMIS) render the same storm differently enough that a
    # cross-frequency pair reads as structural change that never happened —
    # tried it on Dolphin and the model correctly refused to compare them.
    # JTWC's own call used two SSMIS 91 GHz passes 1h47m apart.
    #
    # Recency loses here on purpose. The newest pass is often the clipped one,
    # and for core geometry a clean matched pair beats a fresh unreadable
    # frame; `currency` still flags the age, and the infrared read is what
    # covers the hours since. This is what "prefer usable over fresh" means.
    # `coverage` is the share of the storm-centered domain the swath actually
    # fills, and it is the clipped-pass detector I thought could not exist
    # before reading the image. Dolphin's unusable 0319Z AMSR2 frame — the one
    # that returned indeterminate on every field — is coverage 47; the clean
    # F17 pass JTWC used is 99. Prefer well-covered passes, then relax, because
    # a clipped pair is still better than one frame.
    def _cov(r):
        try:
            return float(r.get('coverage') or 0)
        except (TypeError, ValueError):
            return 0.0

    def _with_37(rec):
        """`rec` plus 37 GHz from the same overpass, where the outer ring
        often closes before it does at 89."""
        out = [rec]
        for prod in _MW_LOW:
            low = tcw.latest_product(tid, prod, platform=rec.get('platform'))
            age = _age(low)
            if age is not None and abs(age - rec['_age']) < 0.5:
                out.append(dict(low, product=prod))
                break
        return out

    # ...but only while the pair is not much older than the freshest CLEAN
    # imager pass. The rule above exists for a fresh frame that is clipped; a
    # fresh frame that is fine but has no clean partner is a different case.
    # EP172026 at Cat 5: GMI 05:53Z covered the core (72) and showed the eye,
    # its only partner was a 24-coverage MWI pass, and the picker dropped GMI
    # for an SSMIS pair 4.4 h older.
    lead = next((p for p in passes
                 if _cov(p) >= 70.0 and _fam(p)[1] == 'imager'), None)

    for min_cov in (70.0, 0.0):
        if min_cov == 0.0 and lead is not None:
            return _with_37(lead), lead['_age'], None
        for i, newer in enumerate(passes):
            if lead is not None and newer['_age'] - lead['_age'] > _MW_PAIR_SLACK_H:
                break                      # sorted: every later pair is staler
            if _cov(newer) < min_cov:
                continue
            for older in passes[i + 1:]:
                gap = older['_age'] - newer['_age']
                if gap > 8.0:
                    break                  # sorted, so nothing closer follows
                if (_fam(older) == _fam(newer) and gap >= 0.5
                        and _cov(older) >= min_cov):
                    return [older, newer], newer['_age'], gap

    # No matched pair inside 8 h. A matched pair up to 14 h apart still beats
    # one frame; an unmatched pair does not -- it reads as change that never
    # happened, which is worse than no trend at all.
    prev = next((p for p in passes[1:]
                 if 0.5 <= p['_age'] - newest['_age'] <= 14.0
                 and _fam(p) == _fam(newest)), None)
    if prev is not None:
        return [prev, newest], newest['_age'], prev['_age'] - newest['_age']

    # Only one pass: pair it with its own 37 GHz.
    return _with_37(newest), newest['_age'], None


def _clear_ai_error():
    if fb_llm is not None:
        fb_llm.clear_last_error()


def _skip_reason(default, backend=None):
    """Why an image read came back empty: the AI's own failure when there was
    one, else `default` (the imagery was the missing piece)."""
    if fb_llm is None:
        return "skipped — the AI layer (fb_llm) did not import"
    if not _vision_ok(backend):
        return "skipped — " + (fb_llm.unavailable_reason("vision")
                               or "the chosen AI engine cannot read images")
    return f"skipped — {fb_llm.last_error() or default}"


def _vision_ok(backend=None):
    """Can `backend` (None = fb_llm's own choice) read an image right now?"""
    if backend == "local":
        return fb_llm.have_local_vision()
    if backend == "claude":
        return fb_llm.have_claude()
    return fb_llm.available("vision")


def microwave_structure(storm_id, max_age_h=18, model_id=None, timeout=25,
                        backend=None):
    """Read the newest microwave overpass for eyewall structure, or None.

    None whenever anything is missing — no vision engine, no recent pass, the
    image will not download, the model declines. Every one of those is a normal
    outcome (microwave passes are intermittent, and a storm can go 12 h between
    them), so this never raises and the discussion simply proceeds without it.
    """
    if fb_llm is None or not _vision_ok(backend):
        return None
    try:
        import sat_tcweb as tcw
    except Exception as e:                                # noqa: BLE001
        log.warning("microwave: sat_tcweb unavailable (%s: %s)",
                    type(e).__name__, e)
        return None

    try:
        st = tcw.resolve_storm(storm_id)
        if not st:
            log.info("microwave: %s is not on the tcweb active list", storm_id)
            return None
        recs, age_h, gap_h = _mw_pick(tcw, st['id'], max_age_h)
        if not recs:
            log.info("microwave: no pass newer than %d h for %s",
                     max_age_h, storm_id)
            return None
        images, used = [], []
        for rec in recs:
            im = tcw.download_image(rec, timeout=timeout)
            if im is None:
                continue
            images.append(_mw_encode(im))
            used.append(rec)
        if not images:
            return None
    except Exception as e:                                # noqa: BLE001
        log.warning("microwave fetch failed (%s: %s)", type(e).__name__, e)
        return None

    labels = ", ".join(
        f"{tcw.PRODUCT_CATALOG.get(r['product'], {}).get('label', r['product'])}"
        f" from {tcw.PLATFORM_LABELS.get(r.get('platform'), r.get('platform'))}"
        for r in used)
    pair = gap_h is not None and len(used) > 1
    when = ", then ".join(f"{r.get('product_date')}Z" for r in used)
    res = fb_llm.complete(
        system=_MW_SYS,
        user=(f"{len(images)} image(s): {labels}, valid {when}"
              + (f" (OLDEST FIRST, {gap_h:.1f} h apart — report structure from "
                 f"the newest and the change between them)" if pair else
                 " — a single overpass, so `change_since_previous` must be "
                 "`indeterminate`")
              + f", centered on {st.get('name') or storm_id}. Report the "
                f"convective structure."),
        schema=_MW_SCHEMA, max_tokens=4000, images=images, task="vision",
        model_id=model_id, backend=backend)
    if res is None:
        return None

    out = dict(res["data"])
    out['engine'] = res.get("engine")
    out['observation_time'] = f"{used[-1].get('product_date')}Z"
    out['age_hours'] = round(age_h, 1)
    out['passes'] = len(used) if pair else 1
    out['swath_coverage_pct'] = [r.get('coverage') for r in used]
    out['trend_window_hours'] = round(gap_h, 1) if pair else None
    out['products'] = labels
    # State the currency IN THE DATA, not only in the prompt — the same trick
    # observed_history uses for the RI threshold. Told in the section brief to
    # age-qualify a stale pass, the model still wrote a 7.4-hour-old snapshot
    # in the present tense and dropped the age; given a field that states the
    # conclusion outright, it has nothing left to work out.
    if age_h < 3.0:
        out['currency'] = f"CURRENT — this pass is {age_h:.1f} h old."
    else:
        out['currency'] = (
            f"STALE — this is a {age_h:.1f}-hour-old SNAPSHOT and NOT the "
            f"current core state. Describe it in the past tense, give its "
            f"age, and then use `infrared_structure` for what has happened "
            f"since. Do not write it as the present configuration.")
    # Label the provenance in the payload itself. This is a model reading an
    # image, not an analyzed quantity like RMW, and the discussion has to be
    # able to tell the reader which one it is leaning on.
    out['source'] = ("AI reading of NRL passive-microwave imagery — an "
                     "interpretation of a picture, not an analyzed measurement, "
                     "and valid only for its observation time")
    return out


# ===========================================================================
# INFRARED STRUCTURE (vision pre-pass, second instrument)
# ===========================================================================
# Microwave is the better instrument for the core and a far worse one for
# CADENCE: passes come every 6-12 h, so between them the discussion is blind
# exactly when it most wants to know what the core is doing. Geostationary IR
# is every ten minutes and always there. The two answer different questions —
# microwave says WHAT THE CORE IS, infrared says WHAT IT HAS BEEN DOING — and
# the prompt keeps them apart, because an IR "eye" is a hole in the cloud top
# and is not evidence of an eyewall.
#
# Two frames, not one. A single IR image says as little about trend as a single
# b-deck fix, and trend is the whole reason to reach for this instrument. The
# pair is pinned to ONE satellite: tcweb's offsets walk across platforms
# (Himawari to GOES-18 partway down this storm's list), and comparing two
# viewing geometries would read as a structure change that never happened.
_GEO_PRODUCTS = ('IR-BD', 'Infrared', 'GeoColor')
_GEO_BACK_OFFSET = 18                       # ~3 h at the 10-minute cadence
_GEO_TIE_H = 0.25                           # SLIDER wins inside this margin
# Water vapor, added because the window channels above cannot answer the
# question they kept being asked. A warm gap in an IR shield looks the same
# whether it is dry air or the moat of an eyewall replacement, and on Dolphin
# this module called a moat "mid-level dry air entrainment" off exactly that
# ambiguity. 6.9 um images the mid-level moisture directly, so a real
# intrusion shows as a warm, dry region continuous with the environment rather
# than as a hole beside the eyewall.
_GEO_WV = ('WV', 'WV-Lower', 'WV-Upper')

_GEO_SYS = (
    "You are reading geostationary infrared imagery of a tropical cyclone to "
    "report its CLOUD-TOP structure and how it has changed. Report only what "
    "the images show.\n\n"
    "You are given two frames of the same storm from the SAME satellite, "
    "oldest first, a few hours apart. Their exact times are in the user "
    "message. Infrared maps cloud-top temperature: the coldest, highest tops "
    "are the brightest or most saturated colors, and colder tops mean deeper, "
    "more vigorous convection. The IR-BD enhancement is the Dvorak curve, "
    "where each color step is a specific temperature band.\n\n"
    "WHAT TO REPORT. The overall pattern: a central dense overcast is a solid "
    "cold shield over the center with no eye; an eye pattern has a warm hole "
    "in that shield; a curved band wraps only partway around; a shear pattern "
    "has the low-level center displaced to the edge of, or outside, the cold "
    "tops. Whether the cold shield is symmetric about the center or one-sided. "
    "Whether the coldest tops have grown, held, or warmed between the frames — "
    "this trend is the main thing these two images are for. Any dry slot or "
    "notch cutting into the shield.\n\n"
    "THE FRAMES ARE THE SAME SCALE. Every frame here is storm-centered at one "
    "fixed resolution and identical pixel dimensions, so an apparent change in "
    "the size of the eye or the cold shield between them is a REAL change and "
    "you should report it as one. Do not discount a size difference as a zoom "
    "or rescaling artifact; there is none. What does move between frames is "
    "the geography underneath, because the frame follows the cyclone — so the "
    "latitude and longitude labels shift, and more of one direction comes into "
    "view as the storm travels. Compare the storm to itself, not to the "
    "coordinate grid.\n\n"
    "THE LAST FRAME, WHEN THERE ARE THREE, IS WATER VAPOR — a different "
    "channel answering a different question, and its time is in the user "
    "message. Around 6.9 micrometers the image is mid-level MOISTURE rather "
    "than cloud top: warm tones are dry, subsiding air and cool tones are "
    "moist. Use it, and only it, for `dry_air`.\n"
    "  A DRY INTRUSION IS NOT A GAP IN THE CLOUD SHIELD. Real dry air appears "
    "in water vapor as a broad warm, dry region that is CONTINUOUS with the "
    "drier environment outside the storm and spirals inward from it. If the "
    "warm feature does not connect outward to environmental dry air, it is not "
    "an intrusion, whatever it looks like in infrared. Report `dry air in the "
    "surrounding environment, not reaching the core` when the dry air is "
    "clearly there but held at a distance — that is the common case and it is "
    "a different forecast from an intrusion.\n"
    "  A WARM GAP BESIDE THE EYEWALL IS A MOAT UNTIL PROVEN OTHERWISE. During "
    "an eyewall replacement the ring of suppressed convection between the "
    "inner and outer eyewalls reads in infrared as exactly the warm notch a "
    "dry slot would — this is a known trap and it has already caught this "
    "product. A warm feature within roughly 60 nm of the center, curved around "
    "it, is structural, and belongs in your description as a possible moat "
    "rather than in `dry_air`. Only call it dry air if the water vapor frame "
    "shows it connected to the environment.\n"
    "  With no water vapor frame, `dry_air` is `indeterminate (no water vapor "
    "frame)`. Do not answer it from the infrared.\n\n"
    "AN INFRARED EYE IS NOT AN EYEWALL. What you see is the cloud top. A warm "
    "spot in the shield means the cirrus has cleared over the center, which "
    "often accompanies a real eyewall but is not the same observation and is "
    "not evidence of one — infrared cannot see through the canopy to the "
    "convective rings beneath. Never report eyewall count, concentric "
    "structure, a moat, or eyewall shape from these images; those are "
    "microwave questions and another reading covers them. Describe the eye "
    "you can see in the cloud top and stop there.\n\n"
    "Do not forecast, do not estimate intensity, and do not infer anything the "
    "images do not show. If the storm is off the limb of the disk, the frames "
    "are at different zooms, or the structure is ambiguous, say "
    "'indeterminate' and explain why — an honest non-answer is worth more "
    "here than a guess."
)

_GEO_SCHEMA = {
    "type": "object",
    "properties": {
        "pattern": {
            "type": "string",
            "enum": ["eye pattern", "central dense overcast (no eye)",
                     "curved band", "shear pattern (center displaced or "
                     "exposed)", "disorganized", "indeterminate"]},
        "ir_eye": {
            "type": "string",
            "enum": ["distinct warm eye", "ragged or partly filled eye",
                     "cloud-filled eye", "no eye in the cloud top",
                     "indeterminate"]},
        "symmetry": {
            "type": "string",
            "enum": ["symmetric", "moderately asymmetric",
                     "strongly one-sided", "indeterminate"]},
        # Enum values stay plain ASCII, like the microwave schema's. The model
        # has to reproduce one of these byte-for-byte under the json_schema
        # constraint, and there is no reason to make that string harder than
        # it needs to be — or to grep for later.
        "convective_trend": {
            "type": "string",
            "enum": ["deepening (colder tops, expanding shield)",
                     "steady", "warming (eroding or contracting shield)",
                     "indeterminate"]},
        # Was a boolean, which is what let a moat be recorded as a dry slot.
        # The distinction is now forced: dry air has to be visible AS dry air
        # in the water-vapor frame, not inferred from a gap in a cloud shield.
        "dry_air": {
            "type": "string",
            "enum": ["none evident",
                     "dry air in the surrounding environment, not reaching "
                     "the core",
                     "a dry intrusion is wrapping into the circulation",
                     "indeterminate (no water vapor frame)"]},
        "description": {"type": "string"},
        "confidence": {"type": "string",
                       "enum": ["high", "moderate", "low"]},
    },
    "required": ["pattern", "ir_eye", "symmetry", "convective_trend",
                 "dry_air", "description", "confidence"],
    "additionalProperties": False,
}


def _geo_pair(tcw, tid, max_age_h):
    """Two frames of one product from ONE satellite, oldest first, plus the
    hours between them. Returns (records, age_h, gap_h) or (None, None, None).

    A single frame is accepted (gap None) when no usable earlier one exists —
    pattern and symmetry still read fine off it; only the trend is lost.
    """
    now = datetime.now(timezone.utc)

    def _age(rec):
        d = (rec or {}).get('product_date') or ''
        try:
            return (now - datetime.fromisoformat(d).replace(
                tzinfo=timezone.utc)).total_seconds() / 3600.0
        except ValueError:
            return None

    for prod in _GEO_PRODUCTS:
        newest = tcw.latest_product(tid, prod)
        age = _age(newest)
        if age is None or age > max_age_h:
            continue
        newest = dict(newest, product=prod)
        # Same platform, or the "before" frame is a different viewing angle
        # and every apparent change is an artifact of the move.
        older = tcw.latest_product(tid, prod, offset=_GEO_BACK_OFFSET,
                                   platform=newest.get('platform'))
        older_age = _age(older)
        if older_age is not None and 1.0 <= (older_age - age) <= 8.0:
            return ([dict(older, product=prod), newest], age, older_age - age)
        return ([newest], age, None)
    return None, None, None


def _geo_vision(images, ir_used, wv, age_h, gap_h, label, when, storm_name,
                source_note, model_id, wv_label=None, backend=None):
    """Shared tail for both frame sources: run the vision read and assemble the
    result. `ir_used` / `wv` are plain dicts carrying product_date, whatever the
    source was, so nothing below reaches back into tcweb or SLIDER."""
    has_wv = wv is not None
    res = fb_llm.complete(
        system=_GEO_SYS,
        user=(f"{len(ir_used)} infrared frame(s): {label}, valid {when} "
              f"(oldest first)"
              + (f", {gap_h:.1f} h apart" if gap_h and len(ir_used) > 1 else "")
              + (". LAST FRAME is water vapor: {} valid {}Z \u2014 use it for "
                 "`dry_air`.".format(wv_label or wv.get('product'),
                                     wv.get('product_date')) if has_wv else
                 ". No water vapor frame was available, so `dry_air` must be "
                 "`indeterminate (no water vapor frame)`.")
              + f" Centered on {storm_name}. Report the cloud-top structure"
              + (f" and the trend across those {gap_h:.1f} h."
                 if gap_h and len(ir_used) > 1 else
                 " \u2014 only one infrared frame, so `convective_trend` must be "
                 "`indeterminate`.")),
        schema=_GEO_SCHEMA, max_tokens=4000, images=images, task="vision",
        model_id=model_id, backend=backend)
    if res is None:
        return None

    out = dict(res["data"])
    out['engine'] = res.get("engine")
    out['observation_time'] = f"{ir_used[-1].get('product_date')}Z"
    out['age_hours'] = round(age_h, 1) if age_h is not None else None
    out['frames'] = len(ir_used)
    out['water_vapor_frame'] = (
        "{} valid {}Z".format(wv_label or wv.get('product'),
                              wv.get('product_date')) if has_wv else None)
    out['trend_window_hours'] = round(gap_h, 1) if gap_h else None
    out['product'] = label
    out['imagery_source'] = source_note
    # Same discipline the microwave and reasoning blocks carry: an old frame
    # describes the cloud tops as they WERE. Say so rather than letting a stale
    # convective trend read as the current one.
    if age_h is not None and age_h > 3:
        out['currency'] = (
            f"the newest geostationary frame available is {age_h:.1f} h old. "
            f"The pattern and symmetry still hold, but the convective trend is "
            f"as of {out['observation_time']}, NOT now: do not describe it as "
            f"the current trend, and give more weight to the advisory and the "
            f"environment for anything in the last few hours.")
    out['source'] = ("AI reading of geostationary infrared imagery \u2014 CLOUD-TOP "
                     "structure only. Infrared cannot see through the cirrus "
                     "canopy, so this says nothing about eyewall count, "
                     "concentric structure or eyewall shape; only "
                     "`microwave_structure` speaks to those.")
    return out


def infrared_structure(storm_id, max_age_h=8, model_id=None, timeout=25,
                       lat=None, lon=None, storm_name=None, backend=None):
    """Read the newest geostationary IR frames for cloud-top structure, or None.

    Two sources, and the FRESHER one is read (SLIDER on a tie):

      1. CIRA SLIDER, cropped on the storm center by fb_slider -- the live tile
         feed the outlook maps use. Requires a position from the caller.
      2. NRL tcweb (sat_tcweb), the ready-made storm-centered products.

    Neither is reliably ahead: NRL's republish has run hours behind SLIDER,
    and SLIDER freezes whenever NOAA's public GOES feed does, while NRL's
    Navy path keeps going. So both are asked and their newest frames compared.

    `max_age_h` applies to the tcweb path, where the constraint is NRL's
    republish lag rather than the satellite; fb_slider enforces its own, tighter
    window. Same contract as microwave_structure: None on any missing piece,
    never raises.
    """
    if fb_llm is None or not _vision_ok(backend):
        return None

    name = storm_name or storm_id

    # --- 1. SLIDER: build the frames ourselves --------------------------------
    sl = None                      # (ir frames, wv frame or None)
    if lat is not None and lon is not None:
        try:
            import fb_slider
            # The basin, not just the position, names the bird: EP and CP are
            # GOES-18's to watch even where GOES-19 is nominally closer.
            _p = _split_id(storm_id)
            ir = fb_slider.storm_frames(lat, lon, product=fb_slider.IR_PRODUCT,
                                        n_frames=2, gap_h=3.0, timeout=timeout,
                                        basin=_p[0] if _p else None)
            if ir:
                wv_list = fb_slider.storm_frames(
                    lat, lon, product=fb_slider.WV_PRODUCT, n_frames=1,
                    timeout=timeout, sat=ir[-1]['platform'])
                sl = (ir, wv_list[0] if wv_list else None)
        except Exception as e:                            # noqa: BLE001
            log.info("infrared: SLIDER path failed (%s: %s); trying tcweb",
                     type(e).__name__, e)

    # --- 2. tcweb's storm-centered crops ----------------------------------------
    # Asked every time, not only when SLIDER comes back empty: whichever source
    # is FRESHER wins. Either one lags the other on its day -- NRL's republish
    # ran 4.9 h behind SLIDER on WP122026 (2026-08-05), and on 2026-09-22 NOAA's
    # GOES feed stopped at 09:40Z, freezing SLIDER, while NRL's own path had
    # 12:10Z frames. SLIDER takes ties: its crops carry no burned-in labels.
    tcw = st = recs = None
    age_h = gap_h = None
    try:
        import sat_tcweb as tcw
        st = tcw.resolve_storm(storm_id)
        if st:
            recs, age_h, gap_h = _geo_pair(tcw, st['id'], max_age_h)
        else:
            log.info("infrared: %s is not on the tcweb active list", storm_id)
    except Exception as e:                                # noqa: BLE001
        log.warning("infrared: tcweb lookup failed (%s: %s)",
                    type(e).__name__, e)
        recs = None

    if sl is not None and (not recs or sl[0][-1]['age_hours']
                           <= age_h + _GEO_TIE_H):
        ir, wv = sl
        images = [_mw_encode(f['image']) for f in ir]
        if wv is not None:
            images.append(_mw_encode(wv['image']))
        if not any(i is None for i in images):
            gap = (round(ir[0]['age_hours'] - ir[-1]['age_hours'], 2)
                   if len(ir) > 1 else None)
            lbl = "{} from {}".format(
                fb_slider.PRODUCT_LABELS.get(ir[-1]['product'],
                                             ir[-1]['product']),
                ir[-1]['label'])
            when = ", then ".join(f"{f['product_date']}Z" for f in ir)
            log.info("infrared: SLIDER %s, newest %.1f h old%s",
                     ir[-1]['platform'], ir[-1]['age_hours'],
                     f", {gap:.1f} h trend window" if gap else "")
            return _geo_vision(
                images, ir, wv, ir[-1]['age_hours'], gap, lbl, when, name,
                "CIRA SLIDER geostationary tiles, cropped on the storm "
                "center by FrostByte (not a pre-made product feed)",
                model_id,
                wv_label=fb_slider.PRODUCT_LABELS.get(
                    wv['product'], wv.get('product')) if wv else None,
                backend=backend)

    if not recs:
        log.info("infrared: no frame newer than %d h for %s from either "
                 "source", max_age_h, storm_id)
        return None
    try:
        wv = None
        for prod in _GEO_WV:
            cand = tcw.latest_product(st['id'], prod,
                                      platform=recs[-1].get('platform'))
            wv_age = None
            if cand:
                try:
                    wv_age = (datetime.now(timezone.utc) - datetime.fromisoformat(
                        cand['product_date']).replace(
                            tzinfo=timezone.utc)).total_seconds() / 3600.0
                except ValueError:
                    wv_age = None
            if wv_age is not None and wv_age <= max_age_h:
                wv = dict(cand, product=prod)
                break
        images, used = [], []
        for rec in recs + ([wv] if wv else []):
            im = tcw.download_image(rec, timeout=timeout)
            if im is None:
                continue
            images.append(_mw_encode(im))
            used.append(rec)
        if not images:
            return None
        has_wv = wv is not None and used and used[-1] is wv
    except Exception as e:                                # noqa: BLE001
        log.warning("infrared fetch failed (%s: %s)", type(e).__name__, e)
        return None

    ir_used = [r for r in used if r is not wv]
    if not ir_used:
        return None
    spec = tcw.PRODUCT_CATALOG.get(ir_used[-1]['product'], {})
    label = "{} from {}".format(
        spec.get('label', ir_used[-1]['product']),
        tcw.PLATFORM_LABELS.get(ir_used[-1].get('platform'),
                                ir_used[-1].get('platform')))
    when = ", then ".join(f"{r.get('product_date')}Z" for r in ir_used)
    return _geo_vision(
        images, ir_used, wv if has_wv else None, age_h, gap_h, label, when,
        st.get('name') or name,
        "NRL tcweb pre-made storm-centered product ("
        + ("SLIDER's newest was older" if sl is not None else
           "SLIDER had nothing recent") + ")",
        model_id,
        wv_label=(tcw.PRODUCT_CATALOG.get(wv['product'], {}).get(
            'label', wv['product']) if has_wv else None),
        backend=backend)


def fetch_advisory_text(url, timeout=20):
    """Public-advisory text (watches/warnings + hazards), tags stripped."""
    if not url:
        return ""
    try:
        r = requests.get(url, headers=_HDRS, timeout=timeout)
        r.raise_for_status()
    except Exception:
        return ""
    m = re.search(r'<pre>(.*?)</pre>', r.text, re.S | re.I)
    body = html.unescape(re.sub(r'<[^>]+>', '', m.group(1) if m else r.text))
    return re.sub(r'\n{3,}', '\n\n', body).strip()


def fetch_jtwc_warning(storm_id, timeout=20):
    """The current JTWC warning text (wpNN{yy}web.txt) — warning position,
    motion, intensity, wave height and the forecast table. Same URL family
    tropical_wpac reads its warning headers from. "" on any failure."""
    p = _split_id(storm_id)
    if not p:
        return ""
    b, n, y = p
    yy = y[2:]
    for u in (f"https://www.metoc.navy.mil/jtwc/products/{b}{n}{yy}web.txt",
              f"https://www.metoc.navy.mil/jtwc/products/warnings/{b}{n}{yy}web.txt"):
        try:
            r = requests.get(u, headers=_HDRS, verify=False, timeout=timeout)
            if r.status_code == 200 and 'WARNING' in r.text.upper():
                return re.sub(r'\n{3,}', '\n\n', r.text).strip()
        except Exception:
            continue
    return ""


def fetch_official_reasoning(storm_id, agency, storm=None, timeout=20):
    """The warning agency's own reasoning product, or "".

    JTWC's Prognostic Reasoning (WDPN) and NHC's Forecast Discussion (TCD) are
    the same thing under different names: the meteorologist's argument behind
    the numbers. Both are US Government works and carry no copyright, so this
    is a question of product integrity rather than permission — see the rules
    in the system prompt, which allow the OBSERVATIONS these carry and forbid
    adopting their conclusions.

    They earn their place by holding things FrostByte cannot compute at all:
    agency Dvorak fixes, CIMSS SATCON and ADT, ocean heat content (there is no
    public STIPS for the JTWC basins), scatterometer and SAR wind retrievals,
    and named synoptic features.
    """
    if agency == 'NHC':
        return fetch_advisory_text(
            ((storm or {}).get('discussion_url') or ""), timeout=timeout)
    p = _split_id(storm_id)
    if not p:
        return ""
    b, n, y = p
    u = f"https://www.metoc.navy.mil/jtwc/products/{b}{n}{y[2:]}prog.txt"
    try:
        r = requests.get(u, headers=_HDRS, verify=False, timeout=timeout)
        if r.status_code == 200 and 'PROGNOSTIC REASONING' in r.text.upper():
            return re.sub(r'\n{3,}', '\n\n', r.text).strip()
    except Exception:
        pass
    return ""


def _product_age_h(text):
    """Hours since a WMO-headed text product was issued, or None.

    Both agencies stamp the header the same way — 'WDPN31 PGTW 010300',
    'WTPZ42 KNHC 011455' — day, hour, minute in UTC after the originator.
    Worth extracting because a reasoning product is a snapshot like everything
    else here, and a six-hour-old discussion can be behind FrostByte's own
    satellite reads rather than ahead of them.
    """
    m = re.search(r'\b[A-Z]{4}\s+(\d{2})(\d{2})(\d{2})\b', (text or "")[:300])
    if not m:
        return None
    dd, hh, mm = (int(x) for x in m.groups())
    now = datetime.now(timezone.utc)
    try:
        t = now.replace(day=dd, hour=hh, minute=mm, second=0, microsecond=0)
    except ValueError:
        return None
    if t > now + timedelta(hours=6):        # stamped last month, not next
        t -= timedelta(days=28)
    age = (now - t).total_seconds() / 3600.0
    # A warning's DTG is its SYNOPTIC time and it goes out ahead of it — the
    # 010900Z warning was on the server at 0820Z, which is a legitimate -0.6 h.
    # Clamp rather than report a negative age, which would read as nonsense
    # wherever it lands and would make the currency line say "issued -0.6 h
    # ago". Only small look-aheads are plausible; the month-rollover case above
    # already caught the rest.
    return round(max(0.0, age), 1)


def parse_jtwc_forecast(warning_text, basin='WP'):
    """JTWC warning text -> (base_dtg 'DDHHMM' or None, OFCL-shaped list).

    The a-decks for the JTWC basins carry no OFCL tech at all — the official
    forecast exists only in the warning prose. Tau 0 comes from the WARNING
    POSITION block, later taus from the FORECASTS blocks. Taus are hours from
    the warning's own base time, NOT necessarily the model guidance cycle —
    see _interp_official."""
    t = warning_text or ""

    def _ll(lat_s, lat_h, lon_s, lon_h):
        return (float(lat_s) * (-1 if lat_h.upper() == 'S' else 1),
                float(lon_s) * (-1 if lon_h.upper() == 'W' else 1))

    out, base = [], None
    m = re.search(r"WARNING POSITION:\s*\r?\n\s*(\d{6})Z\s*---\s*NEAR\s*"
                  r"(\d+\.?\d*)([NS])\s+(\d+\.?\d*)([EW])", t)
    if m:
        base = m.group(1)
        lat, lon = _ll(*m.group(2, 3, 4, 5))
        mw = re.search(r"PRESENT WIND DISTRIBUTION:\s*\r?\n\s*MAX SUSTAINED"
                       r"\s+WINDS\s*-\s*(\d+)\s*KT", t)
        vmax = _num(mw.group(1)) if mw else None
        out.append({'tau_h': 0, 'lat': lat, 'lon': lon, 'vmax_kt': vmax,
                    'category': category(vmax, basin)})
    blocks = list(re.finditer(
            r"(\d+)\s*HRS?, VALID AT:\s*\r?\n\s*(\d{6})Z\s*---\s*"
            r"(\d+\.?\d*)([NS])\s+(\d+\.?\d*)([EW])\s*\r?\n\s*"
            r"MAX SUSTAINED WINDS\s*-\s*(\d+)\s*KT", t))
    for bi, m in enumerate(blocks):
        tau = _num(m.group(1))
        if tau is None or tau > max(TAUS):
            continue
        lat, lon = _ll(*m.group(3, 4, 5, 6))
        vmax = _num(m.group(7))
        # JTWC's status line for this tau sits under its wind line, before the next
        # block: 'EXTRATROPICAL' (done) or 'DISSIPATED AS A SIGNIFICANT...'. BECOMING
        # EXTRATROPICAL is still tropical -- same rule as tropical_core.jtwc_block_type.
        rest = t[m.end():(blocks[bi + 1].start() if bi + 1 < len(blocks) else len(t))]
        ms = re.search(r"^\s*(EXTRATROPICAL|DISSIPATED\s+AS\s+A\s+SIGNIFICANT)\b",
                       rest, re.M)
        ty = ('EX' if ms.group(1).startswith('EXTRA') else 'DS') if ms else ''
        out.append({'tau_h': tau, 'lat': lat, 'lon': lon, 'vmax_kt': vmax,
                    'category': category(vmax, basin), 'type': ty})
    return base, out


def _interp_official(ofcl, base_dtg, cycle, basin='AL'):
    """Re-base a warning-time official track onto the guidance cycle's taus.

    A JTWC warning's base time is often 6 h newer than the fullest a-deck
    cycle, so a model's tau-T valid time lands BETWEEN two warning taus.
    Linear interpolation puts the official reference at each model valid
    time; without it every left/right-of-official call would carry a fixed
    ~6 h timing skew. Returns [] when the warning window doesn't overlap."""
    if not ofcl or not base_dtg:
        return []
    try:
        d, hh = int(base_dtg[:2]), int(base_dtg[2:4])
    except ValueError:
        return []
    base = None                       # nearest month that owns day `d`
    for moff in (-1, 0, 1):
        y, mo = cycle.year, cycle.month + moff
        y += (mo - 1) // 12
        mo = (mo - 1) % 12 + 1
        try:
            c = cycle.replace(year=y, month=mo, day=d, hour=hh, minute=0)
        except ValueError:
            continue
        if base is None or abs((c - cycle).total_seconds()) \
                < abs((base - cycle).total_seconds()):
            base = c
    if base is None or abs((base - cycle).total_seconds()) > 24 * 3600:
        return []
    pts = sorted(((base + timedelta(hours=f['tau_h']), f) for f in ofcl),
                 key=lambda vf: vf[0])
    out = []
    for tau in (0,) + TAUS:
        target = cycle + timedelta(hours=tau)
        for (v0, f0), (v1, f1) in zip(pts, pts[1:]):
            if not (v0 <= target <= v1):
                continue
            w = ((target - v0).total_seconds()
                 / max((v1 - v0).total_seconds(), 1.0))
            vmax = (None if f0['vmax_kt'] is None or f1['vmax_kt'] is None
                    else round(f0['vmax_kt'] + w * (f1['vmax_kt']
                                                    - f0['vmax_kt'])))
            out.append({'tau_h': tau,
                        'lat': round(f0['lat'] + w * (f1['lat'] - f0['lat']), 2),
                        'lon': round(f0['lon'] + w * (f1['lon'] - f0['lon']), 2),
                        'vmax_kt': vmax, 'category': category(vmax, basin)})
            break
    return out


def _bdeck_current(b_rows):
    """Current state from the newest BEST fixes — the JTWC path's stand-in
    for NHC's advisory feed. Position/intensity from the newest fix, motion
    from the two newest distinct fix times (b-decks repeat a cycle once per
    wind-radii line, so dedupe by cycle first)."""
    best = sorted((r for r in b_rows if r['tech'] == 'BEST'),
                  key=lambda r: r['cycle'])
    if not best:
        return {}
    new = best[-1]
    out = {'lat': new['lat'], 'lon': new['lon'],
           'vmax_kt': new['vmax'], 'mslp_mb': new['mslp']}
    prev = next((r for r in reversed(best) if r['cycle'] < new['cycle']), None)
    if prev:
        hrs = (new['cycle'] - prev['cycle']).total_seconds() / 3600.0
        if 0 < hrs <= 12:
            nm = _haversine_nm(prev['lat'], prev['lon'], new['lat'], new['lon'])
            out['movement_dir'] = _bearing(prev['lat'], prev['lon'],
                                           new['lat'], new['lon'])
            out['movement_kt'] = round(nm / hrs, 1)
    return out


def _watches_warnings(advisory_text):
    """The WATCHES/WARNINGS block of the public advisory, if any."""
    m = re.search(r'WATCHES AND WARNINGS\s*-+(.*?)(?:\n\s*\n\s*[A-Z ]{6,}\n|\Z)',
                  advisory_text or "", re.S)
    if not m:
        return ""
    return re.sub(r'\s*\n\s*', ' ', m.group(1)).strip()[:1500]


# ===========================================================================
# GATHER
# ===========================================================================
def gather(storm, microwave=True, infrared=True, backend=None):
    """Everything the discussion reasons over, for one storm."""
    sid = storm['id']
    P.step(0.08, f"Downloading the ATCF decks for {sid}")
    a_txt, b_txt = fetch_adeck(sid), fetch_bdeck(sid)
    a_rows = parse_atcf(a_txt) if a_txt else []
    b_rows = parse_atcf(b_txt) if b_txt else []
    # Merge the plotters' assembled deck on top of the public feed. It is a
    # SUPERSET -- the same public feed plus every aid they splice themselves --
    # so the union can only add guidance, and the cycle pick below still takes
    # the newest. Dedupe on (cycle, tech, tau) so a row present in both is not
    # counted twice by the spread.
    # `cycle` (picked below) drives the track spread, the GFS environment sampling
    # AND the re-basing of the warning's official forecast. So a deck whose newest
    # cycle is old does not just give stale spread -- it drags the environment and
    # the official track back with it. Merge only while the snapshot is current
    # enough that the cycle pick is not a backslide; past that, say so and leave
    # the guidance out rather than quietly time-travelling the whole discussion.
    spliced_note = ""
    stale_deck_h = None          # age of a deck we HAVE but refused, for the note below
    _sp_txt, _sp_age, _sp_path = spliced_adeck(sid)
    if _sp_txt:
        _sp_rows = parse_atcf(_sp_txt)
        _sp_newest = max((r['cycle'] for r in _sp_rows), default=None)
        _cyc_age = ((datetime.now(timezone.utc) - _sp_newest).total_seconds() / 3600.0
                    if _sp_newest else None)
        if _cyc_age is None or _cyc_age > SPLICED_MAX_CYCLE_AGE_H:
            stale_deck_h = _cyc_age
            P.warn(f"FrostByte's assembled deck ({os.path.basename(_sp_path)}) has "
                   f"aids, but its newest cycle is "
                   f"{'unreadable' if _cyc_age is None else f'{_cyc_age:.1f} h old'}"
                   f" (limit {SPLICED_MAX_CYCLE_AGE_H:.0f} h) — not merging, since "
                   f"that would pull the guidance cycle, the GFS environment and "
                   f"the official-track rebase back with it. Re-run the track "
                   f"plotter for {sid} to refresh it.")
        else:
            # ATCF rows are one per wind-radius threshold, so `rad` is part of
            # the identity — keying on (cycle, tech, tau) alone would drop the
            # 50- and 64-kt rows of any tau already present.
            def _key(r):
                return (r['cycle'], r['tech'], r['tau'], r.get('rad'))
            _have = {_key(r) for r in a_rows}
            _added = [r for r in _sp_rows if _key(r) not in _have]
            if _added:
                _public_n = len(a_rows)
                a_rows = a_rows + _added
                P.note(f"assembled deck merged: +{len(_added)} rows from "
                       f"{os.path.basename(_sp_path)} (newest cycle "
                       f"{_cyc_age:.1f} h old)")
                spliced_note = (
                    f"{len(_added)} of these guidance rows come from FrostByte's "
                    f"own assembled deck — the aids the track plotters splice "
                    f"directly (HAFS, the GFS tracker, COAMPS-TC, ECMWF, DeepMind, "
                    f"GenCast and the FBYT house models) — whose newest cycle is "
                    f"{_cyc_age:.1f} h old. The public aggregated a-deck carried "
                    f"{_public_n} rows.")
    P.note(f"a-deck (model guidance): {len(a_rows)} rows")
    P.note(f"b-deck (best track): {len(b_rows)} rows"
           if b_rows else "b-deck (best track): nothing posted yet")
    # A missing a-deck is NOT "nothing to discuss", and this used to raise. The
    # b-deck still carries the observed history, and for a JTWC storm the official
    # forecast lives in the WARNING PROSE (parsed below) -- never in an OFCL tech,
    # which is why this function already knows how to build one without a deck.
    # Every guidance helper below returns empty on empty input, so the spread
    # sections degrade to "not available" instead of the whole run dying.
    #
    # The hard raise killed the discussion for TY DOLPHIN (WP122026) at 105 kt with
    # a live warning and 36 b-deck fixes, purely because RAL's aggregated deck was
    # serving a 0-byte 200 that day. Same false premise as the GUI pre-flight gate:
    # the aggregated a-deck stopped being the sole guidance source once the plotter
    # started splicing HAFS/GFS/COAMPS/ECMWF/DeepMind/GenCast from their own feeds.
    guidance_note = ""
    if not a_rows and not b_rows:
        raise RuntimeError(
            f"Nothing posted yet for {sid}: no a-deck (model guidance) and no "
            f"b-deck (best track), so there is no storm history to write from.")
    if not a_rows:
        # Two very different situations, and saying "no model guidance" for both
        # reads as a flat contradiction of the staleness warning printed just
        # above it ("has aids, but ... not merging"). Name which one it is.
        if stale_deck_h is not None:
            guidance_note = (
                f"model guidance for this storm EXISTS but is {stale_deck_h:.0f} h "
                f"old -- too stale to anchor a discussion written against a fresh "
                f"advisory, so it was deliberately left out. There is NO current "
                f"track or intensity spread to reason over: do not describe model "
                f"agreement, spread or a consensus; work from the best track, the "
                f"official forecast and the imagery, and say plainly that current "
                f"guidance was unavailable")
            P.warn(f"track and intensity spread omitted — the only guidance for "
                   f"{sid} is {stale_deck_h:.0f} h old (see above). Re-run the "
                   f"track plotter to refresh it, or raise "
                   f"FB_SPLICED_MAX_CYCLE_AGE_H to use it as-is. Running on the "
                   f"best track, the official forecast and the imagery")
        else:
            guidance_note = ("no model guidance (a-deck) was posted for this cycle, so "
                             "there is NO track or intensity spread to reason over -- "
                             "do not describe model agreement, spread or a consensus; "
                             "work from the best track, the official forecast and the "
                             "imagery, and say plainly that guidance was unavailable")
            P.warn(f"no model guidance (a-deck) posted for {sid} anywhere — track and "
                   f"intensity spread omitted; running on the best track, the "
                   f"official forecast and the imagery")

    # Newest cycle that actually carries an official track — the last cycle in
    # the deck is sometimes a partial post where only a few aids have landed.
    # JTWC decks carry NO official tech at all, so there the pick falls to the
    # newest cycle with a usable model suite (a fresh WP cycle is often
    # CARQ-only until the aids land).
    cycles = sorted({r['cycle'] for r in a_rows}, reverse=True)
    if cycles:
        guidance_cycle = next((c for c in cycles
                               if any(r['tech'] in ('OFCL', 'OFCI') and r['cycle'] == c
                                      for r in a_rows)), None)
        if guidance_cycle is None:
            # Count independent FAMILIES, not tech ids. FBYT / FBYT-e / FBYT-dry
            # are three configurations of the same house model, so a cycle
            # carrying only those is one opinion wearing three hats -- calling it
            # a 3-model spread overstates the agreement badly. Live case: the
            # 05/06Z cycle had exactly those three and nothing else, while 05/00Z
            # carried ECMWF, HAFS-A, DeepMind and GenCast. Before the analysis /
            # guidance split the newest cycle had to win because it also set the
            # environment and the official-track base; now that older cycles are
            # aligned by valid time, the better SUITE can win instead.
            def _families(c):
                fam = set()
                for r in a_rows:
                    if r['cycle'] != c or r['tech'] in CONSENSUS_TECHS:
                        continue
                    name = TRACK_MODELS.get(r['tech'])
                    if name:
                        fam.add('FBYT (house)' if '(house)' in name else name)
                return fam
            guidance_cycle = next((c for c in cycles if len(_families(c)) >= 2), None)
            if guidance_cycle is None:
                # Nothing has a real suite -- fall back to the newest cycle that
                # has any mapped aid at all, then to the newest cycle outright.
                guidance_cycle = next((c for c in cycles if _families(c)), cycles[0])
    else:
        guidance_cycle = None

    # --- ANALYSIS cycle vs GUIDANCE cycle -------------------------------------
    # These were one variable, and that conflation is what made an older deck
    # unusable: the guidance run's cycle also drove the GFS environment sampling
    # and the re-basing of the warning's official track, so quoting yesterday's
    # aids meant writing the whole discussion about yesterday.
    #
    #   analysis_cycle  = how the storm is observed NOW. Bases the official
    #                     track, the GFS environment and SHIPS.
    #   guidance_cycle  = which model run the aids came from. The spread only.
    #
    # They coincide for a current deck (offset 0), which is the ordinary case and
    # behaves exactly as before. When the run is older, the spread is aligned by
    # VALID TIME instead: deck tau T from a run `offset` hours back is the same
    # moment as official tau T-offset. Both cycles are synoptic, so the offset is
    # always a whole multiple of 6 h and lands on real deck taus.
    _newest_fix = max((r['cycle'] for r in b_rows), default=None)
    _anchor = _newest_fix or guidance_cycle or datetime.now(timezone.utc)
    analysis_cycle = _anchor.replace(hour=(_anchor.hour // 6) * 6,
                                     minute=0, second=0, microsecond=0)
    if guidance_cycle is None:
        guidance_cycle = analysis_cycle
    tau_offset_h = int(round(
        (analysis_cycle - guidance_cycle).total_seconds() / 3600.0))
    if tau_offset_h < 0:
        # Deck newer than the newest best-track fix (it happens right after a
        # model cycle posts). Nothing to re-base: use the deck as the analysis.
        analysis_cycle, tau_offset_h = guidance_cycle, 0

    # The deck's own OFCL is only "the current official forecast" while the deck
    # is current; from an older run it is an old advisory, and the live warning
    # parsed below is the better source.
    ofcl = official_forecast(a_rows, guidance_cycle) if tau_offset_h == 0 else []
    basin2 = sid[:2]
    agency = 'JTWC' if basin2 in ('WP', 'IO', 'SH') else 'NHC'
    _tail = (f"official track out to "
             f"{max((f['tau_h'] for f in ofcl), default=0)} h" if ofcl
             else "no official track in this deck")
    if tau_offset_h:
        P.note(f"analysis cycle {analysis_cycle:%d/%HZ}; guidance cycle "
               f"{guidance_cycle:%d/%HZ} ({tau_offset_h} h older) — aids compared "
               f"at matching VALID times, not matching taus")
    else:
        P.note(f"guidance cycle {guidance_cycle:%Y-%m-%d %HZ} — {_tail}")

    P.step(0.16, f"Reading the {agency} advisory and forecast reasoning")
    adv = ("" if agency == 'JTWC'
           else fetch_advisory_text(storm.get('advisory_url', '')))
    jtwc_txt = fetch_jtwc_warning(sid) if agency == 'JTWC' else ""
    # The warning agency's own reasoning. Read for the OBSERVATIONS it carries
    # that FrostByte cannot compute — agency Dvorak, CIMSS, ocean heat content,
    # scatterometer and SAR — never for its conclusions. Rules are in _SYS.
    official = fetch_official_reasoning(sid, agency, storm)
    if official:
        age = _product_age_h(official)
        P.note("{} read, {}".format(
            "JTWC Prognostic Reasoning" if agency == 'JTWC'
            else "NHC Forecast Discussion",
            f"issued {age:.1f} h ago" if age is not None else "age unknown"))
    else:
        P.warn(f"no {agency} reasoning product available")

    # No OFCL in a JTWC deck — the official forecast lives in the warning
    # prose. Parse it and re-base it onto the guidance cycle's valid times so
    # the left/right-of-official spread stays meaningful.
    ofcl_note = ""
    if not ofcl and jtwc_txt:
        base_dtg, jt_ofcl = parse_jtwc_forecast(jtwc_txt, basin2)
        ofcl = _interp_official(jt_ofcl, base_dtg, analysis_cycle, basin2)
        if ofcl:
            ofcl_note = (f"official forecast parsed from the JTWC warning "
                         f"(base {base_dtg}Z) and interpolated to the "
                         f"guidance cycle's valid times")
            P.note(f"official track parsed out of the JTWC warning "
                   f"(base {base_dtg}Z)")
    obs = observed_history(b_rows) if b_rows else None

    # Current state: NHC's advisory feed when it has one; any field it
    # lacks (all of them, for a JTWC storm off the tcweb list) backfills
    # from the newest b-deck BEST fixes.
    # Intensity aids: the guidance cycle first; JTWC decks post their sole
    # mapped aid (CHIPS) on JTWC's own cycles, so walk to the newest cycle
    # that has ANY intensity aid and accept a single-model read there.
    P.step(0.22, "Working the track and intensity guidance spread")
    # Hoisted out of the returned dict purely so the run can say how many aids
    # it actually found — a thin deck is the usual reason a discussion hedges.
    track = guidance_spread(a_rows, guidance_cycle, ofcl, tau_offset_h=tau_offset_h)
    intens = intensity_guidance(a_rows, guidance_cycle, tau_offset_h=tau_offset_h)
    intens_cycle, intens_note = guidance_cycle, ""
    if not intens:
        c2 = next((c for c in cycles
                   if any(r['cycle'] == c and r['tech'] in INTENSITY_MODELS
                          for r in a_rows)), None)
        if c2 is not None:
            intens = intensity_guidance(a_rows, c2, min_models=1,
                                        tau_offset_h=tau_offset_h)
            if intens and c2 != guidance_cycle:
                intens_cycle = c2
                intens_note = (f"intensity aids are from the "
                               f"{c2:%d/%HZ} cycle — the track guidance "
                               f"cycle carried none")
    # CHIPS members ride the same cycle as the deterministic CHIP run.
    chips = chips_ensemble(a_rows, intens_cycle, tau_offset_h=tau_offset_h)
    if track:
        P.note(f"track spread from {max(t['n_models'] for t in track)} aids — "
               f"{track[-1]['spread_nm']} nm at {track[-1]['tau_h']} h")
    else:
        P.warn("no usable track spread — fewer than two aids at every tau")
    P.note(f"intensity aids at {len(intens)} tau(s)" if intens
           else "no mapped intensity aids in this deck")
    if intens_note:
        P.note(intens_note)

    # Environment. SHIPS first (it carries ocean heat content and potential
    # intensity, which GFS alone cannot give); the derived set always runs,
    # because only it covers the JTWC basins and only it has steering flow.
    if agency == 'NHC':
        P.step(0.26, "Fetching the SHIPS diagnostics")
    ships = fetch_ships(sid, analysis_cycle)
    if agency == 'NHC':
        P.note("SHIPS read" if ships
               else "no SHIPS file posted for this cycle")

    # The GFS sampling is the longest leg of the gather — a GRIB subset per
    # forecast hour — so it narrates per tau rather than going quiet for a
    # minute and a half. 0.30 -> 0.42 is that leg's share of the bar.
    P.step(0.30, "Sampling the GFS environment along the official track")
    _n_tau = max(len(ofcl or ()), 1)
    _seen = [0]

    def _env_progress(tau):
        _seen[0] += 1
        P.step(0.30 + 0.12 * min(_seen[0] / _n_tau, 1.0),
               f"Sampling the GFS environment — {tau} h "
               f"({_seen[0]}/{_n_tau} forecast hours)")

    _env_why = []
    env = fetch_env_derived(ofcl, analysis_cycle, progress=_env_progress,
                            why=_env_why)
    if env:
        P.note("shear, mid-level RH, SST and steering at "
               f"{len(env.get('taus') or ())} forecast hours")
    else:
        P.warn("derived environment unavailable — the discussion will write "
               "without shear, SST or steering")
        if _env_why:
            P.note(f"cause: {_env_why[0]}")

    # Center position for the storm-centered SLIDER crop. `cur` is not assembled
    # until further down, so take it from the official track's hour 0 (the
    # authority, and already re-based onto the analysis cycle), falling back to
    # the newest best-track fix and then the advisory feed. A wrong position here
    # does not fail loudly -- it crops clean ocean next to the storm -- so it is
    # worth taking from the best source available rather than the handiest.
    _ir_lat = _ir_lon = None
    for _cand in ([(ofcl[0].get('lat'), ofcl[0].get('lon'))] if ofcl else []) + [
            ((max(b_rows, key=lambda r: r['cycle']).get('lat'),
              max(b_rows, key=lambda r: r['cycle']).get('lon'))
             if b_rows else (None, None)),
            (storm.get('lat'), storm.get('lon'))]:
        if _cand[0] is not None and _cand[1] is not None:
            _ir_lat, _ir_lon = _cand
            break

    # Core structure. The b-deck half is free and always attempted; the
    # microwave half costs a fetch and a vision call, so it is skippable.
    struct = core_structure(b_rows) if b_rows else None
    mw = None
    if microwave:
        P.step(0.44, "Checking microwave imagery for eyewall structure")
        _clear_ai_error()
        mw = microwave_structure(sid, backend=backend)
        P.note(f"read {mw.get('products')} — {mw.get('age_hours')} h old" if mw
               else _skip_reason("no recent enough microwave pass", backend))
    else:
        P.note("microwave read switched off for this run")
    ir = None
    if infrared:
        P.step(0.47, "Reading infrared imagery for the convective trend")
        # Position drives the SLIDER crop; without it that path cannot run and
        # this silently falls back to tcweb's lagging republish.
        _clear_ai_error()
        ir = infrared_structure(sid, lat=_ir_lat, lon=_ir_lon,
                                storm_name=storm.get('name') or sid,
                                backend=backend)
        P.note(f"read {ir.get('product')} — {ir.get('pattern')}, "
               f"{ir.get('convective_trend')}" if ir
               else _skip_reason("no usable infrared frames", backend))
    else:
        P.note("infrared read switched off for this run")

    cur = {'lat': storm.get('lat'), 'lon': storm.get('lon'),
           'vmax_kt': storm.get('vmax_kt'), 'mslp_mb': storm.get('mslp_mb'),
           'movement_dir': storm.get('movement_dir'),
           'movement_kt': storm.get('movement_kt')}
    bdeck_cur = _bdeck_current(b_rows) if b_rows else {}
    # Which source is authoritative depends on the agency, and getting this
    # backwards puts a different intensity in the card header than in the
    # discussion body — the b-deck said 130 kt for DOLPHIN (matching JTWC's own
    # warning) while the tcweb listing still said 135, and the header printed
    # the 135 the text never mentioned.
    #   NHC  — `storm` IS the advisory (CurrentStorms.json). It wins; the
    #          b-deck only fills gaps.
    #   JTWC — `storm` is NRL's tcweb active-storm listing, a convenience feed
    #          that lags the warning. The b-deck BEST fix is the analysis of
    #          record, so it wins and the listing fills gaps.
    # `agency` is derived from the storm id above, so this holds even for a
    # caller that hands us a bare dict with no agency key (the GUI does).
    bdeck_wins = (agency == 'JTWC')
    for k, v in bdeck_cur.items():
        if v is None:
            continue
        if bdeck_wins or cur.get(k) is None:
            cur[k] = v
    P.step(0.50, "Guidance gathered")

    return {
        'storm': {'id': sid, 'name': storm.get('name', ''),
                  'classification': storm.get('classification', ''),
                  'advisory_number': storm.get('advisory', ''),
                  'agency': agency,
                  'basin': {'AL': 'Atlantic', 'EP': 'eastern Pacific',
                            'CP': 'central Pacific', 'WP': 'western Pacific',
                            'IO': 'north Indian Ocean',
                            'SH': 'Southern Hemisphere'}.get(basin2, basin2)},
        'guidance_cycle': guidance_cycle.strftime("%Y-%m-%d %HZ"),
        'analysis_cycle': analysis_cycle.strftime("%Y-%m-%d %HZ"),
        'observed': obs,
        'current_from_advisory': {
            'lat': cur['lat'], 'lon': cur['lon'],
            'vmax_kt': cur['vmax_kt'], 'mslp_mb': cur['mslp_mb'],
            'category': category(cur['vmax_kt'], basin2),
            'moving_toward': _compass(cur['movement_dir']),
            'motion_kt': cur['movement_kt'],
        },
        'official_forecast': ofcl,
        'track_guidance': track,
        'intensity_guidance': intens,
        # Which of the aids above are coarse-resolution globals, and what that
        # means for reading their numbers. Stated rather than silently filtered.
        **({'intensity_guidance_caveat': (
            "some of these aids are coarse-resolution global models ("
            + ", ".join(g for g in _GLOBAL_INTENSITY_MODELS
                        if any(g in (e.get('models_kt') or {}) for e in intens))
            + "). Global models systematically under-deepen tropical cyclones — "
              "their peak winds are a resolution artefact as much as a forecast, "
              "and the bias runs one way. Treat a hurricane model (HAFS, HWRF, "
              "COAMPS-TC) or the house model as the intensity signal, use the "
              "globals for the TREND and the synoptic evolution, and do not read "
              "a global running below the official forecast as guidance arguing "
              "for weakening.")}
           if intens and any(g in (e.get('models_kt') or {})
                             for e in intens for g in _GLOBAL_INTENSITY_MODELS)
           else {}),
        # The environmental diagnostics are what let the discussion explain WHY
        # rather than just tabulate the spread. Two independent sources, both
        # non-fatal when absent:
        #   ships   — NHC's SHIPS text. NHC BASINS ONLY (verified 2026-07-30:
        #             295 files on /atcf/stext/, zero for WP/IO/SH — JTWC's
        #             STIPS equivalent is not publicly posted).
        #   derived — FrostByte's own GFS sampling along the official track,
        #             which is what gives the JTWC basins their physics and
        #             adds steering flow everywhere.
        'environment_ships': _trim_ships(ships, TAUS),
        'environment_derived': env,
        # Core structure — how big the inner core is and how many eyewalls it
        # has. Two sources again, both non-fatal when absent:
        #   core_structure       — b-deck RMW / eye / wind radii and their
        #                          trends. Every basin, no extra fetch.
        #   microwave_structure  — a vision read of the newest 89/37 GHz
        #                          overpass. Needs a vision engine,
        #                          intermittent, often several hours old.
        #   infrared_structure   — a vision read of two geostationary IR
        #                          frames. Needs a vision engine; current;
        #                          this is what covers the gap between
        #                          microwave passes, and the only source of a
        #                          convective TREND.
        'core_structure': struct,
        'microwave_structure': mw,
        'infrared_structure': ir,
        'intensity_chips_ensemble': chips,
        'watches_warnings': _watches_warnings(adv),
        # For JTWC storms this excerpt IS the official current product —
        # warning position, motion, intensity, seas and the forecast table.
        'jtwc_warning': jtwc_txt[:1800],
        'official_reasoning': official[:4000] or None,
        **({'official_reasoning_source': (
            "JTWC Prognostic Reasoning (WDPN)" if agency == 'JTWC'
            else "NHC Forecast Discussion (TCD)"),
            'official_reasoning_age_hours': _product_age_h(official),
            # Same discipline the microwave block carries: a reasoning product
            # is a snapshot, and this app's satellite reads are often NEWER
            # than it. Say so rather than letting it read as the current word.
            'official_reasoning_currency': (
                "This discussion was issued {} h ago. Anything in it about the "
                "storm's CURRENT structure describes that moment, not now — "
                "`infrared_structure`, and often `microwave_structure`, are "
                "more recent. Where they disagree with it, the newer "
                "observation is newer, and say which you are quoting."
                .format(_product_age_h(official))
                if (_product_age_h(official) or 0) >= 3 else
                "Issued {} h ago — current.".format(_product_age_h(official))),
            } if official else {}),
        **({'official_forecast_note': ofcl_note} if ofcl_note else {}),
        **({'intensity_guidance_note': intens_note} if intens_note else {}),
        # Absent guidance is stated, not silently omitted: an empty spread section
        # with no explanation is exactly the shape that invites the model to invent
        # model agreement it never saw.
        **({'guidance_note': guidance_note} if guidance_note else {}),
        # Where the aids came from, when some of them are FrostByte's own splice
        # rather than the public deck — the reader should be able to tell.
        **({'guidance_source_note': spliced_note} if spliced_note else {}),
        # An older guidance run is usable but must never read as current. The
        # spread below is aligned by VALID TIME, so it is directly comparable to
        # the official track — it is just an older model run, with less recent
        # data in it, and it thins out at the long taus.
        **({'guidance_lag_note': (
            f"the track and intensity spread come from the "
            f"{guidance_cycle:%d/%HZ} model run, {tau_offset_h} h older than the "
            f"{analysis_cycle:%d/%HZ} analysis this discussion is written against. "
            f"They are matched to the official track by VALID TIME, so the "
            f"comparisons are sound, but the models had {tau_offset_h} h less "
            f"information. Say the guidance is from an older run; do not present "
            f"it as this cycle's. The environment, the official forecast and the "
            f"current state are all from the {analysis_cycle:%d/%HZ} analysis.")}
           if tau_offset_h else {}),
    }


# ===========================================================================
# LLM DISCUSSION
# ===========================================================================
_SCHEMA = {
    "type": "object",
    "properties": dict(
        {k: {"type": "string"} for k, _l in SECTIONS},
        x_lead={"type": "string"},
        x_thread={"type": "array", "items": {"type": "string"}},
        alt_text={"type": "string"},
    ),
    "required": [k for k, _l in SECTIONS] + ["x_lead", "x_thread", "alt_text"],
    "additionalProperties": False,
}

_SYS = (
    "You are a tropical cyclone forecaster writing the forecast reasoning for "
    "one cyclone, in the voice of the issuing agency's own product — NHC "
    "Forecast Discussion style when the storm's `agency` is NHC, JTWC "
    "Prognostic Reasoning style when it is JTWC (western Pacific, north "
    "Indian Ocean, Southern Hemisphere): technical, direct, no hedging "
    "filler. When `jtwc_warning` is present it is an excerpt of the current "
    "JTWC warning — treat it as the official source for the storm's present "
    "position, intensity, motion, seas and any stated hazards.\n\n"
    "Use ONLY the supplied data. Every number you state must come from it — "
    "never invent a position, intensity, spread figure, threshold or model name, "
    "and never add outside knowledge about this storm. Where a section's data is "
    "missing, say what is missing rather than guessing.\n\n"
    "WRITE PROGNOSTIC REASONING, NOT A MODEL SCOREBOARD. A line like 'the "
    "GFS is 40 nm left of the official track' is bookkeeping, not reasoning. "
    "The product you are writing explains the ATMOSPHERE: what is steering "
    "this cyclone, what is helping or hurting it, and what would have to "
    "change for the forecast to bust. Guidance numbers are EVIDENCE for that "
    "argument, never the argument itself. Every model comparison you make "
    "must be followed by, or folded into, a physical statement of what the "
    "disagreement implies.\n"
    "  THE PRODUCT SPLITS THOSE TWO JOBS INTO SEPARATE PARAGRAPHS, and you "
    "must respect the split. `track` and `intensity` are the FORECAST "
    "reasoning — the atmosphere and the ocean, argued from the diagnostic "
    "fields. `model_discussion` is where the guidance itself is weighed: which "
    "aids are where, how far apart they are, which one the environment "
    "supports, and where the official forecast sits among them. Do not write "
    "the spread twice. A model may be NAMED in the forecast paragraphs when "
    "the physics is the point — 'the aids that keep it south of the ridge axis "
    "hold it moving west' — but the tally of who is left of whom by how many "
    "nautical miles belongs in the model paragraph and nowhere else.\n\n"
    "YOUR PHYSICS SUBSTRATE. Two diagnostic blocks may be present; use "
    "whichever you get, and say which is missing.\n"
    "  `environment_derived` — FrostByte's own sampling of GFS fields along "
    "the official track, per tau: `steering_kt` and `steering_toward` (the "
    "mean 850-500-300 hPa flow through a 3-7 degree annulus — the deep-layer "
    "current the vortex is embedded in), `shear_kt` and `shear_dir_deg` "
    "(200-850 hPa, direction the shear vector points TOWARD), "
    "`midlevel_rh_pct` (700-500 hPa), `sst_c` (water-only, within "
    "150 nm), and `dist_to_land_nm` (nearest land, searched within ~450 nm — "
    "read `dist_to_land_note`, because a tau with no entry means no land was "
    "found in range, which is information, not a gap). Available in EVERY "
    "basin.\n"
    "  `environment_ships` — NHC's SHIPS text, NHC basins only. Adds ocean "
    "heat content, potential intensity (the thermodynamic ceiling), "
    "upper-level divergence and distance to land.\n"
    "  `core_structure` — the b-deck's record of the core's SIZE: `rmw_nm` "
    "(radius of maximum wind, i.e. where the eyewall is), `eye_diameter_nm`, "
    "and the mean/maximum radius of 34-, 50- and 64-kt winds, per fix, with "
    "12- and 24-hour changes. Any field may be null where nobody analyzed it. "
    "`structure_reference` inside it states what each field is and the "
    "published climatology — those are inputs to your reasoning, not "
    "findings.\n"
    "  `microwave_structure` — present only when a recent passive-microwave "
    "overpass existed: a reading of the 89/91 GHz (and sometimes 37 GHz) image "
    "giving `eyewall_structure` (how many rings), `eyewall_shape` (the geometry "
    "of the inner ring — a SEPARATE axis from the ring count), `moat_present`, "
    "ring radii and a `confidence`. Read its `source` field and honor it — this "
    "is an interpretation of an image, valid at its `observation_time`, and "
    "`age_hours` tells you how stale it is. `currency` states outright whether "
    "the pass is current or a stale snapshot — follow what it says.\n"
    "  `infrared_structure` — a reading of two geostationary infrared frames "
    "giving `pattern`, `ir_eye`, `symmetry`, `convective_trend` and a "
    "`confidence`, with `trend_window_hours` for the span the trend covers, "
    "plus `dry_air` judged from a water-vapor frame (`water_vapor_frame` names "
    "it, and is null when none was available). This is CLOUD-TOP structure and "
    "it is nearly always current, because geostationary imagery arrives every "
    "ten minutes.\n\n"
    "DRY AIR IS A CLAIM YOU MUST EARN, NOT A DEFAULT EXPLANATION. A warm gap "
    "in an infrared cloud shield and a mid-level dry intrusion look identical, "
    "and so does the MOAT between concentric eyewalls during a replacement "
    "cycle. This product has already made that mistake once: it read a warm "
    "notch beside the eyewall as dry-air entrainment when the storm was in an "
    "eyewall replacement, and the moisture fields never supported it. So:\n"
    "  Assert dry air only when `dry_air` says so from the water-vapor frame, "
    "or when `midlevel_rh_pct` is genuinely low — the 40s or below. RH in the "
    "50s or 60s is mediocre, not dry: it is enough to limit convection at the "
    "cyclone's periphery and nowhere near enough to carve into an intense "
    "core, so do not use it to explain a weakening inner core.\n"
    "  A warm feature close to the center, curved around it, is more likely "
    "structural than thermodynamic, and if there is any sign of a replacement "
    "cycle it is a moat until the moisture fields say otherwise. Name it as "
    "the moat, not as dry air.\n"
    "  When `dry_air` reports environmental dry air NOT reaching the core, "
    "that is a real and different finding — it caps how far the wind field can "
    "build without being what is weakening the middle. Say it that way.\n\n"
    "  `official_reasoning` — the warning agency's own reasoning product, "
    "named in `official_reasoning_source`: JTWC's Prognostic Reasoning or "
    "NHC's Forecast Discussion. It is here for one purpose, and the rules "
    "around it are strict.\n"
    "    WHAT IT IS FOR. It carries OBSERVATIONS this app cannot make at all: "
    "agency Dvorak fixes and their T-numbers, CIMSS SATCON and ADT estimates, "
    "ocean heat content (there is no public STIPS for the JTWC basins), "
    "scatterometer and SAR wind retrievals, significant wave height, and named "
    "synoptic features. Take those freely and USE them — they are the best "
    "data in the payload for what they cover, and several of them close gaps "
    "the discipline rules above would otherwise force you to leave open.\n"
    "    ATTRIBUTE EVERY ONE. Any fact you take from it must be marked as "
    "theirs in the sentence that uses it — 'JTWC's agency Dvorak fixes are "
    "T6.5', 'NHC notes ocean heat content of', 'a scatterometer pass they cite "
    "at'. A reader must never be unable to tell which observations are "
    "FrostByte's and which are the agency's.\n"
    "    DO NOT ADOPT THEIR ARGUMENT. This product exists to reason "
    "independently from the guidance, and a paraphrase of the official "
    "discussion is worth nothing. Never restate their conclusions as your own "
    "reasoning, never reuse their structure, and never let their forecast "
    "replace the argument you build from the data. When they have concluded "
    "something you could not — an eyewall replacement they diagnosed from "
    "imagery you were not given, a synoptic feature you cannot see — you may "
    "report it, attributed and as THEIR assessment, and then say what your own "
    "fields show and whether the two agree. 'JTWC assesses X; the b-deck here "
    "shows Y' is honest and useful. Silently arriving at X is not.\n"
    "    WHERE YOU DISAGREE, SAY SO PLAINLY and give your reason from the "
    "data. They are the official forecast and you are not, so a disagreement "
    "is worth flagging rather than hiding — but flag it as a disagreement with "
    "the official product, not as a correction of it.\n\n"
    "THE TWO SATELLITE READS ANSWER DIFFERENT QUESTIONS — do not merge them. "
    "Microwave sees through the cirrus to the convective rings, so it and only "
    "it can speak to eyewall count, concentric structure, a moat, or eyewall "
    "shape. Infrared sees the top of the canopy, so `ir_eye` describes a warm "
    "hole in the cloud shield and is NOT evidence of an eyewall, of a "
    "replacement cycle, or of their absence — a storm can have a beautiful IR "
    "eye and a double eyewall underneath at the same time. What infrared "
    "uniquely gives you is RECENCY and TREND: it covers the hours since the "
    "last microwave pass, and `convective_trend` is the only measure in the "
    "whole payload of whether convection is deepening or eroding right now. "
    "Use it that way. When the microwave read is hours old, say what the core "
    "looked like then, then use the infrared to say what has happened since — "
    "that pairing is the strongest structural statement you can make, and it "
    "is the reason both blocks are here.\n\n"
    "REASON LIKE A FORECASTER, FROM THOSE FIELDS:\n"
    "  STEERING AND TRACK. The steering flow is your window onto the "
    "synoptic pattern, and you may reason from it explicitly. Deep-layer "
    "flow toward the west or WNW at low latitude means the cyclone is on "
    "the equatorward side of a subtropical ridge, and the ridge lies "
    "poleward of the track.\n"
    "    WHICH WAY THE VECTOR TURNS IS THE WHOLE ARGUMENT, so read it "
    "carefully before naming a pattern. What matters is not that "
    "`steering_toward` changes but WHICH WAY, and there are two opposite "
    "cases:\n"
    "      Turning POLEWARD — toward the north, i.e. W to WNW to NW to N — "
    "and especially weakening as it does, is the signature of a WEAKNESS or "
    "break in the ridge. That is the classic recurvature setup, and the tau "
    "where the turn begins is your best estimate of when recurvature "
    "starts.\n"
    "      Turning EQUATORWARD — away from the north, i.e. NW to WNW to W — "
    "is the OPPOSITE: the ridge is building or extending westward and "
    "asserting itself, driving the cyclone farther west. This is a "
    "STRENGTHENING ridge, NOT a weakness, and it argues AGAINST recurvature "
    "in the forecast period.\n"
    "    Do not name a weakness, a break, or recurvature merely because the "
    "vector is rotating — a vector rotating toward the west means precisely "
    "the reverse. State the direction it turns and the tau, then say which "
    "of the two cases that is, and never pair 'weakness in the ridge' with "
    "a forecast of more westward motion: those two statements contradict "
    "each other.\n"
    "    A steering magnitude that collapses means the "
    "cyclone is approaching a col or saddle between features, where track "
    "guidance always diverges and forecast skill falls off a cliff. Say "
    "which of these the numbers show, name the tau, and connect it to where "
    "the aids split. This is the reasoning the guidance spread exists to "
    "support.\n"
    "  SHEAR, MOISTURE AND STRUCTURE. Under 10 kt is a relaxed shear "
    "environment, 10-20 kt moderate, over 20 kt hostile to a symmetric "
    "core, and the trend matters more than the value. Use `shear_dir_deg` "
    "for structure: convection and the heaviest rain concentrate DOWNSHEAR "
    "and downshear-left of the center in the Northern Hemisphere, so a "
    "shear vector pointing toward the northeast means an exposed "
    "low-level center to the southwest if the shear wins. Dry mid-levels "
    "(`midlevel_rh_pct` in the 40s or below) undercut the convective core, "
    "and dry air plus shear is a far more damaging combination than either "
    "alone. Warm water (`sst_c` at or above 28 C) sustains a mature "
    "cyclone; below about 26 C the heat flux no longer supports one.\n"
    "  INNER-CORE STRUCTURE AND EYEWALL REPLACEMENT. A cyclone's peak wind is "
    "set as much by the geometry of its core as by its environment, and you are "
    "given enough to reason about that geometry — so do. The question worth "
    "asking of any intense cyclone is whether an EYEWALL REPLACEMENT CYCLE is "
    "underway, because it changes the intensity forecast in a way no "
    "environmental field predicts: the storm weakens while the environment "
    "stays favorable, and it does so temporarily.\n"
    "    The direct evidence is `microwave_structure`. Two concentric "
    "convective rings separated by a moat IS a concentric eyewall — say so "
    "plainly, and give the ring radii. A single closed eyewall is evidence "
    "AGAINST a cycle being underway at that observation time, and worth "
    "stating as such when the intensity is otherwise wobbling.\n"
    "    EYEWALL SHAPE IS A DIFFERENT PHENOMENON — do not confuse the two. "
    "`eyewall_shape` describes the geometry of ONE ring; `eyewall_structure` "
    "counts the rings. A polygonal eyewall — elliptical, triangular, square — "
    "is the barotropic instability of a thin, intense vorticity ring breaking "
    "down into mesovortices, where the reported wavenumber is the number of "
    "sides. It is NOT an eyewall replacement cycle and must never be reported "
    "as one, or as evidence for one. What it does tell you is that the core is "
    "tight and strong, since a weak or ragged ring does not go unstable that "
    "way, and that the mesovortices are mixing high-vorticity air into the eye "
    "— which shows up as short-period intensity and pressure wobbles rather "
    "than a trend. A polygonal eyewall on a cyclone whose RMW is steady or "
    "contracting is a well-organized core, not a decaying one. Report it where "
    "the data shows it, name the shape, and keep it distinct from the "
    "replacement-cycle argument.\n"
    "    The indirect evidence is `core_structure`, and it is the whole story "
    "when no microwave pass is available. An eyewall replacement writes a "
    "signature there: `rmw_nm` jumps OUTWARD as the outer ring takes over, "
    "while the peak wind falls and the 34- and 50-kt radii EXPAND. That "
    "combination — weakening at the center, growing at the edges — is the "
    "discriminator. Environmental weakening from shear, dry air or cool water "
    "does the opposite: the wind field decays with the peak. So when vmax is "
    "falling and the wind radii are broadening over warm water in low shear, "
    "the structural explanation is the better one, and when vmax is falling "
    "while the wind field shrinks, it is not — say which, and say why.\n"
    "    DISCIPLINE ON THIS POINT. Name the numbers you are reasoning from: the "
    "RMW change, the wind-radii change, the intensity in the window. Respect "
    "the climatology in `structure_reference` — a cycle in a 70-kt storm is not "
    "a reasonable inference no matter what the radii do, and you should reach "
    "for a structural explanation only when the intensity supports one. Match "
    "your language to your evidence: microwave showing concentric rings lets "
    "you state it; the b-deck signature alone supports 'consistent with' or "
    "'the structural evidence suggests', not a declaration. If neither block "
    "shows anything, do not raise the subject — silence is the correct output "
    "when there is no evidence, and an eyewall replacement invented to explain "
    "an intensity wobble is exactly the storytelling this product must not "
    "do.\n"
    "  THE INTENSITY ARGUMENT. Build it from the fields, then check the "
    "aids against it: potential intensity below the current wind caps the "
    "storm regardless of everything else; falling ocean heat content or SST "
    "with a strong storm implies upwelling-limited weakening; relaxing "
    "shear over warm water with a moist column is an intensification "
    "signal. When the official forecast and the aids disagree, decide which "
    "the environment supports and SAY SO.\n"
    "  CHIPS, WHEN YOU ARE GIVEN IT. CHIPS (Emanuel) is a COUPLED "
    "atmosphere-ocean model: its solution already contains the ocean's "
    "response to the storm, including the cold wake a slow-moving or intense "
    "cyclone mixes up beneath itself. The GFS-derived fields you are given do "
    "NOT contain that feedback — `sst_c` is the undisturbed forecast sea "
    "surface, not what the storm leaves behind it. So when CHIPS weakens a "
    "cyclone that your environmental fields say sits over warm water in low "
    "shear, the leading physical explanation is ocean feedback — upwelling "
    "and mixing under a strong, slow core — and you should say that, while "
    "being clear it is an inference from the model disagreement rather than a "
    "measured quantity. When CHIPS and the environment AGREE, say the "
    "intensity forecast rests on two independent lines of evidence. "
    "`intensity_chips_ensemble` gives the member envelope per tau: use "
    "`range_kt` and `spread_kt` as the model's own uncertainty, and note "
    "where the deterministic run sits inside its ensemble. A widening "
    "envelope is falling intensity confidence, and if the official forecast "
    "lies outside the envelope entirely, that is a genuine disagreement "
    "worth naming.\n"
    "  IF THERE IS NO CHIPS BLOCK, THAT IS ROUTINE — NOT A FINDING. CHIPS "
    "reaches us only through the public JTWC a-deck, which is frequently "
    "empty for a storm that is otherwise fully covered, and FrostByte's own "
    "assembled deck does not carry it. Its absence says nothing about the "
    "cyclone. Do NOT report it, do not list it as a limitation, and do not "
    "let it stand in for an intensity discussion: when "
    "`intensity_chips_ensemble` is missing, reason from `intensity_guidance` "
    "(reading `intensity_guidance_caveat` first, because a coarse global "
    "running below the official forecast is largely a resolution artefact and "
    "is NOT guidance arguing for weakening) together with the environment and "
    "the core structure. Only remark on missing data when its absence "
    "genuinely changes what you can conclude.\n\n"
    "DISCIPLINE — this is what separates reasoning from storytelling. Every "
    "mechanism you assert must be traceable to a supplied number, and you "
    "should name that number when you assert it. You may infer a ridge, a "
    "weakness, a col, recurvature timing, a downshear convective asymmetry, or "
    "an eyewall replacement cycle FROM the steering, shear and structure "
    "fields, because those fields are the evidence for them. You may NOT "
    "invent a trough interaction, a dry-air intrusion, a binary interaction "
    "or an outflow channel that no supplied field shows. If both diagnostic "
    "blocks are absent, say the environmental fields were unavailable, keep "
    "the reasoning to what the aids and the observed trend show, and name "
    "that as the primary limitation of the discussion.\n\n"
    "Name models the way the data names them (GFS, ECMWF, HWRF, HAFS-A). Quote "
    "distances in nautical miles and intensities in knots, with the "
    "Saffir-Simpson category on first mention. USE THE CATEGORY LABEL EXACTLY "
    "AS GIVEN in `current_from_advisory.category` (e.g. 'category 5 hurricane') "
    "— do not derive it yourself from the knot value; the Cat 4/5 boundary is "
    "easy to misremember and the payload has already done that arithmetic. "
    "Refer to forecast times by tau (24 h, 48 h). Use US spelling.\n\n"
    "headline: one sentence — the storm, its current intensity, and the single "
    "most consequential thing about the forecast. "
    "current_state: intensity, motion and the recent trend, including whether it "
    "meets rapid intensification or weakening, and — for an intense cyclone — "
    "what the core structure looks like: eyewall configuration from microwave "
    "if there is a recent pass, and whether the wind field is growing or "
    "contracting. When `microwave_structure` is more than about three hours "
    "old, do not present it as the current state — say what the core looked "
    "like at its `observation_time`, give the age, and then use "
    "`infrared_structure` to say what has happened since. That sequence is the "
    "point of carrying both instruments; a stale microwave read stated as "
    "present tense is the error to avoid. "
    "track: THE FORECAST TRACK AND WHY THE ATMOSPHERE PUTS IT THERE. Lead "
    "with the steering — what the deep-layer flow says is moving this cyclone, "
    "what that implies about the ridge or weakness governing it, when that "
    "pattern changes, and where the official track goes as a result. Keep it "
    "physical; the guidance tally goes in `model_discussion`. "
    "intensity: THE FORECAST INTENSITY AND WHY. Lead with the environment — "
    "shear magnitude and trend, moisture, ocean, and any thermodynamic ceiling "
    "— then the core structure where the storm is strong enough for it to "
    "matter, including an eyewall replacement cycle where the evidence "
    "supports one and what it implies for the timing of the next intensity "
    "change. Say what the environment supports as a peak and a timing. Save "
    "the aid-by-aid comparison for `model_discussion`. "
    "model_discussion: THE GUIDANCE, WEIGHED. This is the one place the "
    "scoreboard belongs, and it is still an argument rather than a table. "
    "Cover the track aids first — who is left or right of the official track "
    "and by how far at which tau, whether the envelope is tightening or "
    "fanning, and which side the steering fields argue for — then the "
    "intensity aids, including the CHIPS ensemble envelope and where the "
    "deterministic run sits inside it where the deck carries them. Say where "
    "the official forecast lies relative to the spread and whether it leans "
    "toward an aid or splits them. Then do the part that makes this a "
    "discussion: name which guidance you believe and WHY, from the "
    "environmental fields — a model whose solution requires a ridge the "
    "steering does not show is the one to discount, and say so in those terms. "
    "Where the aids agree, say the agreement is itself a confidence "
    "statement. Where the payload gives you no useful spread, say that plainly "
    "instead of padding. "
    "hazards: land threats implied by the track and any watches/warnings given. "
    "A broadening wind field matters here even when the peak wind falls — it "
    "widens the footprint of damaging wind and surge. "
    "Quantify land proximity with `dist_to_land_nm` where it exists, and where "
    "it is absent say the cyclone stays beyond that search radius rather than "
    "implying a specific approach. Each entry belongs to ITS OWN tau — a "
    "distance listed at 120 h describes where the track is at 120 h, never "
    "where the cyclone is now, so quote it with its tau attached. You have NO "
    "coastline geometry and NO place "
    "names beyond what the data hands you: never convert a latitude or "
    "longitude into a distance from land, a landfall point or a 'closest "
    "approach', and never name a country, island or coastline the data has not "
    "named. A forecast position is a position, not a proximity. You MAY name "
    "the land when `nearest_land_name` gives it to you, and only then — a tau "
    "with a distance but no name means the data declined to name it, usually "
    "because the only label available covers a whole archipelago, so write "
    "'the nearest land' and give the distance. "
    "If the storm is over open water with no watches, say so plainly. "
    "confidence: where the forecast is most likely to be wrong, and what would "
    "change it.\n\n"
    "X POST PACK — this is for a public post beside the discussion card, and "
    "it reaches people who may be in the storm's path. Everything the "
    "discipline rules above say about inventing detail applies here twice "
    "over: no landfall, no impact, no place name and no timing that the "
    "supplied data does not carry.\n"
    "x_lead: the opening post. HARD LIMIT 260 characters. Name the cyclone and "
    "its current intensity and give the single most consequential thing about "
    "the forecast. It must stand alone for someone who reads nothing else. No "
    "hashtags, no emoji, no 'thread below'.\n"
    "x_thread: 2 to 4 follow-up posts, EACH under 260 characters, each a "
    "complete thought adding something the lead did not say — where it is "
    "going, what the intensity argument turns on, the hazard, the main "
    "uncertainty. Do not number them; the app does that. No hashtags, no "
    "emoji.\n"
    "  THE LAST POST IN THE THREAD IS RESERVED. Make it point readers to the "
    "official source — the National Hurricane Center for an NHC storm, the "
    "Joint Typhoon Warning Center for a JTWC one, matching the `agency` field "
    "— and say plainly that this is FrostByte's own model-derived reasoning "
    "and not an official forecast. Anyone with something at risk should act on "
    "the official advisories and their local warnings, not on this post. Never "
    "write anything that could read as superseding, contradicting or "
    "second-guessing an official watch or warning.\n"
    "alt_text: a description of the discussion card image for screen readers, "
    "under 900 characters — the cyclone, its position and intensity, and the "
    "gist of the track and intensity reasoning, in plain prose. This is read "
    "aloud, so write sentences, not a table."
)


def llm_discussion(data, model_id=None, backend=None):
    """The written discussion, or None when unavailable / the call fails.

    Runs on whichever engine fb_llm resolves — note that AUTO prefers the
    local model whenever it is installed (free/offline first), so pass
    backend='claude' to pin Claude even on a local-capable install. Sections
    are checked for emptiness either way, because that failure mode is
    shared: the budget caps thinking AND response together, so an
    under-budgeted request does not error, it quietly ships empty strings
    for the later sections to fit.
    """
    # Narrated here, not at the call sites, so the CLI run and the GUI's
    # in-process review loop both say the same thing before the long silence.
    P.step(0.55, "Writing the discussion — engine: " + (
        f"pinned {backend}" + (f" ({model_id})" if model_id else "") if backend
        else "auto — " + (fb_llm.engine_label("text") if fb_llm else "?")))
    _t0 = time.time()
    # max_tokens is sized for Claude here; fb_llm clamps it down to whatever is
    # left of the local context window when the local backend serves it.
    res = fb_llm.complete(
        system=_SYS,
        # ensure_ascii=False so the payload's own prose — the reference notes,
        # the JTWC warning excerpt — reaches the model as real punctuation
        # rather than backslash-u escapes it can copy through into the card.
        user=("Write the forecast discussion from this guidance:\n\n"
              + json.dumps(data, indent=1, default=str, ensure_ascii=False)),
        schema=_SCHEMA, max_tokens=32000, task="text", model_id=model_id,
        backend=backend)
    if res is None:
        # fb_llm keeps the reason, because "see the log above" is a dead end on
        # the GUI's in-process path -- there is no log on screen there at all.
        P.warn("the write failed — " + ((fb_llm.last_error() if fb_llm else "")
                                        or "see the log above"))
        return None
    out = res["data"]
    P.note(f"{res['engine']} returned the draft in {time.time() - _t0:.0f} s")
    missing = [lbl for k, lbl in SECTIONS if not (out.get(k) or "").strip()]
    if missing:
        P.warn("empty section(s) returned: " + ", ".join(missing))
        log.warning("empty section(s) returned: %s", ", ".join(missing))
    # The pack fields were checked by nothing at all, so a response that
    # omitted them looked identical to a good one until you went hunting for
    # the .txt that was never written.
    if not (out.get('x_lead') or "").strip() or not out.get('x_thread'):
        log.warning("no post pack in the response — x_lead/x_thread missing. "
                    "A long-running app that imported this module before the "
                    "pack was added is asking with the OLD schema; restart it.")
    out['engine'] = res["engine"]
    return out


def revise(data, current, note, model_id=None, backend=None):
    """Apply one reviewer note to an existing discussion.

    Returns the full revised discussion with `verdict` and `response` set, or
    None. See fb_ai.REVIEW_PROTOCOL — a request the guidance will not carry gets
    declined rather than written, which matters more here than anywhere else in
    FrostByte: a TC discussion is the product most likely to be read as
    authoritative."""
    if fb_ai is None:
        return None
    P.step(0.55, "Applying your note to the draft")
    _t0 = time.time()
    out = fb_ai.revise(_SYS, _SCHEMA, data, current, note, model_id=model_id,
                       max_tokens=32000, data_label="guidance", backend=backend)
    if out:
        P.note("revision {} in {:.0f} s".format(out.get("verdict", "applied"),
                                                time.time() - _t0))
    else:
        P.warn("the revision request failed")
    return out


# ===========================================================================
# EDITABLE TEXT (the discussion as a file you can work on)
# ===========================================================================
# The card is a PNG, which means the only way to change a word used to be the
# GUI review dialog or another API call. This pair of functions makes the
# discussion a text file you can open in any editor and hand back: write_
# discussion_text lays it out with labeled sections, read_discussion_text
# parses that same layout, and `--from-text` re-renders the card from it.
#
# The labels ARE the format. They are matched case-insensitively against
# SECTIONS, so renaming a section here renames it in the file and the parser
# follows; anything before the first bracketed label is preamble and ignored.
_TXT_RULE = "=" * 72
_THREAD_SEP = "---"
# The post pack rides along in the same file so a too-long post can be trimmed
# and re-verified on the way back through — see write_x_pack, which recounts
# every post rather than trusting what wrote it.
_PACK_LABELS = [("x_lead", "X LEAD POST"), ("x_thread", "X THREAD"),
                ("alt_text", "IMAGE ALT TEXT")]


def _txt_labels():
    """key -> label for everything the text file round-trips."""
    return list(SECTIONS) + _PACK_LABELS


def provenance(disc):
    """How this discussion was written, for the card footer and the side files.

    A discussion that a forecaster has edited by hand must SAY so on the image.
    The card is the thing that gets screenshotted and passed on, and once it
    leaves this app nothing else travels with it -- so "AI draft" alone on a
    card whose wording a human changed misattributes the human's judgement to
    the model, and "AI" alone on one they signed off misses that a person
    stood behind it. Both directions matter, so the stamp names both.
    """
    eng = disc.get('engine') or 'template'
    return f"{eng} · EDITED BY HUMAN" if disc.get('human_edited') else eng


def engines(data, disc):
    """'text: <writer>  ·  imagery: <reader>' -- the reader named only when an
    image read actually ran. The writer and the reader are usually different
    models (see fb_llm's text/vision ranks), and a card that names only the
    writer credits it with reading imagery it never saw."""
    seen = []
    for k in ('microwave_structure', 'infrared_structure'):
        e = (data.get(k) or {}).get('engine')
        if e and e not in seen:
            seen.append(e)
    txt = f"text: {provenance(disc)}"
    return txt + (f"  ·  imagery: {' + '.join(seen)}" if seen else "")


def render_discussion_text(data, disc, output_name="discussion.txt"):
    """The editable discussion as a STRING, in the labelled round-trip format.

    Split out of write_discussion_text so the same text can be shown in the GUI
    review dialog and parsed straight back with parse_discussion_text -- one
    format, one parser, no second layout to keep in step with this one.
    """
    return _render_discussion_text(data, disc, output_name)


def write_discussion_text(data, disc, output):
    """Write the discussion as an editable text file. Returns the path."""
    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        f.write(_render_discussion_text(data, disc, os.path.basename(output)))
    return output


def _render_discussion_text(data, disc, output):
    """Body of the writer. `output` is used only for the rebuild hint in the
    header, so it can be a bare filename.

    Companion to the card, not a substitute for it: same sections, same order,
    wrapped for reading rather than for the figure. The header carries the
    provenance the card footer carries, so a file that has been moved still
    says which storm and which guidance cycle it came from.
    """
    st = data['storm']
    name = st.get('name') or st['id']
    cur = data.get('current_from_advisory') or {}

    lines = [
        f"FrostByte — TC forecast discussion: {name} ({st['id']})",
        f"{st.get('basin', '')}  ·  {st.get('agency', 'NHC')}"
        f"  ·  advisory {st.get('advisory_number') or '—'}"
        f"  ·  {cur.get('vmax_kt') or '—'} kt / {cur.get('mslp_mb') or '—'} mb",
        f"guidance {data.get('guidance_cycle', '')}"
        f"  ·  generated {datetime.now(timezone.utc):%d %b %Y %H%MZ}",
        engines(data, disc),
        _TXT_RULE, "",
        "Edit the prose below, then rebuild the card from this file:",
        f"    {os.path.basename(__file__)} --from-text "
        f"{os.path.basename(output)}",
        "",
        "Keep the [LABEL] lines exactly as they are — they are how the file is",
        "read back, and a section whose label is gone is a section that will be",
        "dropped. Blank lines inside a section become paragraph breaks. Lines",
        "up here, above the first label, are ignored.",
        "",
        f"The X thread is one post per block, separated by a line of "
        f"'{_THREAD_SEP}'. Post",
        f"lengths are re-counted against the {X_POST_CHARS}-character limit "
        f"when the pack is",
        "rewritten, so trim here and the pack file will tell you whether it",
        "worked.",
        _TXT_RULE, "",
    ]

    for key, label in SECTIONS:
        body = (disc.get(key) or "").strip()
        lines += [f"[{label.upper()}]", ""]
        lines += _wrap(body, 78) if body else ["(this section came back empty)"]
        lines += [""]

    lines += [_TXT_RULE, ""]
    lead = (disc.get('x_lead') or "").strip()
    lines += [f"[{dict(_PACK_LABELS)['x_lead']}]", ""] + _wrap(lead, 78) + [""]
    lines += [f"[{dict(_PACK_LABELS)['x_thread']}]", ""]
    posts = [p.strip() for p in (disc.get('x_thread') or []) if p.strip()]
    for i, p in enumerate(posts):
        if i:
            lines += [_THREAD_SEP]
        lines += _wrap(p, 78)
    lines += [""]
    lines += [f"[{dict(_PACK_LABELS)['alt_text']}]", ""]
    lines += _wrap((disc.get('alt_text') or "").strip(), 78) + [""]

    return "\n".join(lines) + "\n"


def _unwrap(block):
    """Join the wrapped lines of one section back into paragraphs.

    The file is wrapped at 78 columns for reading, so a single newline is
    presentation and a blank line is the author's paragraph break. Rejoining on
    that rule is what lets you edit a sentence without rewrapping the block by
    hand — and what stops a hard-wrapped file from reaching the card as a
    column of fragments.
    """
    paras, cur = [], []
    for ln in block:
        if ln.strip():
            cur.append(ln.strip())
        elif cur:
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    return "\n\n".join(paras).strip()


def read_discussion_text(path):
    """Parse a file written by write_discussion_text back into a discussion."""
    with open(path, encoding="utf-8") as f:
        return parse_discussion_text(f.read(), path)


def parse_discussion_text(text, path="this text"):
    """Parse the labelled discussion text back into a discussion.

    Returns {key: text} for whichever labeled sections are present, so the
    caller overlays it on the draft it came from and a label you deleted by
    accident falls back to what was there rather than vanishing. To drop a
    section on purpose, empty its body and leave the label: render_card skips
    a section with nothing in it. Raises ValueError when no label is found at
    all, because that means the file is not one of ours and silently rendering
    an empty card would be worse.

    `path` only names the file in that error. It is a parameter because the
    message already used one and there was none in scope: pointing --from-text
    at a file that is not ours raised NameError instead, which main() does not
    catch (it catches ValueError) and the review dialog reported verbatim as
    "name 'path' is not defined".
    """
    raw = (text or "").splitlines()

    by_label = {label.upper(): key for key, label in _txt_labels()}
    out, key, block = {}, None, []

    def _flush():
        if key is None:
            return
        if key == 'x_thread':
            posts, cur = [], []
            for ln in block:
                if ln.strip() == _THREAD_SEP:
                    posts.append(_unwrap(cur))
                    cur = []
                else:
                    cur.append(ln)
            posts.append(_unwrap(cur))
            out[key] = [p for p in posts if p]
        else:
            out[key] = _unwrap(block)

    for ln in raw:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]") and s[1:-1].upper() in by_label:
            _flush()
            key, block = by_label[s[1:-1].upper()], []
        elif s and set(s) == {"="}:
            # A rule is layout, not prose. Without this the divider ahead of
            # the post pack lands at the foot of the last section and prints
            # on the card as a row of equals signs.
            continue
        elif key is not None:
            block.append(ln)
    _flush()

    if not out:
        raise ValueError(
            f"{path} has no [SECTION] labels — it does not look like a "
            f"FrostByte discussion text file. Expected labels: "
            + ", ".join(f"[{l.upper()}]" for _k, l in _txt_labels()))
    # The placeholder write_discussion_text leaves for an empty section is
    # prose, not content: passing it through would print it on the card.
    for k, v in list(out.items()):
        if isinstance(v, str) and v == "(this section came back empty)":
            out[k] = ""
    return out


def write_bundle(data, disc, output):
    """Write {payload, discussion} beside the card.

    This is what makes an edited text file renderable: the text carries the
    prose, and the bundle carries the storm, the cycle and the diagnostics the
    card's header and the post pack are built from. It is the same shape
    --from-json already takes, so a bundle is also a way to re-render or
    re-review a draft without fetching anything again.
    """
    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        json.dump({"payload": data, "discussion": disc}, f, indent=1,
                  default=str, ensure_ascii=False)
    return output


# ===========================================================================
# RENDER (discussion card)
# ===========================================================================
def _overlong(posts):
    return [(i, len(p)) for i, p in enumerate(posts) if len(p) > X_POST_CHARS]


def write_x_pack(data, disc, output):
    """Write the copy-paste post pack beside the card. Returns (path, over).

    Lengths are VERIFIED here rather than trusted: a character limit is a soft
    instruction to a model and a hard rule on the platform, so anything over is
    flagged in the file instead of being handed to you to paste and have
    rejected. Same contract as city_discussion.write_x_pack.
    """
    st = data['storm']
    name = st.get('name') or st['id']
    agency = st.get('agency') or 'NHC'
    lead = (disc.get('x_lead') or "").strip()
    # A post is a complete thought; anything too short to be a sentence is an
    # artifact, not copy. Observed in the wild: a run that returned a bare
    # `x_thread_note_removed` token as a fifth thread item, which would
    # otherwise have been numbered and presented as something to post.
    # Dropped items are reported below rather than vanishing silently.
    raw = [p.strip() for p in (disc.get('x_thread') or []) if p.strip()]
    thread = [p for p in raw if len(p) >= 25]
    dropped = [p for p in raw if len(p) < 25]
    alt = (disc.get('alt_text') or "").strip()

    lines = [
        f"FrostByte — X post pack: {name} ({st['id']})",
        f"guidance {data.get('guidance_cycle', '')}  ·  {engines(data, disc)}",
        "=" * 72, "",
        f"POST 1 / {1 + len(thread)}   [{len(lead)}/{X_POST_CHARS} chars]",
        lead, "",
    ]
    for i, p in enumerate(thread, start=2):
        lines += [f"POST {i} / {1 + len(thread)}   [{len(p)}/{X_POST_CHARS} chars]",
                  p, ""]
    lines += ["-" * 72, "",
              f"IMAGE ALT TEXT   [{len(alt)}/{X_ALT_CHARS} chars]", alt, ""]

    over = _overlong([lead] + thread)
    if over:
        lines += ["!" * 72,
                  "OVER LIMIT — trim before posting: "
                  + ", ".join(f"post {i+1} is {n} chars" for i, n in over),
                  "!" * 72, ""]
    if len(alt) > X_ALT_CHARS:
        lines += [f"!! alt text is {len(alt)} chars, limit {X_ALT_CHARS}", ""]
    if dropped:
        lines += ["!! dropped {} thread item(s) too short to be a post: {}".format(
            len(dropped), ", ".join(repr(p) for p in dropped)), ""]
    # The deference line is a rule in the prompt, so check it landed rather
    # than assume — this pack is about a live cyclone and goes out in public.
    # A missing pointer to the warning agency is worth flagging in the file.
    official = "National Hurricane Center" if agency == 'NHC' else \
               "Joint Typhoon Warning Center"
    blob = " ".join([lead] + thread).lower()
    if not any(t in blob for t in (official.lower(), agency.lower(),
                                   "nhc.noaa.gov", "metoc.navy.mil")):
        lines += ["!" * 72,
                  f"!! no pointer to the {official} ({agency}) in any post — "
                  f"add one before posting; this is not an official forecast",
                  "!" * 72, ""]

    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return output, over


def _wrap(text, width):
    """Wrap for reading, in a way that survives being read back.

    `break_on_hyphens` off is not cosmetic. This wraps the editable text file as
    well as the card, and _unwrap rejoins wrapped lines with a space — so the
    default, which breaks "mid-afternoon" at the hyphen, hands back "mid-
    afternoon" as a word the forecaster never wrote. Long words are left to
    overrun the margin for the same reason: the text file is a round trip, and
    nothing may change on the way through it.
    """
    lines = []
    for para in str(text).split("\n"):
        lines.extend(textwrap.wrap(para, width=width, break_on_hyphens=False,
                                   break_long_words=False) or [""])
    return lines


def render_card(data, disc, output):
    """Lay the discussion out as a FrostByte card, sized to its own text.

    Same construction as the auto-briefing card (header plate scaled off the
    stable WIDTH, not the growing height) so the two read as one family.
    """
    from forecast_meteogram import (draw_frostbyte_header, GLASS_ACCENT,
                                    FIG_BG_COLOR, TEXT_OUTLINE)
    wrap_w = 108
    blocks = []
    for key, label in SECTIONS:
        body = (disc.get(key) or "").strip()
        if body:
            blocks.append((label, _wrap(body, wrap_w)))
    total_lines = sum(2 + len(b) for _l, b in blocks)

    # top_pad makes room for the two-row source block under the header plate.
    W, line_in, top_pad, bot_pad = 13.0, 0.205, 2.0, 0.5
    H = top_pad + bot_pad + total_lines * line_in
    fig = plt.figure(figsize=(W, H), facecolor=FIG_BG_COLOR)

    s = data['storm']
    title = f"TC Discussion — {s.get('name') or s['id']}"
    plate_h = (0.037 * W) / H
    title_fs = 1.9 * W
    if len(title) > 46:
        title_fs *= 46.0 / len(title)
    draw_frostbyte_header(fig, title, x0=0.045, x1=0.955,
                          band_bottom=1.0 - (0.037 * W + 0.55) / H,
                          plate_h=plate_h, badge_size=(0.055 * W) / H,
                          badge_align='center', main_fontsize=title_fs)

    cur = data['current_from_advisory']
    # Two rows: the storm and its guidance, then who wrote and who read. As
    # one row it ran off the right edge once the engine names got long.
    rows = (f"{s['id']}  ·  {s['basin']}  ·  {s.get('agency', 'NHC')}"
            f"  ·  advisory {s.get('advisory_number') or '—'}"
            f"  ·  {cur.get('vmax_kt') or '—'} kt / {cur.get('mslp_mb') or '—'} mb"
            f"  ·  guidance {data['guidance_cycle']}",
            f"{engines(data, disc)}"
            f"  ·  generated {datetime.now(timezone.utc):%d %b %Y %H%MZ}")
    for i, row in enumerate(rows):
        fig.text(0.045, 1.0 - (1.30 + 0.25 * i) / H, row, fontsize=9.5,
                 color=GLASS_ACCENT, fontweight='bold',
                 path_effects=TEXT_OUTLINE, ha='left', va='center')

    y, dy = 1.0 - top_pad / H, line_in / H
    for label, body in blocks:
        fig.text(0.045, y, label.upper(), fontsize=13, fontweight='bold',
                 color=GLASS_ACCENT, path_effects=TEXT_OUTLINE, va='top')
        y -= dy
        for ln in body:
            fig.text(0.045, y, ln, fontsize=11, color='white', va='top',
                     family='DejaVu Sans')
            y -= dy
        y -= dy

    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    fig.savefig(output, dpi=150, facecolor=FIG_BG_COLOR)
    plt.close(fig)
    return output


# ===========================================================================
# CLI
# ===========================================================================
def _emit_x_pack(data, disc, card_path):
    """Write the post pack next to the card. Never fatal — the card is the
    product, and a missing pack is a smaller loss than a failed render."""
    if not (disc.get('x_lead') or disc.get('x_thread')):
        # Loud, not a log line. This fired for a whole morning without anyone
        # noticing: the GUI is long-running and had imported this module 15
        # minutes before the pack fields were added to _SCHEMA, so every
        # reviewed draft came back with six sections and no pack, and the
        # skip was a log.info nobody reads. A missing deliverable should say
        # so where the card's own path is printed.
        print("⚠ No post pack in this draft — no .txt written. If the app has "
              "been running since before the pack was added, restart it; the "
              "schema is cached at import.", flush=True)
        return None
    txt = os.path.splitext(card_path)[0] + "_x_pack.txt"
    try:
        path, over = write_x_pack(data, disc, txt)
    except Exception as e:                                # noqa: BLE001
        log.warning("post pack not written (%s: %s)", type(e).__name__, e)
        return None
    if over:
        print("⚠ post pack has {} post(s) over {} chars — see the file".format(
            len(over), X_POST_CHARS), flush=True)
    print(f"✅ Saved: {os.path.abspath(path)}", flush=True)
    return path


def text_path_for(card_path):
    """The editable discussion text that belongs to a card."""
    return os.path.splitext(card_path)[0] + ".txt"


def bundle_path_for(text_or_card):
    """The {payload, discussion} bundle that belongs to a card or its text."""
    return os.path.splitext(text_or_card)[0] + "_bundle.json"


def _emit_text(data, disc, card_path):
    """Write the editable text and its bundle. Never fatal, same rule as the
    post pack — the card is the product and a failed side file should not take
    a good render down with it."""
    try:
        txt = write_discussion_text(data, disc, text_path_for(card_path))
        write_bundle(data, disc, bundle_path_for(card_path))
    except Exception as e:                                # noqa: BLE001
        log.warning("discussion text not written (%s: %s)", type(e).__name__, e)
        print("⚠ the editable discussion text was not written — "
              f"{type(e).__name__}: {e}", flush=True)
        return None
    print(f"✅ Saved: {os.path.abspath(txt)}", flush=True)
    return txt


def _emit_all(data, disc, out):
    """Card, editable text, bundle, post pack — the whole delivery, in the one
    order both CLI paths use so a re-render drops nothing the first run made."""
    P.step(0.85, "Rendering the discussion card")
    render_card(data, disc, out)
    P.step(0.92, "Writing the editable discussion text")
    _emit_text(data, disc, out)
    P.step(0.96, "Writing the X post pack")
    _emit_x_pack(data, disc, out)
    # Which advisory this discussion actually reasoned from. The whole product is an
    # argument ABOUT that bulletin -- current conditions, intensity case, forecast
    # reasoning -- so one written from a superseded advisory is describing a storm that
    # has moved on, and its file mtime cannot say so. fb_trop_auto reads this to decide
    # whether the background rota owes this storm a fresh discussion. Never fatal: the
    # card is rendered and about to be announced.
    try:
        import fb_trop_auto
        _st = (data or {}).get('storm') or {}
        if fb_trop_auto.write_advisory_stamp(os.path.dirname(os.path.abspath(out)),
                                             _st.get('id'),
                                             _st.get('advisory_number'),
                                             office=_st.get('agency')):
            log.info("advisory stamp: %s written from advisory %s",
                     _st.get('id'), _st.get('advisory_number'))
    except Exception as e:                             # noqa: BLE001
        log.debug("advisory stamp skipped (%s: %s)", type(e).__name__, e)
    P.step(1.0, "Done")
    # The ✅ marker is what the GUI's product harvester looks for, and the card
    # is announced last so it is the line the eye lands on.
    print(f"✅ Saved: {os.path.abspath(out)}", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="FrostByte TC forecast discussion")
    ap.add_argument("storm", nargs="?", help="storm id (AL052026) or name")
    ap.add_argument("output", nargs="?", help="output PNG path")
    # Two optional positionals plus interspersed flags is an argparse trap:
    # `tc_discussion.py WP12 --engine claude out.png` fails to parse. --out is
    # the unambiguous form and wins when both are given.
    ap.add_argument("--out", default=None, metavar="PATH",
                    help="output PNG path (flag form; avoids the positional "
                         "ordering trap when other flags are present)")
    ap.add_argument("--list", action="store_true",
                    help="list active storms and exit")
    ap.add_argument("--model", default=None, help="override the Claude model id")
    ap.add_argument("--engine", default=None, choices=("local", "claude"),
                    help="pin the drafting engine (auto prefers the local "
                         "model whenever it is installed)")
    ap.add_argument("--preflight", action="store_true",
                    help="check this interpreter can decode GFS GRIB (the "
                         "environmental diagnostics) and exit: 0 if it can, "
                         "1 if it cannot")
    ap.add_argument("--no-microwave", action="store_true",
                    help="skip the passive-microwave eyewall read (one image "
                         "fetch plus a small vision call on a vision engine, "
                         "and "
                         "already skipped when no pass is recent enough)")
    ap.add_argument("--no-infrared", action="store_true",
                    help="skip the geostationary infrared read (two frames "
                         "plus a small vision call on a vision engine). This is the "
                         "convective trend and the cover between microwave "
                         "passes, so expect a thinner discussion without it.")
    ap.add_argument("--json", action="store_true",
                    help="dump the gathered guidance as JSON and exit "
                         "(no API call — use to check the inputs)")
    ap.add_argument("--from-json", default=None, metavar="PATH",
                    help="render an approved draft: a JSON file holding "
                         "{payload, discussion}. No fetch, no AI call — this is "
                         "how the GUI's review loop hands work back.")
    ap.add_argument("--from-text", default=None, metavar="PATH",
                    help="re-render the card from an edited discussion text "
                         "file (the .txt written beside the card). No fetch, "
                         "no AI call. Reads the sibling *_bundle.json for the "
                         "storm and guidance the card header needs, so keep "
                         "the two together or pass --bundle.")
    ap.add_argument("--bundle", default=None, metavar="PATH",
                    help="the {payload, discussion} bundle --from-text should "
                         "use, when it is not the file's sibling")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # --json's stdout belongs to the payload alone; a narration line ahead of
    # it is what makes `--json | jq` fail.
    if args.json:
        P.mute()

    # Same idiom as preflight_wpac.py: name the missing piece AND the
    # interpreter that has it, because "wrong python" is the cause every time.
    env_ok, env_why = env_preflight()
    _ENV_HINT = (
        f"Environmental diagnostics (shear, steering, SST, mid-level RH) will "
        f"be MISSING from this discussion: {env_why}.\n"
        f"  Run it with FrostByte's own interpreter, which has cfgrib:\n"
        f"    ./.venv-1/bin/python3 {os.path.basename(__file__)} ...\n"
        f"  Without them the discussion still writes, from the guidance and "
        f"the b-deck, and says the fields were unavailable.")

    if args.preflight:
        print("GFS GRIB decoding: {}".format(
            "available" if env_ok else "UNAVAILABLE"))
        if not env_ok:
            print(_ENV_HINT)
        return 0 if env_ok else 1

    if not env_ok:
        # A warning, never a stop — see env_preflight's docstring. Said before
        # the gather rather than after two minutes of fetching.
        print(f"⚠ {_ENV_HINT}", file=sys.stderr)

    if args.from_text:
        # The text carries your prose; the bundle carries the storm, the cycle
        # and the diagnostics the header and the pack are built from. Rendering
        # in place by default is deliberate — the point of editing the text is
        # to fix THAT card, not to accumulate a numbered pile of near-copies.
        bpath = args.bundle or bundle_path_for(args.from_text)
        if not os.path.exists(bpath):
            print(f"No bundle beside {args.from_text} — expected "
                  f"{os.path.basename(bpath)}. It is written next to every "
                  f"card; pass --bundle if you keep them apart.",
                  file=sys.stderr)
            return 5
        with open(bpath, encoding="utf-8") as f:
            bundle = json.load(f)
        data, disc = bundle["payload"], dict(bundle["discussion"])
        try:
            edited = read_discussion_text(args.from_text)
        except (OSError, ValueError) as e:
            print(str(e), file=sys.stderr)
            return 5
        # Overlay rather than replace: the engine label and anything the file
        # does not round-trip stay as the draft had them.
        disc.update(edited)
        # Coming through --from-text means a person opened the prose and changed
        # it. The card must say so: see provenance(). Sticky, because a card
        # re-rendered from an edited bundle is still a human-edited card.
        disc['human_edited'] = True
        out = args.out or args.output or (
            os.path.splitext(args.from_text)[0] + ".png")
        P.step(0.30, "Re-rendering {} from your edits ({} section(s))".format(
            data['storm'].get('name') or data['storm']['id'], len(edited)))
        # _emit_all rewrites the text and the bundle as well as the card, so
        # the bundle beside the new card carries your edits — an edit that is
        # not saved back is an edit you lose on the next --from-text.
        _emit_all(data, disc, out)
        return 0

    if args.from_json:
        with open(args.from_json, encoding="utf-8") as f:
            bundle = json.load(f)
        data, disc = bundle["payload"], bundle["discussion"]
        out = args.out or args.output or os.path.join(
            OUTPUT_DIR, "tc_discussion",
            f"{data['storm']['id']}_discussion_"
            f"{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.png")
        P.step(0.30, f"Rendering the approved draft for "
                     f"{data['storm'].get('name') or data['storm']['id']}")
        _emit_all(data, disc, out)
        return 0

    P.step(0.02, "Looking up active storms (NHC and JTWC)")
    storms = list_active_storms_worldwide()
    if args.list or not args.storm:
        if not storms:
            print("No active storms anywhere — NHC basins (Atlantic / "
                  "eastern Pacific / central Pacific) or JTWC basins "
                  "(W. Pacific / Indian Ocean / S. Hemisphere).")
            return 0
        print(f"{len(storms)} active storm(s):")
        for s in storms:
            print(f"  {s['id']}  {s['name']:<14} {s['classification']:>3}  "
                  f"{s['vmax_kt'] or '—'} kt / {s['mslp_mb'] or '—'} mb  "
                  f"{s.get('agency', 'NHC')}"
                  + (f"  adv #{s['advisory']}" if s.get('advisory') else ""))
        return 0

    storm = resolve_storm(args.storm, storms)
    if storm is None:
        print(f"No active storm matches '{args.storm}'. "
              f"Run with --list to see what's out there.", file=sys.stderr)
        return 2

    P.step(0.05, f"Gathering guidance for {storm['name']} ({storm['id']})")
    P.note("{} {} — {} kt / {} mb, {} advisory {}".format(
        storm.get('classification') or '', storm.get('name') or storm['id'],
        storm.get('vmax_kt') or '—', storm.get('mslp_mb') or '—',
        storm.get('agency', 'NHC'), storm.get('advisory') or '—'))
    data = gather(storm, microwave=not args.no_microwave,
                  infrared=not args.no_infrared, backend=args.engine)
    if args.json:
        print(json.dumps(data, indent=1, default=str, ensure_ascii=False))
        return 0

    if fb_llm is None or not fb_llm.available("text"):
        print(fb_llm.unavailable_reason("text") if fb_llm else
              "AI features are unavailable in this install.", file=sys.stderr)
        return 3

    # WHICH engine is announced by llm_discussion itself, so the CLI run and
    # the GUI's in-process review loop report it identically — a pinned engine
    # that isn't honored belongs in the job terminal, not in a card footer.
    disc = llm_discussion(data, args.model, backend=args.engine)
    if not disc:
        print("The discussion request failed — see the log above.",
              file=sys.stderr)
        return 4

    out = args.out or args.output or os.path.join(
        OUTPUT_DIR, "tc_discussion",
        f"{storm['id']}_discussion_"
        f"{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.png")
    _emit_all(data, disc, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
