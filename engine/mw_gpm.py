"""
mw_gpm.py -- the conical microwave imagers for mw_raw: GMI, AMSR2, SSMIS
=========================================================================

ATMS (mw_raw's keyless source) is a cross-track sounder: quasi-polarized, no
V/H pair, 16 km at best. The imagers forecasters actually read a storm's
structure off -- GMI on GPM, AMSR3 on GOSAT-GW (GCOM-W1's AMSR2 successor),
MWI on WSF-M 1, SSMIS on the DMSP birds --
scan a cone at a fixed incidence angle with true V and H channels, which is
what the 89/37 GHz polarization-corrected temperatures and the NRL-style
color composites are made of.

Their calibrated brightness temperatures (GPM "1C", intercalibrated to GMI)
come from NASA's Precipitation Processing System near-real-time server:

    listing   https://jsimpsonhttps.pps.eosdis.nasa.gov/text/1C/GMI/*20260923*
    download  https://jsimpsonhttps.pps.eosdis.nasa.gov/text/1C/GMI/<file>

HTTP basic auth with the PPS-registered e-mail as BOTH user and password
(registration must tick "Near-Realtime Products"). NRT keeps ~2 weeks. GMI
comes in 5-minute segments; AMSR2 and SSMIS as whole orbits. Reference:
PPS, "Accessing the PPS Near Real Time Data using HTTPS" (2021).

The 1C swath layout per sensor is from the L1C ATBD (PPS, v1.6):
    GMI    S1: 10V 10H 19V 19H 23V 37V 37H 89V 89H      S2: 166V 166H 183+-3V 183+-7V
    AMSR2  S1: 10V/H  S2: 18.7V/H  S3: 23.8V/H  S4: 36.5V/H  S5: 89V/H (A)  S6: 89V/H (B)
    SSMIS  S1: 19V 19H 22V   S2: 37V 37H   S3: 150H 183+-1/3/7H   S4: 91V 91H
Each swath group holds Latitude, Longitude and Tc (scan, pixel, channel),
missing = -9999.9.

CHECKED AGAINST THE LIVE SERVER 2026-09-24 (`python engine/mw_gpm.py
probe`). The files are V08 NetCDF-4 now (.RT-NC; HDF5 underneath, so h5py
reads them) and each Tc carries a LongName listing its channels, which is
where the layouts below were confirmed. /1C/AMSR2 is gone -- AMSR3 on
GOSAT-GW took its place -- and WSF-M's MWI is there too:
    AMSR3  S1 10.25V/H  S2 10.65V/H  S3 18.7V/H  S4 23.8V/H  S5 36.42V/H
           S6 89V/H (A)  S7 89V/H (B)  S8 165.5V  S9 183+-3/7V
    MWI    S1 10.85V/H  S2 18.85V/H  S3 23.8V  S4 36.75V/H  S5 37.3V/H  S6 89V/H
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
import fb_paths
# --- end FrostByte paths ---
import io
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

UTC = timezone.utc
BASE = "https://jsimpsonhttps.pps.eosdis.nasa.gov/text"
CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "mw_raw", "gpm")
FILL = -9999.0

# platform (sat_tcweb.PLATFORM_TLE key) -> sensor, the file name's satellite
# token, and what the header calls it.
PLATFORMS = {
    "GPM": ("GMI", "GPM", "GPM"),
    "gosat-gw": ("AMSR3", "GOSATGW", "GOSAT-GW"),
    "wsfm": ("WSFM", "WSFM1", "WSF-M"),
    "metop-b": ("MHS", "METOPB", "MetOp-B"),
    "metop-c": ("MHS", "METOPC", "MetOp-C"),
    # GCOM-W1's AMSR2 has left the NRT server (no /1C/AMSR2 since 2026-09);
    # its row in BANDS stays in case it comes back.
    "F16": ("SSMIS", "F16", "DMSP F16"),
    "F17": ("SSMIS", "F17", "DMSP F17"),
    "F18": ("SSMIS", "F18", "DMSP F18"),
}

# sensor -> band -> (swath group, V index, H index). "89" on SSMIS is its
# 91 GHz pair, the channel NRL's own SSMIS 89-class products use.
BANDS = {
    "GMI": {"89": ("S1", 7, 8), "37": ("S1", 5, 6)},
    "AMSR3": {"89": ("S6", 0, 1), "37": ("S5", 0, 1)},
    "WSFM": {"89": ("S6", 0, 1), "37": ("S5", 0, 1)},
    "AMSR2": {"89": ("S5", 0, 1), "37": ("S4", 0, 1)},
    "SSMIS": {"89": ("S4", 0, 1), "37": ("S2", 0, 1)},
}
BAND_LABEL = {"GMI": {"89": "89 GHz", "37": "36.6 GHz"},
              "AMSR3": {"89": "89 GHz", "37": "36.4 GHz"},
              "WSFM": {"89": "89 GHz", "37": "37.3 GHz"},
              "AMSR2": {"89": "89 GHz", "37": "36.5 GHz"},
              "SSMIS": {"89": "91 GHz", "37": "37 GHz"}}
# Single channels, for the products with no V/H pair: sensor -> product ->
# (swath group, channel index, what the header calls it). Checked against
# each file's Tc LongName (probe, 2026-09-24).
SINGLES = {
    "GMI": {"165": ("S2", 0, "166 GHz V"), "183-3": ("S2", 2, "183±3 GHz V"),
            "183-7": ("S2", 3, "183±7 GHz V")},
    "AMSR3": {"165": ("S8", 0, "165.5 GHz V"), "183-3": ("S9", 0, "183±3 GHz V"),
              "183-7": ("S9", 1, "183±7 GHz V")},
    "SSMIS": {"183-1": ("S3", 1, "183±1 GHz H"), "183-3": ("S3", 2, "183±3 GHz H"),
              "183-7": ("S3", 3, "183±7 GHz H")},
    "MHS": {"89": ("S1", 0, "89 GHz V"), "165": ("S1", 1, "157 GHz V"),
            "183-1": ("S1", 2, "183±1 GHz H"), "183-3": ("S1", 3, "183±3 GHz H")},
}
# Footprints dropped off each end of every scan: the outermost positions of
# the conical scans come in warm and noisy, and drew a bright line down the
# swath edge (GMI, 2026-09-24).
EDGE_TRIM = 2

# What the header calls the instrument (the PPS directory is WSFM; the
# instrument is MWI).
SENSOR_NAME = {"WSFM": "MWI"}
BAND_LABEL["MWI"] = BAND_LABEL["WSFM"]

_NAME = re.compile(r"1C\.(?P<sat>[A-Z0-9]+)\.(?P<sensor>[A-Z0-9]+)\.[^.]+\."
                   r"(?P<day>\d{8})-S(?P<s>\d{6})-E(?P<e>\d{6})")


def _dbg(msg):
    print(f"[mw_gpm] {msg}", file=sys.stderr, flush=True)


# =============================================================================
#  The credential
# =============================================================================
def credential():
    """The PPS-registered e-mail, or None. The app exports it as PPS_EMAIL
    (Settings > Keys & AI); a standalone run falls back to settings.json."""
    email = (os.environ.get("PPS_EMAIL") or "").strip()
    if email:
        return email
    try:
        import fb_recipes
        with open(os.path.join(fb_recipes.config_dir(), "settings.json"),
                  encoding="utf-8") as fh:
            email = str(json.load(fh).get("pps_credential") or "").strip()
    except Exception:                                        # noqa: BLE001
        email = ""
    return email or None


def available():
    return credential() is not None


def _session():
    import requests
    email = credential()
    if not email:
        raise PermissionError("no NASA PPS registration (Settings > Keys & AI)")
    s = requests.Session()
    s.auth = (email, email)
    s.headers["User-Agent"] = "Mozilla/5.0 Frostbyte/1.0"
    return s


# =============================================================================
#  Finding and fetching a pass
# =============================================================================
def parse_name(path):
    """'.../1C.GPM.GMI.XCAL2016-C.20200605-S120140-E120638.V05A.RT-H5' ->
    (sat, sensor, start, end) in UTC; the end rolls past midnight when it
    reads earlier than the start. None when it is not a 1C file name."""
    m = _NAME.search(os.path.basename(path))
    if not m:
        return None
    day = datetime.strptime(m["day"], "%Y%m%d").replace(tzinfo=UTC)
    s = day + timedelta(hours=int(m["s"][:2]), minutes=int(m["s"][2:4]),
                        seconds=int(m["s"][4:]))
    e = day + timedelta(hours=int(m["e"][:2]), minutes=int(m["e"][2:4]),
                        seconds=int(m["e"][4:]))
    if e < s:
        e += timedelta(days=1)
    return m["sat"], m["sensor"], s, e


_LISTS = {}


def list_files(sensor, day, session=None):
    """Every NRT 1C file of `sensor` whose name carries `day` (UTC), from the
    wildcard listing. Cached 3 minutes (a past day: for the process)."""
    key = (sensor, day.strftime("%Y%m%d"))
    hit = _LISTS.get(key)
    old = day.date() < datetime.now(UTC).date()
    if hit is not None and (old or time.monotonic() - hit[0] < 180):
        return hit[1]
    s = session or _session()
    r = s.get(f"{BASE}/1C/{sensor}/*{day:%Y%m%d}*", timeout=30)
    if r.status_code == 404:
        names = []                       # the server's "nothing matched"
    else:
        r.raise_for_status()
        if r.text.lstrip().startswith("<"):
            raise PermissionError("PPS answered with a page, not a listing -- "
                                  "is the registration NRT-enabled?")
        names = [ln.strip() for ln in r.text.split() if ln.strip()]
    _LISTS[key] = (time.monotonic(), names)
    return names


def files_for_pass(platform, t, window_min=6, session=None):
    """The file(s) of `platform` covering [t - window, t + window]."""
    sensor, sat, _label = PLATFORMS[platform]
    t0 = t - timedelta(minutes=window_min)
    t1 = t + timedelta(minutes=window_min)
    out = []
    for day in sorted({t0.date(), t1.date(), (t0 - timedelta(hours=2)).date()}):
        d = datetime(day.year, day.month, day.day, tzinfo=UTC)
        for path in list_files(sensor, d, session=session):
            info = parse_name(path)
            if info is None or info[0] != sat:
                continue
            if info[2] <= t1 and info[3] >= t0 and path not in out:
                out.append(path)
    return out


def fetch(path, session=None):
    """A 1C file's bytes, through the on-disk cache."""
    local = os.path.join(CACHE_DIR, os.path.basename(path))
    if os.path.isfile(local):
        with open(local, "rb") as fh:
            return fh.read()
    s = session or _session()
    r = s.get(f"{BASE}{path if path.startswith('/') else '/' + path}",
              timeout=120)
    r.raise_for_status()
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = f"{local}.{os.getpid()}.part"
    with open(tmp, "wb") as fh:
        fh.write(r.content)
    os.replace(tmp, local)
    return r.content


# =============================================================================
#  Reading a swath
# =============================================================================
def read_band(raw, sensor, band, lat0, lon0, pad_deg):
    """(lat, lon, V, H) arrays of one band's swath inside a box around
    (lat0, lon0), from a 1C file's bytes. Missing Tc -> NaN."""
    group, iv, ih = BANDS[sensor][band]
    return _read(raw, group, (iv, ih), lat0, lon0, pad_deg)


def read_single(raw, sensor, product, lat0, lon0, pad_deg):
    """(lat, lon, values) of one single channel inside the box, or None."""
    group, ic, _label = SINGLES[sensor][product]
    got = _read(raw, group, (ic,), lat0, lon0, pad_deg)
    return None if got is None else got[:3]


def _read(raw, group, idx, lat0, lon0, pad_deg):
    import h5py
    with h5py.File(io.BytesIO(raw), "r") as h:
        g = h[group]
        lat = g["Latitude"][:]
        lon = g["Longitude"][:]
        if EDGE_TRIM and lat.shape[1] > 4 * EDGE_TRIM:
            lat[:, :EDGE_TRIM] = lat[:, -EDGE_TRIM:] = np.nan
        dlon = ((lon - lon0 + 180.0) % 360.0) - 180.0
        coslat = max(0.2, math.cos(math.radians(lat0)))
        inside = (np.abs(lat - lat0) <= pad_deg) & \
                 (np.abs(dlon) <= pad_deg / coslat)
        if not inside.any():
            return None
        rows = np.where(inside.any(axis=1))[0]
        r0, r1 = int(rows.min()), int(rows.max()) + 1
        tc = g["Tc"][r0:r1]
    inside = inside[r0:r1]
    chans = []
    for i in idx:
        a = tc[..., i].astype(np.float32)
        a[(a <= FILL + 1) | (a < 50) | (a > 350)] = np.nan
        chans.append(a[inside])
    if len(chans) == 1:
        chans.append(chans[0])
    return (lat[r0:r1][inside], lon[r0:r1][inside], *chans)


def load_pass(platform, t_closest, lat0, lon0, half_deg=7.0, session=None):
    """The pass as mw_raw wants it: {lat, lon, fields: {product: values},
    platform, sensor, time}, with the fields every GPM product needs (both
    bands' V and H, and the PCTs). Each band keeps its own geolocation, so
    `bands` carries (lat, lon) per band too. None when the pass missed."""
    sensor, _sat, _label = PLATFORMS[platform]
    s = session or _session()
    files = files_for_pass(platform, t_closest, session=s)
    if not files:
        return None
    raws = [fetch(path, session=s) for path in files]
    bands, singles = {}, {}
    for band in BANDS.get(sensor, {}):
        parts = [p for p in (read_band(r, sensor, band, lat0, lon0,
                                       half_deg + 2.5) for r in raws)
                 if p is not None]
        if parts:
            bands[band] = tuple(np.concatenate([p[i] for p in parts])
                                for i in range(4))
    for prod in SINGLES.get(sensor, {}):
        parts = [p for p in (read_single(r, sensor, prod, lat0, lon0,
                                         half_deg + 2.5) for r in raws)
                 if p is not None]
        if parts:
            singles[prod] = tuple(np.concatenate([p[i] for p in parts])
                                  for i in range(3))
    if not bands and not singles:
        return None
    return dict(platform=platform, sensor=SENSOR_NAME.get(sensor, sensor),
                pps_sensor=sensor, time=t_closest, bands=bands,
                singles=singles)


# =============================================================================
#  The products
# =============================================================================
# Polarization-corrected temperature: the V/H mix that cancels the ocean's
# polarization so only scattering (ice) is left. 89 GHz: Spencer, Goodman &
# Hood (1989); 37 GHz: Cecil & Chronis (2018).
PCT_COEF = {"89": 1.818, "37": 2.18}


def pct(v, h, band):
    b = PCT_COEF[band]
    return b * v - (b - 1.0) * h


# The color composites (Lee et al. 2002, "Tropical cyclone-related satellite
# products at NRL", Wea. Forecasting 17): red = the PCT, INVERTED (more ice,
# more red); green and blue = the two polarizations. Channel roles are the
# published ones; the stretch ranges are FrostByte's, tuned 2026-09-24 on
# real POLO passes from GMI, AMSR3, MWI and SSMIS (which agree to a few K --
# that is the intercalibration). Measured medians:
#   37 GHz  clear ocean V 230 / H 178 / PCT 292   eyewall V 265 / H 260 / PCT 273
#   89 GHz  clear ocean V 280 / H 268 / PCT 290
# 37: green and blue start at the clear ocean, so it is near black and rain
# lifts both (cyan); red is the PCT falling below the ocean's (ice: pink).
COLOR_STRETCH = {
    # band: (pct range, green (pol, range), blue (pol, range))
    "89": ((220.0, 300.0), ("h", (240.0, 300.0)), ("v", (265.0, 295.0))),
    "37": ((255.0, 290.0), ("v", (225.0, 285.0)), ("h", (175.0, 280.0))),
}


def _unit(x, lo, hi, inverse=False):
    u = np.clip((x - lo) / (hi - lo), 0.0, 1.0)
    return 1.0 - u if inverse else u


def color_rgb(v, h, band):
    """(ny, nx, 4) RGBA from gridded V and H of one band; alpha 0 where
    either is missing."""
    (plo, phi), (gp, (glo, ghi)), (bp, (blo, bhi)) = COLOR_STRETCH[band]
    pol = {"v": v, "h": h}
    r = _unit(pct(v, h, band), plo, phi, inverse=True)
    g = _unit(pol[gp], glo, ghi)
    b = _unit(pol[bp], blo, bhi)
    a = (np.isfinite(v) & np.isfinite(h)).astype(np.float32)
    rgba = np.dstack([np.nan_to_num(r), np.nan_to_num(g), np.nan_to_num(b), a])
    return rgba.astype(np.float32)


PRODUCT_BAND = {"89": "89", "89H": "89", "89pct": "89", "color89": "89",
                "37": "37", "37H": "37", "37pct": "37", "color37": "37"}


def makes(sensor):
    """Every product a PPS sensor (its directory name) can give FrostByte."""
    out = set(SINGLES.get(sensor, {}))
    for band in BANDS.get(sensor, {}):
        out |= {p for p, b in PRODUCT_BAND.items() if b == band}
    return out


def gridded(sw, product, lats, lons, regrid):
    """`product` on the grid from a GPM pass: a (ny, nx) Tb field, a
    (ny, nx, 4) RGBA for the color composites, or None. `regrid` is
    mw_raw.regrid (passed in: this module does not import mw_raw)."""
    single = (sw.get("singles") or {}).get(product)
    band = PRODUCT_BAND.get(product)
    if single is not None and (band is None or band not in sw["bands"]):
        lat, lon, vals = single
        gap = 25.0 if sw.get("pps_sensor") == "MHS" else 20.0
        return regrid({"lat": lat, "lon": lon}, vals, lats, lons, gap)
    if band is None or band not in sw["bands"]:
        return None
    lat, lon, v, h = sw["bands"][band]
    geo = {"lat": lat, "lon": lon}
    gap = 20.0 if band == "89" else 30.0
    if product == band + "H":
        return regrid(geo, h, lats, lons, gap)
    gv = regrid(geo, v, lats, lons, gap)
    if product == band:
        return gv
    gh = regrid(geo, h, lats, lons, gap)
    if product.endswith("pct"):
        return pct(gv, gh, band)
    return color_rgb(gv, gh, band)


# =============================================================================
#  CLI: the first-light check
# =============================================================================
def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="NASA PPS 1C access check.")
    ap.add_argument("cmd", choices=("probe",))
    ap.add_argument("--sensor", default="GMI",
                    choices=("GMI", "AMSR3", "WSFM", "SSMIS", "MHS", "AMSR2"))
    a = ap.parse_args(argv)
    if not available():
        print("No NASA PPS registration: set it in Settings > Keys & AI "
              "(or PPS_EMAIL).")
        return 1
    s = _session()
    day = datetime.now(UTC)
    names = list_files(a.sensor, day, session=s)
    print(f"{len(names)} {a.sensor} files today; newest: "
          f"{names[-1] if names else '-'}")
    if not names:
        return 1
    import h5py
    raw = fetch(names[-1], session=s)
    with h5py.File(io.BytesIO(raw), "r") as h:
        for g in sorted(k for k in h.keys() if re.match(r"S\d$", k)):
            tc = h[g].get("Tc")
            print(f"  {g}: Tc {tc.shape if tc is not None else None}, "
                  f"Latitude {h[g]['Latitude'].shape}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
