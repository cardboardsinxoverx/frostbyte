"""
mw_ir.py -- the geostationary IR under a microwave pass
=========================================================

A microwave swath is a stripe. Where the pass did not reach, NRL's storm
imagery shows the geostationary IR of the same minute in gray, so a pass
that clipped the storm's edge still sits in the storm it belongs to. This
module supplies that underlay for mw_raw.py: the clean-IR (ABI band 13,
10.3 um) brightness temperature nearest the pass time, sampled onto the
pass's own storm-centered lat/lon grid.

GOES-East / GOES-West full disk, from NOAA's open-data buckets
(noaa-goes19 / noaa-goes18, ABI-L2-CMIPF, every 10 minutes). The files are
HDF5 inside, chunked by row, so reading the storm's box through s3fs pulls
only the rows it needs -- a few MB, not the 30 MB disk. Positions go through
the GOES-R fixed-grid navigation (GOES-R PUG vol. 4, sec. 4.2.8).

Himawari-9 (the West Pacific) comes off the same kind of bucket in a
different shape: ISatSS tiles (noaa-himawari9/AHI-L2-FLDK-ISatSS), band 13,
mosaicked by sat.py's own tile reader for just the storm's box.

Meteosat (the Indian Ocean) is not wired: it needs the EUMETSAT key and a
slow Data Store round trip per pass. A storm out of every view gets no
underlay, and the pass is drawn on the plain dark background.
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
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

UTC = timezone.utc
CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "mw_raw", "ir")

# name -> (bucket, sub-satellite longitude). The nominal slots; the file's
# own projection attributes are what the navigation actually uses.
GOES = {
    "GOES-19": ("noaa-goes19", -75.2),
    "GOES-18": ("noaa-goes18", -137.2),
}
HIMAWARI = {"Himawari-9": 140.7}
# How far from a bird's sub-point a storm may sit and still be worth its
# view: past ~65 degrees of longitude the limb smears the IR badly.
MAX_VIEW_DEG = 65.0


def _dbg(msg):
    print(f"[mw_ir] {msg}", file=sys.stderr, flush=True)


def pick_bird(lon):
    """The GOES that sees longitude `lon` best, or None when neither does."""
    best, d_best = None, 1e9
    subs = {n: v[1] for n, v in GOES.items()}
    subs.update(HIMAWARI)
    for name, sub in subs.items():
        d = abs(((lon - sub + 180.0) % 360.0) - 180.0)
        if d < d_best:
            best, d_best = name, d
    return best if d_best <= MAX_VIEW_DEG else None


def lonlat_to_scan(lat, lon, proj):
    """Geodetic lat/lon (deg, arrays) -> ABI fixed-grid scan angles (x, y)
    in radians, NaN where the point is off the disk. GOES-R PUG 4.2.8.1."""
    r_eq = float(proj["semi_major_axis"])
    r_pol = float(proj["semi_minor_axis"])
    H = float(proj["perspective_point_height"]) + r_eq
    lon0 = math.radians(float(proj["longitude_of_projection_origin"]))
    lat_r = np.radians(lat)
    lon_r = np.radians(lon)
    e2 = 1.0 - (r_pol * r_pol) / (r_eq * r_eq)
    phi_c = np.arctan((r_pol * r_pol) / (r_eq * r_eq) * np.tan(lat_r))
    r_c = r_pol / np.sqrt(1.0 - e2 * np.cos(phi_c) ** 2)
    sx = H - r_c * np.cos(phi_c) * np.cos(lon_r - lon0)
    sy = -r_c * np.cos(phi_c) * np.sin(lon_r - lon0)
    sz = r_c * np.sin(phi_c)
    hidden = H * (H - sx) < sy * sy + (r_eq * r_eq) / (r_pol * r_pol) * sz * sz
    x = np.arcsin(-sy / np.sqrt(sx * sx + sy * sy + sz * sz))
    y = np.arctan(sz / sx)
    x = np.where(hidden, np.nan, x)
    y = np.where(hidden, np.nan, y)
    return x, y


_LISTS = {}


def _hour_listing(fs, bucket, t):
    key = (bucket, t.strftime("%Y%j%H"))
    hit = _LISTS.get(key)
    fresh = datetime.now(UTC) - t > timedelta(hours=2)
    if hit is not None and (fresh or time.monotonic() - hit[0] < 300):
        return hit[1]
    try:
        names = fs.ls(f"{bucket}/ABI-L2-CMIPF/{t:%Y}/{t:%j}/{t:%H}")
    except FileNotFoundError:
        names = []
    names = [n for n in names if "-M6C13_" in n or "-M3C13_" in n]
    _LISTS[key] = (time.monotonic(), names)
    return names


_START = re.compile(r"_s(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})")


def nearest_file(fs, bucket, t, max_off_min=20):
    """The band-13 full-disk file whose scan start is nearest `t`."""
    best, d_best = None, 1e9
    for h in (t - timedelta(hours=1), t, t + timedelta(hours=1)):
        for n in _hour_listing(fs, bucket, h):
            m = _START.search(n)
            if not m:
                continue
            y, doy, hh, mm, ss = map(int, m.groups())
            st = (datetime(y, 1, 1, tzinfo=UTC)
                  + timedelta(days=doy - 1, hours=hh, minutes=mm, seconds=ss))
            d = abs((st - t).total_seconds())
            if d < d_best:
                best, d_best = (n, st), d
    if best is None or d_best > max_off_min * 60:
        return None
    return best


def ir_on_grid(lats, lons, t, bird=None):
    """Clean-IR brightness temperature (K) on the (lats x lons) grid at the
    scan nearest `t`: (field, label) where label names the bird and minute
    ('GOES-19 IR 08:40Z'), or (None, '') when there is no view or no file."""
    import h5py
    import s3fs
    lat0 = float(np.mean(lats))
    lon0 = float(np.mean(lons))
    bird = bird or pick_bird(lon0)
    if bird is None:
        return None, ""
    if bird in HIMAWARI:
        return _himawari_on_grid(lats, lons, t, bird)
    bucket = GOES[bird][0]
    fs = s3fs.S3FileSystem(anon=True)
    hit = nearest_file(fs, bucket, t)
    if hit is None:
        return None, ""
    path, st = hit
    cache = os.path.join(CACHE_DIR, bird, os.path.basename(path)[:-3]
                         + f"_{lat0:+.1f}_{lon0:+.1f}_{len(lats)}x{len(lons)}.npy")
    label = f"{bird} IR {st:%H:%M}Z"
    if os.path.isfile(cache):
        try:
            return np.load(cache), label
        except (OSError, ValueError):
            pass
    glon, glat = np.meshgrid(lons, lats)
    with fs.open(path, "rb", block_size=2 ** 18) as fh, \
            h5py.File(fh, "r") as h:
        proj = {k: np.ravel(h["goes_imager_projection"].attrs[k])[0]
                for k in ("perspective_point_height", "semi_major_axis",
                          "semi_minor_axis", "longitude_of_projection_origin")}
        xs, ys = lonlat_to_scan(glat, glon, proj)
        xa, ya = h["x"], h["y"]
        x_sf = float(np.ravel(xa.attrs["scale_factor"])[0])
        x_of = float(np.ravel(xa.attrs["add_offset"])[0])
        y_sf = float(np.ravel(ya.attrs["scale_factor"])[0])
        y_of = float(np.ravel(ya.attrs["add_offset"])[0])
        n_y, n_x = h["CMI"].shape
        # Scan angle -> array index (x grows with index, y shrinks).
        ix = np.rint((xs - x_of) / x_sf)
        iy = np.rint((ys - y_of) / y_sf)
        ok = np.isfinite(ix) & np.isfinite(iy) & (ix >= 0) & (ix < n_x) \
            & (iy >= 0) & (iy < n_y)
        if not ok.any():
            return None, ""
        r0, r1 = int(iy[ok].min()), int(iy[ok].max()) + 1
        c0, c1 = int(ix[ok].min()), int(ix[ok].max()) + 1
        cmi = h["CMI"]
        sf = float(np.ravel(cmi.attrs["scale_factor"])[0])
        of = float(np.ravel(cmi.attrs["add_offset"])[0])
        fill = np.ravel(cmi.attrs.get("_FillValue", [-1]))[0]
        raw = cmi[r0:r1, c0:c1]
        block = np.where(raw == fill, np.nan, raw * sf + of).astype(np.float32)
    out = np.full(glat.shape, np.nan, np.float32)
    out[ok] = block[(iy[ok] - r0).astype(int), (ix[ok] - c0).astype(int)]
    _save_npy(cache, out)
    return out, label


def _save_npy(path, arr):
    """Atomically: two builds can cache the same underlay at once."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.part.npy"
        np.save(tmp, arr)
        os.replace(tmp, path)
    except OSError:
        pass


def gray_ir_cmap():
    """The underlay's gray: warm ocean dark, cold tops light -- a quiet
    backdrop that the microwave colors sit on, never competes with."""
    from matplotlib.colors import LinearSegmentedColormap
    cmap = LinearSegmentedColormap.from_list(
        "fb_mw_ir", [(0.0, "#f2f4f7"), (0.35, "#a8adb8"), (0.7, "#4a505c"),
                     (1.0, "#15181f")], N=256)
    cmap.set_bad((0, 0, 0, 0))
    return cmap, 190.0, 305.0


def _himawari_on_grid(lats, lons, t, bird="Himawari-9"):
    """Himawari-9 band 13 on the grid at the 10-minute slot nearest `t`,
    from the ISatSS tiles covering the box (sat.py's mosaic reader)."""
    import pyproj
    import s3fs
    import sat as S
    lat0 = float(np.mean(lats))
    lon0 = float(np.mean(lons))
    fs = s3fs.S3FileSystem(anon=True)
    chan = S.HIMAWARI_ISATSS_CHAN[13][0]
    base = t.replace(minute=(t.minute // 10) * 10, second=0, microsecond=0)
    if t - base >= timedelta(minutes=5):
        base += timedelta(minutes=10)
    urls, slot = [], None
    for k in (0, -1, 1, -2):
        ts = base + timedelta(minutes=10 * k)
        try:
            got = fs.glob(f"{S.HIMAWARI_ISATSS_BUCKET}/{ts:%Y/%m/%d/%H%M}/*{chan}*.nc")
        except Exception:                                    # noqa: BLE001
            got = []
        if got:
            urls, slot = [f"s3://{u}" for u in got], ts
            break
    if not urls:
        return None, ""
    label = f"{bird} IR {slot:%H:%M}Z"
    cache = os.path.join(CACHE_DIR, bird, f"{slot:%Y%m%d_%H%M}"
                         f"_{lat0:+.1f}_{lon0:+.1f}_{len(lats)}x{len(lons)}.npy")
    if os.path.isfile(cache):
        try:
            return np.load(cache), label
        except (OSError, ValueError):
            pass
    extent = [float(lons.min()) - 0.5, float(lons.max()) + 0.5,
              float(lats.min()) - 0.5, float(lats.max()) + 0.5]
    mosaic, xm, ym = S._isatss_mosaic_from_urls(urls, crop_extent=extent)
    mosaic = np.where(mosaic < 150.0, np.nan, mosaic).astype(np.float32)
    tr = pyproj.Transformer.from_crs(
        "EPSG:4326", f"+proj=geos +lon_0={HIMAWARI[bird]} +h={S._ISATSS_PPH} "
                     f"+sweep=y +ellps=GRS80 +units=m +no_defs", always_xy=True)
    glon, glat = np.meshgrid(lons, lats)
    gx, gy = tr.transform(glon, glat)
    gx, gy = np.asarray(gx, float), np.asarray(gy, float)
    ok = np.isfinite(gx) & np.isfinite(gy)
    ok &= (gx >= min(xm[0], xm[-1])) & (gx <= max(xm[0], xm[-1]))
    ok &= (gy >= min(ym[0], ym[-1])) & (gy <= max(ym[0], ym[-1]))
    out = np.full(glat.shape, np.nan, np.float32)
    if ok.any():
        ix = S._nearest_index_1d(xm, gx[ok])
        iy = S._nearest_index_1d(ym, gy[ok])
        out[ok] = mosaic[iy, ix]
    _save_npy(cache, out)
    return out, label
