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


def _output_root():
    """Where rendered maps + data files (a-decks, KMZ) go.

    Unlike cache/runtime data, these are the files a USER opens, so on an installed app
    they must land somewhere a non-technical person can actually find — never a hidden
    per-user data dir like ~/.local/share or %APPDATA%.
      1. $FROSTBYTE_OUTPUT wins (explicit override).
      2. Dev checkout (app dir writable AND no FROSTBYTE_HOME from an installer launcher):
         keep them in-tree at <app>/output, exactly as before.
      3. Installed app: a visible "FrostByte" folder in the user's Documents (or the home
         dir if there's no Documents) — obvious and easy to point a friend to.
    """
    env = os.environ.get("FROSTBYTE_OUTPUT")
    if env:
        return env
    _installed = bool(os.environ.get("FROSTBYTE_HOME")) or not os.access(BASE_DIR, os.W_OK)
    if not _installed:
        return os.path.join(BASE_DIR, "output")
    try:
        from platformdirs import user_documents_dir
        docs = user_documents_dir()
    except Exception:
        docs = ""
    if not docs or not os.path.isdir(docs):
        docs = os.path.expanduser("~")
    return os.path.join(docs, "FrostByte")


# Maps/data users open -> visible folder when installed. Cache (large, transient) and
# runtime data stay in the hidden per-user data dir; only OUTPUT gets surfaced.
OUTPUT_DIR = _output_root()
CACHE_DIR = os.environ.get("FROSTBYTE_CACHE") or os.path.join(DATA_ROOT, "cache")
DATA_DIR = os.path.join(DATA_ROOT, "data")


def output_dir(product=None, when=None):
    """Dated per-product output folder: ``<OUTPUT_DIR>/<product>/<YYYYMMDD>/``.

    This is where products should write ALL their rendered files, so everything
    lands under one root, one folder per tool, split by the day it was made.
    Created on demand.

    * ``product`` defaults to the name of the running script (e.g. ``sat``,
      ``weather_maps``), so a bare ``fb_paths.output_dir()`` groups a tool's
      output automatically. Pass a name to override.
    * ``when`` sets the date (a date/datetime, or a YYYYMMDD string); default is
      the LOCAL calendar day the file is made.
    """
    if product is None:
        import __main__
        _f = getattr(__main__, "__file__", None)
        product = os.path.splitext(os.path.basename(_f))[0] if _f else "misc"
    if when is None:
        from datetime import datetime
        day = datetime.now().strftime("%Y%m%d")          # local calendar day
    elif hasattr(when, "strftime"):
        day = when.strftime("%Y%m%d")
    else:
        day = str(when)
    d = os.path.join(OUTPUT_DIR, str(product), day)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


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
