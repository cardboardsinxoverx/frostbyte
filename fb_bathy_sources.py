"""Depth data sources — the seabed-elevation engine behind bathymetry_maps.py.

This module and its two siblings (fb_bathy_location, fb_bathy_terrain) are the
CANONICAL copy of the bathymetry engine. The standalone browser tool in
`bathy/` imports them from here rather than keeping its own, so the two
frontends cannot drift apart on what a depth means. Nothing here imports a UI
of any kind — not Qt, not matplotlib at module scope, not the web server.

Primary source is NOAA NCEI's DEM_global_mosaic ImageServer. It is a genuine
multi-resolution mosaic: in US coastal waters it answers from CUDEM at 1/9 to
1/3 arc-second (roughly 3-10 m), and falls back to SRTM15+/GEBCO-class data
(15 arc-second, roughly 450 m) everywhere else. Each sample reports the
resolution it came from, so the app can always tell the user what they got.

GMRT is kept as an independent cross-check. Two datasets built by different
groups agreeing is much stronger evidence than one number on its own.

Sign convention, fixed everywhere in this file: the underlying rasters store
ELEVATION, so below sea level is negative. `depth_m` is only ever set when
elevation is negative. Anything at or above zero is reported as land, not as
a depth of zero.
"""

from __future__ import annotations

import hashlib
import json
import os
import time

import numpy as np
import requests

USER_AGENT = "FrostByte-bathy/1.0 (local research use)"
TIMEOUT = 60

NCEI = "https://gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics"

# Tried in order. DEM_tiles_mosaic and CRM_mosaic are deliberately absent:
# their getSamples endpoints return a server-side PROJ error ("crs not found:
# ESRI:3857") and cannot be used.
SERVICES = [
    {
        "id": "ncei_global_mosaic",
        "name": "NOAA NCEI DEM global mosaic",
        "url": f"{NCEI}/DEM_global_mosaic/ImageServer",
        "note": "best available resolution; CUDEM 1/9-1/3 arc-sec in US coastal waters",
    },
    {
        "id": "ncei_dem_all",
        "name": "NOAA NCEI DEM all",
        "url": f"{NCEI}/DEM_all/ImageServer",
        "note": "15 arc-sec (~450 m) global coverage",
    },
]

GMRT_POINT = "https://www.gmrt.org/services/PointServer"

# Plausible Earth elevation range, metres. Anything outside is a nodata
# sentinel of some kind, whatever the server chose to send.
MIN_ELEV, MAX_ELEV = -11500.0, 9000.0

MAX_SAMPLES_PER_CALL = 500  # server caps getSamples at 1001; stay well under
MAX_GRID_PX = 1024  # per side, to bound memory and be polite to NCEI

# Cache under FrostByte's own cache dir so an installed app writes somewhere
# user-writable and `fb_cache_prune` can see it; BATHY_CACHE still wins, which
# is what the standalone tool's docs promise. Bathymetry does not change, so
# there is no TTL — entries are only ever evicted by the pruner.
def _default_cache_dir() -> str:
    try:
        import fb_paths
        return os.path.join(fb_paths.CACHE_DIR, "bathy")
    except Exception:                                          # noqa: BLE001
        return os.path.expanduser("~/.cache/bathy")


CACHE_DIR = os.path.expanduser(os.environ.get("BATHY_CACHE", "") or _default_cache_dir())
CACHE_ENABLED = os.environ.get("BATHY_NO_CACHE", "") == ""


class SourceError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------


def _cache_path(key: str, ext: str) -> str:
    h = hashlib.sha1(key.encode()).hexdigest()
    return os.path.join(CACHE_DIR, f"{h}{ext}")


def _cache_get(key: str, ext: str) -> bytes | None:
    if not CACHE_ENABLED:
        return None
    p = _cache_path(key, ext)
    try:
        with open(p, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _cache_put(key: str, ext: str, data: bytes) -> None:
    if not CACHE_ENABLED:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        p = _cache_path(key, ext)
        tmp = p + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, p)  # atomic, so a killed process cannot leave a partial file
    except OSError:
        pass


# --------------------------------------------------------------------------
# http
# --------------------------------------------------------------------------


def _request(url: str, params: dict, *, method="GET", binary=False, retries=3) -> bytes:
    """Cached HTTP with retries. Cache key covers the method, so switching a
    call between GET and POST does not collide with a stale entry."""
    key = f"{method} {url}?" + json.dumps(params, sort_keys=True)
    ext = ".bin" if binary else ".json"
    hit = _cache_get(key, ext)
    if hit is not None:
        return hit

    last = None
    for attempt in range(retries):
        try:
            if method == "POST":
                r = requests.post(url, data=params, timeout=TIMEOUT,
                                  headers={"User-Agent": USER_AGENT})
            else:
                r = requests.get(url, params=params, timeout=TIMEOUT,
                                 headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            data = r.content
            _cache_put(key, ext, data)
            return data
        except requests.RequestException as exc:
            last = exc
            # A rejected request (URL too long, bad parameter) will be rejected
            # identically every time; only retry things that might be transient.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status is not None and 400 <= status < 500 and status != 429:
                break
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise SourceError(f"{method} {url} failed: {last}")


def _get(url: str, params: dict, *, binary=False, retries=3) -> bytes:
    return _request(url, params, method="GET", binary=binary, retries=retries)


def _get_json(url: str, params: dict, method: str = "GET") -> dict:
    params = dict(params, f="json")
    raw = _request(url, params, method=method)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SourceError(f"{url} did not return JSON: {exc}") from exc
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        raise SourceError(f"{url}: {err.get('message')} {err.get('details') or ''}")
    return data


def _clean_value(raw) -> float | None:
    """ArcGIS returns sample values as strings, sometimes 'NaN' or ''."""
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v) or not (MIN_ELEV <= v <= MAX_ELEV):
        return None
    return v


def _describe(elev: float | None) -> dict:
    """Turn a raw elevation into the app's reporting shape."""
    if elev is None:
        return {"elevation_m": None, "depth_m": None, "is_land": None}
    return {
        "elevation_m": elev,
        "depth_m": (-elev) if elev < 0 else None,
        "is_land": elev >= 0,
    }


# getSamples reports cell size in the units of whichever raster answered, and
# this mosaic mixes geographic rasters (degrees) with projected ones (metres).
# The two ranges do not overlap in practice: the coarsest DEM here is about
# 0.0042 deg (15 arc-sec), and no raster has sub-5-cm cells, so a value at or
# above this cutoff can only be metres already. Without this check a 500 m cell
# was reported as 31 000 km.
_DEGREE_MAX = 0.05


def _res_metres(res: float | None, lat: float) -> float | None:
    """Cell size in approximate ground metres, whatever units it arrived in."""
    if not res:
        return None
    if res >= _DEGREE_MAX:
        return float(res)
    return res * 111_320.0 * max(np.cos(np.radians(lat)), 0.01)


def _res_degrees(res: float | None) -> float | None:
    """The raw cell size, kept only when it really is in degrees."""
    if not res or res >= _DEGREE_MAX:
        return None
    return float(res)


# --------------------------------------------------------------------------
# point and multipoint sampling
# --------------------------------------------------------------------------


def _get_samples(service: dict, geometry: dict, geom_type: str, extra: dict) -> list:
    params = {
        "geometry": json.dumps(geometry),
        "geometryType": geom_type,
        "returnFirstValueOnly": "true",
        **extra,
    }
    # POST, not GET: the geometry JSON for a few hundred points pushes the URL
    # past the server's ~8 KB request-line limit and comes back as HTTP 414.
    data = _get_json(service["url"] + "/getSamples", params, method="POST")
    return data.get("samples") or []


def sample_points(coords: list[list[float]]) -> list[dict]:
    """Sample a list of [lon, lat] points.

    Walks SERVICES in order; a point only falls through to the next service if
    the better one had no data there. Results are reassembled by the server's
    locationId, never by reply order.
    """
    n = len(coords)
    out: list[dict | None] = [None] * n
    pending = list(range(n))
    # A request that failed and a location that genuinely has no data are very
    # different things. Conflating them reports a network fault as "the seabed
    # is unknown here", so transport errors are tracked and re-raised.
    errors: list[str] = []

    for service in SERVICES:
        if not pending:
            break
        still: list[int] = []
        for start in range(0, len(pending), MAX_SAMPLES_PER_CALL):
            idxs = pending[start : start + MAX_SAMPLES_PER_CALL]
            geometry = {
                "points": [coords[i] for i in idxs],
                "spatialReference": {"wkid": 4326},
            }
            try:
                samples = _get_samples(
                    service, geometry, "esriGeometryMultipoint", {}
                )
            except SourceError as exc:
                errors.append(f"{service['name']}: {exc}")
                still.extend(idxs)
                continue

            got: dict[int, dict] = {}
            for s in samples:
                lid = s.get("locationId")
                if lid is None or not 0 <= lid < len(idxs):
                    continue
                elev = _clean_value(s.get("value"))
                if elev is None:
                    continue
                lat = coords[idxs[lid]][1]
                res_deg = s.get("resolution")
                got[lid] = {
                    **_describe(elev),
                    "source": service["name"],
                    "source_id": service["id"],
                    "resolution_deg": _res_degrees(res_deg),
                    "resolution_m": _res_metres(res_deg, lat),
                }
            for local, gi in enumerate(idxs):
                if local in got:
                    out[gi] = got[local]
                else:
                    still.append(gi)
        pending = still

    if pending and errors:
        raise SourceError(
            f"{len(pending)} of {n} locations could not be sampled because every "
            "source errored, so this is a request failure rather than missing "
            "data: " + "; ".join(dict.fromkeys(errors))
        )
    for i in pending:  # every service answered, none had data here
        out[i] = {**_describe(None), "source": None, "source_id": None,
                  "resolution_deg": None, "resolution_m": None}
    return [o for o in out if o is not None]


def gmrt_point(lat: float, lon: float) -> dict | None:
    """Independent cross-check against GMRT. Returns None if unavailable."""
    try:
        raw = _get(GMRT_POINT, {"longitude": lon, "latitude": lat,
                                "format": "text plain"})
        elev = _clean_value(raw.decode().strip())
    except (SourceError, UnicodeDecodeError):
        return None
    if elev is None:
        return None
    return {**_describe(elev), "source": "GMRT", "source_id": "gmrt"}


def point(lat: float, lon: float, cross_check: bool = True) -> dict:
    """Depth at one point, with provenance and an optional second opinion."""
    res = sample_points([[lon, lat]])[0]
    res["lat"], res["lon"] = lat, lon
    if cross_check:
        other = gmrt_point(lat, lon)
        if other and other["elevation_m"] is not None and res["elevation_m"] is not None:
            diff = abs(other["elevation_m"] - res["elevation_m"])
            res["cross_check"] = {
                "source": other["source"],
                "elevation_m": other["elevation_m"],
                "difference_m": diff,
                # Grids of different resolution legitimately disagree on slopes.
                # Flag only a gap too large to explain that way.
                "disagrees": diff > max(50.0, 0.15 * abs(res["elevation_m"])),
            }
        elif other:
            res["cross_check"] = {"source": other["source"], **_describe(other["elevation_m"])}
    return res


# --------------------------------------------------------------------------
# profiles
# --------------------------------------------------------------------------


def profile(coords: list[list[float]], samples: int = 200) -> dict:
    """Sample along a polyline. coords are [lon, lat]; returns along-track distance.

    Distances are geodesic (pyproj Geod on WGS84), not planar, so long
    transects and high latitudes stay honest.
    """
    from pyproj import Geod

    if len(coords) < 2:
        raise SourceError("a profile needs at least two points")
    samples = int(max(2, min(samples, 2000)))
    geod = Geod(ellps="WGS84")

    # Cumulative geodesic length of the input polyline.
    seg_len = []
    for (lon1, lat1), (lon2, lat2) in zip(coords, coords[1:]):
        _, _, d = geod.inv(lon1, lat1, lon2, lat2)
        seg_len.append(d)
    total = float(sum(seg_len))
    if total <= 0:
        raise SourceError("profile has zero length")

    # Walk the line at even distance steps, interpolating along each segment
    # with the geodesic (great-circle) intermediate point.
    targets = np.linspace(0.0, total, samples)
    pts: list[list[float]] = []
    cum = 0.0
    seg_i = 0
    for t in targets:
        while seg_i < len(seg_len) - 1 and cum + seg_len[seg_i] < t:
            cum += seg_len[seg_i]
            seg_i += 1
        frac = 0.0 if seg_len[seg_i] == 0 else (t - cum) / seg_len[seg_i]
        frac = min(max(frac, 0.0), 1.0)
        lon1, lat1 = coords[seg_i]
        lon2, lat2 = coords[seg_i + 1]
        if frac <= 0:
            pts.append([lon1, lat1])
        elif frac >= 1:
            pts.append([lon2, lat2])
        else:
            az, _, dist = geod.inv(lon1, lat1, lon2, lat2)
            lon, lat, _ = geod.fwd(lon1, lat1, az, dist * frac)
            pts.append([lon, lat])

    vals = sample_points(pts)
    used = sorted({v["source"] for v in vals if v["source"]})
    res_m = [v["resolution_m"] for v in vals if v["resolution_m"]]
    return {
        "distance_m": [float(t) for t in targets],
        "total_m": total,
        "points": pts,
        "samples": vals,
        "sources": used,
        "resolution_m": {"min": min(res_m), "max": max(res_m)} if res_m else None,
        # Sampling finer than the grid invents detail it does not have.
        "oversampled": bool(res_m and (total / (samples - 1)) < min(res_m) * 0.5),
        "spacing_m": total / (samples - 1),
    }


# --------------------------------------------------------------------------
# grids
# --------------------------------------------------------------------------


def fetch_grid(bbox: tuple[float, float, float, float], max_px: int = 512):
    """Download a bbox as a float32 elevation grid.

    bbox is (west, south, east, north) in degrees. Returns
    (array, transform, meta); array is float32 with NaN for nodata, oriented
    north-up (row 0 is the northern edge).
    """
    import rasterio

    w, s, e, n = bbox
    if e <= w or n <= s:
        raise SourceError("grid bbox must have east > west and north > south")

    max_px = int(max(16, min(max_px, MAX_GRID_PX)))
    # Keep pixels roughly square on the ground: longitude degrees shrink by
    # cos(latitude), so the box is wider in degrees than it is in metres.
    mid_lat = (s + n) / 2.0
    span_x_m = (e - w) * 111_320.0 * max(np.cos(np.radians(mid_lat)), 0.01)
    span_y_m = (n - s) * 110_540.0
    if span_x_m >= span_y_m:
        width = max_px
        height = int(max(16, round(max_px * span_y_m / span_x_m)))
    else:
        height = max_px
        width = int(max(16, round(max_px * span_x_m / span_y_m)))

    last_err = None
    for service in SERVICES:
        params = {
            "bbox": f"{w},{s},{e},{n}",
            "bboxSR": "4326",
            "imageSR": "4326",
            "size": f"{width},{height}",
            "format": "tiff",
            "pixelType": "F32",
            "noData": "-3.4028235e+38",
            "noDataInterpretation": "esriNoDataMatchAny",
            "interpolation": "RSP_BilinearInterpolation",
            "f": "image",
        }
        try:
            raw = _get(service["url"] + "/exportImage", params, binary=True)
            if raw[:4] not in (b"II*\x00", b"MM\x00*"):  # not a TIFF: an error page
                raise SourceError(f"{service['name']} did not return a TIFF")
            with rasterio.io.MemoryFile(raw) as mem, mem.open() as ds:
                arr = ds.read(1).astype("float32")
                transform = ds.transform
            arr[(arr < MIN_ELEV) | (arr > MAX_ELEV) | ~np.isfinite(arr)] = np.nan
            if np.all(np.isnan(arr)):
                last_err = SourceError(f"{service['name']} had no data in this box")
                continue
            return arr, transform, {
                "source": service["name"],
                "source_id": service["id"],
                "width": arr.shape[1],
                "height": arr.shape[0],
                "bbox": [w, s, e, n],
                "cell_deg_x": (e - w) / arr.shape[1],
                "cell_deg_y": (n - s) / arr.shape[0],
                "nodata_fraction": float(np.mean(np.isnan(arr))),
            }
        except SourceError as exc:
            last_err = exc
            continue
    raise SourceError(f"no source returned a grid for this area: {last_err}")


def service_info() -> list[dict]:
    return [{k: v for k, v in s.items() if k != "url"} for s in SERVICES]
