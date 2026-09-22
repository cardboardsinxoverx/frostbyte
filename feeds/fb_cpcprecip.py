"""What the GAUGES measured: CPC's Unified daily precipitation analysis over
the lower 48, summed over the last week, month and season -- and set against
the 1991-2020 normal for the same days.

The radar estimates already here (radar_mrms) answer "how much fell in this
storm". They reach back 72 hours. "Is it dry?" is a question about ninety
days, and its answer is a percent of normal, which needs a climatology on the
same grid. CPC's analysis is that pair: 0.25 degree, gauge-only, daily since
1948, with its own long-term daily means beside it, both on PSL's OPeNDAP
server with no login.

    totals(days)  -> observed total (mm), normal total (mm), the window

Days end at 12Z and post a day or so behind; the window is the last `days`
days POSTED, and the chart says which.

TWO FILES, each asked for once. The DAYS come from CPC's own server, one
288 KB file a day (two little-endian records of 120 x 300: the analysis in
tenths of a millimetre, then the gauge count), kept on disk by date -- a
posted day never changes. The NORMALS are PSL's 1991-2020 daily means, one
43 MB netCDF taken whole from PSL's download host the first time a percent
chart is asked for and kept for good. (Not over OPeNDAP: PSL throttles it,
and a window of ninety days is a dozen slices where this is one request,
ever.) Until that file is in, the totals still draw and the percent chart
says why it cannot.

No engine import and no matplotlib.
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
import logging
import os
from datetime import datetime, timedelta, timezone

import numpy as np

try:
    import fb_paths
    _CACHE = os.path.join(fb_paths.CACHE_DIR, "cpc_precip")
except Exception:                                   # standalone / test import
    _CACHE = os.path.join(_fb_sources.ROOT,
                          "cache", "cpc_precip")

URL_LTM = ("https://downloads.psl.noaa.gov/Datasets/cpc_us_precip/"
           "precip.V1.0.day.ltm.1991-2020.nc")
URL_DAY = ("https://ftp.cpc.ncep.noaa.gov/precip/CPC_UNI_PRCP/GAUGE_CONUS/"
           "{kind}/{day:%Y}/PRCP_CU_GAUGE_V1.0CONUS_0.25deg.lnx.{day:%Y%m%d}"
           "{ext}")
NLAT, NLON = 120, 300
LAT0, LON0, DEG = 20.125, -129.875, 0.25
CREDIT = "NOAA CPC Unified gauge analysis (0.25\u00b0); normals via NOAA PSL"
_UA = {"User-Agent": "FrostByte/1.0"}


def ltm_index(day):
    """Row of the 365-day normal for a date: 29 February reads 28 February's."""
    d = day.timetuple().tm_yday - 1
    leap = day.year % 4 == 0 and (day.year % 100 != 0 or day.year % 400 == 0)
    if leap and d >= 59:
        d -= 1
    return min(d, 364)


def decode_day(raw):
    """One daily file -> (120, 300) mm, south row first, NaN off the
    analysis. Record 1 of 2; tenths of a millimetre; -999 is missing."""
    a = np.frombuffer(raw[:NLAT * NLON * 4], dtype="<f4")
    if a.size != NLAT * NLON:
        return None
    a = a.reshape(NLAT, NLON).astype("float32") / 10.0
    a[(a < 0.0) | (a > 2000.0)] = np.nan
    return a


def grid():
    lon = LON0 + DEG * np.arange(NLON)
    lat = LAT0 + DEG * np.arange(NLAT)
    return np.meshgrid(lon, lat)


def day_field(day, get=None):
    """The analysis for the 24 h ending 12Z on `day`, off the disk or CPC's
    server (the real-time file, else the reprocessed one). None = not posted."""
    path = os.path.join(_CACHE, "days", f"{day:%Y%m%d}.npy")
    try:
        return np.load(path)
    except (OSError, ValueError):
        pass
    if get is None:
        import requests

        def get(url):
            r = requests.get(url, headers=_UA, timeout=60)
            return r.content if r.status_code == 200 else None
    for kind, ext in (("RT", ".RT"), ("V1.0", ".gz")):
        raw = get(URL_DAY.format(kind=kind, day=day, ext=ext))
        if raw and ext == ".gz":
            import gzip
            try:
                raw = gzip.decompress(raw)
            except OSError:
                raw = None
        a = decode_day(raw) if raw else None
        if a is not None and np.isfinite(a).any():
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                np.save(path + ".part.npy", a)
                os.replace(path + ".part.npy", path)
            except OSError:
                pass
            return a
    return None


def newest_day(now=None, get=None):
    now = now or datetime.now(timezone.utc)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for back in range(0, 8):
        d = day - timedelta(days=back)
        if day_field(d, get=get) is not None:
            return d
    return None


_LTM = {}


def _ltm_path():
    return os.path.join(_CACHE, "precip.day.ltm.1991-2020.nc")


def normals(fetch=None):
    """(365, 120, 300) mm/day, south row first, NaN off the analysis -- from
    memory, the disk, or (once) PSL. None when it cannot be had."""
    if "v" in _LTM:
        return _LTM["v"]
    path = _ltm_path()
    try:
        if not os.path.exists(path):
            if fetch is None:
                import requests

                def fetch(url, dest):
                    with requests.get(url, headers=_UA, timeout=600,
                                      stream=True) as r:
                        r.raise_for_status()
                        with open(dest, "wb") as f:
                            for chunk in r.iter_content(1 << 20):
                                f.write(chunk)
            logging.info("CPC normals: fetching the 1991-2020 daily means "
                         "(once; 43 MB)...")
            os.makedirs(_CACHE, exist_ok=True)
            fetch(URL_LTM, path + ".part")
            os.replace(path + ".part", path)
        import netCDF4
        ds = netCDF4.Dataset(path)
        try:
            v = np.ma.filled(ds.variables["precip"][:].astype("float32"),
                             np.nan)
            lat = np.asarray(ds.variables["lat"][:], dtype="float64")
        finally:
            ds.close()
        if lat[0] > lat[-1]:
            v = v[:, ::-1, :]
        v[(~np.isfinite(v)) | (v < 0.0) | (v > 1000.0)] = np.nan
        if v.shape != (365, NLAT, NLON) or not np.isfinite(v).any():
            raise ValueError(f"unexpected normals grid {v.shape}")
        _LTM["v"] = v
        return v
    except Exception as e:
        logging.warning(f"CPC normals (PSL): {e}")
        try:
            os.unlink(path + ".part")
        except OSError:
            pass
        return None


def normal_total(first, days):
    """Sum of the daily normals over the window, mm; None without them."""
    ltm = normals()
    if ltm is None:
        return None
    rows = [ltm_index(first + timedelta(days=k)) for k in range(days)]
    return np.nansum(ltm[rows], axis=0)


def totals(days, want_normal=True, now=None):
    """-> dict(obs_mm, norm_mm | None, lon2d, lat2d, first, last, days)."""
    days = int(days)
    last = newest_day(now)
    if last is None:
        logging.error("CPC gauge analysis: no daily file posted this week.")
        return None
    first = last - timedelta(days=days - 1)
    stack, missing = [], []
    for k in range(days):
        d = first + timedelta(days=k)
        a = day_field(d)
        if a is None:
            missing.append(d)
        else:
            stack.append(a)
    if missing:
        logging.error(f"CPC gauge analysis: {len(missing)} of {days} days are "
                      f"not posted (first: {missing[0]:%d %b %Y}); a total "
                      f"with holes in it is not a total.")
        return None
    obs = np.stack(stack)
    ok = np.isfinite(obs).all(axis=0)      # a total only where EVERY day is
    obs_mm = np.where(ok, np.nansum(obs, axis=0), np.nan)
    norm_mm = None
    if want_normal:
        norm = normal_total(first, days)
        if norm is not None and norm.shape == obs_mm.shape:
            norm_mm = np.where(ok & (norm > 0.0), norm, np.nan)
    lon2d, lat2d = grid()
    return dict(obs_mm=obs_mm, norm_mm=norm_mm, lon2d=lon2d, lat2d=lat2d,
                first=first, last=last, days=days)


def percent_of_normal(obs_mm, norm_mm, floor_mm=5.0):
    """Percent, blank where the normal itself is next to nothing: a desert
    summer's 2 mm normal makes one shower 900 percent, which is arithmetic,
    not a wet spell."""
    with np.errstate(divide="ignore", invalid="ignore"):
        pct = 100.0 * obs_mm / norm_mm
    return np.where(np.isfinite(pct) & (norm_mm >= floor_mm), pct, np.nan)
