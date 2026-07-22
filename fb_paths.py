"""FrostByte path resolution — makes the app portable across machines/OSes.

Read-only assets (icons, shapefiles, gis_data, GUIDES) live under BASE_DIR,
resolved from the FROSTBYTE_HOME env var that the installed launcher sets, or by
walking up from this file in a dev checkout.

Writable locations (output / cache / runtime data) go to a user-writable dir.
In a dev checkout the app dir itself is writable, so they stay in-tree exactly
where they were before — nothing changes on the development machine. In an
installed app the app dir is read-only, so they fall back to the OS per-user
data dir. All are overridable via environment variables.
"""
import os

# --- Base dir: read-only assets --------------------------------------------
BASE_DIR = os.environ.get("FROSTBYTE_HOME") or os.path.dirname(os.path.abspath(__file__))


# --- Writable root: output / cache / runtime data --------------------------
def _writable_root():
    env = os.environ.get("FROSTBYTE_DATA")
    if env:
        return env
    # Dev checkout: app dir is writable -> keep everything in-tree, identical to
    # the old hardcoded layout (so the dev machine sees no change).
    if os.access(BASE_DIR, os.W_OK):
        return BASE_DIR
    # Installed app: BASE_DIR is read-only -> OS per-user data dir.
    try:
        from platformdirs import user_data_dir
        return user_data_dir("FrostByte", appauthor=False)
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".frostbyte")


DATA_ROOT = _writable_root()

OUTPUT_DIR = os.environ.get("FROSTBYTE_OUTPUT") or os.path.join(DATA_ROOT, "output")
CACHE_DIR = os.environ.get("FROSTBYTE_CACHE") or os.path.join(DATA_ROOT, "cache")
DATA_DIR = os.path.join(DATA_ROOT, "data")

# --- Convenience asset dirs ------------------------------------------------
ICONS_DIR = os.path.join(BASE_DIR, "icons")
EMBLEM_DIR = os.path.join(BASE_DIR, "icons", "new icons")


def ensure_dirs():
    """Create the writable dirs (no-op if they already exist)."""
    for _d in (OUTPUT_DIR, CACHE_DIR, DATA_DIR):
        try:
            os.makedirs(_d, exist_ok=True)
        except OSError:
            pass


ensure_dirs()
