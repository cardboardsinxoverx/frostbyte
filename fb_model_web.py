#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_model_web.py — the model page's chart pane, as a browser page.

WHY THIS AND NOT A QLabel
-------------------------
The Products view's model page showed each forecast hour as a scaled pixmap in
a QLabel. That is a picture of a chart: no zoom into the part of the country
you care about, no pan, no position under the cursor, and a visible hitch on
every hour change while the next PNG decoded. College of DuPage's pane does all
four, and reading a model run is exactly the task those four are for. Evan,
2026-09-16: "instead of displaying an image for the model outputs, I'd like to
display them like how college of dupage does. I guess that's in HTML."

NOT BAKED, AND DELIBERATELY NOT
-------------------------------
The other viewers in this app (Skew-T, meteogram, tracks, the globe) are baked:
frames inlined as data URIs, so the file travels. This one is not, and the
difference is the fan. A GFS run at a 3-hour step is 129 charts — inlining them
would be a hundred megabytes of base64 written every time you click a different
product, to display one hour. The frames are already on this machine, in the
preview scratch, so the page points at them with file:// URLs and the browser
decodes the ones it needs.

That also means the template is live: edit gui_web/model_viewer.html and the
next product click shows the change, with none of the re-bake dance a globe
page needs (see the globe notes in fb_mapwin).

Contract
--------
    import fb_model_web
    path = fb_model_web.emit(out_path, frames, product=..., model=...)
    # frames: [(hour, png path), ...] in hour order
"""

import json
import logging
import os

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "model_viewer.html")
PLACEHOLDER = "__FB_MODEL_DATA__"


def _read_geo(side):
    try:
        with open(side, "r", encoding="utf-8") as f:
            g = json.load(f)
    except (OSError, ValueError):
        return None
    if not (isinstance(g, dict) and g.get("axes_px") and g.get("extent")):
        return None
    return {"axes_px": g["axes_px"], "extent": g["extent"]}


def _geo(png_path):
    """The engine's georeference sidecar for one frame, or None.

    Written beside every chart as <name>.png.geo.json — the axes box inside
    the image and the lon/lat extent that box spans, which is exactly enough
    for a cursor readout and no more.

    A FAN FRAME HAS NO SIDECAR OF ITS OWN, and that is by design upstream: an
    --animate run moves its frames into anim_<run>/frame_NNN.png and leaves the
    sidecars in the real output dir under the names the stills would have had
    (see forecast_maps, "Sidecars go where they always landed"). So the fan's
    is looked up one directory out, by the product prefix the anim folder is
    named for — anim_fcst_gfs_mslp_<stamp> matches fcst_gfs_mslp_*.geo.json.

    That is exact rather than approximate: every hour of one fan is the same
    product over the same region, so they share an axes box and an extent, and
    any of that product's sidecars answers for all of them. Matching on the
    prefix is what keeps it from answering with a DIFFERENT product's
    projection, which would put the readout quietly in the wrong place.
    """
    path = str(png_path)
    g = _read_geo(path + ".geo.json")
    if g:
        return g
    folder = os.path.dirname(path)
    stem = os.path.basename(folder.rstrip(os.sep))
    if not stem.startswith("anim_"):
        return None
    # anim_fcst_gfs_mslp_20260916064035 -> fcst_gfs_mslp
    prefix = stem[len("anim_"):].rsplit("_", 1)[0]
    parent = os.path.dirname(folder)
    try:
        names = sorted(n for n in os.listdir(parent)
                       if n.startswith(prefix) and n.endswith(".geo.json"))
    except OSError:
        return None
    for n in names:
        g = _read_geo(os.path.join(parent, n))
        if g:
            return g
    return None


def payload(frames, product="", model="", region="", run="", empty=""):
    """The page's data: one entry per hour, each with where its PNG is."""
    out = []
    for hour, path in (frames or []):
        if not path or not os.path.exists(path):
            continue
        out.append({"h": int(hour),
                    "url": "file://" + os.path.abspath(path),
                    "geo": _geo(path)})
    return {"frames": out, "product": product, "model": model,
            "region": region, "run": run,
            "empty": empty or "No hour of this fan is built yet."}


def emit(out_path, frames, product="", model="", region="", run="", empty=""):
    """Write the viewer to `out_path` and return it (None if it cannot be
    written — the caller falls back to the pixmap pane, which is degraded
    rather than broken)."""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        fb_web_assets.bake(
            TEMPLATE, out_path,
            payload(frames, product, model, region, run, empty),
            placeholder=PLACEHOLDER)
        return out_path
    except Exception as e:                                   # noqa: BLE001
        logger.warning("model viewer: could not write %s (%s)", out_path, e)
        return None
