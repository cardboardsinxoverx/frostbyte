#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""FrostByte — station MOS guidance, and the raw model it corrects.

Six text guidance products, one station at a time:

  MAV  GFS MOS            3-hourly to 72 h, 00/06/12/18Z
  MET  NAM MOS            3-hourly to 72 h, 00/12Z
  MEX  GFS extended MOS   12-hourly to 192 h, 00/12Z
  LAV  GFS LAMP           hourly to ~25 h, every hour
  NBS  NBM short range    3-hourly to 72 h, hourly runs
  NBE  NBM extended       12-hourly to 264 h, hourly runs

WHERE IT COMES FROM. IEM's MOS service (api/1/mos.json) parses the NWS
bulletins into one JSON row per valid time, a few KB per station. The raw
bulletins on NOMADS are whole-country files (the NBS alone is 30 MB), so
asking IEM for one station is the light road.

WHAT IEM GETS WRONG, checked against the raw bulletins on 2026-09-30:
  * A row that holds ONE number per column (MEX/NBE T12, NBS T06/T12) is
    parsed as if it held a MAV-style "tstm/svr" pair: the pair reads
    "previous column / this column", so the true value is the `_2` half.
    MEX proves it: its T24 cannot sit below either T12 inside its window,
    and only the `_2` series respects that.
  * MAV/MET T12 comes through for one column of five. The row is left off
    rather than drawn mostly empty; T06 carries the same information.
  * WDR arrives in degrees (the bulletin writes tens of degrees).
  * NBS/NBE units stay the bulletin's: CIG and LCB in hundreds of feet
    (-88 = unlimited), VIS in tenths of a mile, Q06/Q12/Q24 in hundredths.

THE RAW MODEL beside it is the station's BUFKIT surface series from IEM's
BUFKIT service (the same archive products/skewt.py reads profiles from):
hourly 2 m temperature and dewpoint, 10 m wind, precipitation and cloud
layers for the run the MOS was built on. When that run is not in yet, the
latest one is used and says so; when the station is not a BUFKIT site, the
nearest one is used and says how far away it is.

THE OBSERVATIONS are the station's METARs since the guidance was issued
(aviationweather.gov), so the chart shows how the forecast is verifying.

Everything here is data: no Qt, no matplotlib. products/mos_guidance.py
draws it.

USAGE:
  python3 fb_mos.py KDSM --guidance MAV
  python3 fb_mos.py KDSM --guidance NBS --raw gfs --json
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
import json
import math
import time
import logging
import argparse
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("fb_mos")

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "mos")
except Exception:                                          # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "mos")

HEADERS = {"User-Agent": "FrostByte-mos/1.0 (weather analysis)"}
IEM_MOS = "https://mesonet.agron.iastate.edu/api/1/mos.json"
IEM_BUFKIT = "https://mesonet.agron.iastate.edu/api/1/nws/bufkit.txt"
AWC_METAR = "https://aviationweather.gov/api/data/metar"
TIMEOUT_S = 40

LATEST_TTL_S = 600.0        # a new cycle can land any time; ten minutes
PINNED_TTL_S = 86400.0      # a named run never changes
STALE_OK_S = 6 * 3600.0     # a failed fetch may fall back this far
OBS_TTL_S = 300.0


class MOSError(RuntimeError):
    """A fetch that has an answer a reader should see verbatim."""


# code: the bulletin's name. iem: IEM's model id. parent: the BUFKIT model
# the guidance is built on (or read against). cats: CIG/VIS are MOS
# categories rather than values.
Guide = namedtuple("Guide", "code iem name parent cats rows")

# Rows in bulletin order. A row with no value in any column is dropped at
# draw time, so a station that does not carry an element (no SWH inland,
# no gusts in the LAMP most hours) simply lacks the line.
_MAV_ROWS = ("X/N", "TMP", "DPT", "CLD", "WDR", "WSP", "P06", "P12", "Q06",
             "Q12", "T06", "POZ", "POS", "TYP", "SNW", "CIG", "VIS", "OBV")
GUIDANCE = {
    "MAV": Guide("MAV", "GFS", "GFS MOS", "gfs", True, _MAV_ROWS),
    "MET": Guide("MET", "NAM", "NAM MOS", "nam", True, _MAV_ROWS),
    "MEX": Guide("MEX", "MEX", "GFS extended MOS", "gfs", True,
                 ("X/N", "TMP", "DPT", "CLD", "WND", "P12", "P24", "Q12",
                  "Q24", "T12", "T24", "PZP", "PSN", "PRS", "TYP", "SNW")),
    "LAV": Guide("LAV", "LAV", "GFS LAMP", "hrrr", True,
                 ("TMP", "DPT", "WDR", "WSP", "WGS", "P01", "PPO", "PCO",
                  "P06", "LP1", "LC1", "CP1", "CC1", "POZ", "POS", "TYP",
                  "CLD", "CIG", "CCG", "VIS", "CVS", "OBV")),
    "NBS": Guide("NBS", "NBS", "NBM short range", "gfs", False,
                 ("TXN", "XND", "TMP", "TSD", "DPT", "DSD", "WBG", "SKY",
                  "SSD", "WDR", "WSP", "WSD", "GST", "GSD", "P06", "P12",
                  "Q06", "Q12", "DUR", "T03", "T06", "T12", "PZR", "PSN",
                  "PPL", "PRA", "S06", "SLV", "I06", "CIG", "IFC", "LCB",
                  "VIS", "IFV", "MHT", "TWD", "TWS", "SOL", "SWH")),
    "NBE": Guide("NBE", "NBE", "NBM extended", "gfs", False,
                 ("TXN", "XND", "TMP", "TSD", "DPT", "DSD", "WBG", "SKY",
                  "SSD", "WDR", "WSP", "WSD", "GST", "GSD", "P12", "Q12",
                  "Q24", "DUR", "T12", "PZR", "PSN", "PPL", "PRA", "S12",
                  "S24", "SLV", "I12", "SOL", "SWH")),
}
ORDER = ("MAV", "MET", "MEX", "LAV", "NBS", "NBE")

# The BUFKIT models IEM serves, by the names the GUI and CLI use.
RAW_MODELS = {"gfs": "GFS", "nam": "NAM", "namm": "NAM4KM", "rap": "RAP",
              "hrrr": "HRRR"}
RAW_LABEL = {"gfs": "GFS", "nam": "NAM", "namm": "NAM 3 km", "rap": "RAP",
             "hrrr": "HRRR"}

# Bulletin code -> IEM field, for the rows that are a plain rename.
_FIELD = {
    "X/N": "n_x", "TXN": "txn", "XND": "xnd", "TMP": "tmp", "DPT": "dpt",
    "TSD": "tsd", "DSD": "dsd", "WBG": "wbg", "CLD": "cld", "SKY": "sky",
    "SSD": "ssd", "WSP": "wsp", "WND": "wsp", "WSD": "wsd", "GST": "gst",
    "WGS": "gst", "GSD": "gsd", "P01": "p01", "PPO": "ppo", "PCO": "pco",
    "P06": "p06", "P12": "p12", "P24": "p24", "Q06": "q06", "Q12": "q12",
    "Q24": "q24", "DUR": "dur", "T03": "t03", "T24": "t24", "LP1": "lp1",
    "LC1": "lc1", "CP1": "cp1", "CC1": "cc1", "POZ": "poz", "POS": "pos",
    "PZP": "pzp", "PSN": "psn", "PRS": "prs", "PZR": "pzr", "PPL": "ppl",
    "PRA": "pra", "TYP": "typ", "SNW": "snw", "S06": "s06", "S12": "s12",
    "S24": "s24", "SLV": "slv", "I06": "i06", "I12": "i12", "CIG": "cig",
    "CCG": "ccg", "IFC": "ifc", "LCB": "lcb", "VIS": "vis", "CVS": "cvs",
    "IFV": "ifv", "OBV": "obv", "MHT": "mht", "TWD": "twd", "TWS": "tws",
    "SOL": "sol", "SWH": "swh",
}
# Rows the bulletin writes in tens of degrees and IEM hands back in degrees.
# (TWD, the NBM's transport-wind direction, IEM leaves in tens.)
_TENS_OF_DEGREES = ("WDR",)

# MOS ceiling / visibility categories (MAV, MET, LAMP), as the lower edge of
# each class in feet and statute miles. Enough to decide a flight category.
CIG_CAT_FT = {1: 0, 2: 200, 3: 500, 4: 1000, 5: 2000, 6: 3100, 7: 6600,
              8: 12001}
VIS_CAT_MI = {1: 0.0, 2: 0.5, 3: 1.0, 4: 2.0, 5: 3.0, 6: 6.0, 7: 7.0}
CIG_CAT_TEXT = {1: "<200 ft", 2: "200–400", 3: "500–900", 4: "1000–1900",
                5: "2000–3000", 6: "3100–6500", 7: "6600–12000",
                8: ">12000 ft"}
VIS_CAT_TEXT = {1: "<½ mi", 2: "½–<1", 3: "1–<2", 4: "2–<3", 5: "3–5",
                6: "6", 7: ">6 mi"}
FLIGHT_CATS = ("LIFR", "IFR", "MVFR", "VFR")


# ===========================================================================
# SMALL HELPERS
# ===========================================================================
def normalize_station(s):
    """'dsm' -> 'KDSM'. IEM wants the four-letter ICAO for airports (some
    three-letter ids are ambiguous), and the CONUS habit is to drop the K."""
    s = re.sub(r"[^A-Za-z0-9]", "", str(s or "")).upper()
    if len(s) == 3 and s.isalpha():
        s = "K" + s
    return s


def _utc(s):
    """IEM's '2026-09-30T06:00:00.000' / '2026-09-30 06:00' -> aware UTC."""
    if s is None:
        return None
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=timezone.utc)
    try:                                   # our own isoformat, offset and all
        d = datetime.fromisoformat(str(s).strip())
        return d.astimezone(timezone.utc) if d.tzinfo else \
            d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    t = str(s).strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(t, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _num(v):
    """A float, or None for anything missing, blank or a bulletin fill."""
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or x in (999.0, 9999.0, -99.0, -9999.0):
        return None
    return x


def _text(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _runtime_param(runtime):
    return _utc(runtime).strftime("%Y-%m-%dT%H:%M") if runtime else None


# ===========================================================================
# DISK CACHE
# ===========================================================================
def _cache_path(*parts):
    name = "_".join(re.sub(r"[^A-Za-z0-9.-]", "-", str(p)) for p in parts)
    return os.path.join(CACHE_DIR, name + ".json")


def _read_cache(path, max_age_s):
    try:
        if time.time() - os.path.getmtime(path) > max_age_s:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_cache(path, obj):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        pass


def _cached_get(path, ttl, fetch):
    """Fresh cache, else fetch, else a stale cache inside STALE_OK_S, else the
    fetch's own error. `fetch` returns the object to keep or raises.

    A kept {"missing": True} answer only lives LATEST_TTL_S whatever `ttl`
    says: a run that is not in yet is the usual reason for one, and pinning
    that for a day would hide the run once it lands."""
    hit = _read_cache(path, ttl)
    if isinstance(hit, dict) and hit.get("missing") and \
            _read_cache(path, LATEST_TTL_S) is None:
        hit = None
    if hit is not None:
        return hit
    try:
        obj = fetch()
    except MOSError:
        raise
    except Exception as e:                                 # noqa: BLE001
        stale = _read_cache(path, STALE_OK_S)
        if stale is not None:
            log.warning("fetch failed (%s); using the cached copy", e)
            return stale
        raise MOSError(f"Could not reach the data service: {e}") from e
    _write_cache(path, obj)
    return obj


# ===========================================================================
# MOS
# ===========================================================================
def fetch_rows(station, guidance, runtime=None):
    """IEM's rows for one station and guidance, oldest valid time first.
    Raises MOSError with a reader-facing message when there are none."""
    station = normalize_station(station)
    g = GUIDANCE[guidance]
    rt = _runtime_param(runtime)
    path = _cache_path(station, g.code, rt or "latest")

    def fetch():
        params = {"station": station, "model": g.iem}
        if rt:
            params["runtime"] = rt
        r = requests.get(IEM_MOS, params=params, headers=HEADERS,
                         timeout=TIMEOUT_S)
        if r.status_code in (404, 422):
            when = f" for the {rt}Z run" if rt else ""
            raise MOSError(f"No {g.name} ({g.code}) for {station}{when}. "
                           "MAV/MET/MEX cover about 2,000 US sites, the LAMP "
                           "about 1,500, the NBM text several thousand "
                           "worldwide.")
        r.raise_for_status()
        rows = (r.json() or {}).get("data") or []
        if not rows:
            raise MOSError(f"No {g.name} ({g.code}) for {station}.")
        return rows

    rows = _cached_get(path, PINNED_TTL_S if rt else LATEST_TTL_S, fetch)
    return sorted(rows, key=lambda r: str(r.get("ftime_utc") or r.get("ftime")))


def _cell(code, row, g):
    """One bulletin cell out of one IEM row, rectified (see the docstring)."""
    if code == "T06":
        if g.code == "NBS":
            return _num(row.get("t06_2"))
        return _text(row.get("t06"))               # MAV/MET/LAMP "tstm/svr"
    if code == "T12":
        return _num(row.get("t12_2"))              # MEX, NBS, NBE
    if code in _TENS_OF_DEGREES:
        x = _num(row.get(_FIELD.get(code, code.lower())))
        return None if x is None else int(round(x / 10.0))
    field = _FIELD.get(code, code.lower())
    v = row.get(field)
    if code in ("CLD", "TYP", "OBV", "PCO", "LC1", "CC1"):
        return _text(v)
    return _num(v)


def bulletin(rows, guidance, lon=None):
    """IEM rows -> the bulletin as data:

        {"station", "guidance", "name", "runtime", "times": [UTC, ...],
         "rows": {code: [cell, ...]}, "maxmin": [(time, value, "max"|"min")]}

    Row order is the bulletin's; empty rows are kept (the drawer drops
    them) so a caller can ask for one by name without a KeyError."""
    g = GUIDANCE[guidance]
    times = [_utc(r.get("ftime_utc") or r.get("ftime")) for r in rows]
    out = {c: [_cell(c, r, g) for r in rows] for c in g.rows}
    runtime = _utc(rows[0].get("runtime_utc") or rows[0].get("runtime")) \
        if rows else None
    station = normalize_station(rows[0].get("station")) if rows else ""
    return {"station": station, "guidance": g.code, "name": g.name,
            "runtime": runtime, "times": times, "rows": out,
            "maxmin": max_min(times, out.get("X/N") or out.get("TXN") or [],
                              lon)}


def max_min(times, values, lon=None):
    """[(time, value, 'max'|'min')] for the X/N (or TXN) row.

    Which one a column holds is a fact about the station's clock, not the
    UTC hour: the daytime max is valid at the end of the local day (00Z in
    the CONUS), the overnight min at the end of the local morning (12Z).
    With the longitude in hand the local solar hour decides; without it the
    CONUS convention does."""
    out = []
    for t, v in zip(times, values):
        if t is None or v is None:
            continue
        hour = t.hour + t.minute / 60.0
        if lon is not None:
            hour = (hour + float(lon) / 15.0) % 24.0
            kind = "max" if 12.0 <= hour < 24.0 else "min"
        else:
            kind = "max" if t.hour in (18, 21, 0, 3) else "min"
        out.append((t, v, kind))
    return out


# ===========================================================================
# CEILING, VISIBILITY, FLIGHT CATEGORY
# ===========================================================================
def ceiling_ft(guidance, cig):
    """A guidance CIG cell -> feet (lower edge of the class for MOS
    categories), inf for unlimited, None for missing."""
    if cig is None:
        return None
    if GUIDANCE[guidance].cats:
        return CIG_CAT_FT.get(int(cig))
    if cig <= -88:
        return math.inf
    return cig * 100.0


def visibility_mi(guidance, vis):
    """A guidance VIS cell -> statute miles (lower edge for categories)."""
    if vis is None:
        return None
    if GUIDANCE[guidance].cats:
        return VIS_CAT_MI.get(int(vis))
    return vis / 10.0


def flight_category(cig_ft, vis_mi):
    """FAA flight category from a ceiling (ft) and visibility (mi). Either
    may be None (unknown), in which case the other decides alone; both
    unknown is None."""
    if cig_ft is None and vis_mi is None:
        return None
    c = math.inf if cig_ft is None else cig_ft
    v = math.inf if vis_mi is None else vis_mi
    if c < 500 or v < 1.0:
        return "LIFR"
    if c < 1000 or v < 3.0:
        return "IFR"
    if c <= 3000 or v <= 5.0:
        return "MVFR"
    return "VFR"


def guidance_flight_categories(b):
    """[flight category or None] per column of a bulletin."""
    rows, code = b["rows"], b["guidance"]
    cig, vis = rows.get("CIG") or [], rows.get("VIS") or []
    if not any(c is not None for c in cig) and \
            not any(v is not None for v in vis):
        return []
    out = []
    for i in range(len(b["times"])):
        c = cig[i] if i < len(cig) else None
        v = vis[i] if i < len(vis) else None
        out.append(flight_category(ceiling_ft(code, c), visibility_mi(code, v)))
    return out


# Sky cover for the MOS cloud classes, as the middle of each class's octas.
CLD_PCT = {"CL": 0.0, "FW": 19.0, "SC": 44.0, "BK": 75.0, "OV": 100.0,
           "PC": 44.0}


# ===========================================================================
# THE RAW MODEL (BUFKIT surface series)
# ===========================================================================
_STN_ROW = re.compile(r"^\s*-?\d+\s+\d{6}/\d{4}\b")


def parse_bufkit_surface(text):
    """A BUFKIT file's surface section -> {"site", "run", "lat", "lon",
    "rows": [{"time": UTC, <PARAM>: float|None, ...}]}. None when the text
    has no surface section."""
    if not text or "STN YYMMDD/HHMM" not in text:
        return None
    head = text[:text.find("STN YYMMDD/HHMM")]
    site = re.search(r"STID\s*=\s*(\S+)", head)
    run = re.search(r"TIME\s*=\s*(\d{6}/\d{4})", head)
    lat = re.search(r"SLAT\s*=\s*(-?[\d.]+)", head)
    lon = re.search(r"SLON\s*=\s*(-?[\d.]+)", head)
    lines = text[text.find("STN YYMMDD/HHMM"):].splitlines()
    names, j = [], 0
    while j < len(lines) and not _STN_ROW.match(lines[j]):
        names += lines[j].split()
        j += 1
    vals = " ".join(lines[j:]).split()
    n = len(names)
    rows = []
    for k in range(0, len(vals) - n + 1, n):
        rec = vals[k:k + n]
        try:
            t = datetime.strptime(rec[1], "%y%m%d/%H%M").replace(
                tzinfo=timezone.utc)
        except ValueError:
            break
        d = {"time": t}
        for name, v in zip(names[2:], rec[2:]):
            try:
                x = float(v)
            except ValueError:
                x = None
            d[name] = None if x is None or x <= -9998.0 else x
        rows.append(d)

    def _t(m):
        return (datetime.strptime(m.group(1), "%y%m%d/%H%M").replace(
            tzinfo=timezone.utc) if m else None)
    return {"site": site.group(1) if site else None, "run": _t(run),
            "lat": float(lat.group(1)) if lat else None,
            "lon": float(lon.group(1)) if lon else None, "rows": rows}


def _dewpoint_c(q_gkg, p_hpa):
    """Dewpoint from specific humidity and pressure (Bolton)."""
    if q_gkg is None or p_hpa is None or q_gkg <= 0:
        return None
    q = q_gkg / 1000.0
    e = q * p_hpa / (0.622 + 0.378 * q)
    if e <= 0:
        return None
    a = math.log(e / 6.112)
    return 243.5 * a / (17.67 - a)


def raw_series(parsed):
    """Parsed BUFKIT surface -> plain series in forecaster units:
    {"times", "tmpf", "dwpf", "wspd_kt", "wdir", "p01_in", "sky_pct",
     "vis_mi"} (lists, None where the file had nothing)."""
    out = {k: [] for k in ("times", "tmpf", "dwpf", "wspd_kt", "wdir",
                           "p01_in", "sky_pct", "vis_mi")}
    for r in parsed.get("rows") or []:
        t2 = r.get("T2MS")
        td = r.get("TD2M")
        if td is None:
            td = _dewpoint_c(r.get("Q2MS"), r.get("PRES"))
        u, v = r.get("UWND"), r.get("VWND")
        if u is not None and v is not None:
            spd = math.hypot(u, v) * 1.943844
            wdir = (270.0 - math.degrees(math.atan2(v, u))) % 360.0
        else:
            spd = wdir = None
        clouds = [r.get(k) for k in ("LCLD", "MCLD", "HCLD")]
        clouds = [c for c in clouds if c is not None]
        sky = None
        if clouds:
            clear = 1.0
            for c in clouds:
                clear *= 1.0 - max(0.0, min(100.0, c)) / 100.0
            sky = 100.0 * (1.0 - clear)      # random overlap of the layers
        vis = r.get("VSBK")
        out["times"].append(r["time"])
        out["tmpf"].append(None if t2 is None else t2 * 1.8 + 32.0)
        out["dwpf"].append(None if td is None else td * 1.8 + 32.0)
        out["wspd_kt"].append(spd)
        out["wdir"].append(wdir)
        p = r.get("P01M")
        out["p01_in"].append(None if p is None else max(0.0, p) / 25.4)
        out["sky_pct"].append(sky)
        out["vis_mi"].append(None if vis is None else vis / 1.609344)
    return out


def window_sums(times, hourly, ends, hours):
    """Sum an hourly series over the `hours` ending at each of `ends`, or
    None where the window is not fully covered by hourly steps (the GFS
    BUFKIT goes 3-hourly past F120, and a 1-h amount at a 3-h step is not a
    3-h amount)."""
    have = {t: v for t, v in zip(times, hourly)}
    out = []
    for end in ends:
        total, ok = 0.0, True
        for h in range(hours):
            v = have.get(end - timedelta(hours=h))
            if v is None:
                ok = False
                break
            total += v
        out.append(total if ok else None)
    return out


def fetch_raw(model, station, runtime=None, lat=None, lon=None):
    """The raw model's surface series at the station for `runtime` (falling
    back to the latest run, then to the nearest BUFKIT site by lat/lon).

    Returns {"model", "site", "run", "distance_km", "pinned", "series"} or
    None when no road gives anything."""
    model = (model or "").lower()
    if model not in RAW_MODELS:
        return None
    station = normalize_station(station)
    rt = _runtime_param(runtime)
    tries = []
    for when in ([rt, None] if rt else [None]):
        tries.append(({"station": station}, when))
    if lat is not None and lon is not None:
        tries.append(({"lat": "%.4f" % lat, "lon": "%.4f" % lon}, rt))
        if rt:
            tries.append(({"lat": "%.4f" % lat, "lon": "%.4f" % lon}, None))
    for where, when in tries:
        key = where.get("station") or "%s,%s" % (where["lat"], where["lon"])
        path = _cache_path("bufkit", model, key, when or "latest")

        def fetch(where=where, when=when):
            params = dict(where, model=RAW_MODELS[model], fall=1)
            if when:
                params["runtime"] = when
            r = requests.get(IEM_BUFKIT, params=params, headers=HEADERS,
                             timeout=TIMEOUT_S)
            if r.status_code in (404, 422):
                return {"missing": True}
            r.raise_for_status()
            parsed = parse_bufkit_surface(r.text)
            if not parsed or not parsed["rows"]:
                return {"missing": True}
            return {"site": parsed["site"], "lat": parsed["lat"],
                    "lon": parsed["lon"],
                    "run": parsed["run"].isoformat() if parsed["run"] else None,
                    "series": _jsonable(raw_series(parsed))}
        try:
            got = _cached_get(path, PINNED_TTL_S if when else LATEST_TTL_S,
                              fetch)
        except MOSError as e:
            log.warning("raw %s: %s", model, e)
            continue
        if got.get("missing"):
            # A miss is cached briefly too, so a station that is not a
            # BUFKIT site does not cost a request per chart.
            continue
        dist = None
        if lat is not None and lon is not None and got.get("lat") is not None:
            dist = _km(lat, lon, got["lat"], got["lon"])
        run = _utc(got.get("run"))
        return {"model": model, "label": RAW_LABEL[model], "site": got["site"],
                "run": run, "distance_km": dist,
                "pinned": bool(rt) and run is not None and
                _runtime_param(run) == rt,
                "series": _from_json(got["series"])}
    return None


def _jsonable(series):
    s = dict(series)
    s["times"] = [t.isoformat() for t in s["times"]]
    return s


def _from_json(series):
    s = dict(series)
    s["times"] = [_utc(t) for t in s["times"]]
    return s


def _km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


def default_raw(guidance):
    """The raw model a guidance is read against: its parent for MOS, the HRRR
    for the hourly LAMP, the GFS for the NBM (a blend has no single parent;
    the GFS is the deterministic run most of its members lean on)."""
    return GUIDANCE[guidance].parent


# ===========================================================================
# OBSERVATIONS
# ===========================================================================
def _vis_mi(v):
    if v is None:
        return None
    s = str(v).strip().rstrip("+")
    try:
        if " " in s:
            whole, frac = s.split(" ", 1)
            n, d = frac.split("/")
            return float(whole) + float(n) / float(d)
        if "/" in s:
            n, d = s.split("/")
            return float(n) / float(d)
        return float(s)
    except (ValueError, ZeroDivisionError):
        return None


def _ceiling_from(clouds):
    for layer in clouds or []:
        if str(layer.get("cover", "")).upper() in ("BKN", "OVC", "OVX", "VV"):
            base = _num(layer.get("base"))
            if base is not None:
                return base
    return math.inf if clouds is not None else None


def fetch_obs(station, since):
    """The station's METARs from `since` to now (at most 7 days), oldest
    first: [{"time", "tmpf", "dwpf", "wspd", "wgst", "wdir", "cig_ft",
    "vis_mi", "fltcat"}]. [] when there are none or the service is down;
    the chart is complete without them."""
    station = normalize_station(station)
    since = _utc(since)
    need = (datetime.now(timezone.utc) - since).total_seconds() / 3600.0 + 1
    # Bucketed, so a chart remade an hour later reuses the same file.
    hours = next((h for h in (3, 12, 24, 48, 72, 168) if h >= need), 168)
    path = _cache_path("obs", station, hours)

    def fetch():
        r = requests.get(AWC_METAR, params={"ids": station, "format": "json",
                                            "hours": hours},
                         headers=HEADERS, timeout=TIMEOUT_S)
        if r.status_code == 204:
            return []
        r.raise_for_status()
        return r.json() or []
    try:
        recs = _cached_get(path, OBS_TTL_S, fetch)
    except MOSError as e:
        log.warning("METARs for %s: %s", station, e)
        return []
    out = []
    for rec in recs:
        try:
            t = datetime.fromtimestamp(int(rec["obsTime"]), tz=timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        if t < since:
            continue
        tc, dc = _num(rec.get("temp")), _num(rec.get("dewp"))
        cig = _ceiling_from(rec.get("clouds"))
        vis = _vis_mi(rec.get("visib"))
        out.append({
            "time": t,
            "tmpf": None if tc is None else tc * 1.8 + 32.0,
            "dwpf": None if dc is None else dc * 1.8 + 32.0,
            "wspd": _num(rec.get("wspd")), "wgst": _num(rec.get("wgst")),
            "wdir": _num(rec.get("wdir")) if str(rec.get("wdir")).upper() != "VRB" else None,
            "cig_ft": cig, "vis_mi": vis,
            "fltcat": rec.get("fltCat") or flight_category(cig, vis),
            "name": rec.get("name"), "lat": _num(rec.get("lat")),
            "lon": _num(rec.get("lon")),
        })
    out.sort(key=lambda o: o["time"])
    return out


# ===========================================================================
# ONE CALL
# ===========================================================================
def guidance_bundle(station, guidance="MAV", raw="parent", obs=True,
                    runtime=None, lat=None, lon=None):
    """Everything the chart needs:
    {"bulletin", "raw" (or None), "obs" ([]), "station", "lat", "lon"}."""
    guidance = guidance.upper()
    if guidance not in GUIDANCE:
        raise MOSError(f"Unknown guidance {guidance!r}; one of "
                       + ", ".join(ORDER))
    station = normalize_station(station)
    rows = fetch_rows(station, guidance, runtime)
    b = bulletin(rows, guidance, lon=lon)
    observed = fetch_obs(station, b["runtime"]) if obs and b["runtime"] else []
    if (lat is None or lon is None) and observed:
        lat = lat if lat is not None else observed[-1].get("lat")
        lon = lon if lon is not None else observed[-1].get("lon")
        b["maxmin"] = max_min(b["times"], b["rows"].get("X/N")
                              or b["rows"].get("TXN") or [], lon)
    model = default_raw(guidance) if raw in (None, "", "parent") else raw
    raw_out = None
    if model and model != "none":
        raw_out = fetch_raw(model, station, b["runtime"], lat=lat, lon=lon)
    return {"station": station, "lat": lat, "lon": lon, "bulletin": b,
            "raw": raw_out, "obs": observed}


def main(argv=None):
    p = argparse.ArgumentParser(description="Station MOS guidance as data.")
    p.add_argument("station")
    p.add_argument("--guidance", default="MAV", choices=ORDER)
    p.add_argument("--raw", default="parent",
                   help="parent, none, or one of " + ", ".join(RAW_MODELS))
    p.add_argument("--runtime", default=None, help="YYYY-MM-DDTHH:MM (UTC)")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        got = guidance_bundle(a.station, a.guidance, a.raw,
                              runtime=a.runtime)
    except MOSError as e:
        print(f"❌ {e}")
        return 2
    b = got["bulletin"]
    if a.json:
        print(json.dumps(got, default=str, indent=1))
        return 0
    print(f"{b['station']}  {b['name']} ({b['guidance']})  "
          f"{b['runtime']:%Y-%m-%d %HZ}")
    print("     " + " ".join(f"{t:%H}".rjust(3) for t in b["times"]))
    for code, cells in b["rows"].items():
        if any(c is not None for c in cells):
            print(code.ljust(4), " ".join(
                ("" if c is None else (c if isinstance(c, str) else
                                       f"{c:.0f}")).rjust(3)[-3:]
                for c in cells))
    r = got["raw"]
    if r:
        print(f"raw {r['label']} {r['site']} run {r['run']:%Y-%m-%d %HZ}"
              f"{'' if r['pinned'] else ' (latest, not the MOS run)'}")
    print(f"{len(got['obs'])} METARs since issue")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
