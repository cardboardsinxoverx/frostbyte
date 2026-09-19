"""What is NORMAL for the date: the climatology the anomaly charts subtract.

COD's "500 mb Height Anomaly" and "850 mb Temperature Anomaly" rows
(2026-09-19) are a model field minus the long-term mean for that day of the
year, and FrostByte had no long-term mean anywhere. This is one: the
NCEP/NCAR Reanalysis 1991-2020 daily long-term means NOAA's Physical Sciences
Laboratory publishes (public domain), 2.5 degrees, 17 pressure levels, 365
days.

ONE LEVEL OF ONE VARIABLE IS FETCHED ONCE, EVER -- 365 x 73 x 144 float32 is
15 MB -- and kept in the cache as an .npz; after that a chart costs no network
at all. 2.5 degrees is coarse beside a 0.25 degree model and that is fine: a
30-year mean has no small scales in it to resolve.

A DAILY MEAN, which matters for temperature: an 850 mb chart valid at 00Z
over the Plains in July is a few degrees warmer than the day's mean for no
reason but the hour. The charts say "vs 1991-2020 daily mean" so the reader
knows which normal it is. Heights barely have a diurnal cycle.

No engine import and no matplotlib: fb_meso_global reads this too.
"""
import logging
import os

import numpy as np

try:
    import fb_paths
    _CACHE = os.path.join(fb_paths.CACHE_DIR, "climo")
except Exception:                                   # standalone / test import
    _CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "cache", "climo")

_URL = ("https://psl.noaa.gov/thredds/dodsC/Datasets/ncep.reanalysis.derived/"
        "pressure/{var}.day.ltm.1991-2020.nc")
VARS = {"hgt": "hgt", "air": "air"}     # ours -> PSL's file and variable name
CREDIT = "NCEP/NCAR Reanalysis 1991-2020 daily mean (NOAA PSL)"

_mem = {}
_CHUNK_DAYS = 10


def _path(var, level_hpa):
    return os.path.join(_CACHE, f"ncep_ltm9120_{var}_{int(level_hpa)}.npz")


def _load(var, level_hpa):
    """{'lat' (73, north first), 'lon' (144, 0..357.5), 'ltm' (365, 73, 144)}
    for one variable at one level, from memory, the cache, or PSL -- in that
    order. None when it is nowhere (no network and never fetched)."""
    key = (var, int(level_hpa))
    if key in _mem:
        return _mem[key]
    path = _path(var, level_hpa)
    got = None
    try:
        with np.load(path) as z:
            got = {k: z[k] for k in ("lat", "lon", "ltm")}
    except (OSError, ValueError, KeyError):
        got = None
    if got is None:
        try:
            import netCDF4
            ds = netCDF4.Dataset(_URL.format(var=VARS[var]))
            try:
                levels = np.asarray(ds.variables["level"][:], dtype="float64")
                k = int(np.argmin(np.abs(levels - float(level_hpa))))
                if abs(levels[k] - float(level_hpa)) > 1.0:
                    logging.error(f"climatology: no {level_hpa} mb level in "
                                  f"the reanalysis means.")
                    return None
                logging.info(f"Climatology: fetching the 1991-2020 daily means "
                             f"of {var} at {int(level_hpa)} mb (once; ~15 MB)…")
                # TEN DAYS AT A TIME. Asked for the whole year in one slice,
                # PSL's OPeNDAP server answers 200 with an array of zeros (its
                # response-size limit, reported as data); ten days it
                # serves correctly (thirty failed one try in two). And nothing is cached that does not look
                # like the atmosphere, because a cached lie is permanent.
                v = ds.variables[VARS[var]]
                parts = []
                for t0 in range(0, 365, _CHUNK_DAYS):
                    for attempt in range(3):       # the server drops a slice
                        try:                       # now and then; ask again
                            parts.append(np.ma.filled(
                                v[t0:min(t0 + _CHUNK_DAYS, 365), k, :, :],
                                np.nan))
                            break
                        except (RuntimeError, OSError):
                            if attempt == 2:
                                raise
                ltm = np.concatenate(parts, axis=0).astype("float32")
                if (ltm.shape[0] != 365 or not np.isfinite(ltm).all()
                        or float(np.abs(ltm).min()) == 0.0
                        and float(np.abs(ltm).max()) == 0.0
                        or float(ltm.std()) < 1e-3):
                    logging.error("climatology: PSL returned an empty field; "
                                  "not caching it.")
                    return None
                got = {"lat": np.asarray(ds.variables["lat"][:], "float64"),
                       "lon": np.asarray(ds.variables["lon"][:], "float64"),
                       "ltm": ltm}
            finally:
                ds.close()
            os.makedirs(_CACHE, exist_ok=True)
            tmp = path + ".part.npz"
            np.savez_compressed(tmp, **got)
            os.replace(tmp, path)
        except Exception as e:                                 # noqa: BLE001
            logging.error(f"climatology: could not fetch {var} at "
                          f"{level_hpa} mb ({e}).")
            return None
    _mem[key] = got
    return got


def day_index(when):
    """0..364 for a date. The means have no 29 February; it reads the 28th."""
    doy = when.timetuple().tm_yday
    leap = (when.year % 4 == 0 and (when.year % 100 != 0
                                    or when.year % 400 == 0))
    if leap and doy >= 60:
        doy -= 1
    return min(max(doy - 1, 0), 364)


def normal_on_grid(var, level_hpa, when, grid_x, grid_y):
    """The long-term mean of `var` ('hgt' in m, 'air' in K) at `level_hpa`
    for `when`'s day of the year, bilinear onto the (grid_x, grid_y) mesh of
    signed or 0-360 longitudes. None when the climatology is unavailable."""
    c = _load(var, level_hpa)
    if c is None:
        return None
    from scipy.interpolate import RegularGridInterpolator
    fld = np.asarray(c["ltm"][day_index(when)], dtype="float64")
    lat, lon = c["lat"], c["lon"]
    if lat[0] > lat[-1]:
        lat, fld = lat[::-1], fld[::-1, :]
    # close the circle, so 357.5 -> 360 interpolates instead of extrapolating
    lon = np.concatenate([lon, [lon[0] + 360.0]])
    fld = np.concatenate([fld, fld[:, :1]], axis=1)
    f = RegularGridInterpolator((lat, lon), fld, bounds_error=False,
                                fill_value=np.nan)
    gx = np.mod(np.asarray(grid_x, dtype="float64"), 360.0)
    gy = np.clip(np.asarray(grid_y, dtype="float64"), lat[0], lat[-1])
    return f(np.stack([gy.ravel(), gx.ravel()], axis=1)).reshape(gx.shape)
