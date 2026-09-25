"""fb_adeck_archive.py -- rolling per-storm a-deck snapshot archive.

The tropical track scripts (tropical_atl / tropical_epac / tropical_wpac) each
assemble a *full* a-deck in memory every run: the public aid_public / RAL feed
plus every aid we splice in afterwards (HAFS-A/-B, GFS/AVNO trackers, COAMPS-TC,
and the FrostByte house aids FBYT / FBYE / FEMN...). They already drop the LATEST
copy next to the rendered map (OUTPUT_DIR/adeck_<sid>.dat), but that file is
overwritten every run, so the deck's history is lost.

This module keeps the history instead of just the latest. Each run appends a
numbered snapshot into a per-storm child folder under DATA_DIR:

    <DATA_DIR>/AL02/adeck_al022026_1.dat
    <DATA_DIR>/AL02/adeck_al022026_2.dat
    <DATA_DIR>/AL02/adeck_al022026_3.dat
    ...

    folder  = short storm id (basin + number, upper-case)  e.g. AL02, EP05, WP09
    file    = adeck_<full-sid-lower>_<N>.dat                 N = next free integer

The accumulated snapshots are what fbyt_verify.py and post-mortem replays lean
on -- the peer benchmark (OFCL + every guidance model) at each cycle the storm
was tracked.

Because the dev machine re-runs the track scripts constantly (and each deck is
1-15 MB), a snapshot that is byte-identical to the newest one already on disk is
skipped rather than written again -- so nothing new since the last run costs no
disk. A genuinely changed deck (a fresh model cycle posted, a new aid spliced)
still rolls a new number.

Overrides:
    FB_NO_ADECK_ARCHIVE=1     disable archiving entirely
    FB_ADECK_ARCHIVE_DIR=...  base dir for the child folders (default DATA_DIR)

Best-effort by contract: archive_adeck never raises. A full disk or an
unwritable DATA_DIR must never take down a render.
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
import re
import glob

try:
    import fb_paths
    _DEFAULT_BASE = fb_paths.DATA_DIR
except Exception:  # standalone / fb_paths missing -> in-tree data/ next to this file
    _DEFAULT_BASE = os.path.join(_fb_sources.ROOT, "data")


def archive_dir(storm_id, base_dir=None):
    """Return the per-storm child folder path for a storm id (no I/O)."""
    base = base_dir or os.environ.get("FB_ADECK_ARCHIVE_DIR") or _DEFAULT_BASE
    return os.path.join(base, storm_id[:4].upper())


def archive_adeck(atcf_text, storm_id, base_dir=None):
    """Append a numbered snapshot of the assembled a-deck for one storm.

    Returns a ``(path, created)`` tuple: ``path`` is the snapshot representing
    this run and ``created`` is True if a new file was written, False if this
    run was byte-identical to the newest existing snapshot (so nothing new was
    written and ``path`` points at that existing file). Returns None when there
    is nothing to archive (empty deck, unusable storm id, or archiving disabled).

    Never raises.
    """
    if os.environ.get("FB_NO_ADECK_ARCHIVE", "") == "1":
        return None
    if not atcf_text or not atcf_text.strip():
        return None
    if not storm_id or len(storm_id) < 4:
        return None

    try:
        sid = storm_id.lower()
        folder = archive_dir(storm_id, base_dir)
        os.makedirs(folder, exist_ok=True)

        payload = atcf_text if atcf_text.endswith("\n") else atcf_text + "\n"
        data = payload.encode("utf-8", errors="ignore")

        # Existing snapshots -> the next counter and the newest for a dedup check.
        pat = re.compile(rf"adeck_{re.escape(sid)}_(\d+)\.dat$")
        nums = []
        for p in glob.glob(os.path.join(folder, f"adeck_{sid}_*.dat")):
            m = pat.search(os.path.basename(p))
            if m:
                nums.append((int(m.group(1)), p))
        nums.sort()

        if nums:
            newest = nums[-1][1]
            try:
                with open(newest, "rb") as fh:
                    if fh.read() == data:
                        return (newest, False)  # nothing new since last run
            except OSError:
                pass

        n = (nums[-1][0] + 1) if nums else 1
        out = os.path.join(folder, f"adeck_{sid}_{n}.dat")
        tmp = out + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, out)  # atomic: never leave a half-written snapshot
        return (out, True)
    except Exception:
        return None
