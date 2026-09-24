"""
mw_gpm.py -- the conical microwave imagers for mw_raw: GMI, AMSR2, SSMIS
=========================================================================

ATMS (mw_raw's keyless source) is a cross-track sounder: quasi-polarized, no
V/H pair, 16 km at best. The imagers forecasters actually read a storm's
structure off -- GMI on GPM, AMSR2 on GCOM-W1, SSMIS on the DMSP birds --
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

UNVERIFIED AGAINST A LIVE FILE (2026-09-24): written from the two PPS
documents above before a PPS account existed on this machine. The first
real pass is the test -- `python engine/mw_gpm.py probe` lists what the
server has and reads one file's layout.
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
    "gcom-w1": ("AMSR2", "GCOMW1", "GCOM-W1"),
    "F16": ("SSMIS", "F16", "DMSP F16"),
    "F17": ("SSMIS", "F17", "DMSP F17"),
    "F18": ("SSMIS", "F18", "DMSP F18"),
}

# sensor -> band -> (swath group, V index, H index). "89" on SSMIS is its
# 91 GHz pair, the channel NRL's own SSMIS 89-class products use.
BANDS = {
    "GMI": {"89": ("S1", 7, 8), "37": ("S1", 5, 6)},
    "AMSR2": {"89": ("S5", 0, 1), "37": ("S4", 0, 1)},
    "SSMIS": {"89": ("S4", 0, 1), "37": ("S2", 0, 1)},
}
BAND_LABEL = {"GMI": {"89": "89 GHz", "37": "36.6 GHz"},
              "AMSR2": {"89": "89 GHz", "37": "36.5 GHz"},
              "SSMIS": {"89": "91 GHz", "37": "37 GHz"}}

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
    import h5py
    group, iv, ih = BANDS[sensor][band]
    with h5py.File(io.BytesIO(raw), "r") as h:
        g = h[group]
        lat = g["Latitude"][:]
        lon = g["Longitude"][:]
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
    v = tc[..., iv].astype(np.float32)
    hh = tc[..., ih].astype(np.float32)
    for a in (v, hh):
        a[(a <= FILL + 1) | (a < 50) | (a > 350)] = np.nan
    return (lat[r0:r1][inside], lon[r0:r1][inside], v[inside], hh[inside])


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
    bands = {}
    for band in ("89", "37"):
        parts = []
        for path in files:
            got = read_band(fetch(path, session=s), sensor, band, lat0, lon0,
                            half_deg + 2.5)
            if got is not None:
                parts.append(got)
        if parts:
            bands[band] = tuple(np.concatenate([p[i] for p in parts])
                                for i in range(4))
    if not bands:
        return None
    return dict(platform=platform, sensor=sensor, time=t_closest, bands=bands)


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
# published ones; the stretch ranges are FrostByte's starting values, to be
# tuned on the first real passes.
COLOR_STRETCH = {
    # band: (pct range, green (pol, range), blue (pol, range))
    "89": ((220.0, 300.0), ("h", (240.0, 300.0)), ("v", (265.0, 295.0))),
    "37": ((255.0, 285.0), ("v", (180.0, 300.0)), ("h", (150.0, 300.0))),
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


PRODUCT_BAND = {"89": "89", "89pct": "89", "color89": "89",
                "37": "37", "37pct": "37", "color37": "37"}


def gridded(sw, product, lats, lons, regrid):
    """`product` on the grid from a GPM pass: a (ny, nx) Tb field, a
    (ny, nx, 4) RGBA for the color composites, or None. `regrid` is
    mw_raw.regrid (passed in: this module does not import mw_raw)."""
    band = PRODUCT_BAND.get(product)
    if band is None or band not in sw["bands"]:
        return None
    lat, lon, v, h = sw["bands"][band]
    geo = {"lat": lat, "lon": lon}
    gap = 20.0 if band == "89" else 30.0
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
    ap.add_argument("--sensor", default="GMI", choices=("GMI", "AMSR2", "SSMIS"))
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
