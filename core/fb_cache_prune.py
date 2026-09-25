#!/usr/bin/env python3
"""fb_cache_prune.py — once-per-boot sweep of the shared cache/ directory.

cache/ accumulates big refreshed-in-place downloads (himawari_chgt_latest.nc
~785 MB, rtofs_today.nc ~150 MB, ...) plus the sector_maps basemap PNGs, and
nothing ever deleted them. The sweep removes stale files, but ONLY on the
first call after a reboot: the GUI gets relaunched constantly during testing,
and pruning on every app start would re-trigger multi-hundred-MB refetches
mid-session. The gate is the kernel's boot_id (a fresh UUID per boot)
remembered in cache/.prune_boot_id — same boot => instant no-op.

Policy per file:
  * dotfiles (the marker itself, lock files)      -> kept
  * permanent static assets (see KEEP_NAMES)      -> kept forever
  * modified within the last hour                 -> kept (in-flight writes)
  * sector_maps/ basemaps older than 30 days      -> deleted (long leash:
    tiny on disk but slow to rebuild)
  * bathy/ DEM responses older than 30 days       -> deleted (same leash, for a
    different reason: the seabed does not change, so a 7-day TTL would refetch
    identical bytes forever. Not KEEP_NAMES, because the box a user asked for
    once is not necessarily worth keeping on disk indefinitely.)
  * anything else older than 7 days               -> deleted

forecast/ (raw NCSS + GRIB replies, fb_fcst_cache) needs no rule here: it
prunes itself to 48 h on first write, since a superseded cycle is dead weight
long before the 7-day sweep would notice. This stays its backstop.

Call sites: frostbyte_gui.py startup (daemon thread) and watch_wpac.sh.
Also runnable by hand:  .venv-1/bin/python fb_cache_prune.py [--dry-run]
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
import sys
import time

# Sweep the cache tree fb_paths actually hands the products, not a
# __file__-relative guess: installed, the app dir is root-owned, so the guess
# points at an unwritable /opt path the products never wrote to -- the sweep
# would find nothing there while the real cache grew forever. Resolves in-tree
# on a dev checkout, so the sweep covers the same files as before.
try:
    from fb_paths import CACHE_DIR
except Exception:                                   # standalone/dev fallback
    CACHE_DIR = os.path.join(_fb_sources.ROOT, 'cache')

MARKER = os.path.join(CACHE_DIR, '.prune_boot_id')

MAX_AGE_DAYS = 7.0
SECTOR_MAX_AGE_DAYS = 30.0
MIN_QUIET_SECS = 3600.0          # never touch anything written in the last hour

# Permanent static assets: expensive to fetch, never change upstream, so the
# sweep leaves them alone regardless of age. The state-map suite's high-res
# Natural Earth terrain (state_maps/NE1_HR_LC_SR_W_DR.tif, 700 MB unpacked from
# a 324 MB download) lives here so it's fetched once and kept forever. The zip
# is kept from the sweep too, but not forever: fb_relief_raster deletes it as
# soon as it has checked the tif against it. That check is how a tif truncated
# by an older build's canceled unpack gets noticed and unpacked again, so the
# zip must not vanish on a boot sweep before a state map has had the chance.
KEEP_NAMES = {
    'NE1_HR_LC_SR_W_DR.tif',
    'NE1_HR_LC_SR_W_DR.zip',
}


def _boot_id():
    """A marker that changes on reboot and not otherwise, on any OS.

    Read /proc directly, which meant this returned None on Windows and the
    once-per-boot prune silently never ran there. fb_platform derives it from
    psutil.boot_time() (already a dependency), which satisfies the same
    requirement everywhere and replaces the /proc read on Linux too."""
    try:
        import fb_platform
        return fb_platform.boot_id()
    except Exception:                                # noqa: BLE001
        try:
            with open('/proc/sys/kernel/random/boot_id') as f:
                return f.read().strip()
        except OSError:
            return None


def prune_cache_once_per_boot(dry_run=False, log=print):
    """Sweep stale cache files, at most once per boot. -> (n_removed, mb_freed)"""
    boot = _boot_id()
    if boot is None or not os.path.isdir(CACHE_DIR):
        return 0, 0.0
    try:
        with open(MARKER) as f:
            if f.read().strip() == boot:
                return 0, 0.0    # already swept this boot — the common case
    except OSError:
        pass                     # no marker yet: first run this boot (or ever)

    n, freed_mb = 0, 0.0
    now = time.time()
    for root, _dirs, files in os.walk(CACHE_DIR):
        rel_parts = os.path.relpath(root, CACHE_DIR).split(os.sep)
        ttl_secs = (SECTOR_MAX_AGE_DAYS
                    if ('sector_maps' in rel_parts or 'bathy' in rel_parts)
                    else MAX_AGE_DAYS) * 86400.0
        for fn in files:
            if fn.startswith('.') or fn in KEEP_NAMES:
                continue
            path = os.path.join(root, fn)
            try:
                st = os.stat(path)
            except OSError:
                continue
            age = now - st.st_mtime
            if age < max(ttl_secs, MIN_QUIET_SECS):
                continue
            if not dry_run:
                try:
                    os.remove(path)
                except OSError:
                    continue
            n += 1
            freed_mb += st.st_size / 1048576.0

    if not dry_run:
        with open(MARKER, 'w') as f:
            f.write(boot + '\n')
    if n:
        verb = "would remove" if dry_run else "removed"
        log(f"cache prune: {verb} {n} stale file(s), {freed_mb:.0f} MB "
            f"(first sweep this boot)")
    return n, freed_mb


if __name__ == '__main__':
    dry = '--dry-run' in sys.argv
    count, _mb = prune_cache_once_per_boot(dry_run=dry)
    if count == 0:
        print("cache prune: nothing to do (already swept this boot, "
              "or nothing stale).")
