#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_sources.py — which folders FrostByte's source lives in, said once.

WHAT CHANGED. The modules used to sit in one directory: 448 .py files in the
repo root, which is where the app, the engines, the products, the browser
views and the tests all were. They are in folders now (core/, engine/,
products/, tropical/, gui/, web/, ...), and they keep the names they always
had. `import weather_maps` still means weather_maps; nothing about how a
module is imported or spelled changed, only where the file sits.

WHY THE NAMES STAYED FLAT. FrostByte runs its work as SCRIPTS, by path:
SCRIPT_FILES maps a product to "engine/weather_maps.py" and the launcher
spawns it; fb_warm rewrites `sys.modules["__main__"].__file__` to an engine
path and forks; the installed launcher cd's to the app root and runs
frostbyte_gui.py. Turning the tree into dotted packages (`from fb.engine
import weather_maps`, `python -m fb.engine.weather_maps`) would mean rewriting
that execution model, not moving files. So the folders are source roots, the
way "state maps/" has always been one -- see state_maps/state_flightcat.py,
which has done exactly this since long before the reorg.

HOW A SCRIPT FINDS THEM. Every entry point starts with the portable-paths
block, which walks up from its own directory until it finds THIS file, puts
that directory on sys.path and imports it. Importing it runs install(), which
adds the source folders. A module that is only ever imported needs nothing:
whoever started the process has already done this.

WHAT IS DELIBERATELY NOT ON THE PATH. state_maps/ -- it carries its own
crtm_helper.py and pyCRTM.py, which would shadow the ones in tools/. Its
scripts put their own directory first themselves, which is what makes that
shadowing correct rather than accidental. test_no_shadowed_modules (in core/)
holds the rest of the tree to one file per name.
"""
import os
import sys

__all__ = ["ROOT", "FOLDERS", "install", "source", "name_process",
           "C_PRELUDE"]

ROOT = os.path.dirname(os.path.abspath(__file__))

# The source folders, in the order they go on sys.path. Every .py in one of
# these is importable by its bare name from anywhere in the app.
FOLDERS = (
    "core",       # the app's own plumbing: paths, limits, logging, updates
    "look",       # the house style: watermark, banner, glass, key bands
    "feeds",      # remote data in, and the caches under it
    "wxmath",     # the meteorology, as functions
    "engine",     # the big renderers every product sits on
    "products",   # one product, one script
    "tropical",   # the hurricane suite
    "gui",        # Qt
    "web",        # what the browser views are built from
    "ai",         # the optional language-model features
    "rota",       # what the app builds on its own, in the background
    "tools",      # developer and build-time scripts
)

# The head of every `python -c` snippet that imports our modules. A -c child
# is not an entry point: it has no portable-paths block, and its sys.path is
# the interpreter's plus the cwd, so `import sat` fails there even with
# cwd=ROOT (sat lives in engine/). This puts ROOT on the path and imports this
# file, which runs install() -- the same two steps an entry point takes.
# Written against ROOT itself, so it holds whatever cwd the child gets.
C_PRELUDE = "import sys; sys.path.insert(0, %r); import fb_sources; " % ROOT

# Folders that exist but stay OFF sys.path. state_maps/ shadows on purpose.
NOT_ON_PATH = ("state_maps",)

# Exactly the directories a FrostByte module may live in: the root (which
# still holds frostbyte_gui.py and this file) and the source folders. Used by
# source() to tell our modules from everything else find_spec can reach.
_SOURCE_DIRS = frozenset(
    [ROOT] + [os.path.join(ROOT, name) for name in FOLDERS])


def install():
    """Put ROOT and every source folder on sys.path. Idempotent and cheap:
    safe to call from any number of entry points in the same process."""
    for name in reversed(FOLDERS):
        folder = os.path.join(ROOT, name)
        if folder not in sys.path:
            sys.path.insert(0, folder)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    # Every process that reaches our modules comes through here, so this is where
    # all NOMADS traffic gets one machine-wide pace (see core/fb_nomads.py).
    try:
        import fb_nomads
        fb_nomads.install_hooks()
    except Exception:
        pass


def source(name):
    """Absolute path to a FrostByte module's .py file, by its MODULE name.

    `source("sat")` -> "<root>/engine/sat.py". Callers that read a module's
    source rather than import it -- sector_map's AST extraction of the sector
    boxes, the GUI spawning a product as a subprocess -- used to spell this
    os.path.join(HERE, "sat.py") back when HERE was the root and every module
    sat in it. Asking here instead means a module can move folders without
    those call sites being wrong again.

    Never imports the module. Raises ImportError for anything that is not one
    of OURS -- a name that does not resolve, a built-in, or a third-party
    package that happens to share the name -- because every caller here is
    about to read the file as FrostByte source, and a site-packages path would
    be a confusing way to find that out. The old os.path.join spelling
    answered all three cases with a path that simply did not exist.
    """
    import importlib.util
    install()
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        spec = None
    origin = getattr(spec, "origin", None)
    # A built-in or frozen module reports "built-in"/"frozen" here rather than
    # a path, and os.path.abspath would happily turn that into a filename
    # under the current directory. Only a real file answers this.
    if not origin or not origin.endswith(".py") or not os.path.isfile(origin):
        raise ImportError("no FrostByte module named %r" % (name,))
    origin = os.path.abspath(origin)
    # "Ours" is a file sitting IN the root or in one of the source folders --
    # not merely somewhere under the root. The virtualenv lives inside the
    # project directory on the dev box (.venv-1/), so "under the root" would
    # accept every package in site-packages: source("pytest") would hand back
    # .venv-1/lib/python3.12/site-packages/pytest/__init__.py and the caller
    # would go on to read it as FrostByte source.
    if os.path.dirname(origin) not in _SOURCE_DIRS:
        raise ImportError(
            "%r is not a FrostByte module; it resolves to %s" % (name, origin))
    return origin


def name_process(stem):
    """Name this process for the system monitor, by script stem.

    Linux names a process after the program it runs, and every FrostByte
    process runs the Python interpreter -- so the app, each lane and each
    render all showed as a wall of `python3`, the installed app no less than
    the dev tree. The main window becomes `frostbyte`; everything else
    `fb:` plus the script (`fb:weather_maps`, `fb:warm`), cut to the 15
    characters the kernel keeps. The command line is untouched; this is
    only the short name. Linux only, and silent anywhere it cannot."""
    if not sys.platform.startswith("linux"):
        return
    if stem == "frostbyte_gui":
        name = "frostbyte"
    else:
        name = "fb:" + (stem[3:] if stem.startswith("fb_") else stem)
    try:
        import ctypes
        ctypes.CDLL(None).prctl(15, ctypes.c_char_p(name[:15].encode()),
                                0, 0, 0)                  # 15 = PR_SET_NAME
    except Exception:                                     # noqa: BLE001
        pass


def _name_main():
    """name_process() for a FrostByte script run as __main__ -- never for
    pytest, a shell, or anything else that merely imported us."""
    main = getattr(sys.modules.get("__main__"), "__file__", None)
    if main and os.path.dirname(os.path.abspath(main)) in _SOURCE_DIRS:
        name_process(os.path.splitext(os.path.basename(main))[0])


install()
_name_main()
