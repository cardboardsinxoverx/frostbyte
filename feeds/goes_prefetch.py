#!/usr/bin/env python3
"""Pre-fetch the GOES ABI scans FrostByte animates most into the shared on-disk
cache (fb_goes_cache), so building an animation skips the per-frame S3 download.

Run from cron every few minutes. Deliberately light -- only s3fs + the cache
module, NO cartopy/metpy -- so a frequent cron costs almost nothing.

Default targets (Evan's heaviest animation usage):
  * GOES-East (19) and GOES-West (18)
  * CONUS, Mesoscale-1, Mesoscale-2
  * bands 02 (0.64um visible), 09 (6.9um mid WV), 14 (10.3um clean IR)
Composite CONUS needs no separate target -- it reads the same per-side CMIPC
files, so caching East+West CONUS warms it too. `--rgb` also mirrors each
requested sector's MCMIP (all-band) twin for the RGB composites.

Storm floaters ride the FULL DISK feed: add `fd` to --sectors (CMIPF, bands
via --fd-bands, default 09/14 -- WV + clean IR/Dvorak; GeoColor floaters use
SLIDER tiles, not CMIPF). With --rgb that also mirrors MCMIPF (fd_rgb) for the
RGB floaters. FD files are big (C09/C14 ~60 MB, MCMIPF ~250 MB per scan, 6
scans/h/bird), so fd keeps its own leaner --fd-frames window; expect roughly
1.5 GB/h/bird steady-state for fd+fd_rgb -- check the per-stream "MB" log
lines and drop --rgb or a side if that's too much.

Typical cron (10-min FD cadence; flock so a slow backfill never overlaps):
  */10 * * * * flock -n /tmp/fb_goes_prefetch.lock <venv>/python goes_prefetch.py \
      --sectors fd --rgb --quiet

Env: FROSTBYTE_GOES_EAST / FROSTBYTE_GOES_WEST pin a bird (e.g. "16"); the sat.py
render honours the same pins so cache keys line up. FROSTBYTE_GOES_CACHE moves
the cache dir. FROSTBYTE_PREFETCH_FRAMES / _PRUNE set the defaults below.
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
import argparse
import logging
from datetime import datetime, timezone, timedelta

import fb_goes_cache as cache

# Mirror sat.py's chain so cache keys match exactly (op bird -> on-orbit standby).
GOES_BUCKET_CHAIN = {
    'east': [('noaa-goes19', '19'), ('noaa-goes16', '16')],
    'west': [('noaa-goes18', '18'), ('noaa-goes17', '17')],
}

# sector -> (S3 product directory, filename token)
SECTORS = {
    'conus': ('ABI-L2-CMIPC', 'CMIPC'),
    'meso1': ('ABI-L2-CMIPM', 'CMIPM1'),
    'meso2': ('ABI-L2-CMIPM', 'CMIPM2'),
    # Full disk: what the storm floaters read (goes_east/west_floater raw
    # IR/WV/Dvorak singles; RGB floaters read MCMIPF via the fd_rgb sector
    # --rgb adds). 10-min cadence and BIG files, so fd gets its own leaner
    # --fd-bands / --fd-frames instead of the global knobs.
    'fd': ('ABI-L2-CMIPF', 'CMIPF'),
}
DEFAULT_BANDS = ('02', '09', '14')          # vis / mid-WV / clean-IR
# FD floater singles need only WV + clean IR (Dvorak 114 renders from C14 too);
# code-2 GOES floaters ride the SLIDER/RAMMB GeoColor engines, never CMIPF C02,
# and C02 full disk is ~5x the bytes of the 2 km bands -- so it stays out.
FD_BANDS = ('09', '14')


def bucket_chain(side):
    chain = list(GOES_BUCKET_CHAIN[side])
    pin = ''.join(c for c in os.environ.get(f"FROSTBYTE_GOES_{side.upper()}", "")
                  if c.isdigit())
    if pin:
        chain.sort(key=lambda bs: bs[1] != pin)   # pinned bird first, order otherwise kept
    return chain


def _recent_dirs(bucket, dirname, hours):
    """Hour-partitioned S3 prefixes covering the last `hours`, newest first."""
    now = datetime.now(timezone.utc)
    seen, out = set(), []
    for h in range(hours + 1):
        t = now - timedelta(hours=h)
        d = (f"{bucket}/{dirname}/{t.year}/"
             f"{t.timetuple().tm_yday:03d}/{t.hour:02d}/")
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _ls_retry(fs, d, tries=3):
    """FULL directory listing with backoff retries (anonymous S3 LISTs throttle
    in bursts; the final failure is LOGGED, never silent).

    Full `ls` (not `glob`) is load-bearing: fs.glob's prefix-optimized listing
    POISONS s3fs's dircache with a partial listing, so a LATER band's glob over
    the same hour dir returns [] -- reproduced 2026-07-20: after C09 globs, every
    C14 glob of the same dirs found 0 files a fresh process found fine. One full
    ls per dir also serves every band from cache instead of re-listing."""
    for i in range(tries):
        try:
            return fs.ls(d)
        except FileNotFoundError:
            return []                     # hour dir not born yet (top of hour)
        except Exception as e:
            if i == tries - 1:
                logging.warning(f"S3 list failed for {d}: {e}")
            else:
                time.sleep(1.5 * (i + 1))
    return []


def _prefix_hits(fs, bucket, dirname, hours, prefix):
    hits = []
    for d in _recent_dirs(bucket, dirname, hours):
        hits += [k for k in _ls_retry(fs, d)
                 if os.path.basename(k).startswith(prefix) and k.endswith('.nc')]
    return hits


def newest_urls(fs, side, dirname, tok, band, n, hours):
    """The newest `n` s3:// URLs for one (side, sector, band) stream, using the
    operational bird if it has data in the window else the standby -- matching
    _goes_s3_latest so the render finds these exact keys."""
    for bucket, sat in bucket_chain(side):
        prefix = f"OR_ABI-L2-{tok}-M6C{band}_G{sat}_"
        hits = _prefix_hits(fs, bucket, dirname, hours, prefix)
        if hits:
            return [f"s3://{k}" for k in sorted(set(hits), reverse=True)[:n]]
    return []


def main():
    # This runs from cron every 10 minutes with its output appended to
    # goes_prefetch.log, and nothing had ever trimmed that file. Rotation has to
    # happen HERE rather than in the crontab line, because the shell hands this
    # process an already-open fd -- see fb_logrotate for why that rules out
    # rename-based rotation. A no-op when stdout is a terminal or under the cap.
    try:
        import fb_logrotate
        fb_logrotate.rotate_own_output(max_mb=20, keep=3)
    except Exception:
        pass

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--sides', default='east,west')
    ap.add_argument('--sectors', default='conus,meso1,meso2')
    ap.add_argument('--bands', default=','.join(DEFAULT_BANDS))
    ap.add_argument('--frames', type=int,
                    default=int(os.environ.get('FROSTBYTE_PREFETCH_FRAMES', '24')),
                    help='newest N scans to keep warm per stream (default 24)')
    ap.add_argument('--fd-bands', default=','.join(FD_BANDS),
                    help='bands for the fd sector only (default %(default)s)')
    ap.add_argument('--fd-frames', type=int,
                    default=int(os.environ.get('FROSTBYTE_PREFETCH_FD_FRAMES', '13')),
                    help='newest N FULL DISK scans per stream (default 13 = a '
                         '12-frame floater loop + one spare at the 10-min cadence; '
                         'FD files are big, so this stays leaner than --frames)')
    ap.add_argument('--window-hours', type=int, default=3,
                    help='how far back to list S3 for those N scans')
    ap.add_argument('--prune-hours', type=float,
                    default=float(os.environ.get('FROSTBYTE_PREFETCH_PRUNE', '6')),
                    help='delete cached files older than this (default 6h)')
    ap.add_argument('--rgb', action='store_true',
                    help='also cache MCMIP (all-band) files for RGB composites')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    logging.basicConfig(level=logging.WARNING if args.quiet else logging.INFO,
                        format='%(asctime)s prefetch %(message)s')
    return prefetch_once(
        sides=args.sides, sectors=args.sectors, bands=args.bands,
        frames=args.frames, fd_bands=args.fd_bands, fd_frames=args.fd_frames,
        window_hours=args.window_hours, prune_hours=args.prune_hours,
        rgb=args.rgb)


def prefetch_once(sides='east,west', sectors='conus,meso1,meso2',
                  bands=','.join(DEFAULT_BANDS), frames=24,
                  fd_bands=','.join(FD_BANDS), fd_frames=13,
                  window_hours=3, prune_hours=6.0, rgb=False,
                  should_stop=None):
    """One prefetch sweep. Returns 0 on success, 1 if s3fs is missing.

    Split out of main() so the GUI can warm the cache in-process (a daemon
    thread on a timer) instead of shelling out -- the installed app ships this
    module but no cron to drive it, so without an in-app caller the cache is
    read-only there and every installed render streams live. Arguments mirror
    the CLI flags one-for-one, so the cron path and the in-app path can never
    drift apart.

    `should_stop` is an optional zero-arg predicate polled between streams and
    between files; return True from it to abandon the sweep early. The GUI
    passes its shutdown flag so closing the app can't leave a thread pulling
    hundreds of MB. Partial work is kept -- every file already stored stays
    cached, since the cache is keyed per object with no index to corrupt."""
    try:
        import s3fs
    except ImportError:
        logging.error("The s3fs package is missing from this install, so "
                      "satellite images can't be pre-fetched "
                      "(pip install s3fs).")
        return 1
    fs = s3fs.S3FileSystem(anon=True)

    _stop = should_stop if callable(should_stop) else (lambda: False)

    sec_map = dict(SECTORS)
    if rgb:
        sec_map['conus_rgb'] = ('ABI-L2-MCMIPC', 'MCMIPC')
        sec_map['meso1_rgb'] = ('ABI-L2-MCMIPM', 'MCMIPM1')
        sec_map['meso2_rgb'] = ('ABI-L2-MCMIPM', 'MCMIPM2')
        sec_map['fd_rgb'] = ('ABI-L2-MCMIPF', 'MCMIPF')

    req = [s.strip() for s in sectors.split(',') if s.strip()]
    if rgb:
        # --rgb means "and the MCMIP twin of every requested sector" -- before,
        # the twins had to be NAMED in --sectors as well, which made --rgb a
        # silent no-op with the default sector list.
        req += [f"{s}_rgb" for s in req
                if f"{s}_rgb" in sec_map and f"{s}_rgb" not in req]

    got = skip = fail = 0
    t0 = time.time()
    for side in [s.strip() for s in sides.split(',') if s.strip()]:
        for sec in req:
            if _stop():
                logging.info("stopped early")
                return 0
            if sec not in sec_map:
                logging.warning(f"unknown sector {sec!r}; skipping")
                continue
            dirname, tok = sec_map[sec]
            # Full disk gets its own leaner frame/band budget (see --fd-frames).
            is_fd = sec in ('fd', 'fd_rgb')
            n_frames = fd_frames if is_fd else frames
            # MCMIP is multi-band: one file per scan, band arg is ignored.
            band_list = ['ALL'] if tok.startswith('MCMIP') else \
                [b.strip() for b in (fd_bands if is_fd else bands).split(',')
                 if b.strip()]
            for band in band_list:
                if band == 'ALL':
                    # MCMIP filenames have no C-band token: OR_ABI-L2-MCMIPC-M6_G19_
                    urls = _newest_mcmip(fs, side, dirname, tok, n_frames,
                                         window_hours)
                else:
                    urls = newest_urls(fs, side, dirname, tok, band,
                                       n_frames, window_hours)
                if not urls:
                    logging.info(f"{side}/{sec}/C{band}: nothing on S3 in last "
                                 f"{window_hours}h")
                    continue
                sgot = sskip = 0
                sbytes = 0
                for u in urls:
                    if _stop():
                        logging.info("stopped early")
                        return 0
                    if cache.lookup(u):
                        skip += 1
                        sskip += 1
                        continue
                    p = cache.store(u, fs=fs)
                    if p:
                        got += 1
                        sgot += 1
                        try:
                            sbytes += os.path.getsize(p)
                        except OSError:
                            pass
                    else:
                        fail += 1
                logging.info(f"{side}/{sec}/C{band}: {len(urls)} newest "
                             f"({sgot} fetched {sbytes/1e6:.0f} MB, "
                             f"{sskip} already cached)")

    pn, pb = cache.prune(prune_hours)
    _sz = cache.cache_size_bytes()
    _szs = f"{_sz/1e9:.2f} GB" if _sz >= 1e9 else f"{_sz/1e6:.0f} MB"
    logging.info(f"done in {time.time()-t0:.1f}s: {got} fetched, {skip} cached, "
                 f"{fail} failed; pruned {pn} old ({pb/1e6:.0f} MB); cache now {_szs}")
    return 0


def _newest_mcmip(fs, side, dirname, tok, n, hours):
    """MCMIP files carry no per-band token in the name."""
    for bucket, sat in bucket_chain(side):
        prefix = f"OR_ABI-L2-{tok}-M6_G{sat}_"
        hits = _prefix_hits(fs, bucket, dirname, hours, prefix)
        if hits:
            return [f"s3://{k}" for k in sorted(set(hits), reverse=True)[:n]]
    return []


if __name__ == '__main__':
    sys.exit(main())
