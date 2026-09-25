"""FrostByte — tropical-cyclone LANDFALL IMPACTS board.

The old briefing gap: the cone says where, the meteogram impacts band says what
-- but nothing says WHO gets WHAT WHEN for a landfalling system. This product
is that slide: populated places in the storm's path as rows, forecast time as
the x-axis, and each row a stoplight severity strip (the fb_impacts gradient,
so it reads exactly like the meteogram band) colored by the sustained wind the
official forecast implies AT THAT PLACE, hour by hour. Landfall(s) are marked
where the interpolated center crosses the Natural Earth coastline, and each row
carries its bottom line on the right: peak wind, 34-kt onset, and CPA.

How the point-wind timeline is built (all derived, no extra fetches):

  * The official forecast (track, vmax, and the 34/50/64-kt quadrant radii the
    cone already fetched) is interpolated to 1-h steps out to 120 h.
  * Radii are interpolated per quadrant between issued taus. Beyond the last
    issued tau (NHC stops at 72 h) the Knaff et al. (2016) climatological
    profile takes over, SCALED per quadrant to match the last issued radii so
    the handoff is seamless -- the same estimator, copied from the basin
    scripts, that fills the cone's radii gaps (they deliberately do not import
    each other; see tc_discussion.py for the precedent).
  * Wind at a place: bearing from the hourly center picks the quadrant, and a
    piecewise profile through that quadrant's radii anchors -- vmax at the
    climatological RMW, then 64/50/34 kt at their radii, then a modified-
    Rankine (x=0.5) tail -- gives the sustained wind at the place's range.
    Inside the RMW the profile is floored at half of vmax so an eye passage
    reads as the real lull, not a bogus all-clear.

Honest limits, stated on the chart: timing is the DETERMINISTIC advisory track
(onset can run earlier -- plan to the earliest reasonable arrival), and the
quadrant radii already include overland extent, so no extra land-friction knob
is applied. Surge and rain are other slides (tc_surge, the meteograms).

Design mirrors ``tc_surge``/``tc_shear_closeup``: a shared, basin-agnostic
module bundled into every ``spaghetti_*`` run, drawing its own figure with the
house banner/watermark, saving a timestamped PNG, printing the ``✅ Generated``
line the GUI scrapes, and returning None (logged, never raised) when the storm
threatens no charted place -- a fish storm simply produces no slide.
"""
import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import fb_paths
# --- end FrostByte paths ---
import logging
import math
from datetime import datetime, timedelta

import numpy as np
import fb_banner        # broadcast banner (shared house header)
import fb_impacts       # stoplight cmap + strip renderer (shared with meteograms)
import matplotlib
matplotlib.use('Agg')  # headless
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib import patheffects
from matplotlib.lines import Line2D
from matplotlib.patches import FancyBboxPatch, Rectangle

# Glass palette + Saffir-Simpson colors (shared with every FrostByte TC product).
from tropical_outlook_atl import GLASS_ACCENT, GLASS_FILL, get_category_color

# FrostByte house background texture (guarded; never fatal). No in-panel
# emblem here -- the board is wall-to-wall data rows and the banner already
# wears the emblem.
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

BYLINE_GRAY = "#9AA0A6"
TEXT_OUTLINE = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]
LINE_OUTLINE = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]

# Which office owns the advisory, by ATCF basin prefix (labels the banner).
_BASIN_INFO = {'AL': ('Atlantic', 'NHC'), 'EP': ('Eastern Pacific', 'NHC'),
               'CP': ('Central Pacific', 'CPHC'), 'WP': ('Western Pacific', 'JTWC'),
               'IO': ('Indian Ocean', 'JTWC'), 'SH': ('Southern Hemisphere', 'JTWC')}

HORIZON_H = 120            # hours charted (and the hourly-interp span)
MAX_ROWS = 12              # place rows on the board
MAX_DETAIL_PANELS = 6      # place panels on the locations (category) figure

# Over-land open-terrain gust factor: sustained -> gust for the category
# ramps (WMO guidance runs 1.35-1.5; rough terrain gusts higher, exposed
# water lower). The radii give SUSTAINED wind, the fb_impacts category rules
# are written against gusts, so the detail panels need the conversion.
GUST_FACTOR = 1.35
ROW_MIN_PEAK_KT = 30       # a place must see at least this to earn a row
GATE_PEAK_KT = 34          # ...and SOME place must reach TS force (or a
                           # landfall exist) for the product to render at all
ROW_DEDUP_NM = 45          # greedy min separation between charted places
LANDFALL_LABEL_NM = 90     # how far a landfall looks for a place to name

# Sustained wind (kt) -> strip severity. 34 kt lands exactly on the amber
# fb_impacts.TAG_THRESH (0.45) so TS force is where run tags start appearing,
# hurricane force reads deep red, and majors saturate -- one visual language
# with the meteogram impacts band.
_SEV_KT = [15.0, 25.0, 34.0, 50.0, 64.0, 83.0, 100.0]
_SEV_VAL = [0.0, 0.22, 0.45, 0.62, 0.80, 0.92, 1.0]

_EARTH_NM = 3440.065


# --------------------------------------------------------------------------- #
#  geometry
# --------------------------------------------------------------------------- #

def _haversine_nm(lat1, lon1, lat2, lon2):
    """Great-circle distance in nm. Vectorized; dateline-safe (trig folds)."""
    la1, lo1, la2, lo2 = (np.radians(np.asarray(v, dtype=float))
                          for v in (lat1, lon1, lat2, lon2))
    a = (np.sin((la2 - la1) / 2.0) ** 2
         + np.cos(la1) * np.cos(la2) * np.sin((lo2 - lo1) / 2.0) ** 2)
    return _EARTH_NM * 2.0 * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _bearing_deg(lat1, lon1, lat2, lon2):
    """Initial bearing from point 1 toward point 2, degrees true. Vectorized."""
    la1, lo1, la2, lo2 = (np.radians(np.asarray(v, dtype=float))
                          for v in (lat1, lon1, lat2, lon2))
    dlon = lo2 - lo1
    y = np.sin(dlon) * np.cos(la2)
    x = np.cos(la1) * np.sin(la2) - np.sin(la1) * np.cos(la2) * np.cos(dlon)
    return (np.degrees(np.arctan2(y, x)) + 360.0) % 360.0


def _fold180(x):
    return ((np.asarray(x, dtype=float) + 180.0) % 360.0) - 180.0


# --------------------------------------------------------------------------- #
#  wind model
# --------------------------------------------------------------------------- #

def _rmw_nm(vmax_kt, lat_deg):
    """Knaff et al. (2016) climatological radius of maximum wind (nm), same
    fit and 6-150 nm clip as the basin scripts' estimate_wind_radii_climo."""
    v = float(vmax_kt) if np.isfinite(vmax_kt) else 35.0
    lat = abs(float(lat_deg)) if np.isfinite(lat_deg) else 15.0
    rmw_km = (218.3784 - 1.2014 * v + (v / 10.9844) ** 2
              - (v / 35.3052) ** 3 - 145.509 * np.cos(np.deg2rad(lat)))
    return float(np.clip(rmw_km / 1.852, 6.0, 150.0))


def _climo_quad_radii(V_th_kt, vmax_kt, lat_deg, motion_dir_deg, motion_speed_kt):
    """Climatological first-guess quadrant radii (nm; NE, SE, SW, NW) of the
    V_th-kt wind: modified-Rankine profile on the Knaff RMW with a wavenumber-1
    motion asymmetry. Copied from the basin scripts' estimate_wind_radii_climo
    (which fills the cone's radii gaps) so both products speak one wind field;
    the TC modules deliberately duplicate rather than import each other's 8k-line
    hosts -- see tc_discussion.py for the precedent."""
    if (not np.isfinite(vmax_kt)) or vmax_kt <= V_th_kt:
        return [0.0, 0.0, 0.0, 0.0]
    V_th_kt = float(V_th_kt)
    rmw_nm = _rmw_nm(vmax_kt, lat_deg)
    x = 0.5   # canonical modified-Rankine outer-wind decay exponent
    r_sym_nm = rmw_nm * (vmax_kt / V_th_kt) ** (1.0 / x)
    has_motion = (motion_dir_deg is not None) and (motion_speed_kt is not None) \
        and np.isfinite(motion_dir_deg) and np.isfinite(motion_speed_kt) \
        and (motion_speed_kt > 0)
    asym_kt = 0.6 * float(motion_speed_kt) if has_motion else 0.0
    out = []
    for az in (45, 135, 225, 315):
        shift = asym_kt * np.sin(np.deg2rad(az - motion_dir_deg)) if has_motion else 0.0
        V_eff = V_th_kt - shift
        if V_eff <= 1.0:
            r_nm = r_sym_nm * 1.6
        else:
            r_nm = rmw_nm * (vmax_kt / V_eff) ** (1.0 / x)
        out.append(max(float(r_nm), 0.0))
    return out


def _wind_profile_kt(r_nm, vmax_kt, rmw_nm, r64_nm, r50_nm, r34_nm):
    """Sustained wind (kt) at range r from the center, through this quadrant's
    radii anchors. Piecewise-linear vmax@RMW -> 64@R64 -> 50@R50 -> 34@R34,
    modified-Rankine (x=0.5) tail beyond the outermost anchor, and a half-vmax
    floor inside the RMW so an eye passage dips instead of going green."""
    if not np.isfinite(r_nm) or not np.isfinite(vmax_kt) or vmax_kt <= 0:
        return 0.0
    rmw = max(float(rmw_nm), 1.0)
    if r_nm <= rmw:
        return float(vmax_kt) * max((r_nm / rmw) ** 0.7, 0.5)
    anchors_r = [rmw]
    anchors_v = [float(vmax_kt)]
    for rr, vv in ((r64_nm, 64.0), (r50_nm, 50.0), (r34_nm, 34.0)):
        # Only radii the storm actually supports, in strictly increasing range.
        if np.isfinite(rr) and rr > anchors_r[-1] + 0.1 and vv < anchors_v[-1]:
            anchors_r.append(float(rr))
            anchors_v.append(vv)
    if r_nm <= anchors_r[-1]:
        return float(np.interp(r_nm, anchors_r, anchors_v))
    return anchors_v[-1] * (anchors_r[-1] / r_nm) ** 0.5


def wind_severity(wind_kt):
    """Strip severity 0..1 for sustained wind (kt); 34 kt = 0.45 (amber)."""
    return np.interp(np.asarray(wind_kt, dtype=float), _SEV_KT, _SEV_VAL)


# --------------------------------------------------------------------------- #
#  official forecast -> hourly storm state
# --------------------------------------------------------------------------- #

def hourly_track(official_forecast, horizon_h=HORIZON_H):
    """Interpolate the official forecast to 1-h steps. Returns a dict of
    parallel arrays {hours, times, lat, lon, vmax, mdir, mspd} (lon folded to
    -180..180; motion from centered 6-h differences), or None when the forecast
    carries fewer than two usable points or no init time."""
    if not isinstance(official_forecast, dict):
        return None
    init = official_forecast.get('init')
    fhr = np.asarray(official_forecast.get('fhr', []), dtype=float)
    lat = np.asarray(official_forecast.get('lat', []), dtype=float)
    lon = np.asarray(official_forecast.get('lon', []), dtype=float)
    vmax = np.asarray(official_forecast.get('vmax', []), dtype=float)
    if init is None or fhr.size < 2 or fhr.size != lat.size or fhr.size != lon.size:
        return None
    good = np.isfinite(fhr) & np.isfinite(lat) & np.isfinite(lon)
    if good.sum() < 2:
        return None
    fhr, lat, lon = fhr[good], lat[good], lon[good]
    vmax = vmax[good] if vmax.size == good.size else np.full(fhr.shape, np.nan)
    order = np.argsort(fhr)
    fhr, lat, lon, vmax = fhr[order], lat[order], lon[order], vmax[order]
    keep = np.concatenate([[True], np.diff(fhr) > 0.01])
    fhr, lat, lon, vmax = fhr[keep], lat[keep], lon[keep], vmax[keep]
    if fhr.size < 2:
        return None

    hours = np.arange(0.0, min(float(horizon_h), float(fhr[-1])) + 0.5, 1.0)
    # Unwrap longitudes so a dateline-crossing WPac track interpolates through
    # 180 instead of snapping the long way around, then fold back for display.
    lon_u = np.degrees(np.unwrap(np.radians(lon)))
    lat_h = np.interp(hours, fhr, lat)
    lon_h = _fold180(np.interp(hours, fhr, lon_u))
    vgood = np.isfinite(vmax)
    vmax_h = (np.interp(hours, fhr[vgood], vmax[vgood])
              if vgood.sum() >= 2 else np.full(hours.shape, float(vmax[vgood][0]) if vgood.any() else np.nan))

    # Motion from centered 6-h differences (clamped at the ends) -- feeds the
    # climo radii's wavenumber-1 asymmetry, so it only needs to be smooth.
    n = hours.size
    i0 = np.clip(np.arange(n) - 3, 0, n - 1)
    i1 = np.clip(np.arange(n) + 3, 0, n - 1)
    span_h = np.maximum((hours[i1] - hours[i0]), 1.0)
    mdir = _bearing_deg(lat_h[i0], lon_h[i0], lat_h[i1], lon_h[i1])
    mspd = _haversine_nm(lat_h[i0], lon_h[i0], lat_h[i1], lon_h[i1]) / span_h

    times = [init + timedelta(hours=float(h)) for h in hours]
    return {'hours': hours, 'times': times, 'lat': lat_h, 'lon': lon_h,
            'vmax': vmax_h, 'mdir': mdir, 'mspd': mspd}


def _radii_thr_major(radii):
    """Normalize a radii dict to {thr: {tau: [NE,SE,SW,NW]}}. The basin
    fetchers hand the bundled products the transposed thr-major dict, but the
    raw TCM parse is tau-major -- accept either so a caller wiring this from
    parse_nhc_tcm_text directly still works."""
    if not isinstance(radii, dict) or not radii:
        return {}
    keys = set()
    for k in radii.keys():
        try:
            keys.add(int(k))
        except (TypeError, ValueError):
            return {}
    if keys and keys <= {34, 50, 64}:
        return {int(t): {int(tau): list(q) for tau, q in (v or {}).items()}
                for t, v in radii.items()}
    out = {34: {}, 50: {}, 64: {}}
    for tau, thr_map in radii.items():
        for thr, quads in (thr_map or {}).items():
            try:
                out[int(thr)][int(tau)] = list(quads)
            except (TypeError, ValueError, KeyError):
                continue
    return out


def quad_radii_series(official_forecast, trk):
    """Hourly quadrant radii for each threshold: {34|50|64: array (T, 4)} nm.

    Issued radii are interpolated per quadrant between their taus; beyond the
    last issued tau the climatological profile continues the series, scaled per
    quadrant to match the final issued values (clip 0.4-2.5) so the handoff is
    continuous instead of stepping to raw climatology at hour 73. Hours where
    vmax has fallen to/below the threshold zero out."""
    T = trk['hours'].size
    climo = {thr: np.zeros((T, 4)) for thr in (34, 50, 64)}
    for t in range(T):
        for thr in (34, 50, 64):
            climo[thr][t] = _climo_quad_radii(thr, trk['vmax'][t], trk['lat'][t],
                                              trk['mdir'][t], trk['mspd'][t])
    issued = _radii_thr_major((official_forecast or {}).get('radii'))
    out = {}
    for thr in (34, 50, 64):
        table = issued.get(thr) or {}
        taus, quads = [], []
        for tau in sorted(table):
            q = np.asarray(table[tau], dtype=float)
            if q.size == 4 and np.isfinite(q).any():
                taus.append(float(tau))
                quads.append(np.where(np.isfinite(q), np.clip(q, 0.0, None), 0.0))
        if taus:
            taus = np.asarray(taus)
            quads = np.vstack(quads)                       # (K, 4)
            ser = np.empty((T, 4))
            for qi in range(4):
                ser[:, qi] = np.interp(trk['hours'], taus, quads[:, qi])
            beyond = trk['hours'] > taus[-1] + 0.01
            if beyond.any():
                k = int(np.argmin(np.abs(trk['hours'] - taus[-1])))
                for qi in range(4):
                    c_end = climo[thr][k, qi]
                    scale = quads[-1, qi] / c_end if c_end > 1.0 else 1.0
                    scale = float(np.clip(scale, 0.4, 2.5))
                    ser[beyond, qi] = climo[thr][beyond, qi] * scale
            out[thr] = ser
        else:
            out[thr] = climo[thr]
        out[thr][~(trk['vmax'] > thr), :] = 0.0
    return out


def wind_series_at(place_lat, place_lon, trk, radii):
    """Hourly sustained wind (kt) at one place from the hourly storm state."""
    r = _haversine_nm(trk['lat'], trk['lon'], place_lat, place_lon)
    quad = (np.floor(_bearing_deg(trk['lat'], trk['lon'],
                                  place_lat, place_lon) / 90.0).astype(int)) % 4
    T = trk['hours'].size
    idx = np.arange(T)
    r34 = radii[34][idx, quad]
    r50 = radii[50][idx, quad]
    r64 = radii[64][idx, quad]
    wind = np.zeros(T)
    for t in range(T):
        wind[t] = _wind_profile_kt(r[t], trk['vmax'][t],
                                   _rmw_nm(trk['vmax'][t], trk['lat'][t]),
                                   r64[t], r50[t], r34[t])
    return wind, r


# --------------------------------------------------------------------------- #
#  geography: populated places + land polygons (Natural Earth, cached locally)
# --------------------------------------------------------------------------- #

_PLACES = None          # dict of parallel arrays, loaded lazily
_LAND_TREE = None       # shapely STRtree over NE 10m land polygons

# USPS abbreviations so a US row reads "Gulfport MS", not "Gulfport, Mississippi".
_US_STATE_ABBR = {
    'Alabama': 'AL', 'Alaska': 'AK', 'Arizona': 'AZ', 'Arkansas': 'AR',
    'California': 'CA', 'Colorado': 'CO', 'Connecticut': 'CT', 'Delaware': 'DE',
    'District of Columbia': 'DC', 'Florida': 'FL', 'Georgia': 'GA', 'Hawaii': 'HI',
    'Idaho': 'ID', 'Illinois': 'IL', 'Indiana': 'IN', 'Iowa': 'IA',
    'Kansas': 'KS', 'Kentucky': 'KY', 'Louisiana': 'LA', 'Maine': 'ME',
    'Maryland': 'MD', 'Massachusetts': 'MA', 'Michigan': 'MI', 'Minnesota': 'MN',
    'Mississippi': 'MS', 'Missouri': 'MO', 'Montana': 'MT', 'Nebraska': 'NE',
    'Nevada': 'NV', 'New Hampshire': 'NH', 'New Jersey': 'NJ', 'New Mexico': 'NM',
    'New York': 'NY', 'North Carolina': 'NC', 'North Dakota': 'ND', 'Ohio': 'OH',
    'Oklahoma': 'OK', 'Oregon': 'OR', 'Pennsylvania': 'PA', 'Rhode Island': 'RI',
    'South Carolina': 'SC', 'South Dakota': 'SD', 'Tennessee': 'TN', 'Texas': 'TX',
    'Utah': 'UT', 'Vermont': 'VT', 'Virginia': 'VA', 'Washington': 'WA',
    'West Virginia': 'WV', 'Wisconsin': 'WI', 'Wyoming': 'WY',
}


def _place_label(name, adm0_a3, adm1name):
    """Row label: 'Biloxi MS' for US places, 'Nassau BHS' elsewhere."""
    if adm0_a3 == 'USA' and adm1name in _US_STATE_ABBR:
        return f"{name} {_US_STATE_ABBR[adm1name]}"
    return f"{name} {adm0_a3}" if adm0_a3 else str(name)


def _load_places():
    """Natural Earth 10m populated places as parallel arrays (lazy, cached).
    Returns None when the shapefile is unavailable -- the caller skips the
    product rather than raising mid-run."""
    global _PLACES
    if _PLACES is not None:
        return _PLACES or None
    try:
        import cartopy.io.shapereader as shpreader
        path = shpreader.natural_earth(resolution='10m', category='cultural',
                                       name='populated_places')
        names, labels, lats, lons, pops = [], [], [], [], []
        for rec in shpreader.Reader(path).records():
            a = rec.attributes
            name = a.get('NAME') or a.get('name')
            if not name:
                continue
            try:
                plat = float(a.get('LATITUDE', rec.geometry.y))
                plon = float(a.get('LONGITUDE', rec.geometry.x))
            except (TypeError, ValueError, AttributeError):
                continue
            if not (np.isfinite(plat) and np.isfinite(plon)):
                continue
            pop = a.get('POP_MAX') or a.get('pop_max') or 0
            adm0 = a.get('ADM0_A3') or a.get('adm0_a3') or ''
            adm1 = a.get('ADM1NAME') or a.get('adm1name') or ''
            names.append(str(name))
            labels.append(_place_label(str(name), str(adm0), str(adm1)))
            lats.append(plat)
            lons.append(plon)
            pops.append(float(pop) if np.isfinite(float(pop)) else 0.0)
        _PLACES = {'name': names, 'label': labels,
                   'lat': np.asarray(lats), 'lon': np.asarray(lons),
                   'pop': np.asarray(pops)}
        logging.info(f"Impacts: loaded {len(names)} populated places.")
    except Exception as e:  # noqa: BLE001
        logging.info(f"Impacts: populated-places load failed ({e}).")
        _PLACES = {}
    return _PLACES or None


def _land_tree():
    """STRtree over the NE 10m land polygons (lazy). None if unavailable."""
    global _LAND_TREE
    if _LAND_TREE is not None:
        return _LAND_TREE or None
    try:
        import cartopy.io.shapereader as shpreader
        from shapely.strtree import STRtree
        path = shpreader.natural_earth(resolution='10m', category='physical',
                                       name='land')
        geoms = [g for g in shpreader.Reader(path).geometries() if g is not None]
        _LAND_TREE = STRtree(geoms)
    except Exception as e:  # noqa: BLE001
        logging.info(f"Impacts: land-polygon load failed ({e}).")
        _LAND_TREE = ()
    return _LAND_TREE or None


def _over_land(lat, lon):
    tree = _land_tree()
    if tree is None:
        return False
    from shapely.geometry import Point
    return len(tree.query(Point(float(_fold180(lon)), float(lat)),
                          predicate='intersects')) > 0


def find_landfalls(trk, max_events=3, coalesce_h=9.0):
    """Water->land crossings of the interpolated center: list of
    {t, lat, lon, vmax, label}, timing refined to 10 minutes between the
    bracketing hours, each labeled with the nearest charted-size place. The
    'already inland at t0' case is not a landfall (returns [] for it alone).
    Crossings within `coalesce_h` of the previous kept one are dropped -- a
    center threading a delta or barrier islands makes several wet/dry flips
    that are all the SAME landfall to a reader."""
    tree = _land_tree()
    if tree is None:
        return []
    over = np.array([_over_land(la, lo) for la, lo in zip(trk['lat'], trk['lon'])])
    events = []
    last_hr = -np.inf
    for i in range(1, over.size):
        if over[i] and not over[i - 1]:
            if trk['hours'][i] - last_hr < coalesce_h:
                last_hr = trk['hours'][i]
                continue
            f = 1.0
            for sub in np.arange(1.0 / 6.0, 1.0001, 1.0 / 6.0):   # 10-min steps
                la = trk['lat'][i - 1] + (trk['lat'][i] - trk['lat'][i - 1]) * sub
                lo = trk['lon'][i - 1] + (trk['lon'][i] - trk['lon'][i - 1]) * sub
                if _over_land(la, lo):
                    f = sub
                    break
            hr = trk['hours'][i - 1] + f
            last_hr = hr
            events.append({
                't': trk['times'][0] + timedelta(hours=float(hr)),
                'lat': float(np.interp(hr, trk['hours'], trk['lat'])),
                'lon': float(np.interp(hr, trk['hours'], trk['lon'])),
                'vmax': float(np.interp(hr, trk['hours'], trk['vmax'])),
                'label': '',
            })
            if len(events) >= max_events:
                break
    places = _load_places()
    if places:
        big = places['pop'] >= 5000
        for ev in events:
            d = _haversine_nm(places['lat'][big], places['lon'][big],
                              ev['lat'], ev['lon'])
            if d.size and d.min() <= LANDFALL_LABEL_NM:
                k = int(np.argmin(d))
                ev['label'] = str(np.asarray(places['label'])[big][k])
    return events


# --------------------------------------------------------------------------- #
#  board assembly
# --------------------------------------------------------------------------- #

def _round5(v):
    return int(round(float(v) / 5.0) * 5)


def _build_row(label, plat, plon, pop, trk, radii):
    wind, rng = wind_series_at(plat, plon, trk, radii)
    sev = wind_severity(wind)
    tags = [f"{_round5(w)}KT" if w >= 30.0 else '' for w in wind]
    # Onset on the DISPLAY threshold: peak chips round to 5 kt, so a 33.6-kt
    # place shows a "35 KT" chip -- its onset must not read "—" beside it.
    # 32.5 is exactly where the rounded wind first reads 35 (and errs a hair
    # early, the right direction for arrival planning).
    onset_idx = np.argmax(wind >= 32.5) if (wind >= 32.5).any() else None
    cpa_idx = int(np.argmin(rng))
    peak_idx = int(np.argmax(wind))
    return {
        'name': label, 'lat': plat, 'lon': plon, 'pop': pop,
        'sev': sev, 'tags': tags, 'wind': wind,
        'peak_kt': float(wind[peak_idx]), 'peak_t': trk['times'][peak_idx],
        'onset34_t': trk['times'][int(onset_idx)] if onset_idx is not None else None,
        'onset34_h': float(trk['hours'][int(onset_idx)]) if onset_idx is not None else np.inf,
        'cpa_nm': float(rng[cpa_idx]), 'cpa_t': trk['times'][cpa_idx],
        'cpa_h': float(trk['hours'][cpa_idx]),
    }


def category_rows_for(row):
    """The operational category strips for one place, scored from its hourly
    sustained wind through fb_impacts' OWN wind rules (shared constants, so
    this board and the meteogram band can never drift): Personnel, Logistics,
    Aviation, Marine (coastal places only), Utilities. Gusts derive from
    sustained via the over-land factor; Marine scores on the sustained-wind
    small-craft ladder, so its tags stamp sustained wind while the others
    stamp the gust that drove their ramp."""
    wind = row['wind']
    gust = wind * GUST_FACTOR
    cats = ['Personnel', 'Logistics', 'Aviation'] \
        + (['Marine'] if row.get('coastal') else []) + ['Utilities']
    out = []
    for name in cats:
        sev = fb_impacts.wind_rule_severity(name, gust, wind)
        if name == 'Marine':
            tags = _run_max_tags(sev, wind, lambda v: f"{_round5(v)}KT")
        else:
            tags = _run_max_tags(sev, gust, lambda v: f"G{_round5(v)}KT")
        out.append({'name': name, 'sev': sev, 'tags': tags})
    return out


def _run_max_tags(sev, values, fmt):
    """Per-hour tag strings carrying each tag-worthy run's PEAK value. The
    category ramps saturate (sev pins at 1.0 for hours), and the strip
    renderer stamps the tag at the run's first severity max -- which would
    read the first gust that PINNED the ramp, not the run's actual peak. So
    every hour of a run carries the run maximum and any stamp point is right."""
    n = len(sev)
    tags = [''] * n
    above = np.asarray(sev) >= fb_impacts.TAG_THRESH
    i = 0
    while i < n:
        if not above[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and above[j + 1]:
            j += 1
        label = fmt(float(np.nanmax(np.asarray(values[i:j + 1], dtype=float))))
        for k in range(i, j + 1):
            tags[k] = label
        i = j + 1
    return tags


def select_places(trk, radii, landfalls=(), max_rows=MAX_ROWS):
    """Rows for the board: places inside the storm's reach, biggest first with
    a greedy spacing so one metro area doesn't fill the chart, force-including
    the place that names each landfall, ordered by 34-kt onset (then CPA)."""
    places = _load_places()
    if not places:
        return []
    band = ((places['lat'] >= trk['lat'].min() - 6.0) &
            (places['lat'] <= trk['lat'].max() + 6.0))
    # Longitude prefilter in each candidate's fold relative to the track.
    reach_nm = max(float(radii[34].max()) * 1.9, 250.0) + 30.0
    cand = np.where(band)[0]
    if cand.size == 0:
        return []
    dmin = np.full(cand.size, np.inf)
    step = max(1, trk['hours'].size // 41)          # every ~3 h is plenty for reach
    for t in range(0, trk['hours'].size, step):
        d = _haversine_nm(places['lat'][cand], places['lon'][cand],
                          trk['lat'][t], trk['lon'][t])
        dmin = np.minimum(dmin, d)
    cand = cand[dmin <= reach_nm]
    if cand.size == 0:
        return []

    rows = []
    for i in cand:
        row = _build_row(places['label'][i], float(places['lat'][i]),
                         float(places['lon'][i]), float(places['pop'][i]),
                         trk, radii)
        if row['peak_kt'] >= ROW_MIN_PEAK_KT:
            rows.append(row)
    if not rows:
        return []

    # Force-in the landfall towns, then fill by population with spacing.
    must = {ev['label'] for ev in landfalls if ev.get('label')}
    ordered = sorted(rows, key=lambda r: (r['name'] not in must, -r['pop']))
    picked = []
    for row in ordered:
        if len(picked) >= max_rows:
            break
        if any(_haversine_nm(row['lat'], row['lon'], p['lat'], p['lon'])
               < ROW_DEDUP_NM for p in picked):
            continue
        picked.append(row)
    picked.sort(key=lambda r: (r['onset34_h'], r['cpa_h']))
    return picked


def compute_board(official_forecast, horizon_h=HORIZON_H):
    """Everything the figure needs, derived offline from the official forecast:
    {trk, radii, rows, landfalls}, or None when there is no usable track, no
    charted place reaches TS force AND no landfall occurs (fish storm), or no
    place earns a row at all."""
    trk = hourly_track(official_forecast, horizon_h)
    if trk is None:
        logging.info("Impacts: official forecast has no usable track; skipping.")
        return None
    radii = quad_radii_series(official_forecast, trk)
    landfalls = find_landfalls(trk)
    rows = select_places(trk, radii, landfalls)
    if not rows:
        logging.info("Impacts: no populated place inside the storm's reach; skipping.")
        return None
    if not landfalls and max(r['peak_kt'] for r in rows) < GATE_PEAK_KT:
        logging.info("Impacts: no landfall and no place reaches 34 kt; skipping.")
        return None
    # Coastal verdict per charted place gates its Marine category row on the
    # locations figure; the injected land test reuses this module's STRtree.
    for r in rows:
        try:
            r['coastal'] = fb_impacts.is_coastal(r['lat'], r['lon'],
                                                 over_land_fn=_over_land)
        except Exception:
            r['coastal'] = False
    return {'trk': trk, 'radii': radii, 'rows': rows, 'landfalls': landfalls}


# --------------------------------------------------------------------------- #
#  figure
# --------------------------------------------------------------------------- #

def _cat_label(vmax_kt):
    if vmax_kt < 34:
        return 'TD'
    if vmax_kt < 64:
        return 'TS'
    for cap, lab in ((83, 'C1'), (96, 'C2'), (113, 'C3'), (137, 'C4')):
        if vmax_kt < cap:
            return lab
    return 'C5'


def _fmt_when(t):
    return t.strftime('%a %HZ') if t is not None else '—'


def _banner_bits(basin, storm_id, storm_name, storm_type, official_forecast):
    """(sub line, stamp chip) for the house banner, shared by both figures."""
    prefix = str(storm_id)[:2].upper()
    basin_label, agency = _BASIN_INFO.get(prefix, (str(basin).upper(), 'OFCL'))
    off = official_forecast or {}
    adv = off.get('adv_nr')
    init = off.get('init')
    sub_bits = [f"{storm_type} {storm_name} ({str(storm_id).upper()})", basin_label]
    if adv:
        sub_bits.append(f"{agency} advisory {adv}")
    stamp = None
    if init is not None:
        try:
            sub_bits.append(f"init {init:%H%MZ %a %b %d %Y}")
            stamp = f"OFCL {init:%d/%H%MZ}"
        except Exception:
            stamp = None
    return '  ·  '.join(sub_bits), stamp


def _draw_storm_band(ax, trk, x, t0, t1):
    """Thin category-colored band of the storm's own intensity, stamped every
    24 h with category + wind so the board carries its context."""
    rgba = np.zeros((1, x.size, 4))
    for i, v in enumerate(trk['vmax']):
        col, _mk = get_category_color(float(v) if np.isfinite(v) else 20.0)
        rgba[0, i] = matplotlib.colors.to_rgba(col)
    ax.imshow(rgba, aspect='auto', extent=[t0, t1, 0.0, 1.0],
              interpolation='nearest', zorder=2)
    ax.add_patch(Rectangle((t0, 0.0), t1 - t0, 1.0, fill=False,
                           edgecolor='#0B1622', linewidth=1.2, zorder=3))
    pad = 0.006 * (t1 - t0)
    for h in range(0, int(trk['hours'][-1]) + 1, 24):
        i = int(np.argmin(np.abs(trk['hours'] - h)))
        v = trk['vmax'][i]
        if not np.isfinite(v):
            continue
        # Clamp the end stamps inward so h=0 / h=120 don't clip on the frame.
        xs, ha = x[i], 'center'
        if h == 0:
            xs, ha = t0 + pad, 'left'
        elif h >= trk['hours'][-1] - 6:
            xs, ha = t1 - pad, 'right'
        ax.text(xs, 0.5, f"{_cat_label(v)} {_round5(v)}KT",
                ha=ha, va='center', fontsize=8.0, fontweight='bold',
                color='white', path_effects=TEXT_OUTLINE, zorder=4, clip_on=True)
    ax.set_ylim(0, 1)
    ax.set_yticks([0.5])
    ax.set_yticklabels(['Storm'], fontsize=9, fontweight='bold', color='white')
    for lbl in ax.get_yticklabels():
        lbl.set_path_effects(TEXT_OUTLINE)
    ax.tick_params(axis='y', length=0)


def _draw_table(ax_tbl, rows, centers, row_h):
    """Right-hand columns: peak wind (category-colored chip), 34-kt onset, CPA."""
    cols = ((0.16, 'PEAK'), (0.53, '34-KT ONSET'), (0.865, 'CPA'))
    for cx, head in cols:
        ax_tbl.text(cx, 1.012, head, ha='center', va='bottom', fontsize=8.5,
                    fontweight='bold', color=GLASS_ACCENT,
                    path_effects=TEXT_OUTLINE, clip_on=False)
    chip_h = row_h * 0.66
    for row, yc in zip(rows, centers):
        # Color from the ROUNDED value the chip displays, so "35 KT" can never
        # wear the TD blue a raw 33.6 would pick.
        disp_kt = _round5(row['peak_kt'])
        col, _mk = get_category_color(disp_kt)
        ax_tbl.add_patch(FancyBboxPatch(
            (cols[0][0] - 0.13, yc - chip_h / 2.0), 0.26, chip_h,
            boxstyle="round,pad=0.004,rounding_size=0.012",
            facecolor=col, edgecolor='#0B1622', linewidth=1.0, zorder=3,
            mutation_aspect=0.35))
        ax_tbl.text(cols[0][0], yc, f"{disp_kt} KT",
                    ha='center', va='center', fontsize=8.6, fontweight='bold',
                    color=('white' if disp_kt >= 137 else 'black'), zorder=4)
        if row['onset34_t'] is None:
            onset = '—'
        elif row['onset34_h'] <= 0.5:
            onset = 'NOW'
        else:
            onset = _fmt_when(row['onset34_t'])
        ax_tbl.text(cols[1][0], yc, onset, ha='center', va='center', fontsize=9,
                    fontweight='bold', color='white', path_effects=TEXT_OUTLINE,
                    zorder=4)
        ax_tbl.text(cols[2][0], yc, f"{row['cpa_nm']:.0f} NM", ha='center',
                    va='center', fontsize=9, fontweight='bold', color='white',
                    path_effects=TEXT_OUTLINE, zorder=4)
    ax_tbl.set_xlim(0, 1)
    ax_tbl.set_ylim(0, 1)
    ax_tbl.axis('off')


def _draw_landfall_marks(axes, landfalls, top_panel_h_in, base_lift_in=0.10):
    """Dashed vertical line through every axes in `axes` per landfall, with
    the label block above the FIRST (topmost) axes."""
    for k, ev in enumerate(landfalls):
        xv = mdates.date2num(ev['t'])
        for a in axes:
            a.axvline(xv, color='white', linestyle=(0, (4, 3)), linewidth=2.0,
                      alpha=0.95, zorder=5, path_effects=LINE_OUTLINE)
        lift_in = base_lift_in + 0.42 * (k % 2)  # stagger back-to-back labels
        y = 1.0 + lift_in / top_panel_h_in
        near = f"near {ev['label']}  ·  " if ev['label'] else ""
        axes[0].text(xv, y, f"LANDFALL ~{ev['t'].strftime('%a %H%MZ')}\n"
                            f"{near}~{_round5(ev['vmax'])} kt {_cat_label(ev['vmax'])}",
                     ha='center', va='bottom', fontsize=8.5, fontweight='bold',
                     color=GLASS_ACCENT, path_effects=TEXT_OUTLINE, zorder=6,
                     clip_on=False, linespacing=1.25)


def _style_time_axis(ax_storm):
    """The shared bottom time axis: 12-hourly 'Sat 12Z' labels, bold white."""
    ax_storm.xaxis.set_major_locator(mdates.HourLocator(byhour=(0, 12)))
    ax_storm.xaxis.set_major_formatter(mdates.DateFormatter('%a %HZ'))
    ax_storm.tick_params(axis='x', colors='white', labelsize=9, length=3)
    for lbl in ax_storm.get_xticklabels():
        lbl.set_fontweight('bold')
        lbl.set_path_effects(TEXT_OUTLINE)


def _day_lines(ax, trk, x):
    """Day boundaries through a strips panel so a 5-day board stays countable."""
    for h in range(24, int(trk['hours'][-1]) + 1, 24):
        ax.axvline(x[int(np.argmin(np.abs(trk['hours'] - h)))], color='#0B1622',
                   linewidth=1.0, alpha=0.8, zorder=2.8)


async def render_tc_impacts(*, basin, storm_id, storm_name, storm_type,
                            lat=None, lon=None, vmax=None,
                            official_forecast=None, obs_lons=None, obs_lats=None,
                            output_dir=None, session=None):
    """Render the landfall wind-impacts board for one storm.

    Returns the saved path on success, None (logged, never raised) when the
    storm threatens no charted place -- so a fish storm silently omits the
    slide and a failure can never take down the surrounding spaghetti run.
    Prints the house '✅ Generated <path>' line the GUI scrapes."""
    import asyncio
    try:
        board = await asyncio.to_thread(compute_board, official_forecast)
        if board is None:
            return None
        out_dir = output_dir or fb_paths.output_dir()
        path = _render_board(board, basin=basin, storm_id=storm_id,
                             storm_name=storm_name, storm_type=storm_type,
                             official_forecast=official_forecast,
                             output_dir=out_dir)
        # The companion per-location category figure rides the same board;
        # its failure must never cost the summary slide already saved.
        try:
            _render_locations(board, basin=basin, storm_id=storm_id,
                              storm_name=storm_name, storm_type=storm_type,
                              official_forecast=official_forecast,
                              output_dir=out_dir)
        except Exception as e:  # noqa: BLE001
            logging.info(f"Impacts: locations figure skipped ({e}).")
        return path
    except Exception as e:  # noqa: BLE001
        logging.info(f"Impacts: render skipped ({e}).")
        return None


def _render_board(board, *, basin, storm_id, storm_name, storm_type,
                  official_forecast=None, output_dir=None):
    trk, rows, landfalls = board['trk'], board['rows'], board['landfalls']
    n = len(rows)
    x = mdates.date2num(trk['times'])
    half = (x[-1] - x[0]) / (x.size - 1) / 2.0 if x.size > 1 else 1.0 / 48.0
    t0, t1 = float(x[0]) - half, float(x[-1]) + half

    # --- layout (inches) ---------------------------------------------------
    fig_w = 16.5
    name_w, strips_w, gap_w, table_w = 1.62, 11.05, 0.10, 3.30
    panel_h = max(2.6, 0.50 * n + 0.30)
    top_h, band_gap, band_h, xlab_h, foot_h = 1.00, 0.12, 0.50, 0.46, 0.92
    fig_h = top_h + panel_h + band_gap + band_h + xlab_h + foot_h

    fig = plt.figure(figsize=(fig_w, fig_h), facecolor='#333333')
    ax = fig.add_axes([name_w / fig_w, (foot_h + xlab_h + band_h + band_gap) / fig_h,
                       strips_w / fig_w, panel_h / fig_h])
    ax_storm = fig.add_axes([name_w / fig_w, (foot_h + xlab_h) / fig_h,
                             strips_w / fig_w, band_h / fig_h])
    ax_tbl = fig.add_axes([(name_w + strips_w + gap_w) / fig_w,
                           (foot_h + xlab_h + band_h + band_gap) / fig_h,
                           table_w / fig_w, panel_h / fig_h])
    for a in (fig.axes):
        a.set_facecolor('#2B2B2B')
    # Invisible spacer over the top-overhang zone (landfall labels, column
    # headers). fb_banner sizes its room from the axes tops, so without this
    # the banner would sit ON the overhang text instead of growing above it.
    ax_spacer = fig.add_axes([name_w / fig_w, 1.0 - (top_h - 0.04) / fig_h,
                              (strips_w + gap_w + table_w) / fig_w,
                              (top_h - 0.06) / fig_h])
    ax_spacer.axis('off')
    ax_spacer.patch.set_alpha(0.0)

    # --- strips (the shared meteogram stoplight renderer) -------------------
    handles, _sev_labels = fb_impacts.draw_impacts_panel(
        ax, trk['times'], rows, accent=GLASS_ACCENT, text_outline=TEXT_OUTLINE)
    ax.set_xlim(t0, t1)
    centers = list(ax.get_yticks())
    # The town that names a landfall wears the accent, tying its row to the
    # dashed marker's label above.
    landfall_towns = {ev['label'] for ev in landfalls if ev.get('label')}
    for lbl in ax.get_yticklabels():
        if lbl.get_text() in landfall_towns:
            lbl.set_color(GLASS_ACCENT)
    # Same geometry the strip renderer used, so the table's chips wear the row
    # height instead of a second copy of the formula that can drift from it.
    _gap, row_h = fb_impacts.strip_geometry(n)
    _day_lines(ax, trk, x)

    # --- storm intensity band + shared time axis ----------------------------
    _draw_storm_band(ax_storm, trk, x, t0, t1)
    ax_storm.set_xlim(t0, t1)
    _style_time_axis(ax_storm)
    ax.tick_params(axis='x', labelbottom=False, length=0)

    # --- table + landfall marks --------------------------------------------
    _draw_table(ax_tbl, rows, centers, row_h)
    _draw_landfall_marks([ax, ax_storm], landfalls, panel_h)

    # --- legend + provenance ------------------------------------------------
    handles = list(handles) + [Line2D([0], [0], color='white', lw=2.0,
                                      linestyle=(0, (4, 3)), label='Landfall')]
    labels = ['Low impact', 'Moderate impact', 'Severe impact',
              'Landfall (center crosses coast)']
    leg = fig.legend(handles=handles, labels=labels, loc='lower left',
                     bbox_to_anchor=(name_w / fig_w, 0.02 / fig_h + 0.0),
                     ncol=4, fontsize=8.5, facecolor=GLASS_FILL, framealpha=0.82,
                     edgecolor=GLASS_ACCENT, fancybox=True, borderpad=0.55,
                     handletextpad=0.55, columnspacing=1.3)
    leg.get_frame().set_linewidth(1.5)
    for text in leg.get_texts():
        text.set_color('white')
        text.set_fontweight('bold')
    fig.text((name_w + strips_w + gap_w + table_w) / fig_w, 0.34 / fig_h,
             'Wind timing: official forecast track, intensity, and 34/50/64-kt quadrant radii  ·  '
             'Knaff (2016) climatological profile beyond issued radii',
             ha='right', va='bottom', fontsize=8.5, color=BYLINE_GRAY)
    fig.text((name_w + strips_w + gap_w + table_w) / fig_w, 0.12 / fig_h,
             'Deterministic advisory timing — onset can arrive earlier than shown; '
             'plan to the earliest reasonable arrival',
             ha='right', va='bottom', fontsize=8.5, color=BYLINE_GRAY)

    # --- house banner (grows the figure; call once axes exist) --------------
    sub, stamp = _banner_bits(basin, storm_id, storm_name, storm_type,
                              official_forecast)
    fb_banner.draw_top_banner(fig, "Landfall Wind Impacts", sub=sub, stamp=stamp)

    if draw_dynamic_background:
        try:
            draw_dynamic_background(fig, panels=[ax, ax_storm])
        except Exception:
            pass

    out_dir = output_dir or fb_paths.output_dir()
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception:
        pass
    timestamp = datetime.now().strftime("%Y_%m_%d_%H%MZ")
    out_path = os.path.join(out_dir, f"{str(storm_id).upper()}_landfall_impacts_{timestamp}.png")
    plt.savefig(out_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close(fig)
    print(f"✅ Generated {out_path}")
    return out_path


def _onset_str(row):
    if row['onset34_t'] is None:
        return '—'
    if row['onset34_h'] <= 0.5:
        return 'NOW'
    return _fmt_when(row['onset34_t'])


def _render_locations(board, *, basin, storm_id, storm_name, storm_type,
                      official_forecast=None, output_dir=None):
    """The companion locations figure: the top-threat places stacked on one
    shared timeline, each with its OWN operational category strips (Personnel /
    Logistics / Aviation / Marine-if-coastal / Utilities) -- the per-location
    breakdown the fleet board's single wind row summarizes. One PNG, not one
    per city, so the GUI pager keeps one slide and the aligned time axes keep
    site-to-site timing comparable."""
    trk, landfalls = board['trk'], board['landfalls']
    # Most-impacted places (landfall towns first), displayed in onset order.
    must = {ev['label'] for ev in landfalls if ev.get('label')}
    ranked = sorted(board['rows'],
                    key=lambda r: (r['name'] not in must, -r['peak_kt']))
    places = sorted(ranked[:MAX_DETAIL_PANELS],
                    key=lambda r: (r['onset34_h'], r['cpa_h']))
    if not places:
        return None
    x = mdates.date2num(trk['times'])
    half = (x[-1] - x[0]) / (x.size - 1) / 2.0 if x.size > 1 else 1.0 / 48.0
    t0, t1 = float(x[0]) - half, float(x[-1]) + half

    # --- layout (inches) ---------------------------------------------------
    fig_w = 16.5
    name_w, right_w = 1.30, 0.35
    strips_w = fig_w - name_w - right_w
    title_h, strips_h, panel_gap = 0.30, 1.40, 0.22
    top_h, band_gap, band_h, xlab_h, foot_h = 1.15, 0.12, 0.50, 0.46, 1.05
    n_p = len(places)
    fig_h = (top_h + n_p * (title_h + strips_h) + (n_p - 1) * panel_gap
             + band_gap + band_h + xlab_h + foot_h)

    fig = plt.figure(figsize=(fig_w, fig_h), facecolor='#333333')
    panel_axes = []
    y_cursor = fig_h - top_h
    for row in places:
        y_cursor -= title_h + strips_h
        a = fig.add_axes([name_w / fig_w, y_cursor / fig_h,
                          strips_w / fig_w, strips_h / fig_h])
        a.set_facecolor('#2B2B2B')
        panel_axes.append(a)
        y_cursor -= panel_gap
    ax_storm = fig.add_axes([name_w / fig_w, (foot_h + xlab_h) / fig_h,
                             strips_w / fig_w, band_h / fig_h])
    ax_storm.set_facecolor('#2B2B2B')
    ax_spacer = fig.add_axes([name_w / fig_w, 1.0 - (top_h - 0.04) / fig_h,
                              strips_w / fig_w, (top_h - 0.06) / fig_h])
    ax_spacer.axis('off')
    ax_spacer.patch.set_alpha(0.0)

    handles = None
    for a, row in zip(panel_axes, places):
        cat_rows = category_rows_for(row)
        handles, _lbl = fb_impacts.draw_impacts_panel(
            a, trk['times'], cat_rows, accent=GLASS_ACCENT,
            text_outline=TEXT_OUTLINE)
        a.set_xlim(t0, t1)
        a.tick_params(axis='x', labelbottom=False, length=0)
        for lbl in a.get_yticklabels():
            lbl.set_fontsize(8.2)
        _day_lines(a, trk, x)
        name_col = GLASS_ACCENT if row['name'] in must else 'white'
        a.text(0.0, 1.0 + 0.07 / strips_h, row['name'], transform=a.transAxes,
               ha='left', va='bottom', fontsize=11.5, fontweight='bold',
               color=name_col, path_effects=TEXT_OUTLINE)
        a.text(1.0, 1.0 + 0.07 / strips_h,
               f"PEAK {_round5(row['peak_kt'])} KT   ·   34-KT ONSET "
               f"{_onset_str(row)}   ·   CPA {row['cpa_nm']:.0f} NM",
               transform=a.transAxes, ha='right', va='bottom', fontsize=9,
               fontweight='bold', color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)

    _draw_storm_band(ax_storm, trk, x, t0, t1)
    ax_storm.set_xlim(t0, t1)
    _style_time_axis(ax_storm)
    _draw_landfall_marks(panel_axes + [ax_storm], landfalls, strips_h,
                         base_lift_in=title_h + 0.12)

    handles = list(handles or []) + [Line2D([0], [0], color='white', lw=2.0,
                                            linestyle=(0, (4, 3)), label='Landfall')]
    labels = ['Low impact', 'Moderate impact', 'Severe impact',
              'Landfall (center crosses coast)']
    leg = fig.legend(handles=handles, labels=labels, loc='lower left',
                     bbox_to_anchor=(name_w / fig_w, 0.12 / fig_h),
                     ncol=4, fontsize=8.5, facecolor=GLASS_FILL, framealpha=0.82,
                     edgecolor=GLASS_ACCENT, fancybox=True, borderpad=0.55,
                     handletextpad=0.55, columnspacing=1.3)
    leg.get_frame().set_linewidth(1.5)
    for text in leg.get_texts():
        text.set_color('white')
        text.set_fontweight('bold')
    for y_in, line in ((0.62, 'Category scores: the meteogram band\'s wind rules on the '
                              f'derived point wind  ·  gusts ≈ {GUST_FACTOR:.2f}× sustained '
                              '(open-terrain over-land factor)'),
                       (0.40, 'Marine row: coastal places only  ·  wind-driven scores — '
                              'rain, surge, and flood ride their own products'),
                       (0.18, 'Deterministic advisory timing — onset can arrive earlier '
                              'than shown; plan to the earliest reasonable arrival')):
        fig.text((name_w + strips_w) / fig_w, y_in / fig_h, line,
                 ha='right', va='bottom', fontsize=8.5, color=BYLINE_GRAY)

    sub, stamp = _banner_bits(basin, storm_id, storm_name, storm_type,
                              official_forecast)
    fb_banner.draw_top_banner(fig, "Landfall Impacts by Location",
                              sub=sub, stamp=stamp)
    if draw_dynamic_background:
        try:
            draw_dynamic_background(fig, panels=panel_axes + [ax_storm])
        except Exception:
            pass

    out_dir = output_dir or fb_paths.output_dir()
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception:
        pass
    timestamp = datetime.now().strftime("%Y_%m_%d_%H%MZ")
    out_path = os.path.join(
        out_dir, f"{str(storm_id).upper()}_landfall_impacts_locations_{timestamp}.png")
    plt.savefig(out_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close(fig)
    print(f"✅ Generated {out_path}")
    return out_path


# --------------------------------------------------------------------------- #
#  demo: a synthetic Gulf landfall, so the board can be proofed offline
# --------------------------------------------------------------------------- #

def _demo_forecast():
    """A plausible major hurricane approaching SE Louisiana. Offline stand-in
    for fetch_nhc_atcf's official_forecast, for demos and the regression test."""
    return {
        'init': datetime(2026, 8, 1, 6, 0),
        'fhr': np.array([0, 12, 24, 36, 48, 60, 72, 96, 120], dtype=float),
        'lat': np.array([25.5, 26.3, 27.2, 28.1, 28.9, 29.9, 31.5, 34.5, 37.0]),
        'lon': np.array([-86.5, -87.2, -87.9, -88.6, -89.3, -89.9, -90.2, -89.8, -88.5]),
        'vmax': np.array([90, 100, 110, 115, 105, 75, 50, 30, 20], dtype=float),
        'mslp': np.array([955.0] + [np.nan] * 8),
        'adv_nr': 12, 'name': 'DEMO', 'cls': 'HURRICANE', 'source': 'demo',
        'radii': {
            34: {0: [120, 110, 70, 90], 12: [130, 120, 75, 95], 24: [140, 130, 80, 100],
                 36: [145, 135, 85, 105], 48: [150, 140, 90, 110], 60: [155, 145, 95, 115],
                 72: [160, 150, 100, 120]},
            50: {0: [70, 60, 40, 50], 12: [75, 65, 42, 52], 24: [80, 70, 45, 55],
                 36: [85, 75, 48, 58], 48: [90, 80, 50, 60], 60: [85, 75, 48, 55],
                 72: [80, 70, 45, 55]},
            64: {0: [35, 30, 20, 25], 12: [38, 32, 21, 26], 24: [42, 36, 23, 28],
                 36: [45, 40, 25, 30], 48: [45, 40, 25, 30], 60: [35, 30, 0, 20],
                 72: [30, 25, 0, 20]},
        },
    }


if __name__ == '__main__':
    import asyncio
    logging.basicConfig(level=logging.INFO)
    path = asyncio.run(render_tc_impacts(
        basin='atl', storm_id='AL072026', storm_name='Demo', storm_type='Hurricane',
        official_forecast=_demo_forecast(), output_dir=fb_paths.output_dir()))
    raise SystemExit(0 if path else 1)
