"""
sat_tcweb.py -- FrostByte companion module for NRL Tropical Cyclone Web (tcweb4)
================================================================================

Passive-microwave, sounder, scatterometer and rain imagery for tropical-cyclone
analysis, pulled from the U.S. Naval Research Laboratory's public GeoIPS tcweb4
JSON API. These are the products that see convective structure *through* the
cirrus canopy that blinds the GOES/Himawari/SEVIRI imagery already in ``sat.py``
(89/91 GHz ice scattering, the 37 GHz rapid-intensification ring, ATMS/MHS
water-vapor sounding, ASCAT surface winds, IMERG/AMSU rain).

This module is deliberately *attached to* ``sat.py`` rather than folded into it:
``sat.py`` imports it lazily and calls :func:`render` / :func:`predict_overpasses`,
passing in its own ``_frost_title_header`` so the framing matches the rest of the
app. The module never imports ``sat`` (which runs as ``__main__``), so there is
no circular import. It is also runnable on its own for testing -- see ``--help``.

Data source (no auth):  https://science.nrlmry.navy.mil/geoips/prod_api/tcweb4
    /active-storms                     GeoJSON of live systems (id, name, center)
    /products/summary/<STORM_ID>       what imagery is available (fresh/stale)
    /products/<year>?storm_id=&product= paginated image records (newest first)
    <record>.product_url               the pre-annotated storm-centered PNG/webp

The "next expected scans" predictor propagates each microwave satellite's TLE
with pyephem (already in .venv-1) and reports when the storm center falls inside
each sensor's swath -- NRL's own /overpass endpoint is empty for every active
storm, so we compute it ourselves.

Author: Evan J. Lane / FrostByte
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
import io
import re
import sys
import json
import math
import time
import logging
import argparse
from datetime import datetime as dt, timedelta, timezone

import numpy as np

import matplotlib
try:
    from fb_watermark import draw_dynamic_background, draw_map_watermark
except Exception:                                          # pragma: no cover
    draw_dynamic_background = None
    draw_map_watermark = None
matplotlib.use("Agg")
import matplotlib.pyplot as plt

try:
    import requests
    from PIL import Image as PILImage
    _NET_DEPS = True
except Exception:                                    # pragma: no cover
    _NET_DEPS = False

try:
    import ephem
    _EPHEM = True
except Exception:                                    # pragma: no cover
    _EPHEM = False

# --- FrostByte look, duplicated as defaults so the module is standalone. -------
# sat.py passes its own values + _frost_title_header when it drives us, so the
# framing stays identical to every other FrostByte plot.
FIG_BG_COLOR = "#333333"
AXES_BG_COLOR = "#2B2B2B"
GLASS_ACCENT = "#00BFFF"

API_BASE = "https://science.nrlmry.navy.mil/geoips/prod_api/tcweb4"
USER_AGENT = "Mozilla/5.0 Frostbyte/1.0"
REJECT_BACKOFF_S = 4.0            # NRL rate-limit page: wait this long, retry once
DEFAULT_ARCHIVE_DIR = os.path.join(fb_paths.OUTPUT_DIR, "mw")
_TLE_CACHE = os.path.join("data", "tcweb_tle_cache.json")
_TLE_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR={norad}&FORMAT=TLE"


# =============================================================================
#  Product catalog  --  the sensor guide (also feeds GUI tooltips / --list)
# =============================================================================
# Each product string served by tcweb4 maps to a human label, the frequency /
# physical basis, the product group, and a one-line "what it shows". Groups:
#   mw_imager    conical microwave imagers (SSMIS, AMSR2, GMI, MWI)
#   mw_sounder   cross-track microwave sounders (ATMS, MHS, SSMIS UAS)
#   scat         scatterometer / radiometer surface winds (ASCAT, SMAP, SMOS)
#   rain         retrieved rain rate / accumulation (IMERG, AMSU-A/MHS)
#   geo          storm-centered geostationary passthrough (ABI / AHI)
PRODUCT_CATALOG = {
    # --- Microwave imagers: high-frequency (ice-scattering, deep convection) ---
    "89V": dict(group="mw_imager", label="89 GHz V-pol", freq="89 GHz",
                desc="High-res ice scattering -- lights up deep convection / eyewall through cirrus. (Microwave.)"),
    "89H": dict(group="mw_imager", label="89 GHz H-pol", freq="89 GHz",
                desc="89 GHz horizontal pol; strong scattering signal from precipitation-size ice."),
    "89H-Physical": dict(group="mw_imager", label="89 GHz H (physical Tb)", freq="89 GHz",
                desc="89H on a physical brightness-temperature scale (quantitative, not the color enhancement)."),
    "89HW": dict(group="mw_imager", label="89 GHz H (weighted)", freq="89 GHz",
                desc="Weighted 89H enhancement tuned to emphasize convective ice scattering."),
    "89pct": dict(group="mw_imager", label="89 GHz PCT", freq="89 GHz",
                desc="Polarization-Corrected Temp: combines V+H to cancel the ocean surface and isolate ice scattering."),
    "color89": dict(group="mw_imager", label="89 GHz color composite", freq="89 GHz",
                desc="The classic 'is there an eyewall' image -- deep convection glows bright red."),
    "91H": dict(group="mw_imager", label="91 GHz H-pol (SSMIS)", freq="91 GHz",
                desc="SSMIS 91 GHz analogue of 89 GHz -- ice scattering / deep convection, high resolution."),
    "91H-Physical": dict(group="mw_imager", label="91 GHz H (physical Tb)", freq="91 GHz",
                desc="SSMIS 91H on a physical brightness-temperature scale."),
    "91HW": dict(group="mw_imager", label="91 GHz H (weighted)", freq="91 GHz",
                desc="Weighted SSMIS 91H enhancement emphasizing convective structure."),
    "91pct": dict(group="mw_imager", label="91 GHz PCT (SSMIS)", freq="91 GHz",
                desc="SSMIS 91 GHz Polarization-Corrected Temperature -- surface-suppressed ice signal."),
    "color91": dict(group="mw_imager", label="91 GHz color composite (SSMIS)", freq="91 GHz",
                desc="SSMIS 91 GHz color composite -- deep convection in red, the eyewall detector."),
    # --- Microwave imagers: low-frequency (liquid water, low-level structure) ---
    "37V": dict(group="mw_imager", label="37 GHz V-pol", freq="37 GHz",
                desc="Emission from liquid water -- sees LOW-LEVEL rainbands and the LLC beneath the cirrus. (Microwave.)"),
    "37H": dict(group="mw_imager", label="37 GHz H-pol", freq="37 GHz",
                desc="37 GHz horizontal pol; complements 89 GHz by revealing warm-rain / low-level circulation."),
    "37H-Physical": dict(group="mw_imager", label="37 GHz H (physical Tb)", freq="37 GHz",
                desc="37H on a physical brightness-temperature scale."),
    "37H-Legacy": dict(group="mw_imager", label="37 GHz H (legacy)", freq="37 GHz",
                desc="Legacy 37H enhancement kept for continuity with older imagery."),
    "37pct": dict(group="mw_imager", label="37 GHz PCT", freq="37 GHz",
                desc="37 GHz Polarization-Corrected Temperature -- surface-suppressed low-level rain signal."),
    "color37": dict(group="mw_imager", label="37 GHz color composite", freq="37 GHz",
                desc="The famous cyan/green '37 GHz ring' -- a closed warm ring is a documented RI precursor (Kieper & Jiang 2012)."),
    # --- Microwave sounders (water-vapor / temperature sounding) --------------
    "150H": dict(group="mw_sounder", label="150 GHz H", freq="150 GHz",
                desc="Window-ish high-freq sounding channel; ice scattering, fills gaps between imager passes."),
    "157V": dict(group="mw_sounder", label="157 GHz V (MHS)", freq="157 GHz",
                desc="MHS 157 GHz channel -- upper-level moisture / ice, convective structure."),
    "165H": dict(group="mw_sounder", label="165 GHz H", freq="165 GHz",
                desc="High-frequency sounding channel sensitive to ice and upper-tropospheric water vapor."),
    "183H": dict(group="mw_sounder", label="183 GHz H", freq="183 GHz",
                desc="On the 183 GHz water-vapor line -- mid/upper-tropospheric moisture and convection."),
    "183-1H": dict(group="mw_sounder", label="183±1 GHz H", freq="183 GHz",
                desc="183±1 GHz: highest peaking -- upper-tropospheric water vapor / deep convective ice."),
    "183-3H": dict(group="mw_sounder", label="183±3 GHz H", freq="183 GHz",
                desc="183±3 GHz: peaks a bit lower than ±1 -- mid/upper-level moisture structure."),
    "190V": dict(group="mw_sounder", label="190 GHz V", freq="190 GHz",
                desc="190 GHz water-vapor channel -- moisture and convective ice; frequent (many sounders carry it)."),
    "TB50": dict(group="mw_sounder", label="50-60 GHz Tb", freq="50-60 GHz",
                desc="Oxygen-band temperature sounding -- warm-core detection."),
    "TB89": dict(group="mw_sounder", label="89 GHz Tb (MWI/AWS)", freq="89 GHz",
                desc="Brightness-temperature 89 GHz from newer imager/sounder birds (MWI / AWS-class)."),
    "TB165": dict(group="mw_sounder", label="165 GHz Tb", freq="165 GHz",
                desc="Brightness-temperature 165 GHz sounding channel (newer birds)."),
    "TB180": dict(group="mw_sounder", label="180 GHz Tb", freq="180 GHz",
                desc="Brightness-temperature ~180 GHz water-vapor channel (newer birds)."),
    "TB325-1": dict(group="mw_sounder", label="325±1 GHz Tb", freq="325 GHz",
                desc="Sub-mm 325 GHz water-vapor sounding -- cloud ice microphysics (newest imagers)."),
    # --- Scatterometer / L-band surface winds ---------------------------------
    "windspeed": dict(group="scat", label="Surface wind speed", freq="C/Ku/L-band",
                desc="Retrieved surface wind field -- gale radii, wind asymmetry, LLC position (ASCAT/SMAP/SMOS/AMSR2)."),
    "nrcs": dict(group="scat", label="Radar cross-section (NRCS)", freq="C-band",
                desc="ASCAT normalized radar backscatter -- raw signal behind the wind retrieval; shows rain/foam texture."),
    # --- Rain -----------------------------------------------------------------
    "Rain": dict(group="rain", label="Rain (IMERG)", freq="multi-sat",
                desc="GPM IMERG merged multi-satellite rain -- accumulation / coverage between MW passes."),
    "RainRate": dict(group="rain", label="Rain rate (AMSU-A/MHS)", freq="sounder-derived",
                desc="Instantaneous rain rate retrieved from AMSU-A/MHS sounding."),
    # --- Geostationary passthrough (storm-centered from NRL) -------------------
    "GeoColor": dict(group="geo", label="GeoColor (true color / IR night)", freq="ABI/AHI",
                desc="CIRA GeoColor storm-centered -- daytime true color, nighttime IR. Same family as your GEO birds."),
    "Infrared": dict(group="geo", label="Infrared (color)", freq="ABI/AHI ~11 µm",
                desc="Enhanced longwave IR window -- cloud-top temperature, the standard TC IR."),
    "Infrared-Gray": dict(group="geo", label="Infrared (grayscale)", freq="ABI/AHI ~11 µm",
                desc="Grayscale longwave IR window."),
    "IR-BD": dict(group="geo", label="IR (Dvorak BD curve)", freq="ABI/AHI ~11 µm",
                desc="IR with the Dvorak BD enhancement -- the curve used for satellite intensity estimates."),
    "Visible": dict(group="geo", label="Visible", freq="ABI/AHI ~0.64 µm",
                desc="Daytime visible reflectance -- fine low-cloud / LLC detail (daylight only)."),
    "WV": dict(group="geo", label="Water vapor (mid)", freq="ABI/AHI ~6.9 µm",
                desc="Mid-level water-vapor channel -- moisture, dry-air intrusion, upper-level flow."),
    "WV-Upper": dict(group="geo", label="Water vapor (upper)", freq="ABI/AHI ~6.2 µm",
                desc="Upper-level water-vapor channel."),
    "WV-Lower": dict(group="geo", label="Water vapor (lower)", freq="ABI/AHI ~7.3 µm",
                desc="Lower-level water-vapor channel."),
    "Overshooting-Top": dict(group="geo", label="Overshooting tops", freq="ABI/AHI",
                desc="Highlights overshooting convective tops -- vigorous updrafts / intensification."),
    "TrueColor": dict(group="geo", label="True color", freq="ABI/AHI",
                desc="Daytime true-color composite."),
    "Night-Vis": dict(group="geo", label="Night visible (low-light)", freq="VIIRS DNB",
                desc="Day/Night Band low-light imagery -- moonlit cloud structure at night."),
    "Night-Vis-IR": dict(group="geo", label="Night visible + IR", freq="VIIRS DNB + IR",
                desc="Low-light DNB blended with IR for nighttime structure."),
    "Lunar-Ref": dict(group="geo", label="Lunar reflectance", freq="VIIRS DNB",
                desc="Moonlight-reflectance imagery (needs adequate lunar illumination)."),
    "Lunar-Ref-IR": dict(group="geo", label="Lunar reflectance + IR", freq="VIIRS DNB + IR",
                desc="Lunar reflectance blended with IR."),
}

GROUP_LABELS = {
    "mw_imager": "Microwave imager",
    "mw_sounder": "Microwave sounder",
    "scat": "Scatterometer / surface wind",
    "rain": "Rain",
    "geo": "Geostationary (storm-centered)",
}

# Display names for tcweb platforms (used in plot titles / overpass table).
PLATFORM_LABELS = {
    "F16": "DMSP F16 (SSMIS)", "F17": "DMSP F17 (SSMIS)", "F18": "DMSP F18 (SSMIS)",
    "gcom-w1": "GCOM-W1 (AMSR2)", "GPM": "GPM (GMI)", "goes-18": "GOES-18 (ABI)",
    "himawari-9": "Himawari-9 (AHI)", "metop-b": "Metop-B", "metop-c": "Metop-C",
    "noaa-20": "NOAA-20 (ATMS)", "noaa-21": "NOAA-21 (ATMS)", "npp": "Suomi-NPP (ATMS)",
    "smap": "SMAP", "smos": "SMOS", "wsfm": "WSF-M (MWI)", "aws": "AWS (MWR)",
}

# =============================================================================
#  Overpass predictor configuration (pyephem + Celestrak TLEs)
# =============================================================================
# NRL platform -> orbit/sensor facts for next-pass prediction. ``swath_km`` is
# the FULL cross-track swath; a storm is "scanned" when the sub-satellite ground
# track passes within swath_km/2 of the storm center. ``norad`` is the Celestrak
# catalog number; None means we can't reliably fetch a TLE and skip it.
PLATFORM_TLE = {
    "F16":     dict(norad=28054, swath_km=1707, sensors="SSMIS", sunsync=True),
    "F17":     dict(norad=29522, swath_km=1707, sensors="SSMIS", sunsync=True),
    "F18":     dict(norad=35951, swath_km=1707, sensors="SSMIS", sunsync=True),
    "gcom-w1": dict(norad=38337, swath_km=1450, sensors="AMSR2", sunsync=True),
    "GPM":     dict(norad=39574, swath_km=885,  sensors="GMI",  sunsync=False,
                    note="Non-sun-sync 65° orbit -- variable pass times, good tropical sampling."),
    "npp":     dict(norad=37849, swath_km=2300, sensors="ATMS/VIIRS", sunsync=True),
    "noaa-20": dict(norad=43013, swath_km=2300, sensors="ATMS/VIIRS", sunsync=True),
    "noaa-21": dict(norad=54234, swath_km=2300, sensors="ATMS/VIIRS", sunsync=True),
    "metop-b": dict(norad=38771, swath_km=2180, sensors="MHS/ASCAT", sunsync=True,
                    note="ASCAT is a dual ~550 km swath with a ~700 km nadir GAP -- center may be missed even on a pass."),
    "metop-c": dict(norad=43689, swath_km=2180, sensors="MHS/ASCAT", sunsync=True,
                    note="ASCAT is a dual ~550 km swath with a ~700 km nadir GAP -- center may be missed even on a pass."),
    "smap":    dict(norad=40376, swath_km=1000, sensors="SMAP radiometer", sunsync=True),
    "smos":    dict(norad=36036, swath_km=1200, sensors="SMOS (MIRAS)", sunsync=True),
    # WSF-M 1 and GOSAT-GW (AMSR3, GCOM-W1's successor): NORAD ids off
    # Celestrak's name lookup, 2026-09-24. Both are on NASA PPS's NRT server,
    # so FrostByte Microwave draws them too (mw_gpm.py).
    "wsfm":    dict(norad=59481, swath_km=1700, sensors="MWI", sunsync=True),
    "gosat-gw": dict(norad=64694, swath_km=1450, sensors="AMSR3", sunsync=True),
}


# =============================================================================
#  HTTP helpers
# =============================================================================
def _dbg(msg):
    """A visible [mw] debug line on stderr while a product is being made. Goes to
    the terminal and the watch log, and never pollutes stdout (the GUI parses
    stdout for 'Success:')."""
    print(f"[mw] {msg}", file=sys.stderr, flush=True)


def _session(session=None):
    if session is not None:
        return session
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    return s


def _get_json(url, session=None, timeout=20, **params):
    """Fetch JSON with one retry on connection-level failures, and on NRL's
    rate-limit page: a burst of queries is answered 200 with an HTML 'Request
    Rejected' body, and the same query succeeds a few seconds later. Unretried,
    that cost a TC discussion its GMI 89 GHz pass (EP172026, 2026-09-22) and
    the read fell back to an older, coarser one."""
    s = _session(session)
    last_exc = None
    for attempt in range(2):
        try:
            r = s.get(url, params=params or None,
                      timeout=timeout if attempt == 0 else min(timeout, 10))
            r.raise_for_status()
            return r.json()
        except (requests.ConnectionError, requests.Timeout) as e:
            last_exc = e
            logging.debug("_get_json attempt %d failed (%s): %s", attempt, url, e)
            continue
        except ValueError as e:                    # HTML where JSON belongs
            last_exc = e
            logging.debug("_get_json attempt %d got non-JSON (%s)", attempt, url)
            if attempt == 0:
                time.sleep(REJECT_BACKOFF_S)
            continue
        except Exception:
            raise
    raise last_exc


# -- UCAR b-deck fallback for active storm enumeration ----------------------
# When the NRL tcweb API is unreachable, we fall back to scraping the UCAR RAL
# ATCF b-deck directory to discover active storms worldwide.  This is the same
# mirror that sat.py's fetch_bdeck_systems() reads, but we return dicts in the
# shape that sat_tcweb.active_storms() callers expect.

_BDECK_DIR_URL = "https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/"
_BDECK_MAX_AGE_H = 24.0
_BDECK_MTIME_H = 72.0
_ALL_PREFIXES = ('WP', 'IO', 'SH')       # basins NRL covers beyond NHC


def _bdeck_coord(tok):
    """Parse ATCF b-deck coordinate token: '266N' -> 26.6, '1265W' -> -126.5."""
    tok = str(tok or '').strip().upper()
    if len(tok) < 2 or tok[-1] not in 'NSEW' or not tok[:-1].isdigit():
        return None
    val = int(tok[:-1]) * 0.1
    return -val if tok[-1] in 'SW' else val


def _read_one_bdeck(url):
    """Parse a single b-deck file -> dict in active_storms() shape, or None."""
    try:
        txt = requests.get(url, timeout=15).text
    except Exception:
        return None
    fixes = {}
    for line in txt.splitlines():
        f = [c.strip() for c in line.split(',')]
        if len(f) < 10 or f[4].upper() != 'BEST':
            continue
        try:
            fixes[dt.strptime(f[2], '%Y%m%d%H')] = f
        except ValueError:
            continue
    if not fixes:
        return None
    times = sorted(fixes)
    when = times[-1]
    now = dt.now(timezone.utc).replace(tzinfo=None)
    age_h = (now - when).total_seconds() / 3600.0
    if age_h > _BDECK_MAX_AGE_H or age_h < -48.0:
        return None
    last = fixes[when]
    lat, lon = _bdeck_coord(last[6]), _bdeck_coord(last[7])
    if lat is None or lon is None:
        return None
    try:
        vmax = float(last[8])
        vmax = vmax if vmax > 0 else None
    except (ValueError, IndexError):
        vmax = None
    name = last[27].strip() if len(last) > 27 else ''
    if name.upper() in ('', 'INVEST', 'NONE', 'UNNAMED', 'NAMELESS'):
        name = ''
    # Build the storm_id from the filename, matching NRL's format: "wp242026"
    m = re.search(r'b([a-z]{2})(\d{2})(\d{4})\.dat$', url, re.I)
    if not m:
        return None
    storm_id = f"{m.group(1).lower()}{m.group(2)}{m.group(3)}"
    cls = last[10].strip() if len(last) > 10 else ''
    return {
        "id": storm_id,
        "name": name,
        "lat": lat,
        "lon": lon,
        "vmax": vmax,
        "type": cls,
        "basin": m.group(1).upper(),
    }


def _active_storms_bdeck_fallback():
    """Worldwide active storms from the UCAR RAL b-deck mirror.

    Only fetches WP/IO/SH basins (the ones NRL covers that NHC does not).
    Returns a list in the same shape as the NRL tcweb active_storms() output."""
    from concurrent.futures import ThreadPoolExecutor
    now = dt.now(timezone.utc).replace(tzinfo=None)
    row_re = re.compile(r'(b[a-z]{2}\d{6}\.dat)</a>.{0,300}?'
                         r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2})', re.S)
    urls = []
    for year in (now.year, now.year + 1):
        base = _BDECK_DIR_URL.format(year=year)
        try:
            listing = requests.get(base, timeout=20).text
        except Exception as e:
            logging.debug("b-deck fallback listing failed (%s): %s", base, e)
            continue
        rows = row_re.findall(listing)
        if not rows:
            rows = [(f, '') for f in re.findall(r'b[a-z]{2}\d{6}\.dat', listing)]
        for fname, mtime in rows:
            if fname[1:3].upper() not in _ALL_PREFIXES:
                continue
            if mtime:
                try:
                    age = abs((now - dt.strptime(mtime, '%Y-%m-%d %H:%M')).total_seconds())
                    if age / 3600.0 > _BDECK_MTIME_H:
                        continue
                except ValueError:
                    pass
            u = base + fname
            if u not in urls:
                urls.append(u)
    if not urls:
        return []
    systems = []
    seen = set()
    with ThreadPoolExecutor(max_workers=min(12, len(urls))) as ex:
        for result in ex.map(_read_one_bdeck, urls):
            if result is None:
                continue
            sid = result["id"]
            if sid in seen:
                continue
            seen.add(sid)
            systems.append(result)
    logging.info("b-deck fallback found %d active WP/IO/SH systems", len(systems))
    return systems


def active_storms(session=None):
    """List of live systems from tcweb4 /active-storms, normalized to dicts.

    Falls back to scraping UCAR RAL b-decks for WP/IO/SH basins when the
    NRL Monterey API is unreachable (the server resets connections periodically
    due to security or maintenance windows)."""
    try:
        j = _get_json(f"{API_BASE}/active-storms", session=session)
        out = []
        for f in j.get("features", []):
            p = f.get("properties", {})
            out.append({
                "id": p.get("storm_id"),
                "name": p.get("storm_name"),
                "lat": _f(p.get("center_latitude")),
                "lon": _f(p.get("center_longitude")),
                "vmax": _f(p.get("vmax")),
                "type": p.get("storm_type"),
                "basin": (p.get("sub_basin") or ""),
            })
        return [s for s in out if s["id"]]
    except Exception as primary_exc:
        logging.warning("NRL tcweb API unreachable (%s: %s); "
                        "falling back to UCAR b-deck scan.",
                        type(primary_exc).__name__, primary_exc)
        try:
            return _active_storms_bdeck_fallback()
        except Exception as fb_exc:
            logging.warning("UCAR b-deck fallback also failed (%s: %s); "
                            "re-raising original NRL error.",
                            type(fb_exc).__name__, fb_exc)
            raise primary_exc


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None



# =============================================================================
#  Storm resolution
# =============================================================================
_BASIN_LETTER_TO_PREFIX = {"W": "wp", "L": "al", "E": "ep", "C": "cp",
                           "A": "io", "B": "io", "S": "sh", "P": "sh", "Q": "sh"}
_BASIN_NAME_TO_PREFIX = {"wpac": "wp", "atlantic": "al", "atl": "al", "epac": "ep",
                         "cpac": "cp", "nio": "io", "io": "io", "shem": "sh", "sh": "sh"}


def _designation_to_prefix_num(query):
    """'09W'/'WP09'/'WP092026'/'wp092026' -> ('wp','09'); '05L' -> ('al','05').
    Returns (prefix, 'NN') or (None, None) if it doesn't look like a designation."""
    q = str(query).strip()
    m = re.match(r"^([A-Za-z]{2})(\d{2})(?:\d{4}.*)?$", q)     # WP09 / WP092026 / wp9720262026...
    if m and m.group(1).lower() in _BASIN_NAME_TO_PREFIX.values():
        return m.group(1).lower(), m.group(2)
    m = re.match(r"^(\d{2})([A-Za-z])$", q)                    # 09W / 05L / 01E / 97W
    if m and m.group(2).upper() in _BASIN_LETTER_TO_PREFIX:
        return _BASIN_LETTER_TO_PREFIX[m.group(2).upper()], m.group(1)
    return None, None


def resolve_storm(query, basin=None, session=None, systems=None):
    """Resolve a user query to a live tcweb storm dict {id,name,lat,lon,vmax,...}.

    Accepts an NRL storm_id ('wp092026', 'wp9720262026070606'), a JTWC/NHC
    designation ('09W', '97W', '05L'), an ATCF id ('WP092026'), or a storm name
    ('BAVI'). Returns None if nothing matches. `basin` narrows number-only ties."""
    if systems is None:
        systems = active_storms(session=session)
    if not query:
        return None
    q = str(query).strip()
    ql = q.lower()

    # 1) exact storm_id
    for s in systems:
        if s["id"].lower() == ql:
            return s
    # 2) storm name (skip generic 'INVEST')
    for s in systems:
        if (s["name"] or "").lower() == ql and ql != "invest":
            return s
    # 3) designation / ATCF -> prefix+number
    prefix, num = _designation_to_prefix_num(q)
    if prefix is None and basin:
        # bare number with a basin hint (rare) -- not handled; fall through
        pass
    if prefix:
        cands = [s for s in systems if s["id"].lower().startswith(f"{prefix}{num}")]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1 and basin:
            bp = _BASIN_NAME_TO_PREFIX.get(str(basin).lower())
            cands = [s for s in cands if s["id"].lower().startswith(bp or prefix)]
            if cands:
                return cands[0]
        if cands:
            return cands[0]
    return None


# =============================================================================
#  Product availability + fetch
# =============================================================================
def _storm_year(storm_id):
    """Calendar year from an NRL storm_id. IDs are basin(2)+number(2)+YEAR(4)+...
    ('wp092026' -> 2026, 'wp9720262026070606' -> 2026). We must skip the basin
    number first -- a bare \\d{4} search would grab '0920' out of 'wp092026'."""
    m = re.match(r"^[A-Za-z]{2}\d{2}(\d{4})", str(storm_id))
    if m:
        return m.group(1)
    m = re.search(r"(20\d{2})", str(storm_id))          # fallback: a plausible year
    return m.group(1) if m else str(dt.now(timezone.utc).year)


# What FrostByte now makes itself, so the NRL microwave page drops it:
#  * every ATMS pass (NOAA-20/21, Suomi-NPP) -- the FrostByte Microwave bird
#    draws those from NOAA's brightness temperatures (mw_raw.py);
#  * the storm-centered geostationary passthroughs the GOES / Himawari /
#    Meteosat storm floaters already render from their own data.
# Opt-in (skip_frostbyte=True) on the three calls below: the NRL page, its
# menu gating and its Generate ask for it; the AI discussion, which reads
# whatever imagery exists, does not.
FROSTBYTE_DRAWS_SENSORS = frozenset({"atms"})
FROSTBYTE_DRAWS_PRODUCTS = frozenset({"GeoColor", "Infrared", "IR-BD", "WV"})


# With a NASA PPS registration FrostByte also draws the conical imagers and
# MHS (mw_gpm.py). NRL's name for each of those sensors -> the PPS one, and
# each NRL product -> the FrostByte product that replaces it. NRL's own
# enhancements of one channel (-Physical, W(eighted), -Legacy) are the same
# data under FrostByte's colortable, so they go with it; what FrostByte does
# not make (MWI wind speed, MHS 190 GHz, SSMIS 150 GHz, ...) stays.
PPS_SENSORS = {"gmi": "GMI", "amsr2": "AMSR2", "amsr3": "AMSR3", "mwi": "WSFM",
               "ssmis": "SSMIS", "mhs": "MHS"}
NRL_TO_FROSTBYTE = {
    "89V": "89", "89H": "89H", "89H-Physical": "89H", "89HW": "89H",
    "89pct": "89pct", "color89": "color89",
    "91H": "89H", "91H-Physical": "89H", "91HW": "89H",
    "91pct": "89pct", "color91": "color89",
    "37V": "37", "37H": "37H", "37H-Physical": "37H", "37H-Legacy": "37H",
    "37pct": "37pct", "color37": "color37",
    "165H": "165", "166H": "165", "166V": "165", "157V": "165",
    "183-1H": "183-1", "183-3H": "183-3", "183-7H": "183-7",
    "183-3V": "183-3", "183-7V": "183-7",
}


def _pps_makes(sensor):
    """What FrostByte draws from this NRL sensor via NASA PPS -- nothing
    without a registration (the products would then exist only here)."""
    pps = PPS_SENSORS.get(sensor)
    if not pps:
        return set()
    try:
        import mw_gpm
        return mw_gpm.makes(pps) if mw_gpm.available() else set()
    except Exception:                                        # noqa: BLE001
        return set()


def frostbyte_draws(record):
    """Does FrostByte make this NRL record (or availability row) itself?"""
    sensor = str(record.get("sensor") or "").lower()
    if sensor in FROSTBYTE_DRAWS_SENSORS \
            or record.get("product") in FROSTBYTE_DRAWS_PRODUCTS:
        return True
    if sensor == "ascat" and record.get("product") == "windspeed":
        # FrostByte draws ASCAT itself (mw_ascat.py) -- keyless from NOAA
        # CoastWatch, 12.5 km with the EUMETSAT key. NOAA's ultra-high-res
        # "ascatuhr" is not that product and stays.
        try:
            import mw_ascat
            return mw_ascat.available()
        except Exception:                                    # noqa: BLE001
            return False
    ours = NRL_TO_FROSTBYTE.get(record.get("product"))
    return bool(ours) and ours in _pps_makes(sensor)


def product_summary(storm_id, session=None):
    """Raw tcweb4 availability tree (platforms -> sensors -> products)."""
    return _get_json(f"{API_BASE}/products/summary/{storm_id}", session=session)


def available_products(storm_id, session=None, skip_frostbyte=False):
    """Flattened availability: list of dicts with product/platform/sensor/count/latest,
    newest first. Handy for 'what's fresh' and the GUI product picker.
    skip_frostbyte drops what FrostByte makes itself (frostbyte_draws)."""
    try:
        summ = product_summary(storm_id, session=session)
    except Exception as e:
        logging.warning(f"tcweb summary failed for {storm_id}: {e}")
        return []
    rows = []
    for plat in summ.get("platforms", []):
        for sens in plat.get("sensors", []):
            for prod in sens.get("products", []):
                row = {
                    "product": prod.get("product"),
                    "platform": plat.get("platform"),
                    "sensor": sens.get("sensor"),
                    "count": prod.get("count"),
                    "latest": prod.get("latest_datetime"),
                }
                if not (skip_frostbyte and frostbyte_draws(row)):
                    rows.append(row)
    rows.sort(key=lambda r: (r["latest"] or ""), reverse=True)
    return rows


def latest_product(storm_id, product, platform=None, sensor=None, offset=0,
                   session=None, skip_frostbyte=False):
    """Newest tcweb image record for `product` (optionally pinned to a platform/
    sensor), skipping `offset` newer frames. Records come back newest-first;
    returns None if there's nothing. Auto-picks the freshest platform otherwise.
    skip_frostbyte passes over what FrostByte makes itself (frostbyte_draws)."""
    if skip_frostbyte:
        recs = [r for r in recent_products(storm_id, product, platform=platform,
                                           limit=int(offset) + 1,
                                           session=session, skip_frostbyte=True)
                if not sensor or r.get("sensor") == sensor]
        return recs[int(offset)] if len(recs) > int(offset) else None
    year = _storm_year(storm_id)
    params = dict(storm_id=storm_id, product=product, offset=int(offset), limit=1)
    if platform:
        params["platform"] = platform
    if sensor:
        params["sensor"] = sensor
    try:
        j = _get_json(f"{API_BASE}/products/{year}", session=session, **params)
    except Exception as e:
        logging.error(f"tcweb product query failed ({product}/{storm_id}): {e}")
        return None
    recs = j.get("products", [])
    if not recs:
        return None
    return recs[0]


def recent_products(storm_id, product, platform=None, limit=12, session=None,
                    skip_frostbyte=False):
    """The newest `limit` image records for `product`, newest first, in ONE
    query. Walking them by offset costs a slow round trip each (8-11 s), and
    an offset past the end is answered by NRL's firewall with an HTML
    'Request Rejected' page rather than an empty list. [] on any failure.
    skip_frostbyte drops what FrostByte makes itself (frostbyte_draws) --
    asking for a few more so the page still fills."""
    year = _storm_year(storm_id)
    ask = int(limit) + (12 if skip_frostbyte else 0)
    params = dict(storm_id=storm_id, product=product, offset=0,
                  limit=max(1, ask))
    if platform:
        params["platform"] = platform
    try:
        j = _get_json(f"{API_BASE}/products/{year}", session=session, **params)
    except Exception as e:
        logging.error(f"tcweb product query failed ({product}/{storm_id}): {e}")
        return []
    recs = [r for r in j.get("products", []) if r.get("product_url")
            and not (skip_frostbyte and frostbyte_draws(r))]
    recs.sort(key=lambda r: r.get("product_date") or "", reverse=True)
    return recs[:max(1, int(limit))]


def download_bytes(record, session=None, timeout=30):
    """A record's image exactly as NRL served it (webp/png bytes), or None.

    For callers holding a whole storm's worth of passes: the encoded file is
    a few hundred kB where the decoded 1600x1800 raster is 8 MB, so the
    microwave gallery keeps these and decodes a pass only when it is opened."""
    url = record["product_url"] if isinstance(record, dict) else record
    try:
        r = _session(session).get(url, timeout=timeout)
        r.raise_for_status()
        return r.content
    except Exception as e:
        logging.error(f"tcweb image download failed ({url}): {e}")
        return None


def download_image(record, session=None, timeout=30):
    """Fetch a record's image (webp/png) as a PIL RGB image, or None on failure."""
    raw = download_bytes(record, session=session, timeout=timeout)
    if raw is None:
        return None
    try:
        return PILImage.open(io.BytesIO(raw)).convert("RGB")
    except Exception as e:
        url = record["product_url"] if isinstance(record, dict) else record
        logging.error(f"tcweb image decode failed ({url}): {e}")
        return None


# =============================================================================
#  Rendering  --  framed passthrough (mirrors sat.plot_tc_realtime_floater)
# =============================================================================
def _valid_time_str(record):
    d = record.get("product_date") if isinstance(record, dict) else None
    if not d:
        return ""
    try:
        t = dt.fromisoformat(d.replace("Z", ""))
        return t.strftime("%Y-%m-%d %H%Mz")
    except Exception:
        return str(d)


def _nrl_title_crop(arr):
    """Row to crop the NRL title text-band down to, so the storm/sensor/time
    lives in the FrostByte header instead (source stays credited). KEEPS the
    lon-axis labels + swath + colorbar. Returns 0 (no crop) if NRL's title
    layout isn't recognized -- a safe fallback to the intact image.

    NRL frames stack, top to bottom: centered title line(s), then the
    longitude-axis label row ("135E ... 150E"), then the map raster. We can't
    key on the lon-label row reaching both image edges -- at higher resolutions
    its leftmost glyph falls just inside the 12%% margin, so that test latches
    onto the map raster below instead and slices through the labels (this bug).
    Instead: locate the map raster (the first SUSTAINED full-width dark block),
    then walk up through the gap into the lon-label text band that sits directly
    above it, and cut a few px above those labels. Longitudes are preserved; the
    title above the label band is dropped."""
    h, w = arr.shape[:2]
    if h < 600 or w < 400:
        return 0
    dark = arr.max(2) < 110                        # near-black text / raster
    counts = dark.sum(1)
    limit = min(int(h * 0.30), 400)
    # 1) map raster top = first row starting a sustained full-width dark block
    #    (a thin full-width gridline in the title area won't sustain 15 rows).
    map_top = None
    run = 0
    for y in range(limit):
        cols = np.where(dark[y])[0]
        if cols.size >= 2 and cols[0] < 0.12 * w and cols[-1] > 0.88 * w:
            run += 1
            if run >= 15:
                map_top = y - run + 1
                break
        else:
            run = 0
    if map_top is None or map_top < 40:
        return 0
    # 2) climb from just above the map into the lon-label band. The lon-label row
    #    spans most of the plot width; skip both blank gaps AND any narrow stray
    #    label sitting flush above the map (e.g. the top "16N" latitude tick when
    #    the map's first row is a labelled gridline -- that would otherwise be
    #    mistaken for the band and crop through the longitudes above it).
    blank = max(int(0.03 * w), 20)                 # rows below this ink = a gap
    wide = 0.50 * w                                 # lon-label row spans >50% w

    def _rowspan(y):
        cols = np.where(dark[y])[0]
        return (cols[-1] - cols[0]) if cols.size >= 2 else 0

    y = map_top - 1
    while y > 0 and not (counts[y] >= blank and _rowspan(y) >= wide):
        y -= 1                                      # skip gaps + narrow lat ticks
    if y <= 0:
        return 0
    band_bottom = y
    while y > 0 and counts[y] >= blank:            # climb through the label text
        y -= 1
    band_top = y + 1
    # sanity: a real label band with a title gap above it, not the whole header
    if band_bottom <= 0 or band_top >= map_top or (map_top - band_top) > 200:
        return 0
    return max(0, band_top - 6)


def _fallback_header(ax, title_top, title_bottom):
    """Minimal frost title bar used only when sat.py doesn't hand us its header."""
    fig = ax.figure
    fig.text(0.5, 0.965, title_top, color="white", weight="bold", fontsize=13,
             ha="center", va="top")
    if title_bottom:
        fig.text(0.5, 0.935, title_bottom, color=GLASS_ACCENT, weight="bold",
                 fontsize=10, ha="center", va="top")


def plot_tcweb_product(pil_img, record, storm, output_path_preview,
                       output_path_archive=None, frost_header=None,
                       fig_bg=FIG_BG_COLOR, axes_bg=AXES_BG_COLOR, accent=GLASS_ACCENT,
                       crop_title=True):
    """Present NRL's pre-annotated storm-centered frame inside the FrostByte
    figure (title header + cyan border). NRL frames already carry their own
    coastlines / grid / colorbar, so -- exactly like the RAMMB floater path in
    sat.py -- we deliberately don't overlay cartopy.

    With crop_title (default), NRL's own title text-band is cropped off and the
    storm/sensor/time is re-rendered in the FrostByte header instead, with the
    source ('NRL-Monterey / GeoIPS tcweb') credited there. The lat/lon labels,
    swath and colorbar are kept. Crop falls back to the intact image if NRL's
    title geometry isn't recognized."""
    arr = np.asarray(pil_img)
    if crop_title:
        cr = _nrl_title_crop(arr)
        if cr:
            arr = arr[cr:]
            _dbg(f"cropped NRL title band ({cr}px); source moved to FrostByte header")
    h, w = arr.shape[:2]
    img_w_in = 10.0
    img_h_in = img_w_in * h / w
    side_in, bottom_in, header_in = 0.35, 0.35, 1.20
    fig_w = img_w_in + 2 * side_in
    fig_h = img_h_in + bottom_in + header_in
    fig = plt.figure(figsize=(fig_w, fig_h))
    fig.set_facecolor(fig_bg)
    ax = fig.add_axes([side_in / fig_w, bottom_in / fig_h,
                       img_w_in / fig_w, img_h_in / fig_h])
    ax.imshow(arr, interpolation="bilinear", aspect="auto")
    ax.set_xticks([]); ax.set_yticks([])
    ax.set_facecolor(axes_bg)
    for sp in ax.spines.values():
        sp.set_edgecolor(accent); sp.set_linewidth(2.0)

    name = (storm.get("name") if storm else None) or "Storm"
    if name.upper() == "INVEST" and storm and storm.get("id"):
        name = f"INVEST {storm['id'][:4].upper()}"
    prod = record.get("product", "") if isinstance(record, dict) else ""
    plat = record.get("platform", "") if isinstance(record, dict) else ""
    meta = PRODUCT_CATALOG.get(prod, {})
    prod_label = meta.get("label", prod)
    plat_label = PLATFORM_LABELS.get(plat, plat)
    title_top = f"{name} — {plat_label}  ·  {prod_label}"
    valid = _valid_time_str(record)
    # Re-home NRL's attribution into the FrostByte header (source stays recognizable).
    title_bottom = f"{valid}  ·  NRL-Monterey / GeoIPS tcweb" if valid \
        else "NRL-Monterey / GeoIPS tcweb"

    if frost_header is not None:
        try:
            frost_header(ax, title_top, title_bottom)
        except Exception as e:
            logging.warning(f"frost_header failed, using fallback: {e}")
            _fallback_header(ax, title_top, title_bottom)
    else:
        _fallback_header(ax, title_top, title_bottom)

    fig.canvas.draw()
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    if draw_map_watermark:
        draw_map_watermark(ax)
    logging.info(f"Saving tcweb preview to: {output_path_preview}")
    fig.savefig(output_path_preview, facecolor=fig.get_facecolor(), dpi=200)
    if output_path_archive:
        try:
            import shutil
            shutil.copyfile(output_path_preview, output_path_archive)
        except Exception:
            fig.savefig(output_path_archive, facecolor=fig.get_facecolor(), dpi=200)
    plt.close(fig)


# =============================================================================
#  Top-level render entry (called by sat.py and by our own CLI)
# =============================================================================
def render(product, storm_query, basin="wpac", output_path="sat_preview.jpg",
           archive=True, offset=0, platform=None, archive_dir=DEFAULT_ARCHIVE_DIR,
           frost_header=None, fig_bg=FIG_BG_COLOR, axes_bg=AXES_BG_COLOR,
           accent=GLASS_ACCENT, progress_cb=None, session=None, crop_title=True):
    """Resolve the storm, fetch the newest `product` image, and frost it.

    Returns a success string when an image is written, or None on any failure
    (and prints a clear reason -- never a false 'Success'). This is the single
    function sat.py delegates the ``tcweb_floater`` region to."""
    if not _NET_DEPS:
        print("SCRIPT FAILED: requests/Pillow not available for NRL tcweb products.")
        return None

    def _p(frac, msg):
        if progress_cb:
            try:
                progress_cb(frac, msg)
            except Exception:
                pass

    session = _session(session)
    product = (product or "").strip()
    if product not in PRODUCT_CATALOG:
        logging.warning(f"Unknown tcweb product '{product}' (rendering anyway).")

    _dbg(f"making '{product}' for storm query '{storm_query}' (basin {basin})")
    _p(0.08, f"Resolving storm '{storm_query}'...")
    storm = resolve_storm(storm_query, basin=basin, session=session)
    if storm is None:
        print(f"SCRIPT FAILED: no active NRL tcweb storm matches '{storm_query}'. "
              f"Try one of: {', '.join(s['id'] for s in active_storms(session))}")
        return None

    _dbg(f"resolved -> {storm['name']} ({storm['id']}) at {storm['lat']:.1f},{storm['lon']:.1f}")
    _p(0.30, f"Finding latest {product} for {storm['name']} ({storm['id']})...")
    rec = latest_product(storm["id"], product, platform=platform, offset=offset,
                         session=session, skip_frostbyte=True)
    if rec is None:
        avail = available_products(storm["id"], session=session,
                                   skip_frostbyte=True)
        hint = ", ".join(sorted({r["product"] for r in avail})[:24])
        print(f"SCRIPT FAILED: no '{product}' imagery for {storm['name']} ({storm['id']}). "
              f"Available products include: {hint}")
        return None

    _dbg(f"latest {product} = {rec.get('platform')}/{rec.get('sensor')} @ {_valid_time_str(rec)}")
    _p(0.55, f"Downloading {rec.get('platform')} {product} frame...")
    img = download_image(rec, session=session)
    if img is None:
        print(f"SCRIPT FAILED: could not download {product} image for {storm['id']}.")
        return None

    archive_path = None
    if archive:
        os.makedirs(archive_dir, exist_ok=True)
        stamp = dt.now().strftime("%Y%m%d_%H%M%S")
        safe_prod = re.sub(r"[^A-Za-z0-9]", "", product)
        archive_path = os.path.join(archive_dir, f"tcweb_{storm['id']}_{safe_prod}_{stamp}.jpg")

    _p(0.80, "Rendering FrostByte frame...")
    if frost_header is None:
        # Standalone CLI runs used to fall through to the plain fallback header
        # (only sat.py's delegation and the cron grabber passed one), so a
        # microwave frame rendered from the command line didn't match the rest
        # of the family. Resolve it here the same way grab_new does.
        frost_header = _get_frost_header()
    plot_tcweb_product(img, rec, storm, output_path, output_path_archive=archive_path,
                       frost_header=frost_header, fig_bg=fig_bg, axes_bg=axes_bg,
                       accent=accent, crop_title=crop_title)
    _p(1.0, "Done")

    valid = _valid_time_str(rec)
    msg = (f"Success: {storm['name']} ({storm['id']}) {rec.get('platform')} {product} "
           f"@ {valid} -> {output_path}"
           + (f" (Archive: {os.path.basename(archive_path)})" if archive_path else ""))
    print(msg)
    return msg


def _get_frost_header():
    """Borrow sat.py's full frost header (emblem + byline) when available, so
    cron-grabbed images match the app. sat_tcweb is __main__ here, so importing
    sat runs its module body once (cartopy load) with no circular import."""
    try:
        from sat import _frost_title_header
        return _frost_title_header
    except Exception as e:
        logging.info(f"sat._frost_title_header unavailable ({e}); using fallback header.")
        return None


def grab_new(storm_query, products, out_dir, state_path=None, basin="wpac",
             session=None, frost_header=None):
    """Fetch and frost any product whose newest frame is NEWER than last time --
    for the cron watcher. Dedups on product_date via a small JSON state file so a
    30-min cron only saves genuinely new passes. Returns the list of grabbed items."""
    if not _NET_DEPS:
        print("MW: requests/Pillow unavailable -- skipping tcweb grab.")
        return []
    session = _session(session)
    storm = resolve_storm(storm_query, basin=basin, session=session)
    if storm is None:
        print(f"MW: no active NRL tcweb storm for '{storm_query}' -- nothing to grab.")
        return []
    state = {}
    if state_path:
        try:
            with open(state_path) as fh:
                state = json.load(fh)
        except Exception:
            state = {}
    seen = state.setdefault(storm["id"], {})
    os.makedirs(out_dir, exist_ok=True)
    if frost_header is None:
        frost_header = _get_frost_header()

    _dbg(f"{storm['id']}: checking {len(products)} product(s) for new passes...")
    grabbed = []
    for prod in products:
        prod = prod.strip()
        if not prod:
            continue
        rec = latest_product(storm["id"], prod, session=session)
        if rec is None:
            _dbg(f"{storm['id']}: {prod:<10} none available")
            continue
        pdate = rec.get("product_date") or ""
        if seen.get(prod) and pdate <= seen[prod]:
            _dbg(f"{storm['id']}: {prod:<10} unchanged @ {pdate} (skip)")
            continue                                    # already have this frame
        _dbg(f"{storm['id']}: {prod:<10} NEW {rec.get('platform')} @ {pdate} -> rendering")
        img = download_image(rec, session=session)
        if img is None:
            continue
        ts = re.sub(r"[^0-9]", "", pdate)[:12] or dt.now().strftime("%Y%m%d%H%M")
        safe_prod = re.sub(r"[^A-Za-z0-9]", "", prod)
        out = os.path.join(out_dir, f"{storm['id']}_mw_{safe_prod}_{ts}.jpg")
        try:
            plot_tcweb_product(img, rec, storm, out, frost_header=frost_header)
        except Exception as e:
            logging.error(f"MW render failed for {prod}: {e}")
            continue
        seen[prod] = pdate
        grabbed.append(dict(product=prod, platform=rec.get("platform"), date=pdate, path=out))
        print(f"GRABBED: {prod:<10} {rec.get('platform'):<10} {pdate} -> {out}")

    if state_path:
        try:
            os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
            with open(state_path, "w") as fh:
                json.dump(state, fh)
        except Exception as e:
            logging.warning(f"could not write MW state {state_path}: {e}")
    print(f"MW: {len(grabbed)} new frame(s) for {storm['name']} ({storm['id']}).")
    return grabbed


# =============================================================================
#  Overpass prediction  (pyephem + Celestrak TLEs)
# =============================================================================
def _load_tle_cache():
    try:
        with open(_TLE_CACHE) as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_tle_cache(cache):
    try:
        os.makedirs(os.path.dirname(_TLE_CACHE), exist_ok=True)
        with open(_TLE_CACHE, "w") as fh:
            json.dump(cache, fh)
    except Exception as e:
        logging.warning(f"could not write TLE cache: {e}")


def _get_tle(norad, session=None, cache=None, max_age_h=18):
    """(name, line1, line2) for a NORAD id, from Celestrak with a daily-ish cache
    and offline fallback to whatever is cached. None if unavailable."""
    if norad is None:
        return None
    key = str(norad)
    cache = _load_tle_cache() if cache is None else cache
    ent = cache.get(key)
    fresh = False
    if ent:
        try:
            fresh = (time.time() - ent.get("ts", 0)) < max_age_h * 3600
        except Exception:
            fresh = False
    if ent and fresh:
        return ent["name"], ent["l1"], ent["l2"]
    # fetch
    try:
        txt = _session(session).get(_TLE_URL.format(norad=norad), timeout=20).text.strip()
        lines = [ln.rstrip() for ln in txt.splitlines() if ln.strip()]
        if len(lines) >= 3 and lines[1].startswith("1 ") and lines[2].startswith("2 "):
            name, l1, l2 = lines[0], lines[1], lines[2]
            cache[key] = dict(name=name, l1=l1, l2=l2, ts=time.time())
            _save_tle_cache(cache)
            return name, l1, l2
        logging.warning(f"Celestrak returned no TLE for {norad}: {txt[:80]!r}")
    except Exception as e:
        logging.warning(f"TLE fetch failed for {norad}: {e}")
    if ent:                                             # offline fallback
        return ent["name"], ent["l1"], ent["l2"]
    return None


def _haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(a)))


def predict_overpasses(lat, lon, horizon_h=24, platforms=None, step_s=45,
                       margin_km=0.0, session=None, now=None):
    """Predict when microwave satellites next scan a point (storm center).

    Propagates each platform's TLE with pyephem, walks `horizon_h` hours at
    `step_s`, and flags every window where the sub-satellite ground track passes
    within swath_km/2 (+margin) of (lat, lon). Returns a list of pass dicts
    sorted by start time. Needs pyephem + network (or a cached TLE)."""
    if not _EPHEM:
        logging.error("pyephem not available -- cannot predict overpasses.")
        return []
    if not _NET_DEPS:
        logging.error("requests not available -- cannot fetch TLEs.")
        return []
    plats = platforms or list(PLATFORM_TLE.keys())
    start = now or dt.now(timezone.utc)
    n_steps = int(horizon_h * 3600 / step_s)
    cache = _load_tle_cache()
    passes = []

    for plat in plats:
        cfg = PLATFORM_TLE.get(plat)
        if not cfg:
            continue
        tle = _get_tle(cfg["norad"], session=session, cache=cache)
        if tle is None:
            continue
        try:
            body = ephem.readtle(*tle)
        except Exception as e:
            logging.warning(f"bad TLE for {plat}: {e}")
            continue
        half = cfg["swath_km"] / 2.0 + margin_km
        in_pass = False
        seg = None                                     # {start, best_t, best_d}
        for i in range(n_steps + 1):
            t = start + timedelta(seconds=i * step_s)
            try:
                body.compute(ephem.Date(t))
                d = _haversine_km(lat, lon, math.degrees(body.sublat),
                                  math.degrees(body.sublong))
            except Exception:
                continue
            inside = d <= half
            if inside and not in_pass:
                in_pass = True
                seg = dict(start=t, best_t=t, best_d=d)
            elif inside:
                if d < seg["best_d"]:
                    seg["best_d"], seg["best_t"] = d, t
            elif in_pass:
                in_pass = False
                passes.append(_finalize_pass(plat, cfg, seg, t))
                seg = None
        if in_pass and seg:
            passes.append(_finalize_pass(plat, cfg, seg,
                                         start + timedelta(seconds=n_steps * step_s)))
    passes.sort(key=lambda p: p["closest"])
    return passes


def _finalize_pass(plat, cfg, seg, end_t):
    return {
        "platform": plat,
        "label": PLATFORM_LABELS.get(plat, plat),
        "sensors": cfg.get("sensors", ""),
        "swath_km": cfg["swath_km"],
        "start": seg["start"],
        "end": end_t,
        "closest": seg["best_t"],
        "min_dist_km": round(seg["best_d"], 1),
        "note": cfg.get("note", ""),
    }


def format_overpass_table(passes, storm=None, horizon_h=24):
    """Pretty text table of predicted passes for CLI / GUI display."""
    lines = []
    who = f" for {storm['name']} ({storm['id']})" if storm else ""
    lines.append(f"Predicted microwave overpasses{who} -- next {horizon_h} h (UTC)")
    if storm and storm.get("lat") is not None:
        lines.append(f"  storm center: {storm['lat']:.1f}, {storm['lon']:.1f}")
    lines.append("  " + "-" * 74)
    lines.append("  {:<20} {:<14} {:>7}  {:<11} {}".format(
        "satellite", "sensors", "miss km", "closest", "window (UTC)"))
    lines.append("  " + "-" * 74)
    if not passes:
        lines.append("  (no passes found -- TLEs unavailable, or none within horizon)")
    for p in passes:
        c = p["closest"].strftime("%m-%d %H:%Mz")
        w = f"{p['start'].strftime('%H:%M')}-{p['end'].strftime('%H:%M')}"
        lines.append("  {:<20} {:<14} {:>7} {:<12} {}".format(
            p["label"][:20], p["sensors"][:14], p["min_dist_km"], c, w))
        if p["note"]:
            lines.append(f"      ! {p['note']}")
    lines.append("  " + "-" * 74)
    lines.append("  Note: sun-synchronous birds (DMSP/AMSR2/ATMS/Metop) repeat near fixed")
    lines.append("  local times; GPM drifts. A small 'miss km' = storm well inside the swath.")
    return "\n".join(lines)


# =============================================================================
#  Sensor-guide dump (for --list-products and GUI tooltips)
# =============================================================================
def sensor_guide_text():
    lines = ["FrostByte / NRL tcweb passive-microwave & TC product guide", "=" * 60]
    for grp, glabel in GROUP_LABELS.items():
        items = [(k, v) for k, v in PRODUCT_CATALOG.items() if v["group"] == grp]
        if not items:
            continue
        lines.append("")
        lines.append(f"## {glabel}")
        for k, v in items:
            lines.append(f"  {k:<14} {v['freq']:<12} {v['label']}")
            lines.append(f"                 {v['desc']}")
    return "\n".join(lines)


# convenience for the GUI: {product_string: 'Label -- desc'} for tooltips
SENSOR_GUIDE = {k: f"{v['label']} ({v['freq']}): {v['desc']}"
                for k, v in PRODUCT_CATALOG.items()}


# =============================================================================
#  Standalone CLI (for testing without sat.py / the GUI)
# =============================================================================
def _main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    ap = argparse.ArgumentParser(
        description="FrostByte NRL tcweb passive-microwave / TC products (standalone).")
    ap.add_argument("--storm", help="storm id/designation/name (e.g. WP092026, 09W, BAVI)")
    ap.add_argument("--basin", default="wpac", help="basin hint for --storm")
    ap.add_argument("--product", help="tcweb product (e.g. color89, 37V, windspeed)")
    ap.add_argument("--platform", default=None, help="pin to a platform (e.g. gcom-w1, F17)")
    ap.add_argument("--offset", type=int, default=0, help="skip N newest frames")
    ap.add_argument("--out", default="sat_tcweb_preview.jpg", help="output image path")
    ap.add_argument("--no-archive", action="store_true")
    ap.add_argument("--no-crop-title", action="store_true",
                    help="keep NRL's own title band instead of moving the source into the FrostByte header")
    ap.add_argument("--overpass", action="store_true", help="predict next microwave passes")
    ap.add_argument("--hours", type=int, default=24, help="overpass horizon (hours)")
    ap.add_argument("--grab", action="store_true",
                    help="cron mode: fetch any NEW frame for --products into --out-dir (dedup via --state)")
    ap.add_argument("--products", default="color89,color37,89pct,37V,windspeed",
                    help="comma-separated products for --grab")
    ap.add_argument("--out-dir", default=fb_paths.output_dir(), help="output directory for --grab")
    ap.add_argument("--state", default=None, help="JSON dedup-state file for --grab")
    ap.add_argument("--availability", action="store_true", help="list what imagery is available")
    ap.add_argument("--list-products", action="store_true", help="print the sensor guide")
    ap.add_argument("--list-storms", action="store_true", help="print active tcweb storms")
    args = ap.parse_args(argv)

    if args.list_products:
        print(sensor_guide_text())
        return 0
    if args.list_storms:
        for s in active_storms():
            v = "" if s["vmax"] is None else f"{int(s['vmax'])}kt"
            print(f"{s['id']:<22} {s['name']:<14} {s['type']:<4} {v:<6} "
                  f"{s['lat']:.1f},{s['lon']:.1f}")
        return 0

    if args.grab:
        if not args.storm:
            print("--grab needs --storm")
            return 1
        prods = [p for p in args.products.split(",") if p.strip()]
        grab_new(args.storm, prods, args.out_dir, state_path=args.state, basin=args.basin)
        return 0

    if args.overpass:
        if not args.storm:
            print("--overpass needs --storm")
            return 1
        st = resolve_storm(args.storm, basin=args.basin)
        if not st:
            print(f"no active storm matches '{args.storm}'")
            return 1
        passes = predict_overpasses(st["lat"], st["lon"], horizon_h=args.hours)
        print(format_overpass_table(passes, storm=st, horizon_h=args.hours))
        return 0

    if args.availability:
        if not args.storm:
            print("--availability needs --storm")
            return 1
        st = resolve_storm(args.storm, basin=args.basin)
        if not st:
            print(f"no active storm matches '{args.storm}'")
            return 1
        print(f"Available imagery for {st['name']} ({st['id']}):")
        for r in available_products(st["id"]):
            print(f"  {r['product']:<14} {r['platform']:<10} {r['sensor']:<12} "
                  f"x{r['count']:<4} latest {r['latest']}")
        return 0

    if args.product and args.storm:
        ok = render(args.product, args.storm, basin=args.basin, output_path=args.out,
                    archive=not args.no_archive, offset=args.offset, platform=args.platform,
                    crop_title=not args.no_crop_title)
        return 0 if ok else 1

    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(_main())
