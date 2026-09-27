"""Persistent on-disk cache of RAW forecast replies — the NCSS netCDF the
THREDDS models answer with, the GRIB2 the NOMADS filter returns, and (since
2026-09-19) ECMWF's open-data messages, one entry each (fb_ecmwf_open).

forecast_maps.py already caches within a process (_S2D_CACHE and friends), so
one animation downloads each field once. Nothing survived the process, though:
re-rendering the same frame, adding a sector to a loop you just made, or
replaying a cycle for verification re-downloaded every byte. Model output for a
RESOLVED cycle is immutable, so those bytes never needed asking for twice.

Design notes (same shape as fb_goes_cache):
  * Keyed by the request, not the answer: model + cycle + a hash of the exact
    query (variables, level, stride, box, hour/window). A run is pinned by the
    time it gets here — `latest` is resolved upstream — so a new cycle lands on
    new keys instead of colliding with the old one.
  * Laid out <model>/<runYYYYMMDDHH>/<kind>-<hash>, so a whole stale cycle is
    one directory to drop and the tree is readable when something looks wrong.
  * Atomic publish: write to `.part-<pid>` then os.replace(), so a half-written
    entry is NEVER visible to a concurrent render (the GUI runs products as
    parallel subprocesses).
  * Best-effort throughout: every entry point degrades to None/no-op, so a full
    disk or a read-only cache dir can only cost speed, never a render.
  * COMPLETENESS IS THE CALLER'S JOB. A cycle mid-post answers a time-range
    query with fewer records than it will an hour later, and freezing that
    would be worse than not caching at all. This module stores whatever it is
    handed; forecast_maps checks a cached series actually reaches the hour it
    needs and refetches over the top when it doesn't.

Stdlib only, and imported lazily by the fetchers, so nothing here weighs on a
product that never touches a forecast feed.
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

try:
    from fb_paths import CACHE_DIR as _CACHE_DIR
except Exception:                                   # standalone/dev fallback
    _CACHE_DIR = os.path.join(_fb_sources.ROOT,
                              "cache")

_ENV = os.environ.get("FROSTBYTE_FCST_CACHE", "").strip()
# FROSTBYTE_FCST_CACHE=off|0|no disables; any other value is taken as the root.
DISABLED = _ENV.lower() in ("off", "0", "no", "false")
CACHE_ROOT = ("" if DISABLED
              else (_ENV if _ENV else os.path.join(_CACHE_DIR, "forecast")))

MAX_AGE_HOURS = 48.0      # a cycle older than this is not worth the disk
# ...and A CEILING, since 2026-09-19. The age rule was enough while an entry
# was a box NCSS had already cut (a few MB a window). fb_ecmwf_open keeps
# ECMWF's messages, and open data has no server-side subsetting: every one is
# the whole planet, about a megabyte, 1.2 GB for one thickness fan -- a few
# products over a few cycles would be tens of GB inside the 48 hours. Past the
# ceiling the least recently USED entries go first (lookup() touches what it
# serves) until the tree is back under PRUNE_TO of it.
# FROSTBYTE_FCST_CACHE_GB overrides; 0 or less means no ceiling.
#
# 16 GB WHERE THE DISK HAS ROOM, since 2026-09-27. Idle time now keeps the
# last few products warm on the Blend, the GFS and the ECMWF (frostbyte_gui's
# keep-warm list) on top of the fans looked at lately, and at 8 GB the
# installed app's tree already sat at 7.3 GB: the LRU was cutting the very
# fields the next rebuild wanted. The default is a tenth of the free space on
# the cache's disk, held between the old 8 GB and 16 GB, so a small disk is
# never asked for more than it was before.
CEILING_FLOOR_GB = 8.0
CEILING_TOP_GB = 16.0


def _default_ceiling_gb(root=None):
    """The ceiling when FROSTBYTE_FCST_CACHE_GB is not set: a tenth of the
    free space under `root` (the cache's own disk), clamped to
    CEILING_FLOOR_GB..CEILING_TOP_GB. The floor when the disk cannot be
    read."""
    import shutil
    path = root or CACHE_ROOT or _CACHE_DIR
    while path and not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    try:
        free_gb = shutil.disk_usage(path or os.sep).free / 1e9
    except (OSError, ValueError):
        return CEILING_FLOOR_GB
    return max(CEILING_FLOOR_GB, min(CEILING_TOP_GB, free_gb / 10.0))


try:
    _gb = os.environ.get("FROSTBYTE_FCST_CACHE_GB")
    MAX_BYTES = int(float(_gb if _gb else _default_ceiling_gb()) * 1e9)
except ValueError:
    MAX_BYTES = int(CEILING_FLOOR_GB * 1e9)
PRUNE_TO = 0.8
# ...and SHORT LIVES for the analysis engines' entries (fb_ncss_cache), whose
# top folders all start "ana-". A forecast cycle is replayed for two days; an
# ANALYSIS is of the present hour and of no use once the hour has gone, and
# the globe's whole-planet replies run to 368 MB apiece (2026-09-20). An entry
# is never consulted outside its own hour, so two is already generous.
# Hours, by folder-name prefix.
SHORT_LIVED = {"ana-": 2.0}
_pruned = False           # once-per-process opportunistic sweep


def _cutoff_for(root, now, cutoff):
    """The age cutoff for entries under `root`: the tree's own, or a short
    life where the top folder's name asks for one."""
    try:
        top = os.path.relpath(root, CACHE_ROOT).split(os.sep)[0]
    except ValueError:
        return cutoff
    for prefix, hours in SHORT_LIVED.items():
        if top.startswith(prefix):
            return max(cutoff, now - hours * 3600.0)
    return cutoff


def key(model, run, kind, parts, ext="bin"):
    """Cache key for one upstream request.

    ``run`` is the RESOLVED cycle (datetime or YYYYMMDDHH string), ``kind`` a
    short tag for the feed ('ncss', 'grib'), ``parts`` any JSON-able dict of
    what was asked for. Returns a relative path, or None when caching is off
    or the cycle isn't known (an unpinned run must never be cached — the next
    process would read another cycle's bytes)."""
    if DISABLED or run is None:
        return None
    stamp = run.strftime("%Y%m%d%H") if hasattr(run, "strftime") else str(run)
    try:
        blob = json.dumps(parts, sort_keys=True, default=str)
    except Exception:
        return None
    h = hashlib.sha1(blob.encode("utf-8", "replace")).hexdigest()[:16]
    return os.path.join(str(model), stamp, f"{kind}-{h}.{ext}")


def local_path(k):
    return None if (DISABLED or not k) else os.path.join(CACHE_ROOT, k)


def lookup(k, min_bytes=1):
    """Cached bytes for this key, or None. Reads the whole entry — these are
    the same payloads the fetchers already hold in memory."""
    p = local_path(k)
    if not p:
        return None
    try:
        if os.path.getsize(p) < max(min_bytes, 1):
            return None
        with open(p, "rb") as f:
            data = f.read()
        os.utime(p, None)          # keep hot entries out of the prune's way
        return data
    except OSError:
        return None


def store(k, blob, min_bytes=1):
    """Publish ``blob`` under this key. Returns True on success; any failure is
    swallowed (the caller already has the bytes — the cache is a bonus)."""
    p = local_path(k)
    if not p or not blob or len(blob) < max(min_bytes, 1):
        return False
    tmp = f"{p}.part-{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(blob)
        os.replace(tmp, p)                          # atomic publish
        prune_once()
        return True
    except OSError as e:
        logging.debug(f"fcst_cache: store {k} failed: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def prune(max_age_hours=MAX_AGE_HOURS):
    """Drop entries (and empty cycle dirs) past the window, plus `.part-*`
    temps left by a killed render. -> (files_removed, bytes_freed)."""
    if DISABLED or not os.path.isdir(CACHE_ROOT):
        return 0, 0
    now = time.time()
    cutoff = now - max_age_hours * 3600.0
    n = freed = 0
    kept = []                                       # (mtime, size, path)
    for root, _dirs, files in os.walk(CACHE_ROOT, topdown=False):
        cut = _cutoff_for(root, now, cutoff)
        for fn in files:
            f = os.path.join(root, fn)
            try:
                st = os.stat(f)
                stale = (st.st_mtime < (now - 3600.0) if ".part-" in fn
                         else st.st_mtime < cut)
                if stale:
                    os.remove(f)
                    n += 1
                    freed += st.st_size
                elif ".part-" not in fn:
                    kept.append((st.st_mtime, st.st_size, f))
            except OSError:
                pass
        if root != CACHE_ROOT:
            try:
                os.rmdir(root)                      # only succeeds when empty
            except OSError:
                pass
    total = sum(sz for _m, sz, _f in kept)
    if MAX_BYTES > 0 and total > MAX_BYTES:
        # least recently used first, and never what the last ten minutes
        # touched: that is a fan being built right now
        for mtime, sz, f in sorted(kept):
            if total <= MAX_BYTES * PRUNE_TO or mtime > now - 600.0:
                break
            try:
                os.remove(f)
                n += 1
                freed += sz
                total -= sz
            except OSError:
                pass
    return n, freed


def prune_once():
    """Sweep at most once per process, on the first store — keeps the tree
    bounded without a cron entry or a startup cost for readers."""
    global _pruned
    if _pruned or DISABLED:
        return
    _pruned = True
    try:
        n, freed = prune()
        if n:
            logging.info(f"    Forecast cache: dropped {n} entry(s) past "
                         f"{MAX_AGE_HOURS:.0f} h or over the "
                         f"{MAX_BYTES / 1e9:.0f} GB ceiling "
                         f"({freed / 1e6:.0f} MB).")
    except Exception:
        pass


def cache_size_bytes():
    total = 0
    if DISABLED or not os.path.isdir(CACHE_ROOT):
        return 0
    for root, _dirs, files in os.walk(CACHE_ROOT):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total
