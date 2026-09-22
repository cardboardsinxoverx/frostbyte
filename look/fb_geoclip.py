"""The base map's shapes, kept: between processes, and between draws.

Measured 2026-09-20 inside a real Southeast sector chart (17.8 s of CPU with
every download already on disk), by timing each cartopy feature's draw:

    county lines (MetPy)     6.7 s
    ocean + land fills       2.4 s
    state lines              1.1 s
    coastline, borders       0.4 s

...in every process, which is every analysis chart and the first frame of
every block of a forecast fan.

THE FILLS. At 10 m the land under a Southeast frame is all of North America,
one polygon of 436,000 vertices, and the ocean one of 103,000; cartopy reads
the whole shapefile and keeps every polygon that TOUCHES the frame, to paint a
rectangle of it. Here they are cut to the frame (plus a margin no view
reaches) and the cut is kept on disk, keyed by the frame. A cut polygon fills
the same pixels the whole one did -- the new edges lie outside the view -- and
it is a few thousand vertices instead of half a million: 2.4 s -> 0.03 s.

ONLY THE FILLS ARE CUT. A line feature drawn dotted or dashed (borders,
states, counties) takes its dash phase from where its path starts, and cutting
it would move every dot. Those layers are KEPT WHOLE instead (`kept`): the
shapes that touch the frame, as they are, on disk and -- the part that
mattered -- as the SAME OBJECTS on every draw. cartopy remembers a projected
path against the identity of the geometry it came from. Its own Natural Earth
features hand back the same objects each time; MetPy's county feature reads
its shapefile again on every call and hands back new ones, so the memory never
hit: 1,275 counties read, projected and turned into paths on each of a
figure's three draws, for each of the two county layers -- 6.7 s of a 17.8 s
chart, the largest single thing in it.

Anything that goes wrong here (no shapely clip, a cache that cannot be
written, a frame that wraps the dateline) hands back cartopy's own answer.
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
import hashlib
import logging
import os
import struct

import cartopy.feature as cfeature

try:
    from fb_paths import CACHE_DIR as _CACHE_DIR
except Exception:                                   # standalone/dev fallback
    _CACHE_DIR = os.path.join(_fb_sources.ROOT,
                              "cache")

CACHE_ROOT = os.path.join(_CACHE_DIR, "geoclip")
MARGIN_FRAC = 0.05          # of the frame's span, each side
MARGIN_MIN_DEG = 0.5
# A frame this wide is a hemisphere or a planet: nothing to cut away, and its
# lon/lat box is where dateline and pole cases live.
MAX_LON_SPAN = 200.0
MAX_LAT_SPAN = 120.0
ENABLED = os.environ.get("FB_GEOCLIP", "1").strip().lower() not in (
    "0", "off", "no", "false")
_MAGIC = b"FBGC1\n"


def _source_stamp(name, scale, category="physical"):
    """Size and mtime of the shapefile the cut was made from, so a refreshed
    Natural Earth download is cut again. A feature that is not Natural
    Earth's (`category` None: MetPy's counties) is stamped with the package
    version that ships its shapes."""
    try:
        if category is None:
            import metpy
            return f"metpy-{metpy.__version__}"
        from cartopy.io import shapereader
        p = shapereader.natural_earth(resolution=scale, category=category,
                                      name=name)
        st = os.stat(p)
        return f"{st.st_size}:{int(st.st_mtime)}"
    except Exception:
        return "?"


def _path(name, scale, key, stamp):
    h = hashlib.sha1(repr((name, scale, key, stamp, MARGIN_FRAC,
                           MARGIN_MIN_DEG)).encode()).hexdigest()[:16]
    return os.path.join(CACHE_ROOT, f"{name}_{scale}_{h}.wkb")


def _load(path):
    import shapely
    with open(path, "rb") as f:
        raw = f.read()
    if not raw.startswith(_MAGIC):
        raise ValueError("not a geoclip file")
    out, i = [], len(_MAGIC)
    while i < len(raw):
        (n,) = struct.unpack_from("<I", raw, i)
        i += 4
        out.append(shapely.from_wkb(raw[i:i + n]))
        i += n
    return out


def _store(path, geoms):
    import shapely
    tmp = f"{path}.part-{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(_MAGIC)
            for g in geoms:
                b = shapely.to_wkb(g)
                f.write(struct.pack("<I", len(b)))
                f.write(b)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _polygons_of(g):
    """The polygonal part of a clip result (a cut can leave stray lines and
    points where a coast only touches the box)."""
    if g is None or g.is_empty:
        return []
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return [g]
    if g.geom_type == "GeometryCollection":
        out = []
        for part in g.geoms:
            out.extend(_polygons_of(part))
        return out
    return []


def _cut(geoms, box):
    import shapely
    from shapely.geometry import box as _box
    x0, y0, x1, y1 = box
    rect = _box(x0, y0, x1, y1)
    out = []
    for g in geoms:
        try:
            c = shapely.clip_by_rect(g, x0, y0, x1, y1)
            if c.is_empty and g.intersects(rect):
                raise ValueError("empty clip of a polygon that is in frame")
        except Exception:
            try:
                c = g.buffer(0).intersection(rect)
            except Exception:
                out.append(g)           # uncut is slow, never wrong
                continue
        out.extend(_polygons_of(c))
    return out


class KeptFeature(cfeature.Feature):
    """A feature whose intersecting_geometries() are kept: on disk between
    processes, and as the same objects between draws. With `clip` they are
    also cut to the frame (fills only -- see the module note). Draws exactly
    as the feature it wraps: same CRS, same default style."""

    def __init__(self, base, name, scale, clip=True, category="physical"):
        super().__init__(base.crs, **base.kwargs)
        self._base, self._name, self._scale = base, name, scale
        self._clip, self._category = bool(clip), category
        self._memo = {}

    def geometries(self):
        return self._base.geometries()

    def intersecting_geometries(self, extent):
        try:
            key = self._key(extent)
        except Exception:
            key = None
        if key is None:
            return self._base.intersecting_geometries(extent)
        # The SAME objects on every draw of this figure: cartopy keeps the
        # projected path against the geometry's identity.
        if key not in self._memo:
            try:
                self._memo[key] = self._cut_for(key, extent)
            except Exception as e:
                logging.debug(f"geoclip: {self._name} not cut ({e}).")
                return self._base.intersecting_geometries(extent)
        return iter(self._memo[key])

    @staticmethod
    def _key(extent):
        if not ENABLED or extent is None:
            return None
        x0, x1, y0, y1 = (float(v) for v in extent)
        if not all(v == v and abs(v) < 1e6 for v in (x0, x1, y0, y1)):
            return None
        if not (x0 < x1 and y0 < y1) or x0 < -180.0 or x1 > 180.0:
            return None
        if x1 - x0 > MAX_LON_SPAN or y1 - y0 > MAX_LAT_SPAN:
            return None
        return tuple(round(v, 3) for v in (x0, x1, y0, y1))

    def _cut_for(self, key, extent):
        path = _path(self._name + ("" if self._clip else "-whole"),
                     self._scale, key,
                     _source_stamp(self._name, self._scale, self._category))
        if os.path.exists(path):
            try:
                return _load(path)
            except Exception as e:
                logging.debug(f"geoclip: unreadable cut {path} ({e}).")
        x0, x1, y0, y1 = key
        mx = max(MARGIN_MIN_DEG, (x1 - x0) * MARGIN_FRAC)
        my = max(MARGIN_MIN_DEG, (y1 - y0) * MARGIN_FRAC)
        box = (max(-180.0, x0 - mx), max(-90.0, y0 - my),
               min(180.0, x1 + mx), min(90.0, y1 + my))
        geoms = list(self._base.intersecting_geometries(extent))
        if self._clip:
            geoms = _cut(geoms, box)
        _store(path, geoms)
        return geoms


_FEATURES = {}


def fill(name, scale):
    """cfeature.LAND / OCEAN at `scale` ('10m', '50m', '110m'; None is
    cartopy's default), cut to whatever frame draws it. `name` is 'land' or
    'ocean'."""
    base = {"land": cfeature.LAND, "ocean": cfeature.OCEAN}[name]
    if scale:
        base = base.with_scale(scale)
    if not ENABLED:
        return base
    k = (name, scale)
    if k not in _FEATURES:
        _FEATURES[k] = KeptFeature(base, name, scale or base.scale)
    return _FEATURES[k]


def kept(base, name, scale, category="cultural"):
    """`base` (any cartopy feature), kept WHOLE: no cutting, so a dotted or
    dashed line keeps its dots where they were. `category` is the Natural
    Earth folder the shapefile lives in, or None for a feature from
    elsewhere (MetPy's counties)."""
    if not ENABLED or base is None:
        return base
    k = ("whole", name, scale)
    if k not in _FEATURES:
        _FEATURES[k] = KeptFeature(base, name, scale or "", clip=False,
                                   category=category)
    return _FEATURES[k]
