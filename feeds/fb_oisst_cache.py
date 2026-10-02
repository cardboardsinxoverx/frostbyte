#!/usr/bin/env python3
"""On-disk cache for OISST daily-analysis slices.

WHY. Every SST product opens an OPeNDAP dataset on PSL's THREDDS server to
get the same field: NOAA OISST v2.1, a DAILY analysis posted once a day with
about a day's lag. Asking for it per render is 2-3 seconds of network for an
answer that cannot have changed. On the storm globe, whose environment layers
rebuild on a timer, it was 3.5 of the 3.8 seconds the whole build took --
against 0.2s for the GFS half, which is fifteen megabytes and caches properly.

WHY A VARIANT KEY. The three basin scripts slice OISST's 0..360 longitude
axis differently on purpose -- the Atlantic splices either side of Greenwich
onto a negative axis, the E. Pacific folds one monotonic run to -180..-75,
the W. Pacific stays in 0..360 and pads to the dateline. Those are different
arrays. Keyed on the extent alone, a window one of them had already fetched
would be served to another in the wrong convention, which is a map drawn
across the wrong ocean rather than an error anyone would see.

Best effort throughout. This runs inside render subprocesses and inside the
globe's build subprocess: an unreadable slice, a missing sidecar or a cache
directory that cannot be written are all reasons to refetch, and none of them
a reason to lose the SST layer.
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
import hashlib
import json
import logging
import os
import time

logger = logging.getLogger("fb_oisst_cache")

# Six hours. Conservative for a once-a-day product, and short enough that a
# slice written before a cycle boundary is not trusted into the next one.
TTL_S = 6 * 3600


def _root():
    import fb_paths
    d = os.path.join(fb_paths.CACHE_DIR, "oisst")
    os.makedirs(d, exist_ok=True)
    return d


def paths(variant, extent):
    """(netcdf, sidecar) for one basin variant's view of one window."""
    key = hashlib.sha1(
        f"{variant}|{[round(float(v), 3) for v in extent]}".encode()
    ).hexdigest()[:12]
    base = os.path.join(_root(), f"oisst_{variant}_{key}")
    return base + ".nc", base + ".json"


def read(variant, extent, max_age_s=TTL_S):
    """The cached slice as (DataArray, analysis_date), or None. `max_age_s`
    is longer only when the server has already failed (fb_oisst.STALE_OK_S)."""
    try:
        import xarray as xr
        nc, side = paths(variant, extent)
        if not (os.path.exists(nc) and os.path.exists(side)):
            return None
        if time.time() - os.path.getmtime(nc) > max_age_s:
            return None
        with open(side, encoding="utf-8") as fh:
            when = json.load(fh).get("analysis_date")
        da = xr.open_dataarray(nc).load()
        logger.info("OISST cache hit (%s %s)", variant, when)
        return da, when
    except Exception as e:                                     # noqa: BLE001
        logger.debug("OISST cache unreadable (%s).", e)
        return None


def store(variant, extent, sst, analysis_date):
    """Keep a slice for next time. Never raises."""
    try:
        nc, side = paths(variant, extent)
        tmp = nc + ".tmp"
        sst.to_netcdf(tmp)
        os.replace(tmp, nc)
        with open(side, "w", encoding="utf-8") as fh:
            json.dump({"analysis_date": analysis_date}, fh)
    except Exception as e:                                     # noqa: BLE001
        logger.debug("OISST not cached (%s).", e)
