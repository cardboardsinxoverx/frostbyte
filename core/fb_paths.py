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


# --- Cross-OS stdio encoding -----------------------------------------------
def _harden_stdio():
    """Force UTF-8 on stdout/stderr. Windows consoles and pipes default to the
    legacy cp1252 ('charmap') encoding, which CAN'T encode the emoji products
    print in status lines — a bare `print("🚀…")` raises UnicodeEncodeError and
    kills the render before it saves — and it mangles Latin-1 glyphs (× -> �).
    The installed launcher already sets PYTHONUTF8/PYTHONIOENCODING; this is the
    belt-and-suspenders so any product is safe however it's started (dev shell,
    cron, a future launcher). No-op when stdio is already UTF-8 (e.g. Linux)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if (stream is not None and hasattr(stream, "reconfigure")
                    and (getattr(stream, "encoding", "") or "").lower()
                    not in ("utf-8", "utf8")):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass   # never let stdio hardening break a product


_harden_stdio()


# --- eccodes definitions: point cfgrib at the bundled grib tables -----------
def _harden_eccodes():
    """Make cfgrib/eccodes find its definitions in the installed app.

    conda-forge's eccodes is compiled with a build-time PLACEHOLDER prefix
    (``/home/conda/feedstock_root/build_artifacts/eccodes_.../share/eccodes/
    definitions``). conda's activation scripts normally export
    ``ECCODES_DEFINITION_PATH`` to the real location, but the installed app
    launches the bundled interpreter directly WITHOUT running ``conda
    activate`` — so the var is unset and eccodes falls back to that placeholder
    path, which doesn't exist on the user's machine. The first grib read then
    aborts the ENTIRE process (SIGABRT, exit -6):

        ECCODES ERROR : Unable to find boot.def ...
        ecCodes assertion failed: `0' in grib_context.cc

    This is why a grib product (e.g. gfswave_maps' ECMWF-Wave fallback) works
    from a dev shell — where the env is activated — but crashes in the .deb.
    Setting the var to the definitions bundled alongside this interpreter, before
    eccodes' context initializes, fixes it. No-op when it's already set (dev
    shell / user override) or when no bundled tables are found (system python
    with its own correctly-pathed eccodes). Because the GUI imports fb_paths and
    spawns each product as a subprocess, setting it here also propagates to every
    child via the inherited environment."""
    if os.environ.get("ECCODES_DEFINITION_PATH"):
        return  # already set (activated env, or explicit user override) — respect it
    # Candidate roots: <prefix>/share (Linux/mac conda) and <prefix>/Library/share
    # (Windows conda). Check both sys.prefix and the interpreter's parent, since a
    # relocated/embedded env can disagree.
    roots = []
    for base in (sys.prefix, os.path.dirname(os.path.dirname(os.path.abspath(sys.executable)))):
        roots.append(os.path.join(base, "share", "eccodes"))
        roots.append(os.path.join(base, "Library", "share", "eccodes"))
    for eccodes_root in roots:
        defs = os.path.join(eccodes_root, "definitions")
        if os.path.isfile(os.path.join(defs, "boot.def")):
            os.environ["ECCODES_DEFINITION_PATH"] = defs
            samples = os.path.join(eccodes_root, "samples")
            if os.path.isdir(samples):
                os.environ.setdefault("ECCODES_SAMPLES_PATH", samples)
            return


_harden_eccodes()


# --- cartopy: Natural Earth downloads that land whole ------------------------
def _harden_cartopy():
    """Apply cartopy_userconfig to a cartopy imported before this folder was
    on sys.path.

    cartopy applies cartopy_userconfig by itself when it is imported with the
    app folder on the path, which is every script at the app's root. The
    "state_maps/" scripts import cartopy first and put the app folder on the
    path afterwards, just before they import this module, so their cartopy
    never saw it; this is the late call for them. Without it a first launch
    could still hand one of those lanes a half-written shapefile set, or
    leave one behind for good when the lane is killed mid-download (see
    cartopy_userconfig). Never imports cartopy itself, and never fails."""
    mod = sys.modules.get("cartopy")
    if mod is None or not hasattr(mod, "config"):
        return
    try:
        import cartopy_userconfig
        cartopy_userconfig.update_config(mod.config)
    except Exception:
        pass   # a cartopy detail is never a reason a product does not run


_harden_cartopy()


# --- Base dir: read-only assets --------------------------------------------
BASE_DIR = os.environ.get("FROSTBYTE_HOME") or _fb_sources.ROOT


# --- Writable root: output / cache / runtime data --------------------------
def _writable_root():
    env = os.environ.get("FROSTBYTE_DATA")
    if env:
        return env
    # An app update runs from a tree under the user's data folder (see
    # fb_appupdate), which is writable by construction -- so judging "dev
    # checkout" by the tree that runs would move the cache INTO that tree, and
    # every update would start cold and throw the cache away with the tree. The
    # launcher names the installed tree, and that tree decides, exactly as it
    # did before updates existed.
    probe = os.environ.get("FROSTBYTE_BASE_HOME") or BASE_DIR
    # Dev checkout: app dir is writable -> keep everything in-tree, identical to
    # the old hardcoded layout (so the dev machine sees no change).
    if os.access(probe, os.W_OK):
        return probe
    # Installed app: BASE_DIR is read-only -> OS per-user data dir.
    try:
        from platformdirs import user_data_dir
        return user_data_dir("FrostByte", appauthor=False)
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".frostbyte")


DATA_ROOT = _writable_root()


# The environment override, captured ONCE at import — before refresh_output_dir()
# can export our own resolved value into os.environ for child processes. Reading
# the live var instead would mean the first refresh permanently masked the
# Settings folder with whatever we had just exported.
_ENV_OUTPUT = os.environ.get("FROSTBYTE_OUTPUT")


def _settings_output():
    """The output folder the user picked in the GUI's Settings tab, or "".

    Read from settings.json here, at the path layer, rather than being passed
    down from the GUI: that way the choice reaches EVERY way a product runs —
    spawned from the GUI, `python weather_maps.py` in a shell, or a scheduled
    batch — without a single product knowing the setting exists.

    The location matches fb_recipes.config_dir(); it is inlined read-only (no
    makedirs) because importing a path module must never create a config dir as
    a side effect, and because fb_paths is imported by everything and stays
    dependency-free.
    """
    cfg = os.path.expanduser(os.environ.get("FROSTBYTE_CONFIG_DIR", "").strip())
    if not cfg:
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or \
                os.path.join(os.path.expanduser("~"), ".config")
        cfg = os.path.join(base, "frostbyte")
    try:
        import json
        with open(os.path.join(cfg, "settings.json"), encoding="utf-8") as f:
            picked = json.load(f).get("output_dir", "")
        return os.path.expanduser(str(picked).strip()) if picked else ""
    except Exception:
        return ""      # no settings file yet, unreadable, or not the JSON we expect


def _output_root():
    """Where rendered maps + data files (a-decks, KMZ) go.

    Unlike cache/runtime data, these are the files a USER opens, so on an installed app
    they must land somewhere a non-technical person can actually find — never a hidden
    per-user data dir like ~/.local/share or %APPDATA%.
      1. $FROSTBYTE_OUTPUT wins (explicit override; also how the GUI diverts a run
         into its preview scratch).
      2. The folder picked in Settings → Output folder, if it is usable. A pick that
         has since gone away (unplugged drive, unmounted share, revoked permission)
         falls through to the default rather than losing the render.
      3. Dev checkout (app dir writable AND no FROSTBYTE_HOME from an installer launcher):
         keep them in-tree at <app>/output, exactly as before.
      4. Installed app: a visible "FrostByte" folder in the user's Documents (or the home
         dir if there's no Documents) — obvious and easy to point a friend to.
    """
    if _ENV_OUTPUT:
        return _ENV_OUTPUT
    picked = _settings_output()
    if picked:
        try:
            os.makedirs(picked, exist_ok=True)
            if os.access(picked, os.W_OK):
                return picked
        except OSError:
            pass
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


def refresh_output_dir():
    """Re-resolve OUTPUT_DIR after Settings changed the folder, and return the
    root now in effect.

    Called by the GUI when the user saves a new output folder, so the change
    takes hold without a restart: everything that reads the module attribute at
    call time (``output_dir()``, the GUI's save-a-preview copy, the Open output
    folder button) sees the new root immediately, and exporting it carries it
    into every product spawned from here on. The return value is the root that
    actually took — an unusable pick resolves back to the default, and the
    caller can say so instead of claiming a save that would go nowhere.
    """
    global OUTPUT_DIR
    OUTPUT_DIR = _output_root()
    os.environ["FROSTBYTE_OUTPUT"] = OUTPUT_DIR
    ensure_dirs()
    return OUTPUT_DIR


def output_dir(product=None, when=None, create=True):
    """Dated per-product output folder: ``<OUTPUT_DIR>/<product>/<YYYYMMDD>/``.

    This is where products should write ALL their rendered files, so everything
    lands under one root, one folder per tool, split by the day it was made.
    Created on demand.

    * ``create=False`` only computes the path. For a module constant resolved
      at IMPORT time: a library that merely gets imported -- weather_maps
      under the globe, storm and overlay lanes -- must not leave an empty
      ``<lane name>/<today>/`` in the user's output folder every day. Whoever
      writes there creates it at save time.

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
    if not create:
        return d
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
