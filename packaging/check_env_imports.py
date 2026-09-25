#!/usr/bin/env python
"""Build-time gate: verify every shipped product's third-party imports resolve
in the CURRENT environment.

The product list is taken from frostbyte_gui.py's SCRIPT_FILES dict (the
GUI's own launch table -- the definitive set of shipped scripts), plus the GUI
module itself. Local sibling imports are followed transitively, so shared
helpers (fb_watermark, wwa_overlay, ...) are covered. Anything else in the
repo (legacy scripts/, stray venvs, one-off tools) is ignored on purpose.

Any unresolvable third-party import means the packed installer would ship a
"product missing from the environment" error to users -- so the build fails
here instead.

Runs itself with user site-packages DISABLED (re-execs with -s), because the
installed app's launcher sets PYTHONNOUSERSITE=1: a dev machine's ~/.local
must not paper over holes in the env (exactly how the airportsdata/qrcode gap
of 2026-07 shipped).

Usage (from the repo root, with the build env active):
    python packaging/check_env_imports.py
Exit 0 = every import satisfied; exit 1 = missing modules printed.
"""
import os
import re
import sys

if not sys.flags.no_user_site:
    os.execv(sys.executable,
             [sys.executable, "-s", os.path.abspath(__file__)] + sys.argv[1:])

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Where products live. frostbyte_gui.py is still in the root; every other
# module is in one of the source folders fb_sources names. state_maps/ is
# deliberately not one of them (it stays off sys.path), so it is listed here
# the way it always was.
sys.path.insert(0, REPO)
import fb_sources                                               # noqa: E402
LOCAL_DIRS = ([REPO]
              + [os.path.join(REPO, f) for f in fb_sources.FOLDERS]
              + [os.path.join(REPO, "state_maps")])
OPTIONAL = {
    "pytest",   # dev/test tooling, never imported by a shipped product
    # GRIB reader of last resort: forecast_maps/weather_maps use it ONLY on a
    # machine with no eccodes at all (eccodes + cfgrib ship). A file eccodes
    # decodes to nothing is reported as a bad download, never handed to it.
    "pygrib",
}


def parse_imports(src):
    """Top-level module names from import statements. Token-validated so
    docstring prose like 'this process's import graph pulls netCDF4' or
    'from NOAA's SNODAS...' never false-positives."""
    names = []
    for m in re.finditer(r'^\s*import\s+([^\n#;]+)', src, re.M):
        for seg in m.group(1).split(","):
            toks = seg.strip().split()
            if toks and (len(toks) == 1 or (len(toks) == 3 and toks[1] == "as")) \
                    and re.fullmatch(r'[A-Za-z_][\w.]*', toks[0]):
                names.append(toks[0].split(".")[0])
    for m in re.finditer(r'^\s*from\s+([A-Za-z_][\w.]*)\s+import\s', src, re.M):
        names.append(m.group(1).split(".")[0])
    return names


def script_files():
    """Product paths from frostbyte_gui.py's SCRIPT_FILES dict."""
    src = open(os.path.join(REPO, "frostbyte_gui.py"), encoding="utf-8").read()
    m = re.search(r'^SCRIPT_FILES\s*=\s*\{(.*?)^\}', src, re.M | re.S)
    if not m:
        sys.exit("check_env_imports: SCRIPT_FILES dict not found in frostbyte_gui.py")
    return re.findall(r':\s*"([^"]+\.py)"', m.group(1))


def resolve_local(name):
    """Path of a repo-local module, or None if it's not one of ours."""
    for d in LOCAL_DIRS:
        p = os.path.join(d, name + ".py")
        if os.path.exists(p):
            return p
    return None


seeds = [os.path.join(REPO, "frostbyte_gui.py")]
for rel in script_files():
    p = os.path.join(REPO, rel)
    if os.path.exists(p):
        seeds.append(p)

seen_files, queue = set(), list(seeds)
third = {}   # third-party module name -> first product file importing it
while queue:
    path = queue.pop()
    if path in seen_files:
        continue
    seen_files.add(path)
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        continue
    for name in parse_imports(src):
        local = resolve_local(name)
        if local:
            queue.append(local)
        else:
            third.setdefault(name, os.path.relpath(path, REPO))

std = set(sys.stdlib_module_names)
missing = []

# Modules the app imports behind a guard, so the scan above can never see them
# go missing: the GUI falls back quietly and the build looks healthy. PRESENCE
# is checked with find_spec (no shared libraries loaded), so this holds on a
# headless CI runner too. PyQt6.QtWebEngineWidgets is every in-app web view --
# the landing globe, the model page, Space & Astro -- and its absence is how
# the 0.4.0 .exe shipped. Pin + install: packaging/webengine-requirements.txt.
import importlib.util  # noqa: E402
REQUIRED_GUARDED = {
    "PyQt6.QtWebEngineWidgets": "frostbyte_gui.py (in-app web views)",
}
for name, where in REQUIRED_GUARDED.items():
    try:
        found = importlib.util.find_spec(name) is not None
    except ImportError:
        found = False
    if not found:
        missing.append((name, where))
for name in sorted(third):
    if name in std or name in OPTIONAL:
        continue
    try:
        __import__(name)
    except ImportError:
        missing.append((name, third[name]))
    except Exception:
        # Module exists but its init needs runtime context (display, config...)
        # -- that is not a packaging gap.
        pass

if missing:
    print("ENV IMPORT CHECK FAILED -- these product imports are missing from "
          "the environment:")
    for name, where in missing:
        print(f"  {name}   (first imported in {where})")
    print("\nFix: add them to environment.yml (PyQt6.QtWebEngineWidgets: "
          "pip install --no-deps -r packaging/webengine-requirements.txt), "
          "then rebuild the env (--recreate / -Recreate if reusing one).")
    sys.exit(1)

print(f"env import check OK: {len(third)} distinct third-party imports "
      f"satisfied across {len(seen_files)} product files")
