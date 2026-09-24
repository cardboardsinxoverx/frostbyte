"""
mw_ascat.py -- ASCAT ocean surface winds for FrostByte Microwave
=================================================================

The scatterometer on MetOp-B and MetOp-C, as the OSI SAF / KNMI "coastal"
wind product: 10 m wind vectors on a 12.5 km swath grid, the ones NHC and
JTWC read wind radii and centers off. From the EUMETSAT Data Store with the
EUMETSAT key FrostByte already uses for SEVIRI (Settings > Keys & AI).

    collection  EO:EUM:DAT:METOP:OSI-104  ASCAT Coastal Winds at 12.5 km
    product     one ~100-minute half orbit per file (~8.5 MB NetCDF,
                OASWC12_<start>_<orbit>_<M01/M03>.nc)
    variables   lat/lon, wind_speed (m/s), wind_dir (degrees, wind_to_direction
                -- oceanographic: the way the wind blows), wvc_quality_flag

The swath is two ~550 km bands either side of a ~700 km nadir gap, so a pass
can straddle a storm and miss its center entirely; the gallery shows that as
it is. Which half orbit holds a pass comes from mw_raw's predicted MetOp
passes (the same TLEs as MHS), so a pass costs one search and one file.

Checked against the live Data Store 2026-09-24.

NO KEY? NOAA CoastWatch redistributes the same KNMI winds, keyless, as 4-hour
global grids (1/3 degree, ~37 km): one file per MetOp per pass direction per
4-hour bin, so a storm sees at most one pass in any file. HDF4 (read with
pyhdf), https://coastwatch.noaa.gov/pub/socd1/coastwatch/products/ascat/4hr/hdf/
AS<yyyy><doy><hh><B|C><a|d>s_WW.hdf -- u_wind / v_wind (m/s), quality (its own
bit layout), and a date + time per cell. Coarser and hours slower than the
Data Store, but it needs nothing. Used when there is no EUMETSAT key, and
when the Data Store fails.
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
import json
import math
import os
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

UTC = timezone.utc
COLLECTION = "EO:EUM:DAT:METOP:OSI-104"
CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "mw_raw", "ascat")

# FrostByte platform -> (the MetOp TLE key in sat_tcweb, the product name's
# satellite token, header label)
PLATFORMS = {
    "ascat-b": ("metop-b", "metopb", "MetOp-B"),
    "ascat-c": ("metop-c", "metopc", "MetOp-C"),
}
# Outer edge of the swath from the ground track (two 550 km bands beyond a
# ~350 km half-gap).
SWATH_HALF_KM = 900.0

# wvc_quality_flag bits (the file's own flag_masks/flag_meanings)
F_NOT_USABLE = 0x400        # not_usable_for_visualisation
F_ICE = 0x4000
F_LAND = 0x8000
F_RAIN = 0x200
F_QC_FAIL = 0x10000 | 0x20000   # variational / KNMI quality control fails

# NOAA CoastWatch's own quality bits (the file's flag_masks/flag_meanings)
CW_BASE = ("https://coastwatch.noaa.gov/pub/socd1/coastwatch/products/ascat/"
           "4hr/hdf")
CW_KNMI_QC, CW_VAR_QC = 32, 64
CW_LAND, CW_ICE, CW_NOT_DONE = 128, 256, 512
CW_RAIN = 8192
# How long after a pass its data can still be on the way: the Data Store has
# it within the hour or two; CoastWatch's 4-hour grids trail by up to a day.
NOT_YET_H = {"osisaf": 4.0, "coastwatch": 18.0}


def _dbg(msg):
    print(f"[mw_ascat] {msg}", file=sys.stderr, flush=True)


# =============================================================================
#  The credential (the EUMETSAT key FrostByte already has)
# =============================================================================
def credential():
    key = (os.environ.get("EUMETSAT_KEY") or "").strip()
    secret = (os.environ.get("EUMETSAT_SECRET") or "").strip()
    if key and secret:
        return key, secret
    try:
        import fb_recipes
        with open(os.path.join(fb_recipes.config_dir(), "settings.json"),
                  encoding="utf-8") as fh:
            d = json.load(fh)
        key = str(d.get("eumetsat_key") or "").strip()
        secret = str(d.get("eumetsat_secret") or "").strip()
    except Exception:                                        # noqa: BLE001
        return None
    return (key, secret) if key and secret else None


def keyed():
    """Is the EUMETSAT Data Store route open (key + eumdac)?"""
    if credential() is None:
        return False
    try:
        import eumdac  # noqa: F401
        return True
    except ImportError:
        return False


def keyless():
    """Is the NOAA CoastWatch route open (pyhdf reads its HDF4)?"""
    try:
        from pyhdf.SD import SD  # noqa: F401
        return True
    except ImportError:
        return False


def available():
    return keyed() or keyless()


def source():
    """'osisaf' (12.5 km, EUMETSAT key) or 'coastwatch' (37 km, keyless)."""
    return "osisaf" if keyed() else "coastwatch"


def not_yet_hours():
    return NOT_YET_H[source()]


_STORE = None


def _store():
    global _STORE
    if _STORE is None:
        import eumdac
        cred = credential()
        if cred is None:
            raise PermissionError("no EUMETSAT key (Settings > Keys & AI)")
        _STORE = eumdac.DataStore(eumdac.AccessToken(cred))
    return _STORE


# =============================================================================
#  Finding and fetching a pass
# =============================================================================
_SEARCH = {}


def products_for_pass(platform, t, window_min=12):
    """The OSI-104 half-orbit product(s) of `platform` whose sensing window
    covers `t` (+- window). Cached for the process (a past window's answer
    does not change; a recent one is asked again after 3 minutes)."""
    _tle, token, _label = PLATFORMS[platform]
    key = (platform, t.strftime("%Y%m%d%H%M"))
    hit = _SEARCH.get(key)
    recent = datetime.now(UTC) - t < timedelta(hours=6)
    if hit is not None and (not recent or time.monotonic() - hit[0] < 180):
        return hit[1]
    coll = _store().get_collection(COLLECTION)
    t0 = (t - timedelta(minutes=window_min)).replace(tzinfo=None)
    t1 = (t + timedelta(minutes=window_min)).replace(tzinfo=None)
    out = [p for p in coll.search(dtstart=t0, dtend=t1)
           if token in str(p).lower()]
    _SEARCH[key] = (time.monotonic(), out)
    return out


def fetch(product):
    """The product's NetCDF, through the on-disk cache: a local path."""
    entry = next((e for e in product.entries if e.endswith(".nc")), None)
    if entry is None:
        raise ValueError(f"{product}: no .nc entry")
    local = os.path.join(CACHE_DIR, entry)
    if os.path.isfile(local):
        return local
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = f"{local}.{os.getpid()}.part"
    with product.open(entry=entry) as src, open(tmp, "wb") as dst:
        shutil.copyfileobj(src, dst)
    os.replace(tmp, local)
    return local


def read_box(path, lat0, lon0, pad_deg):
    """The wind vector cells inside a box around (lat0, lon0):
    dict(lat, lon, speed m/s, dir deg (to), bad (QC fail), rain, time (UTC
    datetime per cell)) -- land, ice and not-for-visualisation cells out."""
    import netCDF4
    with netCDF4.Dataset(path) as n:
        lat = np.ma.filled(n.variables["lat"][:], np.nan).astype(np.float64)
        lon = np.ma.filled(n.variables["lon"][:], np.nan).astype(np.float64)
        lon = ((lon + 180.0) % 360.0) - 180.0
        dlon = ((lon - lon0 + 180.0) % 360.0) - 180.0
        coslat = max(0.2, math.cos(math.radians(lat0)))
        inside = (np.abs(lat - lat0) <= pad_deg) & \
                 (np.abs(dlon) <= pad_deg / coslat)
        if not inside.any():
            return None
        rows = np.where(inside.any(axis=1))[0]
        r0, r1 = int(rows.min()), int(rows.max()) + 1
        sl = slice(r0, r1)
        spd = np.ma.filled(n.variables["wind_speed"][sl], np.nan)
        wdir = np.ma.filled(n.variables["wind_dir"][sl], np.nan)
        flag = np.ma.filled(n.variables["wvc_quality_flag"][sl], 0).astype(np.int64)
        tt = np.ma.filled(n.variables["time"][sl], np.nan).astype(np.float64)
    inside = inside[sl]
    keep = inside & np.isfinite(spd) & np.isfinite(wdir) \
        & ((flag & (F_NOT_USABLE | F_ICE | F_LAND)) == 0)
    if not keep.any():
        return None
    epoch = datetime(1990, 1, 1, tzinfo=UTC)
    return dict(lat=lat[sl][keep], lon=lon[sl][keep],
                speed=spd[keep].astype(np.float32),
                dir=wdir[keep].astype(np.float32),
                bad=(flag[keep] & F_QC_FAIL) != 0,
                rain=(flag[keep] & F_RAIN) != 0,
                t=tt[keep], epoch=epoch)


def landed(platform, t):
    """Are this pass's winds posted? (A search or two HEADs; no download.)"""
    if keyed():
        try:
            return bool(products_for_pass(platform, t))
        except Exception:                                    # noqa: BLE001
            pass
    return bool(_cw_urls(platform, t, check=True))


def load_pass(platform, t_closest, lat0, lon0, half_deg=7.0):
    """The pass as mw_raw wants it: {platform, sensor 'ASCAT', time, winds,
    source} or None when nothing covers the time (or the box). The Data
    Store's 12.5 km winds with a key, NOAA CoastWatch's 37 km grids without
    one (or when the Data Store fails). `time` is when the scatterometer
    actually crossed the storm, not the predicted instant."""
    if keyed():
        try:
            sw = _osisaf_pass(platform, t_closest, lat0, lon0, half_deg)
            if sw is not None:
                return sw
        except Exception as e:                               # noqa: BLE001
            _dbg(f"Data Store failed ({type(e).__name__}: {e}); "
                 f"trying NOAA CoastWatch")
    return _cw_pass(platform, t_closest, lat0, lon0, half_deg)


def _osisaf_pass(platform, t_closest, lat0, lon0, half_deg):
    prods = products_for_pass(platform, t_closest)
    if not prods:
        return None
    parts = [w for w in (read_box(fetch(p), lat0, lon0, half_deg + 2.5)
                         for p in prods) if w is not None]
    if not parts:
        return None
    winds = {k: np.concatenate([p[k] for p in parts])
             for k in ("lat", "lon", "speed", "dir", "bad", "rain", "t")}
    when = t_closest
    near = np.hypot(winds["lat"] - lat0, (winds["lon"] - lon0)
                    * math.cos(math.radians(lat0))) < 1.4
    if near.any():
        secs = float(np.nanmean(winds["t"][near]))
        when = parts[0]["epoch"] + timedelta(seconds=secs)
    return dict(platform=platform, sensor="ASCAT", time=when, winds=winds,
                source="osisaf", resolution_km=12.5,
                source_label="EUMETSAT OSI SAF / KNMI (12.5 km)")


# =============================================================================
#  NOAA CoastWatch (keyless)
# =============================================================================
_HEADS = {}


def _cw_names(platform, t):
    """The 4-hour files that can hold this pass: both pass directions, and
    the neighboring bin when the pass sits within 20 min of a boundary."""
    letter = PLATFORMS[platform][1][-1].upper()        # metopb -> B
    bins = {t.replace(hour=(t.hour // 4) * 4, minute=0, second=0,
                      microsecond=0)}
    for dt_ in (timedelta(minutes=-20), timedelta(minutes=20)):
        tt = t + dt_
        bins.add(tt.replace(hour=(tt.hour // 4) * 4, minute=0, second=0,
                            microsecond=0))
    return [f"AS{b:%Y}{b.timetuple().tm_yday:03d}{b:%H}{letter}{ad}s_WW.hdf"
            for b in sorted(bins) for ad in ("a", "d")]


def _cw_urls(platform, t, check=False):
    """URLs of the files that exist (HEAD, cached 10 min; a past answer
    that was yes is kept for the process)."""
    import requests
    out = []
    for name in _cw_names(platform, t):
        local = os.path.join(CACHE_DIR, "cw", name)
        if os.path.isfile(local):
            out.append(f"{CW_BASE}/{name}")
            continue
        hit = _HEADS.get(name)
        if hit is None or (not hit[1] and time.monotonic() - hit[0] > 600):
            try:
                r = requests.head(f"{CW_BASE}/{name}", timeout=20,
                                  headers={"User-Agent": "Mozilla/5.0 Frostbyte/1.0"})
                hit = (time.monotonic(), r.status_code == 200)
            except Exception:                                # noqa: BLE001
                hit = (time.monotonic(), False)
            _HEADS[name] = hit
        if hit[1]:
            out.append(f"{CW_BASE}/{name}")
    return out


def _cw_fetch(url):
    import requests
    local = os.path.join(CACHE_DIR, "cw", url.rsplit("/", 1)[1])
    if os.path.isfile(local):
        return local
    os.makedirs(os.path.dirname(local), exist_ok=True)
    tmp = f"{local}.{os.getpid()}.part"
    with requests.get(url, stream=True, timeout=120,
                      headers={"User-Agent": "Mozilla/5.0 Frostbyte/1.0"}) as r:
        r.raise_for_status()
        with open(tmp, "wb") as fh:
            shutil.copyfileobj(r.raw, fh)
    os.replace(tmp, local)
    return local


def _cw_read(path, lat0, lon0, pad_deg, t, window_min=45):
    """Cells of one CoastWatch grid inside the box whose own time is within
    `window_min` of the pass -- the same fields read_box returns."""
    from pyhdf.SD import SD, SDC
    f = SD(path, SDC.READ)
    try:
        lat = f.select("latitude")[:].astype(np.float64)
        lon = f.select("longitude")[:].astype(np.float64)
        lon = ((lon + 180.0) % 360.0) - 180.0
        dlon = ((lon - lon0 + 180.0) % 360.0) - 180.0
        coslat = max(0.2, math.cos(math.radians(lat0)))
        box = (np.abs(lat - lat0) <= pad_deg) & \
              (np.abs(dlon) <= pad_deg / coslat)
        if not box.any():
            return None
        rows = np.where(box.any(axis=1))[0]
        cols = np.where(box.any(axis=0))[0]
        rs = slice(int(rows.min()), int(rows.max()) + 1)
        cs = slice(int(cols.min()), int(cols.max()) + 1)

        def _get(name, scale):
            a = f.select(name)[rs, cs].astype(np.float64)
            return a * scale

        u = _get("u_wind", 0.01)
        v = _get("v_wind", 0.01)
        spd = _get("windspeed", 0.01)
        q = f.select("quality")[rs, cs].astype(np.int64) & 0xFFFF
        day = f.select("cwdate")[rs, cs].astype(np.float64)
        sec = f.select("cwtime")[rs, cs].astype(np.float64)
    finally:
        f.end()
    lat, lon, box = lat[rs, cs], lon[rs, cs], box[rs, cs]
    secs = day * 86400.0 + sec
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    t_s = (t - epoch).total_seconds()
    keep = box & (spd > -90) & (day < 65535) & (sec > -1e9) \
        & (np.abs(secs - t_s) <= window_min * 60) \
        & ((q & (CW_LAND | CW_ICE | CW_NOT_DONE)) == 0)
    if not keep.any():
        return None
    d_to = (np.degrees(np.arctan2(u[keep], v[keep])) + 360.0) % 360.0
    return dict(lat=lat[keep], lon=lon[keep],
                speed=spd[keep].astype(np.float32),
                dir=d_to.astype(np.float32),
                bad=(q[keep] & (CW_KNMI_QC | CW_VAR_QC)) != 0,
                rain=(q[keep] & CW_RAIN) != 0,
                t=secs[keep] - (datetime(1990, 1, 1, tzinfo=UTC)
                                - epoch).total_seconds(),
                epoch=datetime(1990, 1, 1, tzinfo=UTC))


def _cw_pass(platform, t_closest, lat0, lon0, half_deg):
    if not keyless():
        return None
    parts = []
    for url in _cw_urls(platform, t_closest):
        got = _cw_read(_cw_fetch(url), lat0, lon0, half_deg + 2.5, t_closest)
        if got is not None:
            parts.append(got)
    if not parts:
        return None
    winds = {k: np.concatenate([p[k] for p in parts])
             for k in ("lat", "lon", "speed", "dir", "bad", "rain", "t")}
    when = t_closest
    near = np.hypot(winds["lat"] - lat0, (winds["lon"] - lon0)
                    * math.cos(math.radians(lat0))) < 1.4
    if near.any():
        when = parts[0]["epoch"] + timedelta(
            seconds=float(np.nanmean(winds["t"][near])))
    return dict(platform=platform, sensor="ASCAT", time=when, winds=winds,
                source="coastwatch", resolution_km=37.0,
                source_label="NOAA CoastWatch (KNMI winds, 37 km)")


def uv_knots(speed_ms, dir_to_deg):
    """(u, v) in knots from speed and the wind_TO direction."""
    kt = np.asarray(speed_ms) * 1.943844
    r = np.radians(dir_to_deg)
    return kt * np.sin(r), kt * np.cos(r)


def thin(lat, lon, spacing_km):
    """Indices of a subset at most one per `spacing_km` cell -- barbs every
    12.5 km are a black smear at the scale of a storm box."""
    lat0 = float(np.nanmean(lat))
    kx = 111.195 * math.cos(math.radians(lat0))
    gx = np.floor(lon * kx / spacing_km).astype(np.int64)
    gy = np.floor(lat * 111.195 / spacing_km).astype(np.int64)
    _u, idx = np.unique(np.stack([gx, gy], 1), axis=0, return_index=True)
    return np.sort(idx)
