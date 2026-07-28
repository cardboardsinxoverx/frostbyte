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
  * ATCF b-deck             — observed track: past positions, intensity, motion
  * ATCF a-deck             — model guidance + the official (OFCL) forecast
  * NHC public advisory     — watches/warnings text

USAGE:
  python3 tc_discussion.py --list
  python3 tc_discussion.py <storm-id|name> [out.png] [--model ID] [--json]
"""
import os
import re
import sys
import gzip
import json
import html
import textwrap
import logging
import argparse
from io import BytesIO
from datetime import datetime, timezone, timedelta

import requests
import urllib3
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
log = logging.getLogger("tc_discussion")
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
}
# Consensus aids are summaries of the others — useful to quote, but including
# them in the spread would double-count the members they average.
CONSENSUS_TECHS = {'TVCN', 'HCCA', 'AEMN', 'AEMI', 'TVCA', 'IVCN', 'RVCN', 'GFEX'}

INTENSITY_MODELS = {
    'DSHP': 'SHIPS (decay)', 'SHIP': 'SHIPS', 'LGEM': 'LGEM',
    'HWFI': 'HWRF', 'HMNI': 'HMON', 'HFAI': 'HAFS-A', 'HFBI': 'HAFS-B',
    'CTCI': 'COAMPS-TC', 'IVCN': 'IVCN consensus', 'HCCA': 'HCCA consensus',
    'GDMI': 'DeepMind GraphCast',
}

SECTIONS = [
    ("headline", "Headline"),
    ("current_state", "Current Intensity and Motion"),
    ("track", "Track Forecast and Guidance Spread"),
    ("intensity", "Intensity Forecast"),
    ("hazards", "Hazards"),
    ("confidence", "Confidence and Key Uncertainties"),
]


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
            })
        except Exception:
            continue
    return out


def resolve_storm(token, storms=None):
    """Accept a storm id (EP072026 / ep07) or a name ('genevieve')."""
    storms = storms if storms is not None else list_active_storms()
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


def fetch_bdeck(storm_id):
    p = _split_id(storm_id)
    if not p:
        return None
    b, n, y = p
    return _get_deck([
        f"https://ftp.nhc.noaa.gov/atcf/btk/b{b}{n}{y}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{y}/b{b}{n}{y}.dat",
        f"https://ftp.nhc.noaa.gov/atcf/archive/{y}/b{b}{n}{y}.dat.gz",
    ])


def fetch_adeck(storm_id):
    p = _split_id(storm_id)
    if not p:
        return None
    b, n, y = p
    return _get_deck([
        f"https://ftp.nhc.noaa.gov/atcf/aid_public/a{b}{n}{y}.dat.gz",
        f"http://hurricanes.ral.ucar.edu/repository/data/adecks_active/a{b}{n}{y}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/{y}/a{b}{n}{y}.dat",
        f"https://ftp.nhc.noaa.gov/atcf/archive/{y}/a{b}{n}{y}.dat.gz",
    ], timeout=40)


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


def parse_atcf(text):
    """ATCF rows -> dicts. Only the leading fixed columns are read, because the
    trailing ones drift between producers and we don't need them."""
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


def category(vmax):
    """Saffir-Simpson label for a wind speed in knots."""
    if vmax is None:
        return "unknown"
    if vmax < 34:
        return "tropical depression"
    if vmax < 64:
        return "tropical storm"
    for lim, name in ((83, "category 1 hurricane"), (96, "category 2 hurricane"),
                      (113, "category 3 hurricane"), (137, "category 4 hurricane")):
        if vmax < lim:
            return name
    return "category 5 hurricane"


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


def official_forecast(adeck_rows, cycle):
    """The OFCL track at this cycle, tau -> position/intensity."""
    ofcl = [r for r in adeck_rows
            if r['tech'] in ('OFCL', 'OFCI') and r['cycle'] == cycle]
    seen, out = set(), []
    for r in sorted(ofcl, key=lambda r: r['tau']):
        if r['tau'] in seen or r['tau'] > max(TAUS):
            continue
        seen.add(r['tau'])
        out.append({'tau_h': r['tau'], 'lat': r['lat'], 'lon': r['lon'],
                    'vmax_kt': r['vmax'], 'category': category(r['vmax'])})
    return out


def guidance_spread(adeck_rows, cycle, ofcl):
    """How far apart the track models are at each tau, and who the outliers are.

    Spread is measured as distance from the OFCL position (falling back to the
    member centroid when there is no official track), which is what a forecaster
    actually cares about: not "how wide is the envelope" in the abstract, but
    "how far off the official line could this end up".

    Consensus aids are excluded from the spread — they are averages of the same
    members, so counting them shrinks the apparent disagreement.
    """
    ofcl_at = {f['tau_h']: f for f in ofcl}
    out = []
    for tau in TAUS:
        members = {}
        for r in adeck_rows:
            if r['cycle'] != cycle or r['tau'] != tau:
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


def intensity_guidance(adeck_rows, cycle):
    """Intensity aids by tau: the range the guidance supports."""
    out = []
    for tau in TAUS:
        vals = {}
        for r in adeck_rows:
            if r['cycle'] != cycle or r['tau'] != tau or not r['vmax']:
                continue
            name = INTENSITY_MODELS.get(r['tech'])
            if name:
                vals.setdefault(name, r['vmax'])
        if len(vals) < 2:
            continue
        lo, hi = min(vals.values()), max(vals.values())
        out.append({'tau_h': tau, 'n_models': len(vals),
                    'range_kt': [lo, hi], 'spread_kt': hi - lo,
                    'highest': max(vals, key=vals.get),
                    'lowest': min(vals, key=vals.get),
                    'models_kt': dict(sorted(vals.items(), key=lambda kv: -kv[1]))})
    return out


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
def gather(storm):
    """Everything the discussion reasons over, for one storm."""
    sid = storm['id']
    a_txt, b_txt = fetch_adeck(sid), fetch_bdeck(sid)
    a_rows = parse_atcf(a_txt) if a_txt else []
    b_rows = parse_atcf(b_txt) if b_txt else []
    if not a_rows:
        raise RuntimeError(f"No model guidance (a-deck) available for {sid}.")

    # Newest cycle that actually carries an official track — the last cycle in
    # the deck is sometimes a partial post where only a few aids have landed.
    cycles = sorted({r['cycle'] for r in a_rows}, reverse=True)
    cycle = next((c for c in cycles
                  if any(r['tech'] in ('OFCL', 'OFCI') and r['cycle'] == c
                         for r in a_rows)), cycles[0])

    ofcl = official_forecast(a_rows, cycle)
    adv = fetch_advisory_text(storm.get('advisory_url', ''))
    obs = observed_history(b_rows) if b_rows else None
    return {
        'storm': {'id': sid, 'name': storm.get('name', ''),
                  'classification': storm.get('classification', ''),
                  'advisory_number': storm.get('advisory', ''),
                  'basin': {'AL': 'Atlantic', 'EP': 'eastern Pacific',
                            'CP': 'central Pacific'}.get(sid[:2], sid[:2])},
        'guidance_cycle': cycle.strftime("%Y-%m-%d %HZ"),
        'observed': obs,
        'current_from_advisory': {
            'lat': storm.get('lat'), 'lon': storm.get('lon'),
            'vmax_kt': storm.get('vmax_kt'), 'mslp_mb': storm.get('mslp_mb'),
            'category': category(storm.get('vmax_kt')),
            'moving_toward': _compass(storm.get('movement_dir')),
            'motion_kt': storm.get('movement_kt'),
        },
        'official_forecast': ofcl,
        'track_guidance': guidance_spread(a_rows, cycle, ofcl),
        'intensity_guidance': intensity_guidance(a_rows, cycle),
        # The environmental diagnostics are what let the discussion explain WHY
        # rather than just tabulate the spread. Non-fatal when absent (SHIPS
        # needs IR/OHC availability and lags the deck slightly).
        'environment_ships': _trim_ships(fetch_ships(sid, cycle), TAUS),
        'watches_warnings': _watches_warnings(adv),
    }


# ===========================================================================
# LLM DISCUSSION
# ===========================================================================
_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k, _l in SECTIONS},
    "required": [k for k, _l in SECTIONS],
    "additionalProperties": False,
}

_SYS = (
    "You are a hurricane specialist writing the forecast reasoning for one "
    "tropical cyclone, in the voice of an NHC Forecast Discussion: technical, "
    "direct, no hedging filler.\n\n"
    "Use ONLY the supplied data. Every number you state must come from it — "
    "never invent a position, intensity, spread figure, threshold or model name, "
    "and never add outside knowledge about this storm. Where a section's data is "
    "missing, say what is missing rather than guessing.\n\n"
    "REASON FROM THE PHYSICS, don't just tabulate the spread. When "
    "`environment_ships` is present it gives you, at each tau: sea-surface "
    "temperature, ocean heat content, potential intensity (the thermodynamic "
    "ceiling), deep-layer shear and its direction, mid-level (700-500 mb) "
    "relative humidity, upper-level divergence, and distance to land. Use them "
    "to explain WHY the intensity forecast looks the way it does — a storm "
    "running out of ocean heat content, a shear axis relaxing then rebuilding, "
    "a potential intensity falling below the current wind speed (which caps the "
    "storm no matter what else is favorable), dry mid-levels undercutting the "
    "convective core. Quote the numbers and the taus they occur at.\n\n"
    "The same discipline still applies: a mechanism you cannot see in the data "
    "is not yours to assert. Do NOT invent a ridge position, a trough "
    "interaction, an eyewall replacement cycle or a dry-air intrusion that no "
    "supplied field shows. When the track guidance splits and nothing in the "
    "data explains why, say the steering is the open question — do not invent "
    "the synoptic pattern behind it. If `environment_ships` is absent, say the "
    "environmental diagnostics were unavailable and keep the intensity "
    "reasoning to what the aids themselves show.\n\n"
    "This is guidance-derived reasoning, not a copy of the official product. "
    "Explain WHY the forecast looks the way it does: which models are on which "
    "side of the official track and by how far, whether the spread is growing "
    "or holding, what the intensity aids support versus what the official "
    "forecast carries, and which of those disagreements actually matters.\n\n"
    "Name models the way the data names them (GFS, ECMWF, HWRF, HAFS-A). Quote "
    "distances in nautical miles and intensities in knots, with the "
    "Saffir-Simpson category on first mention. Refer to forecast times by tau "
    "(24 h, 48 h). Use US spelling.\n\n"
    "headline: one sentence — the storm, its current intensity, and the single "
    "most consequential thing about the forecast. "
    "current_state: intensity, motion and the recent trend, including whether it "
    "meets rapid intensification or weakening. "
    "track: the official track and what the guidance spread says about "
    "confidence in it, naming the outliers and their side. "
    "intensity: what the intensity aids support and how that compares with the "
    "official intensity forecast. "
    "hazards: land threats implied by the track and any watches/warnings given. "
    "If the storm is over open water with no watches, say so plainly. "
    "confidence: where the forecast is most likely to be wrong, and what would "
    "change it."
)


def llm_discussion(data, model_id=None):
    """The written discussion, or None when unavailable / the call fails.

    Runs on whichever engine fb_llm resolves — the bundled local model on a
    keyless install, Claude when a key is configured. Sections are checked for
    emptiness either way, because that failure mode is shared: the budget caps
    thinking AND response together, so an under-budgeted request does not error,
    it quietly ships empty strings for the later sections to fit.
    """
    # max_tokens is sized for Claude here; fb_llm clamps it down to whatever is
    # left of the local context window when the local backend serves it.
    res = fb_llm.complete(
        system=_SYS,
        user=("Write the forecast discussion from this guidance:\n\n"
              + json.dumps(data, indent=1, default=str)),
        schema=_SCHEMA, max_tokens=32000, task="text", model_id=model_id)
    if res is None:
        return None
    out = res["data"]
    missing = [lbl for k, lbl in SECTIONS if not (out.get(k) or "").strip()]
    if missing:
        log.warning("empty section(s) returned: %s", ", ".join(missing))
    out['engine'] = res["engine"]
    return out


def revise(data, current, note, model_id=None):
    """Apply one reviewer note to an existing discussion.

    Returns the full revised discussion with `verdict` and `response` set, or
    None. See fb_ai.REVIEW_PROTOCOL — a request the guidance will not carry gets
    declined rather than written, which matters more here than anywhere else in
    FrostByte: a TC discussion is the product most likely to be read as
    authoritative."""
    return fb_ai.revise(_SYS, _SCHEMA, data, current, note, model_id=model_id,
                        max_tokens=32000,
                        data_label="guidance") if fb_ai else None


# ===========================================================================
# RENDER (discussion card)
# ===========================================================================
def _wrap(text, width):
    lines = []
    for para in str(text).split("\n"):
        lines.extend(textwrap.wrap(para, width=width) or [""])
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

    W, line_in, top_pad, bot_pad = 13.0, 0.205, 1.7, 0.5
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
    src = (f"{s['id']}  ·  {s['basin']}  ·  advisory {s.get('advisory_number') or '—'}"
           f"  ·  {cur.get('vmax_kt') or '—'} kt / {cur.get('mslp_mb') or '—'} mb"
           f"  ·  guidance {data['guidance_cycle']}"
           f"  ·  {disc.get('engine', 'template')}"
           f"  ·  generated {datetime.now(timezone.utc):%d %b %Y %H%MZ}")
    fig.text(0.045, 1.0 - 1.25 / H, src, fontsize=9.5, color=GLASS_ACCENT,
             fontweight='bold', path_effects=TEXT_OUTLINE, ha='left', va='center')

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
def main(argv=None):
    ap = argparse.ArgumentParser(description="FrostByte TC forecast discussion")
    ap.add_argument("storm", nargs="?", help="storm id (AL052026) or name")
    ap.add_argument("output", nargs="?", help="output PNG path")
    ap.add_argument("--list", action="store_true",
                    help="list active storms and exit")
    ap.add_argument("--model", default=None, help="override the Claude model id")
    ap.add_argument("--json", action="store_true",
                    help="dump the gathered guidance as JSON and exit "
                         "(no API call — use to check the inputs)")
    ap.add_argument("--from-json", default=None, metavar="PATH",
                    help="render an approved draft: a JSON file holding "
                         "{payload, discussion}. No fetch, no AI call — this is "
                         "how the GUI's review loop hands work back.")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.from_json:
        with open(args.from_json, encoding="utf-8") as f:
            bundle = json.load(f)
        data, disc = bundle["payload"], bundle["discussion"]
        out = args.output or os.path.join(
            OUTPUT_DIR, "tc_discussion",
            f"{data['storm']['id']}_discussion_"
            f"{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.png")
        print("PROGRESS: 60 Rendering the approved draft", flush=True)
        render_card(data, disc, out)
        print("PROGRESS: 100 Done")
        print(f"✅ Saved: {os.path.abspath(out)}", flush=True)
        return 0

    storms = list_active_storms()
    if args.list or not args.storm:
        if not storms:
            print("No active storms in the NHC basins (Atlantic / eastern "
                  "Pacific / central Pacific).")
            return 0
        print(f"{len(storms)} active storm(s):")
        for s in storms:
            print(f"  {s['id']}  {s['name']:<14} {s['classification']:>3}  "
                  f"{s['vmax_kt']} kt / {s['mslp_mb']} mb  "
                  f"adv #{s['advisory']}")
        return 0

    storm = resolve_storm(args.storm, storms)
    if storm is None:
        print(f"No active storm matches '{args.storm}'. "
              f"Run with --list to see what's out there.", file=sys.stderr)
        return 2

    print(f"PROGRESS: 10 Gathering guidance for {storm['name']} ({storm['id']})",
          flush=True)
    data = gather(storm)
    if args.json:
        print(json.dumps(data, indent=1, default=str))
        return 0

    if fb_llm is None or not fb_llm.available("text"):
        print(fb_llm.unavailable_reason("text") if fb_llm else
              "AI features are unavailable in this install.", file=sys.stderr)
        return 3

    print("PROGRESS: 45 Writing the discussion", flush=True)
    disc = llm_discussion(data, args.model)
    if not disc:
        print("The discussion request failed — see the log above.",
              file=sys.stderr)
        return 4

    out = args.output or os.path.join(
        OUTPUT_DIR, "tc_discussion",
        f"{storm['id']}_discussion_"
        f"{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.png")
    print("PROGRESS: 80 Rendering the card", flush=True)
    render_card(data, disc, out)
    print(f"PROGRESS: 100 Done")
    # The ✅ marker is what the GUI's product harvester looks for.
    print(f"✅ Saved: {os.path.abspath(out)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
