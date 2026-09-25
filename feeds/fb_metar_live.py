"""fb_metar_live.py — decoded METARs for a map box, as data.

The surface chart has plotted station models for years: a sky-cover disc, a
wind barb, the temperature and dewpoint at the corners, the altimeter, the
ceiling. The Aviation picker had the same airports on it as bare dots, so
the map that names 1,485 sounding sites could not say what any of them was
reporting — you had to right-click one and read the text.

This is the feed behind putting the numbers ON those dots. It is the
[fb_airsig_live] seam again, for observations instead of hazards: the fetch
and the decode live here once, so a station reads the same on the picker as
it does on the chart the picker launches.

WHY THE BBOX API AND NOT THE BULK CACHE. weather_maps.fetch_metar_obs pulls
AWC's whole decoded network as one gzipped CSV, which is the right trade for
a chart that is drawn once over a fixed extent. The picker asks a different
question — "what is under the frame I am looking at RIGHT NOW" — of a globe
that spins under the cursor, and station models only draw once the zoom has
earned them. One small box query per view is a few hundred KB where the
cache is several MB, and it is current by construction.

SHAPE. The dicts that come back are the SAME plot-ready shape
weather_maps.fetch_metar_obs returns (atmp_f, dewp_f, wspd_kt, sky,
ceil_hft, altim_inhg, fltcat, ...), so anything that can draw one can draw
the other. Two extra keys ride along for a picker that is also a dossier:
`name` (the AWC's own station name) and `raw` (the report itself).

No Qt, no matplotlib, no cartopy: the GUI process must be able to ask
without paying an engine's import bill.

    https://aviationweather.gov/api/data/metar   (decoded JSON, by bbox)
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
from datetime import datetime, timezone

AWC_METAR = "https://aviationweather.gov/api/data/metar"

# Cloud group -> WMO oktas the station model draws (0 clear .. 8 overcast,
# 9 obscured). weather_maps._METAR_SKY_CODE, kept identical on purpose: the
# same station must not read BKN on one surface and SCT on another.
SKY_CODE = {'SKC': 0, 'CLR': 0, 'CAVOK': 0, 'NSC': 0, 'NCD': 0,
            'FEW': 1, 'SCT': 3, 'BKN': 6, 'OVC': 8, 'OVX': 9, 'VV': 9}

# The four AWC flight categories, in the order a fallback tests them.
FLTCATS = ('LIFR', 'IFR', 'MVFR', 'VFR')

# hPa per inHg — the JSON feed's altimeter is millibars, the station model's
# NE corner is the inHg setting's last three digits.
_HPA_PER_INHG = 33.863886666667


def _num(v, lo, hi):
    """`v` as a float inside [lo, hi], or None. Anything unparseable — the
    feed's own nulls, a 'VRB' wind direction, an empty string — is None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if lo <= f <= hi else None


def parse_vis(v):
    """Visibility in statute miles, or None.

    The feed sends this as a number, as '10+' / '6+' for unlimited, and as
    a fraction ('1 1/2', '3/4') for the values a METAR writes that way. The
    '+' is dropped rather than honored: it means "at least", the plot omits
    anything ≥ 6 anyway, and a string that will not become a number would
    otherwise take the whole station off the map."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return _num(v, 0, 200)
    s = str(v).strip().rstrip('+').strip()
    if not s:
        return None
    whole = 0.0
    parts = s.split()
    if len(parts) == 2:                    # '1 1/2'
        whole = _num(parts[0], 0, 200) or 0.0
        s = parts[1]
    if '/' in s:
        a, _, b = s.partition('/')
        num, den = _num(a, 0, 200), _num(b, 0.001, 200)
        if num is None or den is None:
            return None
        return whole + num / den
    val = _num(s, 0, 200)
    return None if val is None else whole + val


def sky_and_ceiling(rec):
    """(sky, ceil_hft) for one decoded record.

    Sky is the GREATEST coverage any layer reports — total sky cover, which
    is what the disc at the model's centre means — and the ceiling is the
    lowest broken-or-worse base (or a reported vertical visibility) in
    hundreds of feet, which is what the number east of it means. Either can
    be None: a station reporting no cloud group simply draws no disc."""
    sky = ceil_ft = None
    layers = rec.get('clouds')
    if not isinstance(layers, list):
        layers = []
    covers = [str(rec.get('cover') or '').strip().upper()]
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        cov = str(layer.get('cover') or '').strip().upper()
        covers.append(cov)
        base = _num(layer.get('base'), 0, 50000)
        if cov in ('BKN', 'OVC', 'OVX', 'VV') and base is not None:
            ceil_ft = base if ceil_ft is None else min(ceil_ft, base)
    for cov in covers:
        code = SKY_CODE.get(cov)
        if code is not None and (sky is None or code > sky):
            sky = code
    return sky, (ceil_ft / 100.0 if ceil_ft is not None else None)


def flight_category(rec_cat, ceil_hft, vis_mi):
    """The AWC's own flight category, or the 14 CFR 91.155 rule applied to
    the ceiling and visibility when the feed did not send one.

    The feed omits fltCat for a station that reported neither cloud nor
    visibility, and the fallback honestly returns None there too — the disc
    is colored by category, and inventing a green VFR for a station that
    said nothing would be the plot asserting something nobody observed."""
    cat = str(rec_cat or '').strip().upper()
    if cat in FLTCATS:
        return cat
    if ceil_hft is None and vis_mi is None:
        return None
    ceil = float('inf') if ceil_hft is None else ceil_hft * 100.0
    vis = float('inf') if vis_mi is None else vis_mi
    if ceil < 500 or vis < 1:
        return 'LIFR'
    if ceil < 1000 or vis < 3:
        return 'IFR'
    if ceil <= 3000 or vis <= 5:
        return 'MVFR'
    return 'VFR'


def wx_family(wx):
    """A present-weather group reduced to the family a station model draws:
    'ts', 'fz', 'ip', 'sn', 'ra', 'fg', 'du', or '' when nothing matches.

    Coarser than the ~100-glyph WMO 4677 font the flat charts plot from
    metpy, and deliberately so: this is read off the METAR's own letters,
    which is all a live feed carries, and the families below cover the
    overwhelming majority of real reports. Anything else comes back '' so
    the drawer can print the raw code rather than guess wrong. Same rules
    the meso globe's own station models use."""
    s = str(wx or '').upper()
    for needles, fam in ((('TS',), 'ts'),
                         (('FZ',), 'fz'),
                         (('GR', 'GS', 'PL'), 'ip'),
                         (('SN', 'SG', 'IC'), 'sn'),
                         (('RA', 'DZ', 'SH'), 'ra'),
                         (('FG', 'BR', 'HZ', 'FU', 'VA'), 'fg'),
                         (('DU', 'SA', 'SS', 'DS', 'PO'), 'du')):
        if any(n in s for n in needles):
            return fam
    return ''


def _age_hours(rec, now=None):
    """How old the report is, in hours, or None when it will not date
    itself. `obsTime` is epoch seconds and `reportTime` an ISO string; both
    appear, so both are read."""
    now = now or datetime.now(timezone.utc)
    ts = rec.get('obsTime')
    dt = None
    if ts not in (None, ''):
        try:
            dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        except (TypeError, ValueError, OSError, OverflowError):
            dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(
                str(rec.get('reportTime') or '').replace('Z', '+00:00'))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt).total_seconds() / 3600.0


def decode(rec, now=None):
    """One AWC JSON record as a plot-ready ob, or None.

    None means the record carries no position or nothing worth plotting —
    a station that reports an id and an age and no weather is not an
    observation, it is a heartbeat."""
    if not isinstance(rec, dict):
        return None
    lat = _num(rec.get('lat'), -90, 90)
    lon = _num(rec.get('lon'), -180, 360)
    if lat is None or lon is None:
        return None
    if lon > 180.0:
        lon -= 360.0
    atmp_c = _num(rec.get('temp'), -90, 60)
    dewp_c = _num(rec.get('dewp'), -90, 45)
    altim_mb = _num(rec.get('altim'), 850, 1100)
    sky, ceil_hft = sky_and_ceiling(rec)
    vis_mi = parse_vis(rec.get('visib'))
    wspd = _num(rec.get('wspd'), 0, 250)
    wdir = _num(rec.get('wdir'), 0, 360)
    if all(v is None for v in (atmp_c, dewp_c, altim_mb, sky, vis_mi, wspd)):
        return None
    return {
        'id': str(rec.get('icaoId') or '').strip().upper(),
        'lat': lat,
        'lon': lon,
        'age_h': _age_hours(rec, now),
        'wdir': wdir,
        'wspd_kt': wspd,
        'gust_kt': _num(rec.get('wgst'), 0, 250),
        # The reported SLP where the station sends one. Unlike the chart's
        # blend this is never derived from the altimeter: the picker plots
        # what was observed and assimilates nothing.
        'pres': _num(rec.get('slp'), 870, 1090),
        'atmp_f': atmp_c * 1.8 + 32.0 if atmp_c is not None else None,
        'dewp_f': dewp_c * 1.8 + 32.0 if dewp_c is not None else None,
        'sky': sky,
        'ceil_hft': ceil_hft,
        'vis_mi': vis_mi,
        'altim_inhg': altim_mb / _HPA_PER_INHG if altim_mb is not None else None,
        'fltcat': flight_category(rec.get('fltCat'), ceil_hft, vis_mi),
        'wx': str(rec.get('wxString') or '').strip(),
        'elev_m': _num(rec.get('elev'), -500, 6000),
        'name': str(rec.get('name') or '').strip(),
        'raw': str(rec.get('rawOb') or '').strip(),
    }


def _bbox_param(box):
    """`box` = (lon0, lon1, lat0, lat1) as the AWC's own
    'minLat,minLon,maxLat,maxLon' string, or None when it will not read."""
    try:
        lon0, lon1, lat0, lat1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    lat0, lat1 = max(-90.0, min(lat0, lat1)), min(90.0, max(lat0, lat1))
    lon0, lon1 = min(lon0, lon1), max(lon0, lon1)
    # A box wider than the world is the whole world; the API wants one that
    # fits inside ±180 and answers a 400 for anything else.
    if lon1 - lon0 >= 360.0:
        lon0, lon1 = -180.0, 180.0
    else:
        lon0 = ((lon0 + 180.0) % 360.0) - 180.0
        lon1 = ((lon1 + 180.0) % 360.0) - 180.0
        if lon1 < lon0:                    # the box straddles the seam
            lon0, lon1 = -180.0, 180.0     # ask for the belt, cull later
    return "%.2f,%.2f,%.2f,%.2f" % (lat0, lon0, lat1, lon1)


def _query(params, timeout):
    """One GET at the decoded endpoint, returning the JSON rows or []."""
    import requests
    params = dict(params)
    params['format'] = 'json'
    try:
        r = requests.get(AWC_METAR, params=params, timeout=timeout)
        r.raise_for_status()
        rows = r.json()
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] metar live: fetch failed ({e}).")
        return []
    return rows if isinstance(rows, list) else []


def fetch_obs(box=None, ids=None, max_age_h=3.0, timeout=20, chunk=250):
    """Current reports as {ICAO id: ob}, freshest per station.

    TWO WAYS TO ASK, and the difference matters. `ids` names the stations
    wanted and gets exactly those; `box` asks what is reporting inside
    (lon0, lon1, lat0, lat1) and gets whatever the AWC decides to send —
    which for a box much bigger than a state is a DECIMATED set, not the
    network (a 4°-box query answers with tens of stations, a CONUS one with
    four hundred, and a hemisphere with fewer than either). So a caller that
    knows which fields it is drawing should name them: a map with 1,485
    airports on it does, and asking by id is the difference between plotting
    the fields you can see and plotting whichever ones the feed felt like
    mentioning. `ids` wins when both are given; a long list is split into
    `chunk`-sized requests so the URL stays a URL.

    Stale reports are dropped rather than drawn: a plotted station model is
    read as current, and a field whose last transmission was five hours ago
    should be a dot again, not a lie with a barb on it. A failed fetch
    returns {} — the map keeps whatever it had and stays a map.

    The requests import lives in [_query] for the reason [fb_airsig_live]
    keeps its own: the GUI pays for it on the worker thread that fetches,
    not at startup."""
    rows = []
    if ids:
        want = [str(i).strip().upper() for i in ids if str(i).strip()]
        for i in range(0, len(want), max(1, chunk)):
            part = want[i:i + max(1, chunk)]
            rows.extend(_query({'ids': ','.join(part)}, timeout))
    elif box is not None:
        bbox = _bbox_param(box)
        if bbox is None:
            return {}
        rows = _query({'bbox': bbox}, timeout)
    out = {}
    now = datetime.now(timezone.utc)
    for rec in rows:
        ob = decode(rec, now)
        if ob is None or not ob['id']:
            continue
        age = ob['age_h']
        if age is not None and not (-0.5 <= age <= max_age_h):
            continue
        prev = out.get(ob['id'])
        if prev is None or (prev['age_h'] is None
                            or (age is not None and age < prev['age_h'])):
            out[ob['id']] = ob
    return out
