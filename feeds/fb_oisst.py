#!/usr/bin/env python3
"""fb_oisst.py — OISST daily analysis slices, normals, and the anomaly math.

WHY THIS AND NOT THE THREE BASIN SCRIPTS' COPY. atl_sst_currents.fetch_oisst
and its two twins each hand-code one basin's way of cutting OISST's 0-360
longitude axis: the Atlantic splices either side of Greenwich onto a negative
axis, the E. Pacific folds one monotonic run, the W. Pacific stays positive
and stops at the dateline. Three special cases of one operation, and none of
them can fetch anything but `sst.day.mean`. The anomaly products need the same
cut applied to four different fields (today's analysis, the same date a week
ago, the daily normal for both), so the cut is written ONCE here, generically,
and the basin windows come from fb_tropchart.

WHAT AN ANOMALY IS HERE, said out loud because the number is only as good as
its baseline: departure from the NOAA/NCEI OISST v2.1 daily long-term mean for
1991-2020 — the current WMO normals period, which is what CPC, NHC and Coral
Reef Watch quote in 2026. PSL also publishes a ready-made `sst.day.anom` file,
and this module deliberately does NOT use it: those anomalies are computed
against the 1971-2000 normals, which over the Atlantic MDR run a few tenths of
a degree cooler than the modern base and so read a few tenths of a degree
WARMER as an anomaly. Half a degree of that is the difference between "warm
year" and "record", and it is not the kind of shift to inherit silently. The
subtraction here is two slices of the same dataset on the same grid, so it
costs one extra OPeNDAP read and owes nothing to a matching rule.

LEAP YEARS. The normals file carries 365 days and no Feb 29. Day-of-year on a
leap year is therefore off by one from March onward, which would compare today
against yesterday's normal for ten months of every fourth year — small, and
exactly the sort of quiet error that survives for years. The normal is selected
by (month, day) instead, with Feb 29 served by Feb 28's.

CACHING rides on fb_oisst_cache (the same 6-hour, variant-keyed store the
basin charts use), under this module's own variant names so a slice cut for one
purpose is never served for another. Every slice is checked against the date it
is supposed to be: for the week-ago field a stale hit is not a slow chart, it
is the wrong week.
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
from datetime import date, datetime, timedelta, timezone

import numpy as np
import xarray as xr

log = logging.getLogger("fb_oisst")

PSL = "https://psl.noaa.gov/thredds/dodsC/Datasets/noaa.oisst.v2.highres"
MEAN_URL = PSL + "/sst.day.mean.{year}.nc"
LTM_URL = PSL + "/sst.day.mean.ltm.1991-2020.nc"
LTM_PERIOD = "1991-2020"
# The belt the global-mean anomaly is taken over. Not pole to pole: OISST fills
# ice-covered cells at the freezing point, whose "anomaly" is a property of the
# ice edge rather than of the ocean, and those cells would dilute the number
# every chart quotes. 60S-60N is the water that behaves like water.
GLOBAL_BELT = (-60.0, 60.0)
FETCH_PAD = 5.0          # degrees past the map window, so a fill meets the frame

# How old a cached slice may be when PSL's THREDDS server will not answer.
# It fails for an hour at a time with "DAP server error" (2026-09-28 10:51 took
# all three Atlantic anomaly charts, which the 11:40 retry then drew from
# cache), and a slice past the cache's six-hour TTL is still the analysis it
# says it is: OISST posts once a day and every chart stamps the date it drew.
# Past three days an outage is a failure again, not a chart of last week.
STALE_OK_S = 3 * 86400


def _cache_read(variant, extent, want_date=None, stale=False):
    try:
        import fb_oisst_cache
        hit = (fb_oisst_cache.read(variant, extent, max_age_s=STALE_OK_S)
               if stale else fb_oisst_cache.read(variant, extent))
    except Exception:                                          # noqa: BLE001
        return None
    if hit is None:
        return None
    da, when = hit
    if want_date is not None and str(when) != str(want_date):
        log.info("OISST cache for %s holds %s, wanted %s; refetching.",
                 variant, when, want_date)
        return None
    if stale:
        log.warning("OISST unreachable; drawing the cached %s analysis (%s).",
                    when, variant)
    return da, when


def _cache_store(variant, extent, da, when):
    try:
        import fb_oisst_cache
        fb_oisst_cache.store(variant, extent, da, when)
    except Exception:                                          # noqa: BLE001
        pass


def window(extent, pad=FETCH_PAD):
    """(lon0, lon1, lat0, lat1) of the fetch window: the map box plus `pad`,
    clamped to the convention the box is written in. A window that starts at a
    negative longitude is signed (-180..180); one that starts at zero or above
    stays positive and stops at the dateline, which is where both of the
    positive-convention basins end."""
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    lo, hi = lon0 - pad, lon1 + pad
    if lon0 < 0.0:
        lo, hi = max(lo, -180.0), min(hi, 180.0)
    else:
        lo, hi = max(lo, 0.0), min(hi, 180.0)
    return lo, hi, max(lat0 - pad, -89.9), min(lat1 + pad, 89.9)


def cut(da, extent, pad=FETCH_PAD):
    """`da` (an OISST field on the native 0-360 longitude axis) cut to the
    window around `extent`, on the window's own convention and monotonic in
    longitude — the one operation the three basin scripts each special-case.

    The splice matters: keyed on a plain slice, the Atlantic's 0-5E strip (the
    Alboran and Balearic seas, the Gulf of Guinea) comes back empty, because a
    single slice of a 0-360 axis cannot reach both sides of Greenwich.
    """
    lo, hi, la0, la1 = window(extent, pad)
    # Sort only if it is actually needed. `sortby` on an already-ascending
    # axis is not free on a lazily-opened remote array: it is fancy indexing,
    # and against an OPeNDAP dataset xarray answers it by pulling the WHOLE
    # field before anything gets sliced. On OISST that is merely wasteful; on
    # the 1/12-degree ocean analysis the ocean-heat chart reads, it is two
    # gigabytes and a render that never finishes.
    for axis in ("lat", "lon"):
        vals = da[axis].values
        if vals.size > 1 and not bool(np.all(np.diff(vals) > 0)):
            da = da.sortby(axis)
    da = da.sel(lat=slice(la0, la1))
    if lo >= 0.0:                               # entirely east of Greenwich
        return da.sel(lon=slice(lo, hi))
    if hi <= 0.0:                               # entirely west of it
        out = da.sel(lon=slice(lo + 360.0, hi + 360.0))
        return out.assign_coords(lon=out.lon - 360.0)
    west = da.sel(lon=slice(lo + 360.0, 360.0))
    west = west.assign_coords(lon=west.lon - 360.0)
    east = da.sel(lon=slice(0.0, hi))
    if east.lon.size == 0:
        return west
    return xr.concat([west, east], dim="lon")


def _mean_file(year):
    return MEAN_URL.format(year=year)


def latest_analysis(extent, variant, pad=FETCH_PAD):
    """(DataArray, 'YYYY-MM-DD') for the newest OISST daily analysis over the
    window, or (None, None). The current-year file does not exist in the first
    hours of January, so the previous year is tried too."""
    hit = _cache_read(variant, list(extent))
    if hit is not None:
        return hit
    year = datetime.now(timezone.utc).year
    for yr in (year, year - 1):
        try:
            with xr.open_dataset(_mean_file(yr)) as ds:
                da = ds["sst"].isel(time=-1)
                when = np.datetime_as_string(da.time.values, unit="D")
                out = cut(da, extent, pad).load()
        except Exception as e:                                 # noqa: BLE001
            log.warning("OISST %s analysis unavailable (%s).", yr, e)
            continue
        _cache_store(variant, list(extent), out, when)
        return out, when
    return _cache_read(variant, list(extent), stale=True) or (None, None)


def analysis_on(extent, when, variant, pad=FETCH_PAD):
    """(DataArray, 'YYYY-MM-DD') for one specific analysis date. Used for the
    week-ago field; reaches back into the previous year's file when the week
    crosses New Year."""
    want = str(when)[:10]
    hit = _cache_read(variant, list(extent), want_date=want)
    if hit is not None:
        return hit
    yr = int(want[:4])
    try:
        with xr.open_dataset(_mean_file(yr)) as ds:
            da = ds["sst"].sel(time=want)
            out = cut(da, extent, pad).load()
    except Exception as e:                                     # noqa: BLE001
        log.warning("OISST analysis for %s unavailable (%s).", want, e)
        return (_cache_read(variant, list(extent), want_date=want, stale=True)
                or (None, None))
    _cache_store(variant, list(extent), out, want)
    return out, want


def ltm_index(when):
    """0-based index into the 365-day normals file for a calendar date.

    By (month, day), NOT by day-of-year: the file has no Feb 29, so a leap
    year's day-of-year runs one ahead of it from March onward. Feb 29 is served
    by Feb 28's normal, the same convention CPC uses.
    """
    d = date.fromisoformat(str(when)[:10]) if not isinstance(when, date) else when
    m, dd = d.month, d.day
    if (m, dd) == (2, 29):
        dd = 28
    return date(2001, m, dd).timetuple().tm_yday - 1


def normals(extent, when, variant, pad=FETCH_PAD):
    """The 1991-2020 daily normal SST over the window for `when`'s calendar
    day, as a DataArray on the same grid the analysis slices come back on."""
    want = str(when)[:10]
    hit = _cache_read(variant, list(extent), want_date=want)
    if hit is not None:
        return hit[0]
    try:
        with xr.open_dataset(LTM_URL, decode_times=False) as ds:
            da = ds["sst"].isel(time=ltm_index(want))
            out = cut(da, extent, pad).load()
    except Exception as e:                                     # noqa: BLE001
        log.warning("OISST normals unavailable (%s).", e)
        hit = _cache_read(variant, list(extent), want_date=want, stale=True)
        return hit[0] if hit is not None else None
    out = out.drop_vars([v for v in ("time",) if v in out.coords], errors="ignore")
    _cache_store(variant, list(extent), out, want)
    return out


def anomaly(extent, slug, when=None, pad=FETCH_PAD):
    """(anomaly, analysis_sst, date) over the window: the analysis minus the
    1991-2020 normal for its own calendar day. `when=None` takes the newest
    analysis; a date string takes that day (the week-ago half of the change
    product). Any missing piece returns (None, None, None) — a chart that
    cannot subtract a normal must not draw a field labeled as a departure.
    """
    if when is None:
        sst, day = latest_analysis(extent, f"{slug}_sst", pad)
    else:
        sst, day = analysis_on(extent, when, f"{slug}_sst_{str(when)[:10]}", pad)
    if sst is None:
        return None, None, None
    ltm = normals(extent, day, f"{slug}_ltm_{day}", pad)
    if ltm is None:
        return None, sst, day
    # Same dataset, same grid: align on the analysis axis and difference. The
    # tiny float difference in the coordinate values between the two files
    # (they are written by different jobs) would otherwise leave every cell
    # NaN under xarray's default alignment.
    ltm = ltm.assign_coords(lat=sst.lat.values, lon=sst.lon.values)
    anom = (sst - ltm).rename("ssta")
    return anom, sst, day


def global_mean_anomaly(when, stride=4, belt=GLOBAL_BELT):
    """The area-weighted mean SST anomaly over the global ocean belt for one
    analysis date, in C, or None.

    This is the number a "relative" anomaly is measured against: the tropical
    atmosphere adjusts to the WHOLE tropical ocean's warmth, so a basin that is
    +0.5 C in a world that is +0.5 C is not anomalously favorable at all. Read
    at `stride` (4 = 1 degree) because a basin-mean of a global field does not
    need eighth-degree detail and the strided request is a quarter of the
    download.
    """
    want = str(when)[:10]
    extent = [-180.0, 180.0, belt[0], belt[1]]
    hit = _cache_read(f"global_ssta_s{stride}_{want}", extent, want_date=want)
    if hit is not None:
        return float(hit[0].values.reshape(-1)[0])
    try:
        with xr.open_dataset(_mean_file(int(want[:4]))) as ds:
            sst = ds["sst"].sel(time=want).sel(lat=slice(*belt)).isel(
                lat=slice(None, None, stride), lon=slice(None, None, stride)).load()
        with xr.open_dataset(LTM_URL, decode_times=False) as ds:
            ltm = ds["sst"].isel(time=ltm_index(want)).sel(lat=slice(*belt)).isel(
                lat=slice(None, None, stride), lon=slice(None, None, stride)).load()
    except Exception as e:                                     # noqa: BLE001
        log.warning("global mean anomaly unavailable (%s).", e)
        hit = _cache_read(f"global_ssta_s{stride}_{want}", extent,
                          want_date=want, stale=True)
        return float(hit[0].values.reshape(-1)[0]) if hit is not None else None
    ltm = ltm.assign_coords(lat=sst.lat.values, lon=sst.lon.values)
    anom = (sst - ltm).values
    w = np.cos(np.deg2rad(sst.lat.values))[:, None] * np.ones((1, sst.lon.size))
    good = np.isfinite(anom)
    if not good.any():
        return None
    val = float(np.sum(anom[good] * w[good]) / np.sum(w[good]))
    _cache_store(f"global_ssta_s{stride}_{want}", extent,
                 xr.DataArray(np.array([val], dtype="float32"), dims=("n",)), want)
    return val


def week_before(when, days=7):
    """The analysis date `days` before `when`, as 'YYYY-MM-DD'."""
    d = date.fromisoformat(str(when)[:10])
    return (d - timedelta(days=days)).isoformat()
