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
from html import escape as html_escape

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


def _lines_from_geoms(geoms, tol, nd):
    """Polylines out of an iterable of shapely geometries, simplified and
    rounded for the wire — the one ring-extraction rule every Natural
    Earth / metpy layer this module bakes shares: a polygon contributes its
    exterior ring, a line contributes itself, anything else (rare on these
    datasets) is skipped. `tol` is a Douglas-Peucker tolerance in degrees,
    `nd` the decimal places coordinates round to afterward."""
    out = []
    for geom in geoms:
        g = geom.simplify(tol, preserve_topology=False) if tol else geom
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


def _ne_geoms(category, name):
    import cartopy.io.shapereader as shpreader
    path = shpreader.natural_earth(resolution="10m", category=category, name=name)
    return shpreader.Reader(path).geometries()


_borders_memo = None


def borders_js():
    """Political borders as JS: `var BORDERS0` (countries) and `BORDERS1`
    (states/provinces), same [[lons],[lats]] shape as COAST.

    Serialized from the SAME cartopy Natural Earth cache the charts draw
    their borders from — 10m admin-0 boundary lines and 10m admin-1
    polygons — at COAST's own fidelity policy (fb_pickmap_geo: "10m
    EVERYWHERE", rounded to 0.01°) rather than the coarser simplification
    this used to carry: states were 0.1°/1-decimal, blocky enough at a
    zoomed-in sector to read as noise instead of the state line it was.
    Countries ~410 KB, states ~4.6 MB — states cost more because there are
    thousands of admin-1 regions worldwide, not because either tier is
    simplified less carefully than the other. The admin-1 rings retrace
    coastlines the way the charts' STATES feature does; drawn under the
    coastline stroke, that reads as one line.

    Never fatal: a missing shapefile cache yields empty arrays and a logged
    warning, and the viewer draws a map with no borders rather than no map
    — the same degrade rule the stitch applies to a region."""
    global _borders_memo
    if _borders_memo is not None:
        return _borders_memo
    import logging

    b0, b1 = [], []
    try:
        b0 = _lines_from_geoms(
            _ne_geoms("cultural", "admin_0_boundary_lines_land"), 0.01, 2)
        b1 = _lines_from_geoms(
            _ne_geoms("cultural", "admin_1_states_provinces"), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("borders_js: no political borders for the viewer "
                        "(%s) — the map ships without them", e)
    _borders_memo = ("var BORDERS0 = "
                     + json.dumps(b0, separators=(",", ":")) + ";"
                     + "var BORDERS1 = "
                     + json.dumps(b1, separators=(",", ":")) + ";")
    return _borders_memo


_lakes_memo = None


def lakes_js():
    """Lake shorelines as JS `var LAKES = [...]`, same [[lons],[lats]] shape
    as COAST — Natural Earth 10m physical `lakes`, at COAST's own fidelity
    (0.01°, see borders_js). Left un-filtered by size or rank at bake time;
    the viewer's own zoom gate (meso_globe.html) is what keeps farm ponds
    off the world view, the same way it gates the political tiers.

    Never fatal: a missing shapefile cache yields an empty array and a
    logged warning, same degrade rule as borders_js."""
    global _lakes_memo
    if _lakes_memo is not None:
        return _lakes_memo
    import logging
    lakes = []
    try:
        lakes = _lines_from_geoms(_ne_geoms("physical", "lakes"), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("lakes_js: no lake geometry for the viewer "
                        "(%s) — the map ships without them", e)
    _lakes_memo = "var LAKES = " + json.dumps(lakes, separators=(",", ":")) + ";"
    return _lakes_memo


_rivers_memo = None


def rivers_js():
    """River centerlines as JS `var RIVERS = [...]` — Natural Earth 10m
    physical `rivers_lake_centerlines`, same shape, tier and un-filtered
    treatment as lakes_js. The viewer gates these to a tighter zoom than
    lakes: a river network is thousands of thin lines rather than a few
    hundred closed shapes, and weather_maps._draw_us_counties already
    learned that lesson for county meshes at continental scale ("even a
    promoted mesh turned the eastern US into texture") — same risk here.

    Never fatal: a missing shapefile cache yields an empty array and a
    logged warning, same degrade rule as borders_js."""
    global _rivers_memo
    if _rivers_memo is not None:
        return _rivers_memo
    import logging
    rivers = []
    try:
        rivers = _lines_from_geoms(
            _ne_geoms("physical", "rivers_lake_centerlines"), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("rivers_js: no river geometry for the viewer "
                        "(%s) — the map ships without them", e)
    _rivers_memo = "var RIVERS = " + json.dumps(rivers, separators=(",", ":")) + ";"
    return _rivers_memo


_counties_memo = None


def counties_js():
    """US county lines as JS `var COUNTIES = [...]` — the same Census
    shapefile (metpy's USCOUNTIES) weather_maps._draw_us_counties draws on
    the static charts, read at its finest '500k' tier. The globe has no
    span-tiered rescale the way the matplotlib charts do (coarser scale as
    the view widens); it ships one set and leans on the viewer's single
    zoom gate to hold it off until counties are "the subject" rather than
    texture — so the shipped set has to be the one that looks right at the
    tight zoom that earns it, not the one that looks right at every zoom.

    US-only, unlike every other layer here: Natural Earth has no worldwide
    admin-2 (county-equivalent) set, and the suite has never asked for one.

    Never fatal: no metpy, or a missing shapefile cache, is a viewer with
    no county layer rather than a failed bake — same degrade rule as
    borders_js."""
    global _counties_memo
    if _counties_memo is not None:
        return _counties_memo
    import logging
    counties = []
    try:
        from metpy.plots import USCOUNTIES
        counties = _lines_from_geoms(
            USCOUNTIES.with_scale("500k").geometries(), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("counties_js: no county geometry for the viewer "
                        "(%s) — the map ships without them", e)
    _counties_memo = ("var COUNTIES = "
                      + json.dumps(counties, separators=(",", ":")) + ";")
    return _counties_memo


_roads_memo = None


def roads_js():
    """Major roads as JS `var ROADS = [...]`, same [[lons],[lats]] shape as
    COAST — Natural Earth 10m `roads`, filtered to the MAJOR classes.

    The same subset sat.draw_major_roads_intl draws on the international
    satellite sectors: type Major Highway or Beltway, plus anything flagged
    expressway. That filter is the whole reason this layer is affordable —
    the full 10m road net is 56,600 polylines and about 3.9 MB on the wire,
    against 10,100 and 585 KB for the major classes, and at any zoom a globe
    is read at the difference between the two is a gray mesh over the field
    rather than the road you were looking for. The charts made the same call
    overseas years ago; this is that call, ported.

    US Interstates are NOT swapped in over CONUS the way the charts swap the
    TIGER file in. Natural Earth carries the Interstates in this same major
    set, so the road you look for is on the map either way, and shipping a
    second national net to sharpen it would cost more than the whole layer.

    Never fatal: a missing shapefile cache yields an empty array and a
    logged warning — same degrade rule as borders_js."""
    global _roads_memo
    if _roads_memo is not None:
        return _roads_memo
    import logging
    roads = []
    try:
        import cartopy.io.shapereader as shpreader
        path = shpreader.natural_earth(resolution="10m", category="cultural",
                                       name="roads")
        keep = [r.geometry for r in shpreader.Reader(path).records()
                if r.geometry is not None
                and (r.attributes.get("type") in ("Major Highway", "Beltway")
                     or r.attributes.get("expressway") == 1)]
        roads = _lines_from_geoms(keep, 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("roads_js: no road geometry for the viewer (%s) — "
                        "the map ships without them", e)
    _roads_memo = ("var ROADS = "
                   + json.dumps(roads, separators=(",", ":")) + ";")
    return _roads_memo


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


_TITLE_RE = re.compile(r"<title>.*?</title>", re.I | re.S)


def _stamp_title(html, payload):
    """Bake the payload's own title into the <title> tag.

    Every viewer template ships the same generic title for its whole family
    ("FrostByte — Interactive Track Map"), and the pages then set the real
    one at RUNTIME from meta.title. That is fine for a browser tab and no
    use at all to anything reading the FILE: the GUI's job card offers one
    button per emitted viewer, and with seventeen of them off a basin run —
    every storm times every product — a row of identical buttons is a row of
    identical buttons. The identity is already in the payload; this puts it
    somewhere the first 8 KB of the file can answer for.

    Best-effort by design. A template with no <title> is left alone, and so
    is a payload with no meta.title, because a viewer that cannot be named
    is still a viewer worth writing."""
    try:
        title = ((payload or {}).get("meta") or {}).get("title")
    except AttributeError:
        return html
    if not title or "<title>" not in html.lower():
        return html
    safe = html_escape(str(title), quote=False)
    # A replacement string is not a literal to re.sub: a storm name carrying a
    # backslash would otherwise be read as a group reference.
    return _TITLE_RE.sub(
        lambda _m: "<title>FrostByte — " + safe + "</title>", html, count=1)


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
    html = _stamp_title(html, payload)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out_path
