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

import base64
import io
import json
import logging
import math
import os
import re
from html import escape as html_escape

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

WEB_DIR = os.path.join(_BASE_DIR, "gui_web")

logger = logging.getLogger(__name__)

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


# --- the geometry layers, kept on disk between processes -------------------
# Every globe bake used to re-read the Natural Earth and Census shapefiles
# and re-simplify them: ~7 s of a lane (borders 1.7, roads 2.6, counties
# 1.7 s, measured 2026-10-01), paid by every globe build, storm globe and
# satellite globe, for strings that never change between two runs of the
# same code over the same files. The finished JS is kept under the cache,
# keyed by the code that made it: a change to a builder or to
# _lines_from_geoms is a new key, and a build that came back empty (a
# missing shapefile) is never kept, so the warning it logged stays honest.
# FB_WEB_ASSETS_MEMO=0 turns the disk half off.
ASSETS_MEMO_EPOCH = "2026-10-01"


def _memo_dir():
    try:
        import fb_paths
        return os.path.join(fb_paths.CACHE_DIR, "web_assets")
    except Exception:                                   # noqa: BLE001
        return os.path.join(_BASE_DIR, "cache", "web_assets")


def _memo_sig(build):
    import hashlib
    import inspect
    h = hashlib.blake2b(digest_size=8)
    h.update(ASSETS_MEMO_EPOCH.encode("utf-8"))
    for fn in (build, _lines_from_geoms):
        try:
            h.update(inspect.getsource(fn).encode("utf-8"))
        except (OSError, TypeError):
            h.update(getattr(fn, "__name__", "?").encode("utf-8"))
    return h.hexdigest()


def _disk_memo(name, build, min_bytes=2000):
    """`build()`'s JS string, from disk when this code already made it."""
    if os.environ.get("FB_WEB_ASSETS_MEMO", "") == "0":
        return build()
    path = os.path.join(_memo_dir(), "%s-%s.js" % (name, _memo_sig(build)))
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if len(text) >= min_bytes:
            return text
    except OSError:
        pass
    text = build()
    if len(text or "") >= min_bytes:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = "%s.%d.part" % (path, os.getpid())
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except OSError as e:
            logger.debug("web assets: could not keep %s (%s)", name, e)
    return text


_borders_memo = None


def _build_borders():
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
    return ("var BORDERS0 = "
            + json.dumps(b0, separators=(",", ":")) + ";"
            + "var BORDERS1 = "
            + json.dumps(b1, separators=(",", ":")) + ";")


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
    if _borders_memo is None:
        _borders_memo = _disk_memo("borders", _build_borders)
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
    if _lakes_memo is None:
        _lakes_memo = _disk_memo("lakes", _build_lakes)
    return _lakes_memo


def _build_lakes():
    import logging
    lakes = []
    try:
        lakes = _lines_from_geoms(_ne_geoms("physical", "lakes"), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("lakes_js: no lake geometry for the viewer "
                        "(%s) — the map ships without them", e)
    return "var LAKES = " + json.dumps(lakes, separators=(",", ":")) + ";"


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
    if _rivers_memo is None:
        _rivers_memo = _disk_memo("rivers", _build_rivers)
    return _rivers_memo


def _build_rivers():
    import logging
    rivers = []
    try:
        rivers = _lines_from_geoms(
            _ne_geoms("physical", "rivers_lake_centerlines"), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("rivers_js: no river geometry for the viewer "
                        "(%s) — the map ships without them", e)
    return "var RIVERS = " + json.dumps(rivers, separators=(",", ":")) + ";"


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
    if _counties_memo is None:
        _counties_memo = _disk_memo("counties", _build_counties)
    return _counties_memo


def _build_counties():
    import logging
    counties = []
    try:
        from metpy.plots import USCOUNTIES
        counties = _lines_from_geoms(
            USCOUNTIES.with_scale("500k").geometries(), 0.01, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("counties_js: no county geometry for the viewer "
                        "(%s) — the map ships without them", e)
    return ("var COUNTIES = "
            + json.dumps(counties, separators=(",", ":")) + ";")


_roads_memo = None


# The trunk tier: Natural Earth's own top scaleranks, plus everything it
# classes as a major highway / beltway / expressway whatever the rank.
ROAD_TRUNK_RANK = 5
_ROAD_SKIP_TYPES = ("Ferry Route", "Ferry, seasonal", "Track")


def _road_is_trunk(attrs):
    if attrs.get("type") in ("Major Highway", "Beltway"):
        return True
    if attrs.get("expressway") == 1:
        return True
    rank = attrs.get("scalerank")
    return isinstance(rank, (int, float)) and rank <= ROAD_TRUNK_RANK


def roads_js():
    """The road net as JS, in two tiers, same [[lons],[lats]] shape as COAST
    — Natural Earth 10m `roads`:

      var ROADS  = [...]   the TRUNKS: NE's scalerank 0-5, plus every road
                           classed Major Highway / Beltway / expressway
      var ROADS2 = [...]   the REST of the net (ferry routes and tracks
                           left out), at a coarser simplification

    The first cut shipped the major classes alone — the subset
    sat.draw_major_roads_intl draws on the international satellite sectors
    — on the argument that the full net is a gray mesh over the field. True
    at the zoom the viewer gates the layer to, and false about where those
    classes exist: "Major Highway" is a class Natural Earth assigned mostly
    in North America and Europe. The Middle East had 53 roads in it, South
    America 264, and a reader zoomed on Riyadh got a road layer that drew
    nothing (Evan: "make the road overlay global too"). NE's own scalerank
    is the worldwide judgement of what a map at a given scale shows, so the
    trunk tier is cut on that, and the rest ships as a second layer the
    viewer holds off to a tighter zoom and draws a weight lighter.

    On the wire: the trunks are about 20,000 polylines and 1.1 MB; the rest
    about 36,000 and 1.5 MB at 0.03°, against 3.9 MB for the whole net at
    the trunks' 0.01°. A road you zoom in on to find is still a road at
    three hundredths of a degree.

    US Interstates are NOT swapped in over CONUS the way the charts swap the
    TIGER file in. Natural Earth carries the Interstates in the trunk set,
    so the road you look for is on the map either way, and shipping a
    second national net to sharpen it would cost more than the whole layer.

    Never fatal: a missing shapefile cache yields two empty arrays and a
    logged warning — same degrade rule as borders_js."""
    global _roads_memo
    if _roads_memo is None:
        _roads_memo = _disk_memo("roads", _build_roads)
    return _roads_memo


def _build_roads():
    import logging
    trunks, rest = [], []
    try:
        import cartopy.io.shapereader as shpreader
        path = shpreader.natural_earth(resolution="10m", category="cultural",
                                       name="roads")
        keep_t, keep_r = [], []
        for r in shpreader.Reader(path).records():
            if r.geometry is None:
                continue
            if r.attributes.get("type") in _ROAD_SKIP_TYPES:
                continue
            (keep_t if _road_is_trunk(r.attributes) else keep_r).append(r.geometry)
        trunks = _lines_from_geoms(keep_t, 0.01, 2)
        rest = _lines_from_geoms(keep_r, 0.03, 2)
    except Exception as e:                                     # noqa: BLE001
        logging.warning("roads_js: no road geometry for the viewer (%s) — "
                        "the map ships without them", e)
    return ("var ROADS = "
            + json.dumps(trunks, separators=(",", ":")) + ";\n"
            + "var ROADS2 = "
            + json.dumps(rest, separators=(",", ":")) + ";")


_cities_memo = None


def city_rows():
    """Natural Earth 10m `populated_places` as rows the viewer labels from:
    [name, lon, lat, rank, pop, capital] — rank is NE's SCALERANK (0 = the
    places a world map names, 10 = the ones only a town map does), pop its
    POP_MAX, capital 1 for a national capital. Sorted by rank then by
    population, descending, so the viewer walks the list and stops at the
    first rank its zoom does not earn (meso_globe.html drawCities).

    Names are NE's plain NAME (with its diacritics), not the ASCII fold:
    the page is UTF-8 and São Paulo is spelled São Paulo."""
    import cartopy.io.shapereader as shpreader
    path = shpreader.natural_earth(resolution="10m", category="cultural",
                                   name="populated_places")
    rows = []
    for r in shpreader.Reader(path).records():
        a = r.attributes
        name = a.get("NAME") or a.get("NAMEASCII")
        if not name or r.geometry is None:
            continue
        lon, lat = r.geometry.x, r.geometry.y
        try:
            rank = int(a.get("SCALERANK", 10))
        except (TypeError, ValueError):
            rank = 10
        try:
            pop = int(a.get("POP_MAX") or 0)
        except (TypeError, ValueError):
            pop = 0
        # NE carries the odd doubled space ("Washington,  D.C.")
        name = " ".join(str(name).split())
        rows.append([name, round(float(lon), 2), round(float(lat), 2),
                     rank, pop, 1 if a.get("ADM0CAP") else 0])
    rows.sort(key=lambda c: (c[3], -c[4], c[0]))
    return rows


def cities_js():
    """The world's cities as JS `var CITIES = [...]` (see city_rows). About
    7,300 places and 260 KB on the wire — the whole set, with the viewer's
    rank gate deciding which of them a given zoom names.

    Never fatal: a missing shapefile cache yields an empty array and a
    logged warning — same degrade rule as borders_js."""
    global _cities_memo
    if _cities_memo is None:
        _cities_memo = _disk_memo("cities", _build_cities)
    return _cities_memo


def _build_cities():
    import logging
    rows = []
    try:
        rows = city_rows()
    except Exception as e:                                     # noqa: BLE001
        logging.warning("cities_js: no populated places for the viewer "
                        "(%s) — the map ships without them", e)
    return ("var CITIES = "
            + json.dumps(rows, separators=(",", ":")) + ";")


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
# The Sun's and the Moon's own surfaces.
#
# astro.py draws the poster's Sun and Moon from three real images in icons/:
# a cleaned AIA 171 A solar disc, the ARC-1 near-side lunar albedo chart, and
# a white-light totality photograph for the corona. The browser sky was
# drawing flat discs instead — a gold circle and a grey circle — which is the
# same drift fb_meso_web's header warns about, one step further out: not a
# hand-sampled colormap but a hand-drawn body.
#
# So the SAME files travel, read through astro's OWN module constants
# (SUN_TEXTURE_MAP, MOON_TEXTURE_MAP, CORONA_TEXTURE_MAP and their contrast /
# blend knobs). Swap the file astro draws from and the page follows; retune
# the contrast on the poster and the page retunes with it.
#
# They are resampled on the way out. The originals are 1200-4000 px square and
# the page never draws a disc wider than about 120, so full resolution would
# be several megabytes of base64 bought for nothing; DISC_TEX_PX is already an
# order of magnitude more texture than the biggest glyph can show.
#
# A missing or unreadable file is NOT an error here. astro.py's own loaders
# fall back to a procedural surface rather than take a run down, and the page
# has the same fallback — a smooth disc — so the rule is the same: log it and
# ship the page without it.
# ---------------------------------------------------------------------------
SKY_TEX_TOKEN = "__FB_SKY_TEX__"
DISC_TEX_PX = 512          # the Sun's disc and the Moon's near side, resampled
CORONA_TEX_PX = 512        # the totality photo, cropped square about its disc


def _png_data_uri(im):
    """A PIL image as a `data:image/png;base64,...` URI."""
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return ("data:image/png;base64,"
            + base64.b64encode(buf.getvalue()).decode("ascii"))


def _disc_tex(path, px=DISC_TEX_PX):
    """A square disc image as a greyscale data URI, or None."""
    if not path:
        return None
    try:
        from PIL import Image
        im = Image.open(path).convert("L")
        if max(im.size) > px:
            im = im.resize((px, px), Image.LANCZOS)
        elif im.size[0] != im.size[1]:
            im = im.resize((px, px), Image.LANCZOS)
        return _png_data_uri(im)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: disc texture not baked (%s): %s", path, e)
        return None


def _corona_tex(astro):
    """The totality photo, cropped square about its auto-calibrated disc and
    carrying its transparency in the alpha channel.

    astro samples the photo per-pixel with the disc centre and limb radius it
    found in the image itself; doing that in the page would mean shipping the
    calibration AND the sampler. Instead the crop is done here, so the page
    gets an image whose centre IS the disc centre and whose half-width is
    exactly CORONA_MAP_REACH disc radii — one `drawImage` scaled to the glyph.

    The round envelope, the background subtraction and the gamma go into the
    alpha channel at the same time, for the same reason: they are functions of
    radius alone once the crop is centred, so they are constants of the image
    rather than of the frame. What is deliberately NOT baked in is the Moon
    keep-out — the page draws the silhouette over the corona anyway, which is
    the same picture and one fewer thing to keep in step.

    Returns (data_uri, reach) or None."""
    try:
        import numpy as np
        from PIL import Image
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: corona not baked (%s)", e)
        return None
    try:
        # astro's loader is what does the calibration, and it caches. Reaching
        # for the private name is deliberate: the alternative is a second
        # implementation of the circle fit, which is exactly the drift this
        # module exists to prevent.
        cm = astro._load_corona_map()
        if cm is None:
            return None
        arr, ccx, ccy, limb = cm
        H, W = arr.shape[:2]
        if limb:
            cx0, cy0, scale = float(ccx), float(ccy), float(limb)
        else:
            scale = max(float(astro.CORONA_MAP_DISC_FRAC), 1e-3) * min(W, H) / 2.0
            cx0, cy0 = W / 2.0, H / 2.0
        reach = float(astro.CORONA_MAP_REACH)
        half = reach * scale
        n = CORONA_TEX_PX
        # Sample the crop straight onto the output grid (nearest is plenty:
        # astro has already downscaled the photo so its limb is ~320 px, and
        # the crop is about the same scale as the target).
        g = (np.arange(n) + 0.5) / n * 2.0 - 1.0           # -1 .. +1
        col = np.clip(np.round(cx0 + g[None, :] * half), 0, W - 1).astype(int)
        row = np.clip(np.round(cy0 - g[::-1][:, None] * half), 0, H - 1).astype(int)
        inb = (((cx0 + g[None, :] * half) >= 0) & ((cx0 + g[None, :] * half) < W)
               & ((cy0 - g[::-1][:, None] * half) >= 0)
               & ((cy0 - g[::-1][:, None] * half) < H))
        samp = np.asarray(arr, dtype=float)[row, col]
        rgb = samp[..., :3]
        if samp.shape[-1] == 4 and float(samp[..., 3].min()) < 0.999:
            a = samp[..., 3].copy()
        else:
            bg = float(astro.CORONA_MAP_BG)
            a = np.clip((rgb.max(-1) - bg) / max(1.0 - bg, 1e-3), 0.0, 1.0)
        a = a * inb
        # The round envelope, in disc radii, exactly as _corona_map writes it.
        R = np.hypot(g[None, :], g[::-1][:, None]) * reach
        a = a * np.clip((reach - R) / max(reach - 1.0, 1e-3), 0.0, 1.0)
        a = np.clip(float(astro.CORONA_MAP_BRIGHTNESS)
                    * (a ** max(float(astro.CORONA_MAP_GAMMA), 1e-3)), 0.0, 1.0)
        rgb = np.clip(rgb * float(astro.CORONA_MAP_BRIGHTNESS), 0.0, 1.0)
        # GREYSCALE + alpha, not RGB + alpha. A white-light corona is very
        # nearly neutral -- the photo's own channels agree to a few percent --
        # and the luminance the alpha was derived from is most of the colour
        # information anyway, so the third channel costs a quarter of a
        # megabyte of base64 to say what the first two already said. The page
        # tints it (for a low Sun) rather than reading a tint out of it.
        out = np.empty((n, n, 2), dtype=np.uint8)
        out[..., 0] = np.round(rgb.max(-1) * 255.0)
        out[..., 1] = np.round(a * 255.0)
        return _png_data_uri(Image.fromarray(out, "LA")), reach
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: corona not baked: %s", e)
        return None


def sky_textures_js():
    """The Sun's disc, the Moon's near side and a totality corona as a JS
    `var SKY_TEX = {...};` — the images astro.py draws the poster's glyphs
    from, with astro's own contrast and blend knobs riding along.

    Never raises: a texture that will not load leaves its key out and the page
    falls back to the smooth disc it drew before, which is what astro does."""
    tex = {}
    try:
        import astro
    except Exception as e:                                     # noqa: BLE001
        logger.warning("live sky: astro is not importable, so the Sun and "
                       "Moon ship untextured: %s", e)
        return "var SKY_TEX = {};"

    src = _disc_tex(getattr(astro, "SUN_TEXTURE_MAP", ""))
    if src:
        tex["sun"] = {
            "src": src,
            "blend": float(getattr(astro, "SUN_MAP_BLEND", 0.72)),
            "contrast": float(getattr(astro, "SUN_MAP_CONTRAST", 1.25)),
            "bright": float(getattr(astro, "SUN_MAP_BRIGHTNESS", 1.0)),
            "rot": float(getattr(astro, "SUN_MAP_ROT_DEG", 0.0)),
        }
    src = _disc_tex(getattr(astro, "MOON_TEXTURE_MAP", ""))
    # Only the orthographic near-side disc travels: an equirectangular map
    # would need the page to unproject every glyph pixel, and the bundled
    # chart is a disc. A configured equirectangular map is left on the poster.
    proj = str(getattr(astro, "MOON_MAP_PROJECTION", "orthographic")).lower()
    if src and proj.startswith("ortho"):
        tex["moon"] = {
            "src": src,
            "contrast": float(getattr(astro, "MOON_MAP_CONTRAST", 1.35)),
            "bright": float(getattr(astro, "MOON_MAP_BRIGHTNESS", 1.0)),
            "rot": float(getattr(astro, "MOON_MAP_ROT_DEG", 0.0)),
            "flip": bool(getattr(astro, "MOON_MAP_FLIP_LON", False)),
        }
    elif src:
        logger.info("live sky: MOON_MAP_PROJECTION is %r, so the Moon ships "
                    "untextured (the page samples a near-side disc)", proj)

    cor = _corona_tex(astro)
    if cor:
        tex["corona"] = {"src": cor[0], "reach": cor[1]}

    # The glyph's own scale rule, so the page cannot pick a different one:
    # a body's drawn radius follows its TRUE angular size about this
    # reference, which is what makes a total eclipse cover and an annular one
    # leave a ring.
    tex["refArcsec"] = float(getattr(astro, "GLYPH_REF_ARCSEC", 1920.0))
    tex["rim"] = float(getattr(astro, "ECLIPSE_RIM_STRENGTH", 0.85))
    # The horizon swell -- the big "moonset" Moon. A PERCEPTUAL effect and
    # astro says so in its own comment: the true angular size is very
    # slightly SMALLER down there, since the observer is one Earth radius
    # further away. It travels because a setting Sun that does not swell
    # looks wrong to anyone who has watched one, and because the amount is a
    # taste that has already been argued out once (0.35, not 1.0, which
    # doubled the disc and parked two ghost blobs on every night panel).
    # The FIRST-PERSON amplitude, not the poster's -- see astro's comment
    # where the two sit together. This page is a picture of standing outside,
    # and it draws nothing below the horizon, so it can afford the swell the
    # poster's crowded dome cannot.
    tex["horizonEnlarge"] = float(
        getattr(astro, "HORIZON_ENLARGE_FIRST_PERSON",
                getattr(astro, "HORIZON_ENLARGE", 0.35)))
    tex["horizonFadeDeg"] = float(
        getattr(astro, "HORIZON_ENLARGE_FADE_DEG", 32.0))
    return "var SKY_TEX = " + json.dumps(tex, separators=(",", ":")) + ";"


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


def _shell(template_path, placeholder, assets=None):
    """The template with every asset inlined and only the payload still to
    come, as (before, after) around the placeholder."""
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
    before, _sep, after = html.partition(placeholder)
    return before, after


def _write_aside(out_path, html):
    # Written aside and renamed into place. A globe page is ~20 MB, and a
    # build killed mid-write (app close, the build watchdog, an OOM kill) used
    # to leave a truncated page carrying the newest mtime -- the one Browse
    # opens, and one the rota then counted as fresh for 45 minutes. The temp
    # name ends in .tmp, so no *.html census ever picks up a half-written one.
    tmp = "%s.%d.tmp" % (out_path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(html)
        os.replace(tmp, out_path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def reskin(page_path, shell):
    """Give a page that is ALREADY BAKED the viewer this build ships, keeping
    its payload. True when the page was rewritten, False when it was already
    current or is not a page of this family.

    WHY THIS EXISTS. A baked page is the viewer and the data in one file, so
    every page in the cache goes on drawing the way the build that baked it
    drew. In the dev tree a viewer edit is patched into the cached pages by
    hand and nobody notices; an installed app that has just been upgraded has
    a cache full of the OLD build's viewer, and shows it until each page
    happens to be rebuilt. 0.5.1 moved the FrostByte mark out from under the
    colorbar and the installed app went on drawing it under the colorbar
    (Evan, 2026-09-19: "im getting sick of the installed app behaving
    differently").

    `shell` is _shell()'s (before, after), worked out once for a whole sweep:
    the inlined map data costs seconds to serialize and is the same for every
    page. The payload is carried across as the text it already is, never
    parsed, and the page keeps its <title> (stamped from its payload) and its
    mtime -- the freshness brakes read mtime, and a re-skinned page holds
    data exactly as old as it was a moment ago.

    A page a builder replaces while this is reading it is left alone: the
    builder's copy is newer in both senses."""
    before, after = shell
    tag = before[before.rindex("<script"):]
    st = os.stat(page_path)
    with open(page_path, "r", encoding="utf-8") as fh:
        old = fh.read()
    i = old.find(tag)
    if i < 0:
        return False
    i += len(tag)
    j = old.find("</script>", i)
    if j < 0:
        return False
    html = before + old[i:j] + after
    title = _TITLE_RE.search(old)
    if title:
        html = _TITLE_RE.sub(lambda _m: title.group(0), html, count=1)
    if html == old:
        return False
    now = os.stat(page_path)
    if (now.st_mtime_ns, now.st_size) != (st.st_mtime_ns, st.st_size):
        return False
    _write_aside(page_path, html)
    os.utime(page_path, ns=(st.st_atime_ns, st.st_mtime_ns))
    return True


def bake(template_path, out_path, payload, placeholder, assets=None):
    """Write `template_path` to `out_path` with the core assets and `payload`
    substituted in. `assets` is an optional {token: text} of extra inlines
    (the coastline, say). Returns out_path."""
    before, after = _shell(template_path, placeholder, assets)
    html = _stamp_title(before + payload_json(payload) + after, payload)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    _write_aside(out_path, html)
    return out_path
