"""Persistent on-disk cache of raw GOES ABI netCDF files from NOAA's anonymous
S3, SHARED by goes_prefetch.py (a cron writer, ahead of time) and sat.py (reader
AND writer, at render time). Keyed by the exact S3 object path, so a frame the
pre-fetcher warmed is found by the render's own S3 lookup -- no separate index
to keep in sync, and a sector the cron doesn't cover warms itself on first use.

Design notes:
  * Whole-file mirrors: xr.open_dataset reads a cached file directly, so the
    render skips the per-frame S3 download entirely (that download is the
    dominant per-frame cost -- an uncached frame streams fresh every run, since
    sat.py's S3 cache_type='blockcache' is in-RAM/per-process, non-persistent).
  * Atomic publish: download to a `.part-<pid>` temp then os.replace(), so a
    half-downloaded file is NEVER visible to a concurrent reader.
  * Best-effort: every entry point degrades to None/no-op on error, so the
    render always falls back to its live S3/OPeNDAP path. The cache can only
    make things faster, never break a render.

Deliberately light (stdlib only; s3fs imported lazily in store()) so the cron
writer doesn't drag in cartopy/metpy every few minutes.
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
import os
import time
import glob as _glob
import logging

# Cache root: alongside the existing `cache/` tree by default; override for a
# bigger disk via FROSTBYTE_GOES_CACHE. Ask fb_paths where that tree IS rather
# than assuming it sits next to this file -- in the installed app the app dir is
# root-owned, so a __file__-relative root is /opt/frostbyte/app/cache/goes_s3 and
# every store() dies on EACCES (the render still works, but re-downloads every
# frame). fb_paths resolves in-tree on a dev checkout, so nothing moves here.
try:
    from fb_paths import CACHE_DIR as _CACHE_DIR
except Exception:                                   # standalone/dev fallback
    _CACHE_DIR = os.path.join(_fb_sources.ROOT, "cache")

CACHE_ROOT = os.environ.get("FROSTBYTE_GOES_CACHE",
                            os.path.join(_CACHE_DIR, "goes_s3"))


def key_of(url):
    """'s3://bucket/a/b.nc' -> 'bucket/a/b.nc' (a bare 'bucket/..' passes through)."""
    return url[5:] if url.startswith("s3://") else url


def local_path(url):
    return os.path.join(CACHE_ROOT, key_of(url))


def lookup(url):
    """Local path if a COMPLETE cached copy exists (non-empty), else None."""
    p = local_path(url)
    try:
        if os.path.getsize(p) > 0:
            return p
    except OSError:
        pass
    return None


def store(url, fs=None, min_bytes=2048):
    """Download `url` into the cache atomically and return the local path.
    Returns the existing path if already cached; returns None on any failure
    (caller then keeps its live S3/OPeNDAP path). `min_bytes` rejects an
    obviously truncated download."""
    hit = lookup(url)
    if hit:
        return hit
    p = local_path(url)
    tmp = f"{p}.part-{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if fs is None:
            import s3fs
            fs = s3fs.S3FileSystem(anon=True)
        fs.get_file(key_of(url), tmp)
        if os.path.getsize(tmp) < min_bytes:
            os.remove(tmp)
            return None
        os.replace(tmp, p)                      # atomic publish
        return p
    except Exception as e:
        logging.warning(f"goes_cache: store {url} failed: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None


def prune(max_age_hours=6.0):
    """Delete cached .nc older than the window (by mtime) and sweep stale
    `.part-*` temps from crashed downloads. Returns (files_removed, bytes_freed)."""
    cutoff = time.time() - max_age_hours * 3600.0
    n = freed = 0
    for f in _glob.glob(os.path.join(CACHE_ROOT, "**", "*.nc"), recursive=True):
        try:
            st = os.stat(f)
            if st.st_mtime < cutoff:
                freed += st.st_size
                os.remove(f)
                n += 1
        except OSError:
            pass
    for f in _glob.glob(os.path.join(CACHE_ROOT, "**", "*.part-*"), recursive=True):
        try:
            if os.stat(f).st_mtime < time.time() - 3600:
                os.remove(f)
        except OSError:
            pass
    return n, freed


def cache_size_bytes():
    total = 0
    for f in _glob.glob(os.path.join(CACHE_ROOT, "**", "*.nc"), recursive=True):
        try:
            total += os.path.getsize(f)
        except OSError:
            pass
    return total
