"""Free-text location -> GeoJSON geometry.

Canonical copy for both bathymetry frontends: the FrostByte product
(bathymetry_maps.py) and the standalone browser tool in `bathy/`, which imports
this module rather than keeping its own. See fb_bathy_sources for why.

The whole point of this module: there is exactly ONE place in the app that
understands coordinate notations, place names, and file formats. Everything
downstream (depth lookup, profiles, area stats) speaks GeoJSON only.

Internal convention is RFC 7946: coordinates are [lon, lat], degrees, WGS84.
Human-facing text is lat-then-lon, because that is what people type. Mixing
those two orders is the single most common bug in geospatial code, so every
conversion between them is explicit and commented.

Parse stages, tried in order:
    1. raw GeoJSON pasted in
    2. prefixed forms      bbox: utm: plus: mgrs:
    3. file reference      @track.gpx  @area.geojson  @points.csv  @route.kml
    4. coordinate pair     DD / DDM / DMS, signs or hemisphere letters
    5. plus code (Open Location Code), unprefixed
    6. gazetteer lookup    Marine Regions, then Nominatim  (network)

Ambiguous input is never silently resolved. It comes back with `candidates`
populated so the caller can ask.
"""

from __future__ import annotations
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

import csv
import io
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict

# --------------------------------------------------------------------------
# result type
# --------------------------------------------------------------------------

KIND_POINT = "point"
KIND_LINE = "line"
KIND_AREA = "area"


@dataclass
class Resolved:
    """A parsed location, normalised."""

    kind: str  # KIND_POINT | KIND_LINE | KIND_AREA
    geometry: dict  # GeoJSON geometry, [lon, lat] order
    label: str  # human-readable echo, lat-then-lon
    how: str  # which stage matched, for the UI to show
    warnings: list = field(default_factory=list)
    candidates: list = field(default_factory=list)  # list[dict] alternatives

    def as_dict(self) -> dict:
        d = asdict(self)
        return d


class LocationError(ValueError):
    """Raised when input cannot be parsed at all."""


# --------------------------------------------------------------------------
# formatting helpers
# --------------------------------------------------------------------------


def fmt_lat(lat: float) -> str:
    h = "N" if lat >= 0 else "S"
    return f"{abs(lat):.4f}°{h}"


def fmt_lon(lon: float) -> str:
    h = "E" if lon >= 0 else "W"
    return f"{abs(lon):.4f}°{h}"


def fmt_point(lat: float, lon: float) -> str:
    return f"{fmt_lat(lat)}, {fmt_lon(lon)}"


def _point(lat: float, lon: float, how: str, warnings=None, label=None) -> Resolved:
    """Build a point Resolved. Note the [lon, lat] flip into GeoJSON."""
    return Resolved(
        kind=KIND_POINT,
        geometry={"type": "Point", "coordinates": [lon, lat]},
        label=label or fmt_point(lat, lon),
        how=how,
        warnings=list(warnings or []),
    )


# --------------------------------------------------------------------------
# stage 4: coordinate pairs
# --------------------------------------------------------------------------

_NUM = r"[-+]?\d+(?:\.\d+)?"

# Unicode and word forms of degree/minute/second markers -> plain space.
_SYMBOLS = re.compile(
    r"[°º∘′″’”'\"]|"
    r"\b(?:deg(?:rees?)?|min(?:utes?)?|sec(?:onds?)?)\b",
    re.I,
)


def _clean(text: str) -> str:
    t = _SYMBOLS.sub(" ", text.strip())
    t = t.upper()
    # Keep only things that can appear in a coordinate.
    t = re.sub(r"[^0-9NSEW+\-./, ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _component(text: str) -> tuple[float, str | None]:
    """'33 30.5 N' -> (33.508333, 'N'). Sign from a leading -, or from hemisphere."""
    t = text.strip()
    hemi = None
    m = re.search(r"[NSEW]", t)
    if m:
        hemi = m.group(0)
        t = t[: m.start()] + t[m.end() :]
    if re.search(r"[NSEW]", t):
        raise LocationError(f"more than one hemisphere letter in {text!r}")

    nums = [float(x) for x in re.findall(_NUM, t)]
    if not nums:
        raise LocationError(f"no number in {text!r}")
    if len(nums) > 3:
        raise LocationError(f"too many numbers in {text!r} (expected degrees[/min[/sec]])")

    if len(nums) > 1 and not 0 <= nums[1] < 60:
        raise LocationError(f"minutes must be 0-59.99, got {nums[1]} in {text!r}")
    if len(nums) > 2 and not 0 <= nums[2] < 60:
        raise LocationError(f"seconds must be 0-59.99, got {nums[2]} in {text!r}")

    sign = -1.0 if nums[0] < 0 else 1.0
    val = abs(nums[0])
    if len(nums) > 1:
        val += nums[1] / 60.0
    if len(nums) > 2:
        val += nums[2] / 3600.0
    return sign * val, hemi


def _split_pair(t: str) -> tuple[str, str]:
    """Split cleaned text into two coordinate components."""
    # Hemisphere-anchored: exactly two N/S/E/W letters present.
    hemis = [m.start() for m in re.finditer(r"[NSEW]", t)]
    if len(hemis) == 2:
        if hemis[0] == 0:  # prefix style: "N33.5 W118.5"
            return t[: hemis[1]], t[hemis[1] :]
        # suffix style: "33.5N 118.5W"
        return t[: hemis[0] + 1], t[hemis[0] + 1 :]
    if len(hemis) > 2:
        raise LocationError("more than two hemisphere letters")

    if t.count(",") == 1:
        a, b = t.split(",")
        return a, b
    if t.count("/") == 1:
        a, b = t.split("/")
        return a, b

    toks = t.split()
    if len(toks) == 2:
        return toks[0], toks[1]
    if len(toks) == 4:  # DDM DDM
        return " ".join(toks[:2]), " ".join(toks[2:])
    if len(toks) == 6:  # DMS DMS
        return " ".join(toks[:3]), " ".join(toks[3:])
    raise LocationError(
        f"cannot split {t!r} into two coordinates -- "
        "use a comma between latitude and longitude"
    )


def _apply_hemi(v: float, h: str | None) -> float:
    if h in ("S", "W"):
        return -abs(v)
    if h in ("N", "E"):
        return abs(v)
    return v


def _validate(lat: float, lon: float) -> None:
    if not -90 <= lat <= 90:
        raise LocationError(f"latitude {lat} out of range (-90..90)")
    if not -180 <= lon <= 180:
        raise LocationError(f"longitude {lon} out of range (-180..180)")


def parse_coord_pair(text: str) -> Resolved:
    """Parse a coordinate pair in DD, DDM or DMS, with signs or hemispheres."""
    cleaned = _clean(text)
    if not re.search(r"\d", cleaned):
        raise LocationError("no digits found")

    a_txt, b_txt = _split_pair(cleaned)
    a, ha = _component(a_txt)
    b, hb = _component(b_txt)
    warnings: list[str] = []

    ns = {"N", "S"}
    ew = {"E", "W"}

    if ha in ns and hb in ew:
        lat, lon = _apply_hemi(a, ha), _apply_hemi(b, hb)
    elif ha in ew and hb in ns:
        lat, lon = _apply_hemi(b, hb), _apply_hemi(a, ha)
        warnings.append("Input was longitude-first; read as lon then lat.")
    elif ha in ns and hb is None:
        lat, lon = _apply_hemi(a, ha), b
    elif ha in ew and hb is None:
        lon, lat = _apply_hemi(a, ha), b
        warnings.append("Input was longitude-first; read as lon then lat.")
    elif hb in ns and ha is None:
        lat, lon = _apply_hemi(b, hb), a
        warnings.append("Input was longitude-first; read as lon then lat.")
    elif hb in ew and ha is None:
        lon, lat = _apply_hemi(b, hb), a
    else:
        # No hemisphere letters at all: positional, latitude first.
        lat, lon = a, b
        if abs(a) > 90 and abs(b) <= 90:
            lat, lon = b, a
            warnings.append(
                f"First value {a:g} exceeds ±90, so it can only be a "
                "longitude -- order was swapped."
            )
        elif abs(a) > 90 and abs(b) > 90:
            raise LocationError(
                f"both values ({a:g}, {b:g}) exceed ±90, so neither can be a latitude"
            )

    _validate(lat, lon)
    res = _point(lat, lon, how="coordinate pair", warnings=warnings)

    # Genuinely ambiguous: no hemisphere letters, no explicit sign, and both
    # values are valid latitudes. Offer the other reading rather than guess.
    had_sign = "-" in text
    if ha is None and hb is None and not had_sign and abs(a) <= 90 and abs(b) <= 90:
        res.warnings.append(
            "Ambiguous: with no N/S/E/W and no minus sign, the order and the "
            "hemisphere are both guesses. Confirm the reading below."
        )
        _validate(b, a)
        alt = _point(b, a, how="coordinate pair (swapped)")
        res.candidates.append(alt.as_dict())
    return res


# --------------------------------------------------------------------------
# stage 5: Open Location Code (plus codes)
# --------------------------------------------------------------------------

_OLC_ALPHABET = "23456789CFGHJMPQRVWX"
_OLC_BASE = 20
_OLC_PAIR_CHARS = 10  # 5 lat/lon pairs before the grid refinement
_OLC_GRID_ROWS = 5
_OLC_GRID_COLS = 4


def parse_plus_code(text: str) -> Resolved:
    """Decode a full Open Location Code to its centre point.

    Short codes (fewer than 8 characters before the '+') need a reference
    location to recover the missing prefix; we have none, so those are
    rejected with an explanation rather than guessed at.
    """
    code = text.strip().upper()
    if "+" not in code:
        raise LocationError("not a plus code (no '+')")
    before, after = code.split("+", 1)
    if len(before) < 8:
        raise LocationError(
            f"'{text.strip()}' is a short plus code. It only means something "
            "relative to a nearby town, which this tool does not know. "
            "Use the full code (8 characters before the '+')."
        )
    digits = (before + after).replace("+", "")
    if any(c not in _OLC_ALPHABET for c in digits):
        raise LocationError("plus code contains characters outside the OLC alphabet")

    lat, lon = -90.0, -180.0
    size = _OLC_BASE  # degrees covered by the current pair

    pair_part = digits[:_OLC_PAIR_CHARS]
    for i in range(0, len(pair_part) - 1, 2):
        lat += _OLC_ALPHABET.index(pair_part[i]) * size
        lon += _OLC_ALPHABET.index(pair_part[i + 1]) * size
        size /= _OLC_BASE
    lat_size = size * _OLC_BASE  # undo the final divide
    lon_size = lat_size

    # Grid refinement: each extra character subdivides 5 rows x 4 columns.
    for c in digits[_OLC_PAIR_CHARS:]:
        idx = _OLC_ALPHABET.index(c)
        row, col = divmod(idx, _OLC_GRID_COLS)
        lat_size /= _OLC_GRID_ROWS
        lon_size /= _OLC_GRID_COLS
        lat += row * lat_size
        lon += col * lon_size

    # Report the centre of the cell, not its corner.
    lat += lat_size / 2
    lon += lon_size / 2
    _validate(lat, lon)
    return _point(lat, lon, how="plus code", label=f"{code} = {fmt_point(lat, lon)}")


# --------------------------------------------------------------------------
# stage 2: prefixed forms
# --------------------------------------------------------------------------


def parse_bbox(spec: str) -> Resolved:
    """'w,s,e,n' -> area polygon."""
    parts = [p for p in re.split(r"[,\s]+", spec.strip()) if p]
    if len(parts) != 4:
        raise LocationError("bbox needs four numbers: west,south,east,north")
    try:
        w, s, e, n = (float(p) for p in parts)
    except ValueError as exc:
        raise LocationError(f"bbox values must be numbers: {exc}") from exc

    warnings = []
    if s > n:
        s, n = n, s
        warnings.append("South was north of north; swapped.")
    if w > e:
        # Legitimate when the box crosses the antimeridian, so say so.
        warnings.append(
            "West is east of east. Treated as crossing the 180° meridian; "
            "if that was not intended, swap them."
        )
    _validate(s, w)
    _validate(n, e)
    ring = [[w, s], [e, s], [e, n], [w, n], [w, s]]  # [lon, lat]
    return Resolved(
        kind=KIND_AREA,
        geometry={"type": "Polygon", "coordinates": [ring]},
        label=f"box {fmt_lat(s)}..{fmt_lat(n)}, {fmt_lon(w)}..{fmt_lon(e)}",
        how="bounding box",
        warnings=warnings,
    )


# The latitude-band letters (C-X) include both N and S, so a band letter and a
# hemisphere letter look identical. Whitespace is the only thing that separates
# them: "11S" is band S, "11 S" is the southern hemisphere. The regex enforces
# that -- band binds tight to the zone, hemisphere must be spaced off it.
_UTM_RE = re.compile(
    r"^(?P<zone>[0-6]?\d)(?P<band>[C-HJ-NP-X])?(?:\s+(?P<hemi>[NS]))?[\s,]+"
    r"(?P<e>[-+]?\d+(?:\.\d+)?)[\s,]+(?P<n>[-+]?\d+(?:\.\d+)?)$",
    re.I,
)


def parse_utm(spec: str) -> Resolved:
    """'11S 385745 3768365' -> point. Needs pyproj."""
    m = _UTM_RE.match(spec.strip())
    if not m:
        raise LocationError("expected: utm:<zone><band> <easting> <northing>")
    zone = int(m.group("zone"))
    if not 1 <= zone <= 60:
        raise LocationError(f"UTM zone must be 1-60, got {zone}")
    band = (m.group("band") or "").upper()
    hemi = (m.group("hemi") or "").upper()
    easting, northing = float(m.group("e")), float(m.group("n"))
    warnings = []

    if band:
        # MGRS latitude bands: C-M are southern, N-X are northern.
        south = band < "N"
        if band in ("N", "S"):
            warnings.append(
                f"'{zone}{band}' is read as latitude band {band}, which is the "
                f"{'southern' if south else 'northern'} hemisphere. If you meant "
                f"the hemisphere letter, write 'utm:{zone} {band} ...' with a space."
            )
    elif hemi:
        south = hemi == "S"
    else:
        south = False
        warnings.append("No hemisphere or latitude band given; assumed northern.")

    try:
        from pyproj import Transformer
    except ImportError as exc:  # pragma: no cover
        raise LocationError("UTM input needs pyproj installed") from exc

    proj = f"+proj=utm +zone={zone} +datum=WGS84 +units=m +no_defs"
    if south:
        proj += " +south"
    tf = Transformer.from_crs(proj, "EPSG:4326", always_xy=True)
    lon, lat = tf.transform(easting, northing)
    _validate(lat, lon)
    return _point(
        lat,
        lon,
        how="UTM",
        warnings=warnings,
        label=f"UTM {zone}{band or ('S' if south else 'N')} "
        f"{easting:.0f}E {northing:.0f}N = {fmt_point(lat, lon)}",
    )


def parse_mgrs(spec: str) -> Resolved:
    """MGRS grid reference -> point, WGS84 only.

    This used to refuse, on the grounds that the 100 km square lettering has
    more than one column scheme and a per-zone row offset, so a subtly wrong
    implementation lands kilometers off with nothing to catch it. That reason
    was about the DATUM: the alternate column sets belong to Bessel-ellipsoid
    datums (ED50, Tokyo), and this app is WGS84 end to end, where the scheme is
    the standard one. fb_wxmath.from_mgrs implements it, checked against real
    references in five zones including both zone exceptions and a southern
    point (see test_wxmath.py) — which is what makes it safe to accept here.

    A reference from a Bessel-datum chart still resolves silently to the wrong
    place, so that limit is stated in the warning rather than assumed known."""
    try:
        import fb_wxmath
    except ImportError as exc:                                # pragma: no cover
        raise LocationError("MGRS input needs fb_wxmath") from exc
    body = spec.split(":", 1)[1] if ":" in spec else spec
    try:
        lat, lon = fb_wxmath.from_mgrs(body)
    except ValueError as exc:
        raise LocationError(str(exc)) from None
    _validate(lat, lon)
    return _point(
        lat,
        lon,
        how="MGRS",
        warnings=["MGRS is read on WGS84. A reference plotted from a chart on "
                  "a local datum (ED50, Tokyo) will resolve to the wrong "
                  "place, without error."],
        label=f"MGRS {body.strip().upper()} = {fmt_point(lat, lon)}",
    )


# --------------------------------------------------------------------------
# stage 3: files
# --------------------------------------------------------------------------


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _from_gpx(text: str) -> tuple[str, list[list[float]]]:
    root = ET.fromstring(text)
    pts: list[list[float]] = []
    # Track points first, then route points, then bare waypoints.
    for want in ("trkpt", "rtept", "wpt"):
        for el in root.iter():
            if _strip_ns(el.tag) == want:
                lat, lon = el.get("lat"), el.get("lon")
                if lat is not None and lon is not None:
                    pts.append([float(lon), float(lat)])  # GeoJSON order
        if pts:
            return want, pts
    raise LocationError("no trkpt, rtept or wpt found in GPX")


def _from_kml(text: str) -> list[list[float]]:
    root = ET.fromstring(text)
    pts: list[list[float]] = []
    for el in root.iter():
        if _strip_ns(el.tag) == "coordinates" and el.text:
            for triple in el.text.split():
                bits = triple.split(",")
                if len(bits) >= 2:
                    pts.append([float(bits[0]), float(bits[1])])  # lon,lat in KML
    if not pts:
        raise LocationError("no <coordinates> found in KML")
    return pts


_LAT_NAMES = ("lat", "latitude", "y", "lat_dd", "ddlat")
_LON_NAMES = ("lon", "long", "lng", "longitude", "x", "lon_dd", "ddlon")


def _from_csv(text: str) -> list[list[float]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise LocationError("CSV has no header row")
    norm = {(f or "").strip().lower(): f for f in reader.fieldnames}
    lat_col = next((norm[n] for n in _LAT_NAMES if n in norm), None)
    lon_col = next((norm[n] for n in _LON_NAMES if n in norm), None)
    if not lat_col or not lon_col:
        raise LocationError(
            f"CSV needs latitude and longitude columns. Found: {reader.fieldnames}"
        )
    pts = []
    for row in reader:
        try:
            pts.append([float(row[lon_col]), float(row[lat_col])])
        except (TypeError, ValueError):
            continue  # skip blank or malformed rows
    if not pts:
        raise LocationError("no usable rows in CSV")
    return pts


def parse_file(path: str) -> Resolved:
    path = os.path.expanduser(path.strip())
    if not os.path.isfile(path):
        raise LocationError(f"file not found: {path}")
    ext = os.path.splitext(path)[1].lower()
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()

    if ext in (".geojson", ".json"):
        return parse_geojson(text, how=f"GeoJSON file {os.path.basename(path)}")
    if ext == ".gpx":
        kind_tag, pts = _from_gpx(text)
        how = f"GPX {kind_tag} ({len(pts)} points)"
    elif ext == ".kml":
        pts = _from_kml(text)
        how = f"KML ({len(pts)} points)"
    elif ext == ".csv":
        pts = _from_csv(text)
        how = f"CSV ({len(pts)} points)"
    else:
        raise LocationError(f"unsupported file type {ext} (use .gpx .kml .csv .geojson)")

    for lon, lat in pts:
        _validate(lat, lon)
    if len(pts) == 1:
        return _point(pts[0][1], pts[0][0], how=how)
    return Resolved(
        kind=KIND_LINE,
        geometry={"type": "LineString", "coordinates": pts},
        label=f"{os.path.basename(path)}: {len(pts)} points",
        how=how,
    )


# --------------------------------------------------------------------------
# stage 1: raw GeoJSON
# --------------------------------------------------------------------------

_GEOJSON_KIND = {
    "Point": KIND_POINT,
    "LineString": KIND_LINE,
    "MultiLineString": KIND_LINE,
    "Polygon": KIND_AREA,
    "MultiPolygon": KIND_AREA,
}


def parse_geojson(text: str, how: str = "GeoJSON") -> Resolved:
    try:
        obj = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise LocationError(f"not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise LocationError("GeoJSON must be an object")

    if obj.get("type") == "FeatureCollection":
        feats = obj.get("features") or []
        if not feats:
            raise LocationError("FeatureCollection has no features")
        geom = feats[0].get("geometry")
        if len(feats) > 1:
            how += f" (first of {len(feats)} features)"
    elif obj.get("type") == "Feature":
        geom = obj.get("geometry")
    else:
        geom = obj

    if not isinstance(geom, dict) or "type" not in geom:
        raise LocationError("no geometry found in GeoJSON")
    gtype = geom["type"]
    if gtype not in _GEOJSON_KIND:
        raise LocationError(f"unsupported geometry type {gtype}")

    return Resolved(
        kind=_GEOJSON_KIND[gtype],
        geometry=geom,
        label=f"{gtype} from GeoJSON",
        how=how,
    )


# --------------------------------------------------------------------------
# stage 6: gazetteers  (network)
# --------------------------------------------------------------------------

USER_AGENT = "FrostByte-bathy/1.0 (local research use)"
_MARINE_URL = "https://www.marineregions.org/rest/getGazetteerRecordsByName.json/{}/"
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


def _http_json(url: str, params: dict | None = None, timeout: int = 20):
    import requests

    r = requests.get(
        url, params=params, timeout=timeout, headers={"User-Agent": USER_AGENT}
    )
    if r.status_code == 404:
        return None
    r.raise_for_status()
    if not r.text.strip():
        return None
    return r.json()


def _marine_regions(name: str) -> list[Resolved]:
    """Marine Regions gazetteer: seas, trenches, banks, EEZs."""
    out: list[Resolved] = []
    try:
        data = _http_json(
            _MARINE_URL.format(requests_quote(name)),
            {"like": "true", "fuzzy": "false"},
        )
    except Exception:
        return out
    if not data:
        return out
    # The API returns either a list of records or a list of lists of records.
    records: list[dict] = []
    for item in data if isinstance(data, list) else [data]:
        if isinstance(item, list):
            records.extend(x for x in item if isinstance(x, dict))
        elif isinstance(item, dict):
            records.append(item)

    for rec in records[:6]:
        lat, lon = rec.get("latitude"), rec.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            lat, lon = float(lat), float(lon)
            _validate(lat, lon)
        except (TypeError, ValueError, LocationError):
            continue
        ptype = rec.get("placeType") or "place"
        pname = rec.get("preferredGazetteerName") or name
        out.append(
            _point(
                lat,
                lon,
                how="Marine Regions gazetteer",
                label=f"{pname} ({ptype}) — {fmt_point(lat, lon)}",
            )
        )
    return out


def _nominatim(name: str) -> list[Resolved]:
    """OSM gazetteer: harbours, coastal towns, landmarks."""
    out: list[Resolved] = []
    try:
        data = _http_json(
            _NOMINATIM_URL, {"q": name, "format": "json", "limit": 5}
        )
    except Exception:
        return out
    for rec in data or []:
        try:
            lat, lon = float(rec["lat"]), float(rec["lon"])
            _validate(lat, lon)
        except (KeyError, TypeError, ValueError, LocationError):
            continue
        disp = rec.get("display_name", name)
        out.append(
            _point(
                lat,
                lon,
                how="OpenStreetMap gazetteer",
                label=f"{disp} — {fmt_point(lat, lon)}",
            )
        )
    return out


def requests_quote(s: str) -> str:
    from urllib.parse import quote

    return quote(s, safe="")


def lookup_place(name: str) -> Resolved:
    """Marine gazetteer first (OSM is poor at seas and undersea features)."""
    hits = _marine_regions(name)
    hits += _nominatim(name)
    if not hits:
        raise LocationError(
            f"No coordinates found for {name!r}. Try coordinates, or a more "
            "specific name (a sea, bank, trench, harbor or town)."
        )
    best = hits[0]
    if len(hits) > 1:
        best.warnings.append(
            f"{len(hits)} places matched {name!r}; showing the best marine "
            "match. Check the alternatives before trusting the depth."
        )
        best.candidates = [h.as_dict() for h in hits[1:]]
    return best


# --------------------------------------------------------------------------
# the cascade
# --------------------------------------------------------------------------

_PREFIXES = {
    "bbox": parse_bbox,
    "box": parse_bbox,
    "utm": parse_utm,
    "mgrs": parse_mgrs,
    "plus": parse_plus_code,
    "olc": parse_plus_code,
}


def parse(text: str, allow_network: bool = True) -> Resolved:
    """Free text -> Resolved. Raises LocationError with a usable message."""
    if text is None or not str(text).strip():
        raise LocationError("empty location")
    raw = str(text).strip()
    tried: list[str] = []

    # 1. raw GeoJSON
    if raw[0] in "{[":
        return parse_geojson(raw)

    # 2. explicit prefix -- an explicit prefix must not silently fall through
    m = re.match(r"^([A-Za-z]+)\s*:\s*(.+)$", raw, re.S)
    if m and m.group(1).lower() in _PREFIXES:
        return _PREFIXES[m.group(1).lower()](m.group(2))

    # 3. file
    if raw.startswith("@"):
        return parse_file(raw[1:])

    # 4. coordinates
    try:
        return parse_coord_pair(raw)
    except LocationError as exc:
        tried.append(f"coordinates: {exc}")

    # 5. unprefixed plus code
    if "+" in raw:
        try:
            return parse_plus_code(raw)
        except LocationError as exc:
            tried.append(f"plus code: {exc}")

    # 6. place name
    if allow_network and re.search(r"[A-Za-z]{3}", raw):
        try:
            return lookup_place(raw)
        except LocationError as exc:
            tried.append(str(exc))

    raise LocationError(
        f"Could not make sense of {raw!r}.\n  " + "\n  ".join(tried)
        if tried
        else f"Could not make sense of {raw!r}."
    )
