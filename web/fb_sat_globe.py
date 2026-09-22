#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_sat_globe.py — the Satellite & Radar tab's globe, as a page.

The mesoanalysis globe's idea, applied to the imagery tab: one spinnable,
zoomable earth instead of a rack of flat sector maps, with the live sky
draped on it and refreshed on its own clock.

What this module builds is deliberately almost NOTHING: the page is the
same viewer every globe flies (gui_web/meso_globe.html, baked
self-contained by fb_meso_web/fb_web_assets), carrying no analysis tiles
at all — just the relief base, the coastlines and borders, and the theme.
Everything the tab is FOR arrives on the overlay wire instead:
fb_globe_overlays builds the full-color imagery mosaic (sat_mode
"imagery"), the radar sheets and the NWS hazards in a subprocess, and the
panel pushes the bundle into the live page through window.FB_OVERLAY.

That split is the whole design, inherited from the mesoanalysis globe and
even more true here: satellite is a new frame every ten minutes and radar
every two, so NOTHING worth looking at belongs baked into the page. The
page is chrome; the sky is live. It also makes the page effectively
static — built once in a second or two, reused across sessions, rebuilt
only when the viewer template itself has moved.

    python fb_sat_globe.py <out_dir>       # prints GLOBE_READY <path>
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
import sys
from datetime import datetime, timezone

import fb_meso_web
import fb_web_assets

logger = logging.getLogger(__name__)

BASENAME = "satrad_globe"
# One globe serves both the Satellite and the Radar pages, so one shelf.
SKETCH_KEY = "satrad"


def build_payload():
    """The whole page as one wire payload: chrome, no weather.

    No tiles, no storms — the viewer opens orthographic on the relief base
    (bare_relief: bare ocean is the ANSWER here, exactly as it is for the
    storm globe, not a gap in an analysis) and waits for the overlay wire.
    """
    meta = {
        "title": "Satellite & Radar — Live",
        "source": ("CIRA SLIDER · NOAA STAR · EUMETView · RainViewer · "
                   "NOAA MRMS · NWS hazards, on the live overlay wire"),
        "valid": datetime.now(timezone.utc).strftime("%d %b %Y %H%MZ"),
        "bare_relief": True,
        # This globe's own sketch shelf. Every globe page shares one
        # file:// localStorage, and without it the pencil marks drawn here
        # replaced the Mesoanalysis globe's on its next reload (see _skKey
        # in meso_globe.html).
        "sketch_key": SKETCH_KEY,
    }
    try:
        import fb_meso_global
        meta = fb_meso_global._relief_meta(meta)
    except Exception as e:                                     # noqa: BLE001
        logger.info("sat globe: terrain base unavailable (%s)", e)
    return fb_web_assets.clean({
        "meta": meta,
        "theme": fb_meso_web.theme(),
        "tiles": [],
    })


def emit(out_dir, basename=BASENAME):
    """Write `<out_dir>/<basename>.html` and return the path."""
    os.makedirs(out_dir, exist_ok=True)
    return fb_meso_web.write_viewer(
        build_payload(), os.path.join(out_dir, basename + ".html"))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print("GLOBE_READY " + emit(sys.argv[1]), flush=True)
