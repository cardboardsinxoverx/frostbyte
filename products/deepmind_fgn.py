"""
deepmind_fgn.py -- splice Google DeepMind's FGN cyclone forecasts into the FrostByte a-deck
============================================================================================

Google DeepMind's experimental cyclone model (FGN / WeatherNext family, 50 members) is
published two ways: NHC receives it directly, so the AL/EP public a-decks carry GDMN/GDMI
-- but JTWC's WPac deck is login-gated, so those techs never reach the open RAL deck your
suite reads. The data DOES exist publicly for WPac storms on Google's Weather Lab
(deepmind.google.com/science/weatherlab), whose front door wants a Google sign-in but
whose DATA files are served from plain public object storage the app fetches client-side.

THE 30-SECOND SETUP (once per layout change, not per storm):
  1. Open Weather Lab in a browser (sign in), click into the active storm.
  2. F12 -> Network -> Fetch/XHR. Look for a request returning track data -- typically a
     .csv or .json from storage.googleapis.com (filter the list on 'csv', 'json', 'cyclone').
  3. Right-click -> Copy URL, paste into FGN_HINT_URLS below. If the URL has an obvious
     date/storm token in the path, replace it with {date} / {storm} and the fetcher will
     fill them per run; a verbatim URL also works for the current storm.

This module doesn't care what format the endpoint serves: raw ATCF passes through a
sanitizer; CSV/JSON goes through a tolerant column-sniffing converter (init/valid/lead
times, member ids, lat/lon, wind, pressure -- names matched by pattern, units guessed
with documented heuristics) and comes out as standard ATCF lines: the ensemble mean as
GDMN and members as F000..F049 -- exactly the techs tropical_wpac.py already registers
('DeepMind': ['GDMI','GDM2','GDMN'] + the F0xx member cloud). Contract mirrors the other
fetchers: fetch_fgn_atcf() returns raw ATCF text or '' and NEVER raises.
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

import io
import json
import math
import re
import time
import numpy as np
import pandas as pd
from datetime import datetime, timezone

# --- paste Weather Lab data URLs here (see module docstring). {date}=YYYYMMDD, ---------
# --- {yyyy}=year, {storm}=lowercase id like wp092026, {nn}{b}=09w, {name}=bavi ---------
# The Weather Lab download tree serves real public ATCF, keyed by init datetime. Per model,
# the MEAN and the MEMBERS live on sibling paths; {initstamp} expands to each 6-hourly
# cycle of the last ~24 h, newest first. Live data (<48 h) is under Google's Terms of Use;
# older data is CC BY 4.0 (see each file's header).
_WLAB = "https://deepmind.google.com/science/weatherlab/download/cyclones"
_WLAB_MODELS = {
    'FNV3': {'mean': _WLAB + "/FNV3/ensemble_mean/paired/atcf/FNV3_{initstamp}_atcf_a_deck.txt",
             'members': _WLAB + "/FNV3/ensemble/paired/atcf/FNV3_{initstamp}_atcf_a_deck.txt"},
    'GENC': {'mean': _WLAB + "/GENC/ensemble_mean/paired/atcf/GENC_{initstamp}_atcf_a_deck.txt",
             'members': _WLAB + "/GENC/ensemble/paired/atcf/GENC_{initstamp}_atcf_a_deck.txt"},
}
FGN_HINT_URLS = []          # optional manual override(s) for the FNV3 mean (legacy hook)
FGN_MEMBER_URLS = []        # optional manual override(s) for the FNV3 member file

_FGN_TECH_RE = re.compile(r'^(FNV3|GENC|GDM[NI2]|GDMN|F0[0-4]\d|G0[0-4]\d)$')
# Weather Lab labels the FGN mean 'FNV3' and the GenCast mean 'GENC'; the FrostByte
# registry knows them as GDMN (DeepMind FGN) and GNCM (GenCast mean). FGN members arrive
# tagged F0xx, GenCast members G0xx -- both pass through unremapped.
_TECH_REMAP = {'FNV3': 'GDMN', 'GENC': 'GNCM'}

# Speculative public-bucket probes tried AFTER hints. These are educated guesses at
# Google's layout and are expected to miss until a real hint teaches us the bucket --
# they cost a few 4-second timeouts and are loudly logged either way.
_CANDIDATE_TEMPLATES = [
    'https://storage.googleapis.com/weatherlab/cyclones/live/{storm}.csv',
    'https://storage.googleapis.com/weatherlab/cyclones/live/{storm}.json',
    'https://storage.googleapis.com/weathernext/cyclones/{yyyy}/{storm}.csv',
    'https://storage.googleapis.com/deepmind-weatherlab/cyclones/{storm}.csv',
]

_MAX_MEMBERS = 50
_MAX_TAU = 168

_COL_PATTERNS = {                       # tolerant, case-insensitive column sniffing
    'init':   r'(init|base[_ ]?time|cycle|model[_ ]?run|run[_ ]?time|issu)',
    'valid':  r'(valid|target[_ ]?time|^time$|datetime|timestamp)',
    'lead':   r'(lead|tau|fhr|forecast[_ ]?hour|^step|^hours?$)',
    'member': r'(member|sample|ensemble|realization|scenario|perturb)',
    'lat':    r'(?<![a-z])lat',                     # not 'translation'
    'lon':    r'(?<![a-z])(lon|lng)',               # not 'cycLONe_id'
    'wind':   r'(wind|vmax|max[_ ]?sustained|intensity)',
    'mslp':   r'(pressure|mslp|min[_ ]?slp|pmin|central)',
    'storm':  r'(storm|cyclone|tc[_ ]?id|^name$|^id$)',
}


def _find_col(df, key):
    pat = re.compile(_COL_PATTERNS[key], re.I)
    hits = [c for c in df.columns if pat.search(str(c))]
    return hits[0] if hits else None


def _wind_to_kt(series, colname):
    """Unit heuristic, documented: an explicit unit in the column name wins; otherwise a
    strong TC should exceed 85 in kt but almost never in m/s, so max>85 -> already kt."""
    s = pd.to_numeric(series, errors='coerce')
    name = str(colname).lower()
    if re.search(r'(kt|knot)', name):
        return s
    if re.search(r'(m/?s|mps|meter)', name):
        return s * 1.94384
    return s if np.nanmax(s.values) > 85 else s * 1.94384


def _ah_mslp(v_kt):
    return max(870.0, 1010.0 - (max(float(v_kt), 1.0) / 6.7) ** (1.0 / 0.644))


def _storm_tokens(storm_id, storm_name=''):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return []
    b, n, y = m.group(1).lower(), m.group(2), m.group(3)
    toks = [storm_id.lower(), f"{b}{n}", f"{n}{ {'wp':'w','ep':'e','cp':'c','al':'l','sh':'s','io':'b'}.get(b, b[0]) }"]
    if storm_name and storm_name.upper() not in ('INVEST', 'UNNAMED'):
        toks.append(storm_name.lower())
    return toks


def _emit_atcf(storm_id, rows):
    """rows: list of (dtg_str, tech, tau, lat, lon, vmax_kt, mslp_or_nan)."""
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    out, seen = [], set()
    for dtg, tech, tau, la, lo, vk, pc in rows:
        if not (np.isfinite(la) and np.isfinite(lo) and np.isfinite(vk)):
            continue
        key = (dtg, tech, int(tau))
        if key in seen:
            continue
        seen.add(key)
        lat_s = f"{abs(la)*10:.0f}{'N' if la >= 0 else 'S'}"
        lon_e = lo % 360.0
        lon_s = f"{lon_e*10:.0f}E" if lon_e <= 180 else f"{(360-lon_e)*10:.0f}W"
        pc = pc if (pc is not None and np.isfinite(pc) and 850 < pc < 1030) else _ah_mslp(vk)
        out.append(f"{basin2}, {num}, {dtg}, 03, {tech:>4s}, {int(tau):3d}, "
                   f"{lat_s}, {lon_s}, {vk:3.0f}, {pc:4.0f}, XX")
    return "\n".join(out)


# ------------------------------ format converters --------------------------------------
def _looks_like_atcf(text):
    good = 0
    for ln in text.splitlines():
        if not ln.strip() or ln.lstrip().startswith('#'):
            continue                                    # skip comment/blank header lines
        f = ln.split(',')
        if len(f) >= 9 and re.fullmatch(r'\s*[A-Z]{2}\s*', f[0] or '') \
                and re.fullmatch(r'\s*\d{10}\s*', f[2] or ''):
            good += 1
            if good >= 2:
                return True
    return False


def _from_atcf(text, storm_id):
    """Keep only FGN-family techs, re-pin nothing: mismatched storm numbers are dropped."""
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    basin2, num = m.group(1).upper(), m.group(2)
    keep = []
    for ln in text.splitlines():
        f = [p.strip() for p in ln.split(',')]
        if len(f) < 9 or not _FGN_TECH_RE.fullmatch(f[4].upper()):
            continue
        if f[0].upper() != basin2 or not f[1].isdigit() or int(f[1]) != int(num):
            continue
        f[4] = _TECH_REMAP.get(f[4].upper(), f[4].upper())   # FNV3 -> GDMN
        keep.append(", ".join(f).rstrip(','))
    return "\n".join(dict.fromkeys(keep))          # order-preserving dedup


def _from_table(df, storm_id, storm_name):
    c = {k: _find_col(df, k) for k in _COL_PATTERNS}
    if not (c['lat'] and c['lon'] and c['wind'] and (c['init'] or c['valid'])):
        return ''
    if c['storm']:
        toks = _storm_tokens(storm_id, storm_name)
        mask = df[c['storm']].astype(str).str.lower().apply(
            lambda s: any(t in s for t in toks))
        if mask.any():
            df = df[mask]
    # times -> init DTG + tau
    if c['init']:
        init = pd.to_datetime(df[c['init']], errors='coerce', utc=True)
    else:
        init = pd.Series(pd.NaT, index=df.index)
    if c['lead']:
        tau = pd.to_numeric(df[c['lead']], errors='coerce')
        if np.nanmax(tau.values) < 20:              # lead given in days
            tau = tau * 24.0
    elif c['valid']:
        valid = pd.to_datetime(df[c['valid']], errors='coerce', utc=True)
        if init.isna().all():                       # no init column: newest synoptic <= min(valid)
            base = valid.min().floor('6h')
            init = pd.Series(base, index=df.index)
        tau = (valid - init).dt.total_seconds() / 3600.0
    else:
        return ''
    if init.isna().all():
        return ''
    newest = init.max()
    keep = init == newest                           # newest cycle only; registry wants latest
    df, tau, init = df[keep], tau[keep], init[keep]
    dtg = newest.strftime('%Y%m%d%H')
    lat = pd.to_numeric(df[c['lat']], errors='coerce')
    lon = pd.to_numeric(df[c['lon']], errors='coerce')
    wind = _wind_to_kt(df[c['wind']], c['wind'])
    mslp = pd.to_numeric(df[c['mslp']], errors='coerce') if c['mslp'] else pd.Series(np.nan, index=df.index)
    if c['mslp'] and np.nanmean(mslp.values) > 10000:
        mslp = mslp / 100.0                          # Pa -> hPa
    member = (pd.to_numeric(df[c['member']], errors='coerce')
              if c['member'] else pd.Series(np.nan, index=df.index))

    rows = []
    work = pd.DataFrame({'tau': tau, 'lat': lat, 'lon': lon, 'v': wind, 'p': mslp, 'm': member})
    work = work[np.isfinite(work['tau']) & (work['tau'] >= 0) & (work['tau'] <= _MAX_TAU)]
    work['tau'] = (work['tau'] / 6.0).round() * 6
    has_members = work['m'].notna().any()
    if has_members:
        for mm, g in work.groupby('m'):
            mi = int(mm)
            if not (0 <= mi < _MAX_MEMBERS):
                continue
            for _, r in g.groupby('tau').mean(numeric_only=True).reset_index().iterrows():
                rows.append((dtg, f"F0{mi:02d}"[:4], r['tau'], r['lat'], r['lon'], r['v'], r['p']))
        mean = work.groupby('tau').mean(numeric_only=True).reset_index()
        for _, r in mean.iterrows():
            rows.append((dtg, 'GDMN', r['tau'], r['lat'], r['lon'], r['v'], r['p']))
    else:
        for _, r in work.groupby('tau').mean(numeric_only=True).reset_index().iterrows():
            rows.append((dtg, 'GDMN', r['tau'], r['lat'], r['lon'], r['v'], r['p']))
    return _emit_atcf(storm_id, rows)


def convert_payload(payload, storm_id, storm_name=''):
    """Bytes/str of unknown format -> ATCF text ('' if unrecognized)."""
    if isinstance(payload, bytes):
        payload = payload.decode('utf-8', errors='ignore')
    payload = payload.strip()
    if not payload or payload[:1] == '<':
        return ''
    if _looks_like_atcf(payload):
        return _from_atcf(payload, storm_id)
    if payload[:1] in '[{':
        try:
            j = json.loads(payload)
            if isinstance(j, dict):                  # dict-of-arrays or wrapper
                for k in ('data', 'forecasts', 'tracks', 'predictions', 'rows'):
                    if k in j and isinstance(j[k], list):
                        j = j[k]; break
            df = pd.json_normalize(j)
            return _from_table(df, storm_id, storm_name)
        except Exception:
            return ''
    try:
        df = pd.read_csv(io.StringIO(payload))
        if len(df.columns) >= 4:
            return _from_table(df, storm_id, storm_name)
    except Exception:
        pass
    return ''


# ------------------------------------ fetcher ------------------------------------------
def _recent_stamps(n=5):
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    c0 = (now - timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    c0 = c0.replace(hour=(c0.hour // 6) * 6)
    return [(c0 - timedelta(hours=6 * k)).strftime('%Y_%m_%dT%H_%M') for k in range(n)]


def _fetch_one(url, storm_id, storm_name, hdrs):
    import requests
    try:
        r = requests.get(url, timeout=6, headers=hdrs)
        if r.status_code != 200 or len(r.content) < 200:
            print(f"[DEBUG] FGN: {r.status_code} {url}")
            return None
        txt = convert_payload(r.content, storm_id, storm_name)
        if txt:
            return txt
        print(f"[DEBUG] FGN: fetched but unrecognized ({len(r.content)}B) {url}")
    except Exception as e:
        print(f"[DEBUG] FGN: {type(e).__name__} {url}")
    return None


def _fetch_model(model, paths, storm_id, storm_name, stamps, want_members, hdrs, t0, budget_s):
    """Pull one Weather Lab model (mean + optional members) for the newest posted cycle.
    Returns (atcf_text, stamp) or ('', None)."""
    subs = {'storm': storm_id.lower()}
    mean_txt = used_stamp = None
    # mean override hook (FNV3 only, legacy): try any manual URLs first
    _mean_templates = ([u for u in FGN_HINT_URLS] if model == 'FNV3' else []) + [paths['mean']]
    for st in stamps:
        for tmpl in _mean_templates:
            if time.monotonic() - t0 > budget_s:
                return (mean_txt or ''), used_stamp
            try:
                url = tmpl.format(initstamp=st, **subs)
            except Exception:
                url = tmpl
            got = _fetch_one(url, storm_id, storm_name, hdrs)
            if got:
                mean_txt, used_stamp = got, st
                print(f"[DEBUG] FGN: {model} mean {len(got.splitlines())} lines <- {url}")
                break
        if mean_txt:
            break
    if not mean_txt:
        return '', None
    if not want_members:
        return mean_txt, used_stamp
    _mem_templates = ([u for u in FGN_MEMBER_URLS] if model == 'FNV3' else []) + [paths['members']]
    for tmpl in _mem_templates:
        if time.monotonic() - t0 > budget_s:
            break
        try:
            url = tmpl.format(initstamp=used_stamp, **subs)
        except Exception:
            url = tmpl
        got = _fetch_one(url, storm_id, storm_name, hdrs)
        if got:
            pref = 'F0' if model == 'FNV3' else 'G0'
            n_m = len({l.split(',')[4].strip() for l in got.splitlines()
                       if l.split(',')[4].strip().startswith(pref)})
            print(f"[DEBUG] FGN: {model} +{len(got.splitlines())} member lines ({n_m}) <- {url}")
            return (mean_txt + '\n' + got).strip(), used_stamp
    print(f"[DEBUG] FGN: {model} members not found (mean only).")
    return mean_txt, used_stamp


def fetch_fgn_atcf(storm_id, storm_name='', budget_s=40.0, models=('FNV3', 'GENC')):
    """Splice-ready entry point. Pulls the requested Weather Lab models (mean + members)
    for the newest posted cycle and returns combined ATCF ('' if nothing). NEVER raises.
    `models` selects which to fetch; default pulls both FGN (-> GDMN/F0xx) and
    GenCast (-> GNCM/G0xx)."""
    t0 = time.monotonic()
    if not re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or ''):
        return ''
    hdrs = {'User-Agent': 'FrostByte/1.0'}
    stamps = _recent_stamps()
    chunks = []
    for model in models:
        paths = _WLAB_MODELS.get(model)
        if not paths:
            continue
        txt, _st = _fetch_model(model, paths, storm_id, storm_name, stamps,
                                want_members=True, hdrs=hdrs, t0=t0, budget_s=budget_s)
        if txt:
            chunks.append(txt)
    if not chunks:
        print("[DEBUG] FGN: no Weather Lab data for any model this cycle. If the layout "
              "moved, harvest a fresh URL (F12 Network) into _WLAB_MODELS in deepmind_fgn.py.")
        return ''
    return "\n".join(chunks).strip()
