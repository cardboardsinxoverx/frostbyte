"""fb_airsig_live.py — the AWC AIR/SIGMET feeds, as data.

Two callers read the NWS Aviation Weather Center feeds and must agree about
them: the drawn chart (airsigmet_map.py) and the Specialty hub's Aviation
picker, which paints the same polygons live on its world map the way the
AWC site's own global chart does. This module is that seam — the fetch, the
hazard taxonomy and the colors live here once, so a hazard that is red on
the picker is red on the chart it launches.

No matplotlib, no cartopy, no Qt: the chart owns its drawing and the picker
owns its own, and this file must stay importable by the GUI process without
paying either import bill.

    https://aviationweather.gov/api/data/airsigmet   (domestic AIRMET/SIGMET)
    https://aviationweather.gov/api/data/isigmet     (international SIGMET)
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

AWC_BASE = "https://aviationweather.gov/api/data"

# Hazard styling. AWC 'hazard' values seen across the two feeds:
#   airsigmet: CONVECTIVE, TURB, ICE, IFR, MTN OBSCN, ASH
#   isigmet:   TS, TURB, ICE, MTW, TC, VA, ...
# Each maps to a normalized category so a hazard filter and a legend stay
# tidy, and every category gets a distinct, readable color.
HAZARD_CATEGORIES = {
    'convective': {'label': 'Convective / TS', 'color': '#FF4D4D',
                   'keys': ('CONVECTIVE', 'TS', 'TSGR', 'TC')},
    'turb':       {'label': 'Turbulence',       'color': '#FFB020',
                   'keys': ('TURB', 'MTW')},
    'ice':        {'label': 'Icing',            'color': '#4DD2FF',
                   'keys': ('ICE', 'ICING')},
    'ifr':        {'label': 'IFR / Mtn Obscn',  'color': '#5CE05C',
                   'keys': ('IFR', 'MTN OBSCN', 'MT OBSC')},
    'ash':        {'label': 'Volcanic Ash',     'color': '#C77DFF',
                   'keys': ('ASH', 'VA')},
}
OTHER_CATEGORY = {'label': 'Other', 'color': '#B0B0B0'}


def hazard_category(hazard):
    """Normalize an AWC hazard string to one of HAZARD_CATEGORIES (or 'other')."""
    h = (hazard or '').upper().strip()
    for cat, spec in HAZARD_CATEGORIES.items():
        for k in spec['keys']:
            if k in h:
                return cat
    return 'other'


def cat_color(cat):
    """'#rrggbb' for a category, the shared chart/picker hue."""
    return HAZARD_CATEGORIES[cat]['color'] if cat in HAZARD_CATEGORIES \
        else OTHER_CATEGORY['color']


def cat_label(cat):
    return HAZARD_CATEGORIES[cat]['label'] if cat in HAZARD_CATEGORIES \
        else OTHER_CATEGORY['label']


def cat_rgb(cat):
    """The category color as an (r, g, b) triple for QPainter callers."""
    h = cat_color(cat).lstrip('#')
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def coords_to_lonlat(coords):
    """AWC coords are a list of {'lat','lon'} dicts. Return [(lon, lat), ...],
    dropping any malformed points. Needs >=3 points to be a polygon."""
    out = []
    for p in coords or []:
        try:
            lon = float(p['lon'])
            lat = float(p['lat'])
        except (KeyError, TypeError, ValueError):
            continue
        out.append((lon, lat))
    return out


def unwrap_lonlat(lonlat):
    """The same ring with each longitude within 180° of the one before it, so
    a polygon that crosses the antimeridian (the Anchorage and Auckland FIRs
    do constantly) is a continuous shape instead of a smear across the whole
    map. The first point stays in [-180, 180]; later ones may run past it,
    and a flat drawer paints the ±360° copy for whatever pokes out."""
    if not lonlat:
        return []
    lon0 = ((lonlat[0][0] + 180.0) % 360.0) - 180.0
    out = [(lon0, lonlat[0][1])]
    for lon, lat in lonlat[1:]:
        prev = out[-1][0]
        while lon - prev > 180.0:
            lon -= 360.0
        while lon - prev < -180.0:
            lon += 360.0
        out.append((lon, lat))
    return out


def _first(rec, *keys):
    for k in keys:
        v = rec.get(k)
        if v not in (None, ''):
            return v
    return None


def fmt_valid(ts):
    """An AWC valid time as 'DD/HHMMZ'. The airsigmet feed carries epoch
    seconds, isigmet ISO strings; either way in, one wording out."""
    if ts in (None, ''):
        return None
    try:
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        try:
            dt = datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
        except ValueError:
            return None
    return dt.strftime('%d/%H%MZ')


def fmt_altitudes(lo, hi):
    """'FL250–FL390' / 'SFC–FL180' from feet, or None when the record says
    nothing. Below the flight-level floor the feet are spelled out."""
    def _one(ft, sfc_word):
        if ft is None:
            return None
        try:
            ft = float(ft)
        except (TypeError, ValueError):
            return None
        if ft <= 0:
            return sfc_word
        if ft >= 17500:
            return "FL%03d" % round(ft / 100.0)
        return "%d ft" % round(ft)
    a, b = _one(lo, "SFC"), _one(hi, None)
    if a and b:
        return f"{a}–{b}"
    return b and f"to {b}" or a


def fetch_features(feeds):
    """Pull the requested AWC feeds and return a flat list of normalized
    feature dicts:

        {kind, hazard, cat, lonlat, valid_from, valid_to,
         severity, alt_lo, alt_hi, fir, raw}

    `lonlat` is the raw ring as the feed gave it (the cartopy chart wants
    exactly that); flat drawers unwrap it themselves via unwrap_lonlat.
    The import lives in here so the GUI only pays for requests when a fetch
    actually runs, on its worker thread."""
    import requests
    feats = []
    for feed in feeds:
        url = f"{AWC_BASE}/{feed}?format=json"
        try:
            r = requests.get(url, timeout=20)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            print(f"[WARN] {feed}: fetch failed ({e}).")
            continue
        for rec in data or []:
            lonlat = coords_to_lonlat(rec.get('coords'))
            if len(lonlat) < 3:
                continue
            if feed == 'airsigmet':
                kind = rec.get('airSigmetType', 'AIRMET')
            else:  # isigmet
                kind = 'SIGMET'
            hazard = rec.get('hazard', '')
            fir = _first(rec, 'firName', 'firId')
            feats.append({
                'kind': kind,
                'hazard': hazard,
                'cat': hazard_category(hazard),
                'lonlat': lonlat,
                'valid_from': rec.get('validTimeFrom'),
                'valid_to': rec.get('validTimeTo'),
                'severity': _first(rec, 'severity'),
                'alt_lo': _first(rec, 'altitudeLow1', 'altitudeLow', 'base'),
                'alt_hi': _first(rec, 'altitudeHi1', 'altitudeHi', 'top'),
                'fir': str(fir).title() if isinstance(fir, str) else fir,
                'raw': _first(rec, 'rawAirSigmet', 'rawSigmet'),
            })
    return feats
