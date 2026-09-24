#!/usr/bin/env python3
"""Build the globe pages that SHIP WITH THE INSTALLER, into seed/globe/.

WHY THIS EXISTS. A globe is a page the app builds, and a first launch has
none: a fresh install's output tree has no globe/ folder at all. So the
Mesoanalysis tab opened on an empty pane and the Tropical tab on a blank
rectangle, for the several minutes the first blend takes -- which is exactly
what Evan kept asking not to happen ("this stuff should be loaded when the
splash screen finishes").

The app cannot build one during the splash: the blend is minutes of fetching,
not seconds. So one is built HERE, at release time, and shipped. On a first
launch both tabs open on a real map immediately; the ordinary refresh timers
notice it is stale and replace it with a live build within the minute.

WHAT THE SEED IS FOR, AND WHAT IT IS NOT. It is a picture of the sky on the
day the installer was cut. It is NOT current weather, and the app says so on
the status line for as long as it is on screen (see _seed_globe_path and the
"shipped sample" notice). The page's own header carries the valid time it was
built for, so a seeded map is self-dating on its face as well.

WHAT A SEED WEIGHS. About 24 MB for the meso page and 22 MB for the storm
globe (measured on the September 2026 bake), so some 45 MB of every
installer. The terrain is NOT the bulk any more. A map that lives for two
minutes does not need 6 km terrain, so FB_RELIEF_PX (RELIEF_PX below) drops
the seed's relief to the 2048x1024 base -- about half a megabyte of base64
instead of the 4.1 MB the shipping resolution costs -- and the live rebuild
brings the full-resolution ground with it. Turning that knob further moves
next to nothing. The weight is what every live page carries too:
  * the vector layers, inlined at full 10m fidelity -- borders, coastlines,
    roads, counties, rivers, lakes and cities, about 16 MB together;
  * the data payload with its baked overlays, about 7 MB on the meso page
    and 5 MB on the storm globe.
There is no seed-only switch for either, so the size is accepted as it is.
A smaller seed would need a lower-fidelity copy of the vector layers made
just for it.

USAGE (from the repo root, in the dev env):

    .venv-1/bin/python3 packaging/make_seed_globes.py            # both
    .venv-1/bin/python3 packaging/make_seed_globes.py --meso     # just the one
    .venv-1/bin/python3 packaging/make_seed_globes.py --storm

Re-run it when the viewer template changes in a way an old page cannot
answer -- the pages inline the template, so a seed built against an older
gui_web/meso_globe.html is a stale VIEWER, not just stale weather. Commit
what it writes; git archive is what puts it in the installers.
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SEED = os.path.join(REPO, "seed", "globe")
if REPO not in sys.path:
    sys.path.insert(0, REPO)
import fb_sources                              # noqa: E402  (REPO is on the path)
fb_sources.install()                           # ...now the source folders are too

# The landing product. MesoPanel opens on the checked parameter, which is the
# 300 mb jet -- "where a synoptic look starts" -- so that is the one page that
# turns a blank first launch into a drawn one.
MESO_PRODUCT = "wind300"

# The seed's terrain. See the module docstring: about half a megabyte instead
# of four, for a map that is replaced within the minute.
RELIEF_PX = "2048x1024"


def _log(msg):
    print(f"[seed] {msg}", flush=True)


def build_meso():
    """The Mesoanalysis tab's landing globe -> seed/globe/global_300mb.html."""
    os.environ["FB_RELIEF_PX"] = RELIEF_PX
    import fb_meso_global

    t0 = time.time()
    _log(f"blending {MESO_PRODUCT} (relief {RELIEF_PX})…")
    path = fb_meso_global.emit_for(SEED, MESO_PRODUCT)
    if not path or not os.path.exists(path):
        raise SystemExit("[seed] the meso blend produced no page")
    # emit_for names the file itself; keep whatever it chose, because the
    # app's lookup matches on that stem (global_<level>mb).
    _log(f"wrote {os.path.relpath(path, REPO)} "
         f"({os.path.getsize(path) / 1e6:.1f} MB, {time.time() - t0:.0f} s)")
    return path


def build_storm():
    """The Tropical tab's map -> seed/globe/storm_globe.html.

    Its own script, in its own process, exactly as the app runs it: the
    builder prints GLOBE_READY when the storms are on a page and GLOBE_FULL
    when the environment fields have been folded in. We wait for the full
    one -- a seed with no ocean underneath it is half the point.
    """
    import fb_storm_globe

    script = os.path.abspath(fb_storm_globe.__file__)
    t0 = time.time()
    _log("building the storm globe (this fetches two advisory feeds and a grib)…")
    env = dict(os.environ, FB_RELIEF_PX=RELIEF_PX)
    proc = subprocess.run([sys.executable, script, SEED], env=env,
                          capture_output=True, text=True, timeout=3600)
    for line in (proc.stdout or "").splitlines()[-12:]:
        _log(f"  {line}")
    out = os.path.join(SEED, "storm_globe.html")
    if proc.returncode != 0 or not os.path.exists(out):
        raise SystemExit(f"[seed] the storm globe build failed "
                         f"(exit {proc.returncode})")
    _log(f"wrote {os.path.relpath(out, REPO)} "
         f"({os.path.getsize(out) / 1e6:.1f} MB, {time.time() - t0:.0f} s)")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--meso", action="store_true", help="only the meso globe")
    ap.add_argument("--storm", action="store_true", help="only the storm globe")
    a = ap.parse_args()
    both = not (a.meso or a.storm)
    os.makedirs(SEED, exist_ok=True)
    if a.meso or both:
        build_meso()
    if a.storm or both:
        build_storm()
    _log("done — commit seed/globe/, and git archive ships it")


if __name__ == "__main__":
    main()
