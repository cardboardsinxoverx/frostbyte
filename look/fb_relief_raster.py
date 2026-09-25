#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""The Natural Earth shaded-relief raster the state maps draw their terrain from:
fetched once per install, never left half-written, and narrated while it comes.

WHAT WENT WRONG. Every state surface, forecast and hazard map starts with
fetch_and_plot_topography, which needs NE1_HR_LC_SR_W_DR.tif (700 MB) from a
324 MB zip. Each of the 48 copies of that function downloaded the zip and
extracted the tif straight to their final names, gated only on
os.path.exists(tif). So:

  * a new user's first state map sat silent for about nine minutes (measured)
    behind a log line promising "160MB ... 1-2 mins", with the progress bar
    frozen because nothing printed;
  * a cancel during extraction, or two state maps starting together, left a
    truncated tif at the final path -- and since the file existed it was never
    fetched again, so hillshade failed on every state map from then on until
    someone found the cache by hand;
  * the 324 MB zip was kept forever for nothing.

WHAT THIS DOES INSTEAD. Download to a per-process .part file and rename it into
place only once it is whole; the same for the tif, checked against the size
the zip says it should be. The zip is deleted once the tif is in place. A lock
file makes a second map wait for the first one's download instead of racing
it; the holder touches the lock as it works, so a lock left by a killed run is
recognized as stale and taken over. The download prints the launcher's
`PROGRESS <frac> <label>` lines, so the job card shows megabytes arriving
rather than a frozen bar. A cache from before this change heals itself: a tif
shorter than its zip's member is unpacked again from that zip, with no
download, and a complete one lets the zip go.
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
import shutil
import time
import zipfile

URL = "https://naturalearth.s3.amazonaws.com/10m_raster/NE1_HR_LC_SR_W_DR.zip"
TIF_NAME = "NE1_HR_LC_SR_W_DR.tif"
ZIP_NAME = "NE1_HR_LC_SR_W_DR.zip"
USER_AGENT = "FrostByte (terrain relief for the state maps)"

ZIP_MB_HINT = 324          # what the log promises if the server sends no length
CHUNK = 1 << 20
LOCK_STALE_S = 180.0       # a lock nobody has touched for this long belongs to a dead run
WAIT_MAX_S = 45 * 60.0     # how long a second map waits on another's download
TOUCH_EVERY_S = 5.0
# Where the download's PROGRESS lines move the launcher's bar. Once a job prints
# PROGRESS the bar stops counting log lines, so the span ends well short of done.
BAR_DOWNLOAD = (0.02, 0.45)
BAR_UNPACK = (0.45, 0.50)


def _say(frac, label):
    print(f"PROGRESS {frac:.3f} {label}", flush=True)


def _touch(lock):
    try:
        os.utime(lock, None)
    except OSError:
        pass


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _tif_member(zip_path):
    """The zip's .tif member (ZipInfo), or None if the zip is missing, not a
    whole zip (a canceled download has no central directory), or has no tif."""
    try:
        if not zipfile.is_zipfile(zip_path):
            return None
        with zipfile.ZipFile(zip_path) as zf:
            return next((i for i in zf.infolist() if i.filename.lower().endswith(".tif")),
                        None)
    except (OSError, zipfile.BadZipFile):
        return None


def _complete(tif, zip_path):
    """True when `tif` is there and nothing says it is short. The only evidence
    there can be is a zip left beside it by the old code, which kept the zip:
    a tif smaller than the zip's member is the truncated file a canceled unpack
    used to leave behind."""
    if not os.path.exists(tif):
        return False
    member = _tif_member(zip_path) if os.path.exists(zip_path) else None
    return member is None or os.path.getsize(tif) == member.file_size


def _acquire(lock):
    """Take the download lock, waiting while another run holds a live one.
    False if it could not be had within WAIT_MAX_S (or cannot be created)."""
    deadline = time.monotonic() + WAIT_MAX_S
    said = False
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            return True
        except FileExistsError:
            pass
        except OSError as e:
            logging.warning(f"Terrain relief: cannot create the download lock ({e}).")
            return False
        try:
            age = time.time() - os.path.getmtime(lock)
        except OSError:
            # Released between the open and the stat, most likely -- try for it
            # again. The deadline is checked here too: a lock that exists and
            # cannot be stat'ed at all would otherwise spin this loop hot,
            # since the wait below is never reached.
            if time.monotonic() > deadline:
                logging.warning("Terrain relief: gave up waiting for a download "
                                "lock that cannot be read.")
                return False
            time.sleep(0.2)
            continue
        if age > LOCK_STALE_S:
            logging.warning(f"Terrain relief: taking over a download lock nobody has "
                            f"touched for {age:.0f} s (a run that was stopped).")
            _remove(lock)
            continue
        if not said:
            said = True
            logging.info("Terrain relief: another FrostByte map is downloading it; "
                         "waiting for that to finish.")
        if time.monotonic() > deadline:
            logging.warning("Terrain relief: gave up waiting for another map's download.")
            return False
        time.sleep(2.0)


def _download(url, zip_path, lock, get):
    """Stream the zip to a .part file and rename it into place whole. Returns
    True on success; a failure leaves no zip behind."""
    part = f"{zip_path}.{os.getpid()}.part"
    try:
        r = get(url, headers={"User-Agent": USER_AGENT}, stream=True, timeout=(20, 120))
        if r.status_code != 200:
            logging.error(f"Terrain relief download failed: HTTP {r.status_code}")
            return False
        total = int(r.headers.get("Content-Length") or 0)
        total_mb = total / 1e6 if total else float(ZIP_MB_HINT)
        logging.info(f"Downloading the Natural Earth terrain relief ({total_mb:.0f} MB, "
                     f"first state map only). It unpacks to about 700 MB; allow several "
                     f"minutes on a typical connection.")
        lo, hi = BAR_DOWNLOAD
        _say(lo, f"Downloading terrain relief (first run only): 0 of {total_mb:.0f} MB")
        done, last_say, last_touch = 0, time.monotonic(), time.monotonic()
        with open(part, "wb") as f:
            for chunk in r.iter_content(CHUNK):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                if now - last_touch >= TOUCH_EVERY_S:
                    _touch(lock)
                    last_touch = now
                if now - last_say >= 3.0:
                    last_say = now
                    frac = min(done / total, 1.0) if total else 0.0
                    _say(lo + (hi - lo) * frac,
                         f"Downloading terrain relief (first run only): "
                         f"{done / 1e6:.0f} of {total_mb:.0f} MB")
        if total and done != total:
            logging.error(f"Terrain relief download ended early ({done} of {total} bytes).")
            return False
        os.replace(part, zip_path)
        return True
    except Exception as e:
        logging.error(f"Error fetching terrain relief: {e}")
        return False
    finally:
        _remove(part)


def _unpack(zip_path, tif, lock):
    """Extract the tif to a .part file, check it is the size the zip says, and
    rename it into place. True on success; a failure leaves no tif behind."""
    part = f"{tif}.{os.getpid()}.part"
    try:
        with zipfile.ZipFile(zip_path) as zf:
            member = next(i for i in zf.infolist() if i.filename.lower().endswith(".tif"))
            _say(BAR_UNPACK[0], f"Unpacking terrain relief ({member.file_size / 1e6:.0f} MB)")
            with zf.open(member) as src, open(part, "wb") as dst:
                last_touch = time.monotonic()
                while True:
                    buf = src.read(CHUNK * 8)
                    if not buf:
                        break
                    dst.write(buf)
                    if time.monotonic() - last_touch >= TOUCH_EVERY_S:
                        _touch(lock)
                        last_touch = time.monotonic()
        if os.path.getsize(part) != member.file_size:
            logging.error("Terrain relief unpacked short; it will be unpacked again next run.")
            return False
        os.replace(part, tif)
        _say(BAR_UNPACK[1], "Terrain relief ready")
        return True
    except zipfile.BadZipFile as e:
        # A damaged download (CRC mismatch): no use keeping it.
        logging.error(f"Terrain relief zip is damaged ({e}); it will be downloaded again.")
        _remove(zip_path)
        return False
    except Exception as e:
        logging.error(f"Error unpacking terrain relief: {e}")
        return False
    finally:
        _remove(part)


def relief_tif(cache_dir, url=URL, get=None):
    """Path to the shaded-relief GeoTIFF in `cache_dir`, fetching and unpacking
    it first if this install does not have it whole. None when it cannot be had
    (offline, disk full, another run's download never finished); the caller
    draws its map without terrain. Never raises."""
    try:
        tif = os.path.join(cache_dir, TIF_NAME)
        zip_path = os.path.join(cache_dir, ZIP_NAME)
        if _complete(tif, zip_path):
            _remove(zip_path)                         # the unpacked tif is all that is needed
            return tif
        os.makedirs(cache_dir, exist_ok=True)
        lock = tif + ".lock"
        if not _acquire(lock):
            return tif if _complete(tif, zip_path) else None
        try:
            if _complete(tif, zip_path):              # another run finished while we waited
                _remove(zip_path)
                return tif
            if _tif_member(zip_path) is None:
                if get is None:
                    import requests
                    get = requests.get
                if not _download(url, zip_path, lock, get):
                    return None
            if not _unpack(zip_path, tif, lock):
                return None
            _remove(zip_path)
            return tif
        finally:
            _remove(lock)
    except Exception as e:                            # noqa: BLE001
        logging.error(f"Terrain relief unavailable: {e}")
        return None
