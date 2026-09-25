#!/usr/bin/env python3
"""fb_wxmath.py — the desk math a forecaster does by hand, as functions.

WHAT LIVES HERE AND WHY IT IS SEPARATE. The Utilities tab used to offer exactly
one calculator: `convert`, a table of static multipliers (KT->MPH, INHG->MB).
Every quantity that is DERIVED rather than rescaled — heat index, wind chill,
wet bulb, density altitude, the crosswind on a runway, the range and bearing
between two points — was not in the app at all, so the answer came off a phone.
This module is those quantities.

Nothing here touches the network or the disk, and nothing imports matplotlib,
so the GUI calls it inline and shows the answer as you type. That is the whole
reason it is a module and not another `frostbyte.py` subcommand: spawning a
Python process that drags in cartopy to compute a heat index would take four
seconds to answer a question worth four milliseconds.

UNITS ARE IN THE NAME. Every function that takes or returns a dimensional
quantity says which unit in its parameter name (`temp_f`, `press_hpa`,
`dist_nm`). Weather work mixes unit systems permanently — Celsius and knots and
inches of mercury and feet, all in the same observation — so a bare `temp`
argument is a bug waiting for a bad day.

ACCURACY CLAIMS. Where a quantity has an official operational definition
(NWS heat index, the 2001 wind chill), that is what is implemented, including
its validity limits, and the function says when you are outside them rather
than returning a confident number nobody should use. Where the honest answer
depends on data we do not have (true sea level pressure needs the 12-hour mean
column temperature, not the current one), the docstring says so and names the
approximation.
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
import math
import re
from datetime import datetime, timedelta, timezone

__all__ = [
    "heat_index_f", "wind_chill_f", "dewpoint_c", "rh_from_dewpoint",
    "wet_bulb_c", "apparent_temp",
    "station_to_altimeter", "altimeter_to_station", "sea_level_pressure",
    "pressure_altitude_ft", "density_altitude_ft",
    "wind_components", "wind_from_uv", "uv_from_wind",
    "great_circle", "destination_point",
    "parse_latlon", "format_dd", "format_dms", "format_ddm",
    "to_mgrs", "from_mgrs", "utm_zone",
    "parse_dtg", "format_dtg", "synoptic_cycle", "cycle_age_hours",
    "c_to_f", "f_to_c", "kt_to_mps", "mps_to_kt", "m_to_ft", "ft_to_m",
    "hpa_to_inhg", "inhg_to_hpa", "nm_to_km", "km_to_nm",
]

# --------------------------------------------------------------------------
# Small unit helpers. The `convert` CLI table covers these too; they exist here
# so the derived quantities below can be written in whatever unit their
# official formula is defined in without the caller having to care.
# --------------------------------------------------------------------------
def c_to_f(c):  return c * 9.0 / 5.0 + 32.0
def f_to_c(f):  return (f - 32.0) * 5.0 / 9.0
def kt_to_mps(kt):  return kt * 0.514444
def mps_to_kt(ms):  return ms / 0.514444
def m_to_ft(m):  return m * 3.280839895
def ft_to_m(ft):  return ft * 0.3048
def hpa_to_inhg(hpa):  return hpa / 33.8638866667
def inhg_to_hpa(inhg):  return inhg * 33.8638866667
def nm_to_km(nm):  return nm * 1.852
def km_to_nm(km):  return km / 1.852


# ==========================================================================
# Thermodynamics
# ==========================================================================
def heat_index_f(temp_f, rh_pct):
    """NWS heat index in °F. -> (value, note)

    The Rothfusz regression the NWS actually publishes, including both of its
    adjustments (dry-and-hot, humid-and-warm) and the low-end Steadman average
    that the NWS substitutes below about 80 °F.

    `note` is the honesty field. Heat index is a shade-and-light-wind construct
    that means nothing at 60 °F or 20 % RH; rather than return a number that
    looks authoritative, the note says the apparent temperature is just the air
    temperature down there. Anything showing this to a user should show the
    note with it."""
    t, rh = float(temp_f), max(0.0, min(100.0, float(rh_pct)))
    # Steadman's simple form first — the NWS uses it, averaged with the dry
    # bulb, to decide whether the full regression applies at all.
    simple = 0.5 * (t + 61.0 + ((t - 68.0) * 1.2) + (rh * 0.094))
    if (simple + t) / 2.0 < 80.0:
        return simple, ("below the regression's range — at these temperatures "
                        "the heat index is essentially the air temperature")
    hi = (-42.379 + 2.04901523 * t + 10.14333127 * rh
          - 0.22475541 * t * rh - 6.83783e-3 * t * t
          - 5.481717e-2 * rh * rh + 1.22874e-3 * t * t * rh
          + 8.5282e-4 * t * rh * rh - 1.99e-6 * t * t * rh * rh)
    note = ""
    if rh < 13.0 and 80.0 <= t <= 112.0:
        hi -= ((13.0 - rh) / 4.0) * math.sqrt((17.0 - abs(t - 95.0)) / 17.0)
        note = "dry-air adjustment applied"
    elif rh > 85.0 and 80.0 <= t <= 87.0:
        hi += ((rh - 85.0) / 10.0) * ((87.0 - t) / 5.0)
        note = "humid-air adjustment applied"
    return hi, note


def wind_chill_f(temp_f, wind_mph):
    """NWS/Environment Canada 2001 wind chill in °F. -> (value, note)

    Defined only for T <= 50 °F and wind > 3 mph, and the formula misbehaves
    outside that (it will happily tell you a 70 °F day feels like 64). Outside
    the envelope this returns the air temperature and says why."""
    t, v = float(temp_f), max(0.0, float(wind_mph))
    if t > 50.0:
        return t, "wind chill is undefined above 50 °F"
    if v <= 3.0:
        return t, "wind chill needs more than 3 mph of wind"
    v16 = v ** 0.16
    return (35.74 + 0.6215 * t - 35.75 * v16 + 0.4275 * t * v16), ""


def dewpoint_c(temp_c, rh_pct):
    """Dew point in °C from temperature and relative humidity.

    Alduchov-Eskridge coefficients for the Magnus form — the same pair MetPy
    defaults to, good to ~0.1 °C over the range weather happens in."""
    a, b = 17.625, 243.04
    rh = max(0.01, min(100.0, float(rh_pct)))
    t = float(temp_c)
    gamma = math.log(rh / 100.0) + (a * t) / (b + t)
    return (b * gamma) / (a - gamma)


def rh_from_dewpoint(temp_c, dewpoint_c_val):
    """Relative humidity (%) from temperature and dew point, both °C.

    The exact inverse of dewpoint_c(), so the two round-trip."""
    a, b = 17.625, 243.04
    t, td = float(temp_c), float(dewpoint_c_val)
    return 100.0 * math.exp((a * td) / (b + td) - (a * t) / (b + t))


def wet_bulb_c(temp_c, rh_pct):
    """Wet bulb temperature in °C (Stull 2011 empirical fit). -> (value, note)

    Fitted at sea level pressure, and stated by Stull as accurate to about
    ±0.3 °C for RH between 5 % and 99 % and temperatures between -20 °C and
    50 °C. Outside that it degrades quietly, so the note flags it — this is the
    number wet bulb globe temperature and aircraft icing decisions key off, and
    silently wrong is the wrong failure mode."""
    t, rh = float(temp_c), max(0.01, min(100.0, float(rh_pct)))
    tw = (t * math.atan(0.151977 * math.sqrt(rh + 8.313659))
          + math.atan(t + rh) - math.atan(rh - 1.676331)
          + 0.00391838 * (rh ** 1.5) * math.atan(0.023101 * rh)
          - 4.686035)
    note = ""
    if not (-20.0 <= t <= 50.0) or rh < 5.0:
        note = ("outside the fit's stated range (-20…50 °C, RH ≥ 5 %) — "
                "treat as approximate")
    return tw, note


def apparent_temp(temp_f, rh_pct, wind_mph):
    """What it feels like: heat index when it's hot, wind chill when it's cold,
    the air temperature in between. -> (value_f, which, note)

    `which` is 'heat index', 'wind chill' or 'ambient', so the caller can label
    the number instead of asserting one or the other."""
    if temp_f >= 80.0:
        v, note = heat_index_f(temp_f, rh_pct)
        return v, "heat index", note
    if temp_f <= 50.0 and wind_mph > 3.0:
        v, note = wind_chill_f(temp_f, wind_mph)
        return v, "wind chill", note
    return float(temp_f), "ambient", "neither heat index nor wind chill applies"


# ==========================================================================
# Pressure and altitude
#
# The altimeter pair below is the standard-atmosphere reduction, which IS the
# definition of an altimeter setting: the sea level pressure that would put a
# standard-atmosphere altimeter at field elevation. Its own test is that an ISA
# station pressure at any elevation reduces to exactly 1013.25.
# ==========================================================================
_ISA_LAPSE_TERM = 2.25577e-5      # 0.0065 K/m over 288.15 K
_ISA_EXP = 5.25588


def _isa_ratio(elev_m):
    return (1.0 - _ISA_LAPSE_TERM * float(elev_m)) ** _ISA_EXP


def station_to_altimeter(press_hpa, elev_m):
    """Station pressure (hPa) at `elev_m` -> altimeter setting (hPa)."""
    return float(press_hpa) / _isa_ratio(elev_m)


def altimeter_to_station(altimeter_hpa, elev_m):
    """Altimeter setting (hPa) -> station pressure (hPa) at `elev_m`."""
    return float(altimeter_hpa) * _isa_ratio(elev_m)


def sea_level_pressure(press_hpa, elev_m, temp_c):
    """Station pressure -> sea level pressure (hPa), hypsometric reduction.

    NOT the official SLP on a METAR. The NWS reduction uses the mean
    temperature of the fictitious air column over the last twelve hours; this
    uses the current station temperature, which is the standard field
    approximation and the only one possible from a single observation. Expect
    agreement within a hPa or two in ordinary conditions and worse over high
    ground on a day with a big diurnal swing — which is exactly the case the
    twelve-hour mean exists to handle."""
    h, t_k = float(elev_m), float(temp_c) + 273.15
    # Column mean temperature: station temp plus half the standard lapse over
    # the column, which is what the (T + 0.0065h/2) term amounts to.
    return float(press_hpa) * math.exp((9.80665 * h)
                                       / (287.05 * (t_k + 0.00325 * h)))


def pressure_altitude_ft(altimeter_inhg, elev_ft):
    """Pressure altitude (ft): what the altimeter reads with 29.92 set."""
    return (29.92 - float(altimeter_inhg)) * 1000.0 + float(elev_ft)


def density_altitude_ft(station_press_inhg, temp_f):
    """Density altitude (ft) from STATION pressure (inHg) and temperature.

    The National Weather Service wxcalc form. Note the input is station
    pressure, not the altimeter setting — feeding it an altimeter setting is
    the classic way to under-read density altitude on a hot day at a high field
    by a thousand feet. pressure_altitude_ft() takes the altimeter setting;
    this one does not."""
    p, t_r = float(station_press_inhg), float(temp_f) + 459.67
    return 145442.16 * (1.0 - ((17.326 * p) / t_r) ** 0.235)


# ==========================================================================
# Wind
# ==========================================================================
def wind_components(runway_heading_deg, wind_dir_deg, wind_speed):
    """Head/tail and crosswind on a heading. -> dict

    `runway_heading_deg` is the magnetic-or-true heading you are flying or
    landing on — the caller keeps the reference frame straight, the arithmetic
    does not care. `wind_dir_deg` is where the wind is FROM, weather
    convention. Returns the signed along-track component (positive = headwind),
    the signed cross component (positive = from the right), and their
    magnitudes with plain-language sides, in whatever speed unit went in."""
    delta = math.radians(float(wind_dir_deg) - float(runway_heading_deg))
    v = float(wind_speed)
    head = v * math.cos(delta)          # + into the nose, - up the tail
    cross = v * math.sin(delta)         # + from the right
    return {
        "headwind": head,
        "crosswind": cross,
        "along_label": "headwind" if head >= 0 else "tailwind",
        "cross_label": "from the right" if cross >= 0 else "from the left",
        "along_mag": abs(head),
        "cross_mag": abs(cross),
    }


def uv_from_wind(wind_dir_deg, wind_speed):
    """Meteorological direction/speed -> (u, v) vector components.

    Wind direction is the direction the wind blows FROM, so both components
    carry the minus sign that trips everyone up the first time."""
    r = math.radians(float(wind_dir_deg))
    return -float(wind_speed) * math.sin(r), -float(wind_speed) * math.cos(r)


def wind_from_uv(u, v):
    """(u, v) -> (direction FROM in degrees, speed). Inverse of uv_from_wind."""
    speed = math.hypot(float(u), float(v))
    if speed < 1e-9:
        return 0.0, 0.0
    d = (math.degrees(math.atan2(-float(u), -float(v)))) % 360.0
    return d, speed


# ==========================================================================
# Geodesy
#
# pyproj is already a hard dependency (cartopy pulls it), so when it is
# importable these run on the WGS84 ellipsoid — the answer a GPS would give.
# The spherical fallback keeps the module usable standalone and is within about
# 0.3 % of the ellipsoidal answer, which is fine for a range ring and not fine
# for a firing solution; `method` in the result says which one answered.
# ==========================================================================
_EARTH_R_NM = 6371.0088 / 1.852        # mean Earth radius in nautical miles


def _geod():
    try:
        from pyproj import Geod
        return Geod(ellps="WGS84")
    except Exception:                                        # noqa: BLE001
        return None


def great_circle(lat1, lon1, lat2, lon2):
    """Range and bearing between two points. -> dict

    Distance in nautical miles (the unit everything marine and aviation is
    quoted in) with kilometers and statute miles alongside, initial bearing
    (the course you leave on) and final bearing (the course you arrive on).
    Those two differ by more than people expect on any long leg — a great
    circle from Norfolk to Rota starts and ends on courses 20° apart."""
    lat1, lon1, lat2, lon2 = map(float, (lat1, lon1, lat2, lon2))
    g = _geod()
    if g is not None:
        fwd, back, dist_m = g.inv(lon1, lat1, lon2, lat2)
        return {"nm": dist_m / 1852.0, "km": dist_m / 1000.0,
                "sm": dist_m / 1609.344,
                "initial_bearing": fwd % 360.0,
                "final_bearing": (back + 180.0) % 360.0,
                "method": "WGS84 ellipsoid"}
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    dp = p2 - p1
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    nm = _EARTH_R_NM * c
    y = math.sin(dlon) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlon)
    initial = math.degrees(math.atan2(y, x)) % 360.0
    y2 = math.sin(-dlon) * math.cos(p1)
    x2 = math.cos(p2) * math.sin(p1) - math.sin(p2) * math.cos(p1) * math.cos(dlon)
    final = (math.degrees(math.atan2(y2, x2)) + 180.0) % 360.0
    return {"nm": nm, "km": nm * 1.852, "sm": nm * 1.15078,
            "initial_bearing": initial, "final_bearing": final,
            "method": "spherical"}


def destination_point(lat, lon, bearing_deg, dist_nm):
    """Where you end up: start point, true bearing, range in nm. -> (lat, lon)"""
    lat, lon = float(lat), float(lon)
    brg, dist = float(bearing_deg), float(dist_nm)
    g = _geod()
    if g is not None:
        lon2, lat2, _back = g.fwd(lon, lat, brg, dist * 1852.0)
        return lat2, ((lon2 + 180.0) % 360.0) - 180.0
    d = dist / _EARTH_R_NM
    p1, l1, b = math.radians(lat), math.radians(lon), math.radians(brg)
    p2 = math.asin(math.sin(p1) * math.cos(d)
                   + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), ((math.degrees(l2) + 540.0) % 360.0) - 180.0


# ==========================================================================
# Coordinates
# ==========================================================================
_LAT_RE = r'[NnSs]'
_LON_RE = r'[EeWw]'


def _dms_to_dd(deg, minute=0.0, sec=0.0, hemi=""):
    dd = abs(float(deg)) + float(minute or 0) / 60.0 + float(sec or 0) / 3600.0
    if str(hemi).upper() in ("S", "W") or float(deg) < 0:
        dd = -dd
    return dd


def parse_latlon(text):
    """Parse a position written any of the ways people actually write them.

    Accepted, in the order tried:
      33.75, -84.39                 decimal degrees, comma or space separated
      33.75N 84.39W                 decimal degrees with hemispheres
      33 45 00 N, 084 23 24 W       degrees minutes seconds
      N33 45.0 W084 23.4            degrees decimal minutes, hemisphere first
      33°45'00"N 084°23'24"W        symbols
      3345N08423W                   packed aviation/military form
      18S UJ 23383 06479            MGRS (delegated to from_mgrs)

    Returns (lat, lon). Raises ValueError with the input echoed back when
    nothing matches — a coordinate that silently parses to the wrong hemisphere
    is worse than one that refuses."""
    s = " ".join(str(text).strip().split())
    if not s:
        raise ValueError("no position given")

    # MGRS first: it is the only form with letters in the middle, so it can be
    # told apart from everything else without ambiguity.
    if re.match(r'^\d{1,2}\s*[C-HJ-NP-X]\s*[A-HJ-NP-Z]{2}\s*[\d\s]+$', s, re.I):
        return from_mgrs(s)

    # Packed form: DDMM(SS)H DDDMM(SS)H with no separators at all.
    m = re.match(r'^(\d{2})(\d{2})(\d{2})?\s*([NnSs])\s*[, ]?\s*'
                 r'(\d{3})(\d{2})(\d{2})?\s*([EeWw])$', s)
    if m:
        lat = _dms_to_dd(m.group(1), m.group(2), m.group(3) or 0, m.group(4))
        lon = _dms_to_dd(m.group(5), m.group(6), m.group(7) or 0, m.group(8))
        return _validated(lat, lon)

    # Everything else: pull the hemisphere letters out, then read the numbers
    # in order. Handles hemisphere-before and hemisphere-after in one pass.
    cleaned = re.sub(r'[°º*]', ' ', s)
    cleaned = re.sub(r"['′]", ' ', cleaned)
    cleaned = re.sub(r'["″]', ' ', cleaned)
    cleaned = cleaned.replace(",", " ")
    hemis = re.findall(r'[NnSsEeWw]', cleaned)
    nums = [float(x) for x in re.findall(r'-?\d+(?:\.\d+)?', cleaned)]
    if len(nums) < 2:
        raise ValueError(f"couldn't read a position from {text!r}")

    lat_h = next((h.upper() for h in hemis if h.upper() in "NS"), "")
    lon_h = next((h.upper() for h in hemis if h.upper() in "EW"), "")
    if len(nums) in (2, 3) and not (len(nums) == 3 and len(hemis) == 2):
        # 2 numbers: plain decimal degrees. 3 with no hemispheres is ambiguous
        # (D M / D or D / D M) so it is refused below rather than guessed at.
        if len(nums) == 2:
            lat, lon = nums[0], nums[1]
            if lat_h:
                lat = _dms_to_dd(abs(lat), 0, 0, lat_h)
            if lon_h:
                lon = _dms_to_dd(abs(lon), 0, 0, lon_h)
            return _validated(lat, lon)
        raise ValueError(f"ambiguous coordinate {text!r} — three numbers could "
                         f"be degrees-minutes on one side and degrees on the "
                         f"other; add the hemisphere letters")
    if len(nums) == 4:      # D M  D M
        lat = _dms_to_dd(nums[0], nums[1], 0, lat_h)
        lon = _dms_to_dd(nums[2], nums[3], 0, lon_h)
        return _validated(lat, lon)
    if len(nums) == 6:      # D M S  D M S
        lat = _dms_to_dd(nums[0], nums[1], nums[2], lat_h)
        lon = _dms_to_dd(nums[3], nums[4], nums[5], lon_h)
        return _validated(lat, lon)
    raise ValueError(f"couldn't read a position from {text!r}")


def _validated(lat, lon):
    if not -90.0 <= lat <= 90.0:
        raise ValueError(f"latitude {lat:.4f} is off the planet")
    if not -180.0 <= lon <= 360.0:
        raise ValueError(f"longitude {lon:.4f} is off the planet")
    if lon > 180.0:
        lon -= 360.0
    return lat, lon


def format_dd(lat, lon, places=4):
    """Signed decimal degrees — the form every script and API here wants."""
    return f"{lat:.{places}f}, {lon:.{places}f}"


def format_dms(lat, lon):
    """Degrees / minutes / seconds with hemisphere letters."""
    def one(v, pos, neg, width):
        h = pos if v >= 0 else neg
        v = abs(v)
        d = int(v)
        rem = (v - d) * 60.0
        mnt = int(rem)
        sec = (rem - mnt) * 60.0
        if round(sec, 1) >= 60.0:       # carry, so 33 59 60.0 never prints
            sec = 0.0
            mnt += 1
        if mnt >= 60:
            mnt = 0
            d += 1
        return f"{d:0{width}d}°{mnt:02d}'{sec:04.1f}\"{h}"
    return f"{one(lat, 'N', 'S', 2)} {one(lon, 'E', 'W', 3)}"


def format_ddm(lat, lon):
    """Degrees and decimal minutes — how a nav plotter and a buoy report it."""
    def one(v, pos, neg, width):
        h = pos if v >= 0 else neg
        v = abs(v)
        d = int(v)
        mnt = (v - d) * 60.0
        if round(mnt, 2) >= 60.0:
            mnt = 0.0
            d += 1
        return f"{d:0{width}d}°{mnt:05.2f}'{h}"
    return f"{one(lat, 'N', 'S', 2)} {one(lon, 'E', 'W', 3)}"


# --- MGRS -----------------------------------------------------------------
# fb_bathy_location.py declined to implement this, for a good reason it wrote
# down: the 100 km square lettering has more than one scheme, and a subtly
# wrong one puts you kilometers off with no error to notice. What makes it
# tractable here is that the ambiguity is a DATUM question — the alternate
# column sets belong to Bessel-ellipsoid datums (ED50, Tokyo). Everything in
# this app is WGS84, where the scheme is the standard AA one, so the answer is
# well defined as long as the WGS84-only limit is stated and enforced.
#
# Column letters cycle A-Z (I and O dropped) in 100 km steps of easting, with
# the start letter set by zone mod 3. Row letters cycle A-V (I, O dropped) in
# 100 km steps of northing, offset half the alphabet on even zones, repeating
# every 2000 km.
_COL_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"        # 24, I and O removed
_ROW_LETTERS = "ABCDEFGHJKLMNPQRSTUV"            # 20, I and O removed
_BANDS = "CDEFGHJKLMNPQRSTUVWX"                  # 8° bands from 80S to 84N


def _lat_band(lat):
    if lat >= 84.0:
        return "X"          # the band is 12° tall at the top, not 8
    if lat < -80.0:
        raise ValueError("MGRS here covers 80°S to 84°N; use UPS below that")
    idx = int((lat + 80.0) / 8.0)
    return _BANDS[min(idx, len(_BANDS) - 1)]


def utm_zone(lat, lon):
    """UTM zone number for a position, including the two exceptions.

    Zone 32 is widened westward over southern Norway, and zones 31/33/35/37 are
    redrawn over Svalbard. Both are in the standard and both are real: get them
    wrong and a Norwegian position lands in the wrong zone, which changes the
    100 km square letters and therefore the whole grid reference."""
    lat, lon = float(lat), float(lon)
    lon = ((lon + 180.0) % 360.0) - 180.0
    zone = int((lon + 180.0) / 6.0) + 1
    if 56.0 <= lat < 64.0 and 3.0 <= lon < 12.0:
        zone = 32
    if 72.0 <= lat < 84.0:
        if 0.0 <= lon < 9.0:
            zone = 31
        elif 9.0 <= lon < 21.0:
            zone = 33
        elif 21.0 <= lon < 33.0:
            zone = 35
        elif 33.0 <= lon < 42.0:
            zone = 37
    return zone


def _utm_transformer(zone, south, inverse=False):
    from pyproj import Transformer
    proj = (f"+proj=utm +zone={zone} +datum=WGS84 +units=m +no_defs"
            + (" +south" if south else ""))
    return (Transformer.from_crs("EPSG:4326", proj, always_xy=True)
            if not inverse
            else Transformer.from_crs(proj, "EPSG:4326", always_xy=True))


def to_mgrs(lat, lon, precision=5):
    """Position -> MGRS grid reference, WGS84 only.

    `precision` is digits per axis: 5 gives 1 m, 4 gives 10 m, 3 gives 100 m,
    2 gives 1 km, 1 gives 10 km — the usual military ladder. Needs pyproj for
    the UTM projection itself."""
    lat, lon = float(lat), float(lon)
    if not 1 <= int(precision) <= 5:
        raise ValueError("MGRS precision is 1-5 digits per axis")
    band = _lat_band(lat)
    zone = utm_zone(lat, lon)
    tf = _utm_transformer(zone, lat < 0)
    easting, northing = tf.transform(lon, lat)
    # 100 km square: column from the easting (zone-dependent start letter),
    # row from the northing (offset on even zones, wrapping every 2000 km).
    col_idx = int(easting // 100000.0) - 1          # 100000 m false easting -> 'A'
    set_num = (zone - 1) % 3
    col = _COL_LETTERS[(set_num * 8 + col_idx) % 24]
    row_idx = int((northing % 2000000.0) // 100000.0)
    if zone % 2 == 0:
        row_idx = (row_idx + 5) % 20
    row = _ROW_LETTERS[row_idx]
    div = 10 ** (5 - int(precision))
    e = int((easting % 100000.0) // div)
    n = int((northing % 100000.0) // div)
    p = int(precision)
    return f"{zone}{band} {col}{row} {e:0{p}d} {n:0{p}d}"


def from_mgrs(ref):
    """MGRS grid reference -> (lat, lon), WGS84 only.

    Accepts it spaced or packed, upper or lower case. The digit string is split
    in half; an odd count is a malformed reference and is refused rather than
    silently misread as one axis."""
    s = re.sub(r'\s+', '', str(ref)).upper()
    m = re.match(r'^(\d{1,2})([C-HJ-NP-X])([A-HJ-NP-Z])([A-HJ-NP-V])(\d*)$', s)
    if not m:
        raise ValueError(f"{ref!r} is not an MGRS reference")
    zone, band, col, row, digits = (int(m.group(1)), m.group(2), m.group(3),
                                    m.group(4), m.group(5))
    if not 1 <= zone <= 60:
        raise ValueError(f"MGRS zone {zone} is out of range")
    if len(digits) % 2:
        raise ValueError(f"{ref!r} has an odd number of grid digits — a "
                         f"reference carries the same count on each axis")
    half = len(digits) // 2
    if half:
        div = 10 ** (5 - half)
        e_frac = int(digits[:half]) * div
        n_frac = int(digits[half:]) * div
    else:
        e_frac = n_frac = 0

    set_num = (zone - 1) % 3
    col_idx = _COL_LETTERS.index(col) - set_num * 8
    if col_idx < 0:
        col_idx += 24
    easting = (col_idx + 1) * 100000.0 + e_frac

    row_idx = _ROW_LETTERS.index(row)
    if zone % 2 == 0:
        row_idx = (row_idx - 5) % 20
    # The row letters repeat every 2000 km, so the band picks which repeat.
    # Take the 2000 km multiple nearest the band's own northing range.
    band_lat = -80.0 + 8.0 * _BANDS.index(band)
    south = band < "N"
    tf = _utm_transformer(zone, south, inverse=True)
    fwd = _utm_transformer(zone, south)
    _e0, band_n = fwd.transform((zone - 1) * 6.0 - 177.0, band_lat)
    base = row_idx * 100000.0 + n_frac
    n = base + round((band_n - base) / 2000000.0) * 2000000.0
    if n < 0:
        n += 2000000.0
    lon, lat = tf.transform(easting, n)
    return _validated(lat, lon)


# ==========================================================================
# Time
# ==========================================================================
_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def format_dtg(when=None, seconds=False):
    """Datetime -> military date-time group: DDHHMMZ MON YY.

    Anything without a timezone is read as UTC, because a naive local time in a
    Zulu-stamped message is how briefs end up an hour wrong."""
    dt = when or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    stamp = f"{dt.day:02d}{dt.hour:02d}{dt.minute:02d}"
    if seconds:
        stamp += f"{dt.second:02d}"
    return f"{stamp}Z {_MONTHS[dt.month - 1]} {dt.year % 100:02d}"


def parse_dtg(text, now=None):
    """Military DTG -> aware UTC datetime.

    Reads 131200ZAUG26, '131200Z AUG 26', '131200Z' (month and year assumed
    current) and 1312Z. A day-of-month that has not happened yet this month is
    read as last month, the way a message stamped 31 on the 2nd is."""
    now = now or datetime.now(timezone.utc)
    s = " ".join(str(text).strip().upper().split())
    m = re.match(r'^(\d{2})(\d{2})(\d{2})?\s*Z?\s*([A-Z]{3})?\s*(\d{2,4})?$', s)
    if not m:
        raise ValueError(f"{text!r} is not a date-time group")
    day, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    mon_s, yr_s = m.group(4), m.group(5)
    if m.group(3) is None:
        # 1312Z form: four digits are day+hour, minutes zero.
        day, hh, mm = int(m.group(1)), int(m.group(2)), 0
    month = now.month
    if mon_s:
        if mon_s not in _MONTHS:
            raise ValueError(f"{mon_s!r} is not a month")
        month = _MONTHS.index(mon_s) + 1
    year = now.year
    if yr_s:
        year = int(yr_s)
        if year < 100:
            year += 2000
    if not 0 <= hh <= 23 or not 0 <= mm <= 59:
        raise ValueError(f"{text!r} has an impossible time")
    try:
        dt = datetime(year, month, day, hh, mm, tzinfo=timezone.utc)
    except ValueError as e:
        raise ValueError(f"{text!r}: {e}") from None
    if not mon_s and dt > now + timedelta(hours=1):
        # No month given and the stamp is in the future -> it was last month.
        month -= 1
        if month == 0:
            month, year = 12, year - 1
        dt = datetime(year, month, day, hh, mm, tzinfo=timezone.utc)
    return dt


def synoptic_cycle(when=None, every_hours=6, lag_hours=0.0):
    """The most recent synoptic cycle at or before `when`, minus a posting lag.

    `lag_hours` is how long after cycle time the data actually shows up: ask
    for the GFS with lag 4 at 0330Z and you get 18Z yesterday, not 00Z, because
    00Z is not on the wire yet. Cycle rollover on the wall clock is not the
    same event as guidance landing, and treating them as one is how a chart
    gets replotted under a header for a run that does not exist."""
    dt = when or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc) - timedelta(hours=float(lag_hours))
    hour = (dt.hour // int(every_hours)) * int(every_hours)
    return dt.replace(hour=hour, minute=0, second=0, microsecond=0)


def cycle_age_hours(cycle, now=None):
    """How old a cycle is, in hours. Negative means it is in the future."""
    now = now or datetime.now(timezone.utc)
    if cycle.tzinfo is None:
        cycle = cycle.replace(tzinfo=timezone.utc)
    return (now - cycle).total_seconds() / 3600.0
