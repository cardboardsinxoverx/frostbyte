#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Bake-time asset inlining for FrostByte's browser-side viewers.

Why this exists
---------------
The interactive viewers (Skew-T, meteogram/plume, tracks) are emitted as ONE
self-contained HTML file each: no sidecar JSON, no stylesheet next to it, no
CDN. That is not neatness — it is the product requirement. A forecaster mails
the file, drops it on a thumb drive, or opens it on a box with no route to the
internet, and it has to draw. test_skewt_web.py pins the rule by asserting no
`http://` survives into the output.

Self-contained conflicts with "don't write the axis code five times", so the
shared parts live in gui_web/fb_core.{css,js} and get INLINED here at write
time. The templates in gui_web/ carry placeholder tokens and are therefore not
viewable on their own — the template is not the product, the emitted file is.

Coastline geometry
------------------
`coastline_js()` serializes fb_pickmap_geo.COAST rather than keeping a second
copy. Same reasoning sector_map.py gives for AST-extracting its sector boxes
out of sat.py: one edit to the geometry moves everything that draws it, and two
copies of a 57 KB polyline set drift silently. It used to be lifted out of
gui_web/region_picker.html with a regex; that page is a QWidget now
(fb_pickmap.py) and its outlines live in fb_pickmap_geo, so the one copy simply
moved -- from a JS literal inside a page to a Python module both drawers
import.

Contract
--------
    import fb_web_assets
    fb_web_assets.bake(template_path, out_path, payload,
                       placeholder="__FB_TRACK_DATA__",
                       assets={"__FB_COAST_JS__": fb_web_assets.coastline_js()})
"""

import json
import math
import os
import re

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))

WEB_DIR = os.path.join(_BASE_DIR, "gui_web")

CORE_CSS_TOKEN = "__FB_CORE_CSS__"
CORE_JS_TOKEN = "__FB_CORE_JS__"

_cache = {}


def _read(name):
    """Read an asset out of gui_web/, cached — a batch run emits one viewer per
    product and re-reading the core for each is pure syscall."""
    if name not in _cache:
        with open(os.path.join(WEB_DIR, name), "r", encoding="utf-8") as fh:
            _cache[name] = fh.read()
    return _cache[name]


def core_css():
    return _read("fb_core.css")


def core_js():
    return _read("fb_core.js")


_borders_memo = None


def borders_js():
    """Political borders as JS: `var BORDERS0` (countries) and `BORDERS1`
    (states/provinces), same [[lons],[lats]] shape as COAST.

    Serialized from the SAME cartopy Natural Earth cache the charts draw
    their borders from — 10m admin-0 boundary lines and 10m admin-1
    polygons — simplified for the wire: countries at 0.02° with 2-decimal
    points (~330 KB), states at 0.1° with 1-decimal points, because the
    viewer only shows them zoomed in past the point that tolerance matters.
    The admin-1 rings retrace coastlines the way the charts' STATES feature
    does; drawn under the coastline stroke, that reads as one line.

    Never fatal: a missing shapefile cache yields empty arrays and a logged
    warning, and the viewer draws a map with no borders rather than no map
    — the same degrade rule the stitch applies to a region."""
    global _borders_memo
    if _borders_memo is not None:
        return _borders_memo
    import logging

    def lines_from(name, tol, nd):
        import cartopy.io.shapereader as shpreader
        path = shpreader.natural_earth(resolution="10m",
                                       category="cultural", name=name)
        out = []
        for geom in shpreader.Reader(path).geometries():
            g = geom.simplify(tol, preserve_topology=False)
            for p in getattr(g, "geoms", [g]):
                if p.geom_type == "Polygon":
                    rings = [p.exterior]
                elif p.geom_type == "LineString":
                    rings = [p]
                else:
                    continue
                for r in rings:
                    xs, ys = r.xy
                    if len(xs) >= 2:
                        out.append([[round(x, nd) for x in xs],
                                    [round(y, nd) for y in ys]])
        return out

    b0, b1 = [], []
    try:
        b0 = lines_from("admin_0_boundary_lines_land", 0.02, 2)
        b1 = lines_from("admin_1_states_provinces", 0.1, 1)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("borders_js: no political borders for the viewer "
                        "(%s) — the map ships without them", e)
    _borders_memo = ("var BORDERS0 = "
                     + json.dumps(b0, separators=(",", ":")) + ";"
                     + "var BORDERS1 = "
                     + json.dumps(b1, separators=(",", ":")) + ";")
    return _borders_memo


def coastline_js():
    """The world coastline polylines as a JS `var COAST = [...];` statement,
    serialized from fb_pickmap_geo — the same outlines the Qt picker maps draw.

    Shape is [[[lons...], [lats...]], ...] in plain degrees — an equirectangular
    draw is a straight lon->x, lat->y, which is all the track viewer's frame
    needs. Raises if the geometry is missing rather than emitting a viewer with
    no geography, because a track map with no coastline is not obviously broken
    on screen — it just looks like a bad projection."""
    try:
        import fb_pickmap_geo
    except Exception as e:                                     # noqa: BLE001
        raise ValueError("fb_pickmap_geo is not importable, so there is no "
                         "coastline to bake into the viewer: %s" % e)
    coast = getattr(fb_pickmap_geo, "COAST", None)
    if not coast:
        raise ValueError("fb_pickmap_geo.COAST is empty — "
                         "fb_web_assets.coastline_js() reads the geometry from there")
    return "var COAST = " + json.dumps(
        [[list(lons), list(lats)] for lons, lats in coast],
        separators=(",", ":")) + ";"


# ---------------------------------------------------------------------------
# Payload sanitizers — shared by every emitter.
#
# JSON has no NaN, and a weather product hands one over from everywhere: a site
# missing from the STATIONS table has a NaN latitude, a member that never
# posted is an all-NaN row, SHARPpy flags a missing level with -9999.0 and a
# failed one with a MaskedConstant. These are the guards fb_skewt_web grew the
# hard way (see test_skewt_web.py) — every viewer needs the same ones, so they
# live here rather than in whichever module needed them first.
# ---------------------------------------------------------------------------
def num(val, nd=2):
    """A finite float rounded for the wire, or None. Accepts pint Quantities,
    numpy scalars, masked constants and SHARPpy's -9999.0 missing flag."""
    try:
        val = getattr(val, "magnitude", val)
        # A MaskedConstant converts to NaN but warns on the way, and this
        # module stays numpy-free — the mask attribute is the tell either way.
        mask = getattr(val, "mask", None)
        if mask is not None and mask is not False and bool(mask):
            return None
        val = float(val)
    except Exception:
        return None
    if not math.isfinite(val) or val == -9999.0:
        return None
    return round(val, nd)


def col(seq, nd=2):
    """A whole column of values, sanitized. Columnar (not row-per-sample) keeps
    the baked JSON roughly a third the size on a long series."""
    return [num(v, nd) for v in (seq if seq is not None else [])]


def clean(obj):
    """Walk a payload and turn every non-finite float into None. One recursive
    pass beats guarding each field — the first NaN that broke the Skew-T export
    came from a metadata field nobody thought to sanitize."""
    if isinstance(obj, float):
        return None if not math.isfinite(obj) else obj
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    return obj


def _guard(text, what):
    """A `</script>` inside inlined JS or CSS would end the block early and
    dump the rest of the file into the page as markup. Nothing we ship does
    this; the check is here so a future edit fails at bake time instead of
    producing a page that renders as garbage."""
    if re.search(r"</\s*script", text, re.I):
        raise ValueError(f"{what} contains a closing script tag; it cannot be inlined")
    return text


def payload_json(payload):
    """A payload as a JSON blob safe to sit inside a <script type=
    "application/json"> block. Mirrors fb_skewt_web.write_viewer's escaping:
    json.dumps leaves the forward slash alone, so `</script>` in a station
    name or a storm name would otherwise close the block."""
    return json.dumps(clean(payload), allow_nan=False).replace("</", "<\\/")


def bake(template_path, out_path, payload, placeholder, assets=None):
    """Write `template_path` to `out_path` with the core assets and `payload`
    substituted in. `assets` is an optional {token: text} of extra inlines
    (the coastline, say). Returns out_path."""
    with open(template_path, "r", encoding="utf-8") as fh:
        html = fh.read()

    subs = {CORE_CSS_TOKEN: _guard(core_css(), "fb_core.css"),
            CORE_JS_TOKEN: _guard(core_js(), "fb_core.js")}
    for tok, text in (assets or {}).items():
        subs[tok] = _guard(text, tok)

    for tok, text in subs.items():
        if tok not in html:
            raise ValueError(f"{template_path} has no {tok} placeholder")
        html = html.replace(tok, text)

    if placeholder not in html:
        raise ValueError(f"{template_path} has no {placeholder} placeholder")
    html = html.replace(placeholder, payload_json(payload))

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out_path
