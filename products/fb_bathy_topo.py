"""Land elevations at 30 m — the topographic half of the elevation surface.

Fourth sibling of the canonical bathymetry engine (fb_bathy_sources,
fb_bathy_location, fb_bathy_terrain). Both frontends get spliced land through
fb_bathy_sources, never by importing this directly, so the two cannot drift on
what an elevation means.

WHY THIS EXISTS: NCEI's DEM_global_mosaic is seamless — it already carries land
as well as seabed — but outside US coastal waters it answers from SRTM15+ at
roughly 405 m, on BOTH sides of the shoreline. An island a few kilometres
across is then a handful of cells, and a profile crossing it reports a slope
that is mostly an artefact of where the samples happened to fall inside those
cells. Copernicus GLO-30 is 30 m, global, and free, so the land half of the
surface can be an order of magnitude better than the water half essentially
everywhere.

WHAT IT IS NOT: a bathymetry source. GLO-30 is land only — there is no tile
over open ocean, and inside a coastal tile the sea is flattened to zero. It
also cannot improve the seabed, which stays at whatever NCEI has; in most of
the world that remains ~405 m and no free source does better.

TWO THINGS TO KNOW ABOUT THE VALUES:

  * GLO-30 is a DSM, a SURFACE model. Buildings, canopy and infrastructure are
    in the heights. On a bare desert island that is irrelevant; over a port or
    a forest the surface is metres above the ground.

  * Heights are orthometric on EGM2008, where the NCEI land it replaces is
    largely EGM96. The two geoids differ by well under a metre nearly
    everywhere, which is far inside the horizontal error of the seabed the
    profile is drawn against, so no correction is applied — but the seam at
    the waterline is not exactly zero, and that is why.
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

import json
import math
import os
import threading

import numpy as np

SOURCE_NAME = "Copernicus GLO-30"
SOURCE_ID = "cop30"

# GLO-30 is 1 arc-second in latitude everywhere, and decimates longitude above
# 50 deg precisely to hold the GROUND cell near 30 m as the meridians converge.
# So 30 m is the honest figure at any latitude. Reads still go through each
# tile's own geotransform rather than assuming a pixel count, because the
# decimation means tiles differ in width.
RESOLUTION_DEG = 1.0 / 3600.0
RESOLUTION_M = 30.0

COP30_BASE = "https://copernicus-dem-30m.s3.amazonaws.com"

# Public AWS Open Data bucket: anonymous reads, no key, no requester-pays.
TIMEOUT = 30

# Deeper than this and a 30 m land check is pointless — no tile will claim a
# point in a hundred metres of water, and the tile lookups cost more than the
# answer is worth. Generous enough to still catch a steep-sided islet that the
# 405 m grid averaged away into apparent shallow water.
LAND_SEARCH_MIN_M = -100.0

# GLO-30 is only an improvement where the incumbent is coarser than it is. In
# US coastal waters the NCEI mosaic answers from CUDEM at 1/9 to 1/3 arc-second
# — 2.8 m on the Monterey shore — and splicing 30 m over that would be a
# tenfold downgrade dressed up as a refinement. The margin above 30 m keeps the
# splice from churning on near-ties where neither source is meaningfully better.
BEATS_ABOVE_M = 45.0

ENABLED = os.environ.get("BATHY_NO_TOPO", "") == ""


class TopoError(RuntimeError):
    pass


# The cache dir is re-derived rather than imported from fb_bathy_sources: that
# module imports THIS one, and a leaf with no sibling imports cannot cycle.
def _default_cache_dir() -> str:
    try:
        import fb_paths
        return os.path.join(fb_paths.CACHE_DIR, "bathy")
    except Exception:                                          # noqa: BLE001
        return os.path.expanduser("~/.cache/bathy")


CACHE_DIR = os.path.expanduser(os.environ.get("BATHY_CACHE", "") or _default_cache_dir())
_MANIFEST = os.path.join(CACHE_DIR, "cop30_tiles.json")

# Which 1-degree tiles exist. Most of the planet is ocean, so most lookups are
# misses, and a miss is worth remembering as firmly as a hit — without this a
# deep-water profile re-probes the same absent tiles on every run.
_tiles: dict[str, bool] | None = None
_lock = threading.Lock()


def _load_manifest() -> dict[str, bool]:
    global _tiles
    if _tiles is None:
        try:
            with open(_MANIFEST, "r") as fh:
                got = json.load(fh)
            _tiles = {k: bool(v) for k, v in got.items()} if isinstance(got, dict) else {}
        except (OSError, ValueError):
            _tiles = {}
    return _tiles


def _save_manifest() -> None:
    if _tiles is None:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _MANIFEST + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(_tiles, fh)
        os.replace(tmp, _MANIFEST)  # atomic; a killed run cannot truncate it
    except OSError:
        pass


def _tile_id(lat_sw: int, lon_sw: int) -> str:
    ns = "N" if lat_sw >= 0 else "S"
    ew = "E" if lon_sw >= 0 else "W"
    return (f"Copernicus_DSM_COG_10_{ns}{abs(lat_sw):02d}_00"
            f"_{ew}{abs(lon_sw):03d}_00_DEM")


def _tile_url(tile: str) -> str:
    return f"{COP30_BASE}/{tile}/{tile}.tif"


def _tile_corner(lat: float, lon: float) -> tuple[int, int]:
    """South-west corner of the 1-degree tile containing a point."""
    lon = ((lon + 180.0) % 360.0) - 180.0  # tiles are named on -180..180
    return int(math.floor(lat)), int(math.floor(lon))


def tile_exists(lat_sw: int, lon_sw: int) -> bool:
    """Is there a GLO-30 tile here? Cached on disk, both hits and misses."""
    tile = _tile_id(lat_sw, lon_sw)
    with _lock:
        known = _load_manifest()
        if tile in known:
            return known[tile]
    ok = False
    try:
        import requests
        r = requests.head(_tile_url(tile), timeout=TIMEOUT,
                          headers={"User-Agent": "FrostByte-bathy/1.0"})
        ok = r.status_code == 200
        # Anything other than a clean 200/404 is the network talking, not the
        # tile index, and must not be cached as "no land here".
        if r.status_code not in (200, 403, 404):
            return False
    except Exception:                                          # noqa: BLE001
        return False
    with _lock:
        _load_manifest()[tile] = ok
        _save_manifest()
    return ok


def _env():
    """GDAL settings that make range reads over HTTPS tolerable."""
    import rasterio
    return rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
        GDAL_HTTP_MAX_RETRY="3",
        GDAL_HTTP_RETRY_DELAY="1",
        VSI_CACHE="TRUE",
        VSI_CACHE_SIZE="33554432",
        AWS_NO_SIGN_REQUEST="YES",
    )


def resolution_m(lat: float) -> float:
    """Ground cell size, metres. One arc-second of latitude, always."""
    return RESOLUTION_DEG * 110_540.0


# GLO-30 flattens water inside a coastal tile to exactly zero rather than to
# nodata, so a returned height near zero is the sea surface, not terrain. The
# band is half a metre because the model's own vertical accuracy is a few
# metres — anything finer would be reading noise as topography.
SEA_EPS_M = 0.5


def is_land(h: float | None) -> bool:
    """Does GLO-30 find real terrain here?"""
    return h is not None and h > SEA_EPS_M


def is_sea(h: float | None) -> bool:
    """Does GLO-30 cover this point and find NO terrain — flattened water?

    Distinct from `h is None`, which means the source has no opinion at all
    (no tile, or a read that failed). This one is a positive finding, and it
    is what lets a caller put the waterline where the 30 m source puts it
    rather than where a 405 m mixed cell averaged it to.
    """
    return h is not None and abs(h) <= SEA_EPS_M


def _clean(vals: np.ndarray, nodata) -> np.ndarray:
    """Nodata becomes NaN. The flattened sea survives, as a real zero.

    Land genuinely below sea level (a salt pan, a rift shore) is refused: this
    module's whole output is spliced into a surface where negative means depth,
    and a dry basin at -30 m would arrive there as thirty metres of water.
    """
    out = np.asarray(vals, dtype="float32").copy()
    if nodata is not None and np.isfinite(nodata):
        out[out == nodata] = np.nan
    out[~np.isfinite(out)] = np.nan
    out[out < -SEA_EPS_M] = np.nan
    out[out > 9000.0] = np.nan
    return out


def sample_points(coords: list[list[float]]) -> list[float | None]:
    """Height at each [lon, lat] — terrain, flattened sea (0), or None.

    None means GLO-30 has no opinion: no tile, or a read that failed. A value
    at or near zero means the opposite — the tile covers this point and finds
    water. Use is_land() / is_sea() rather than testing the float, so the
    three-way answer cannot collapse back into two.
    """
    n = len(coords)
    out: list[float | None] = [None] * n
    if not ENABLED or n == 0:
        return out

    # One open per tile, not per point: a track crossing an island touches the
    # same tile a hundred times and each open is an HTTP round trip.
    groups: dict[tuple[int, int], list[int]] = {}
    for i, (lon, lat) in enumerate(coords):
        groups.setdefault(_tile_corner(lat, lon), []).append(i)

    import rasterio
    with _env():
        for (lat_sw, lon_sw), idxs in groups.items():
            if not tile_exists(lat_sw, lon_sw):
                continue
            url = f"/vsicurl/{_tile_url(_tile_id(lat_sw, lon_sw))}"
            try:
                with rasterio.open(url) as ds:
                    pts = [(coords[i][0], coords[i][1]) for i in idxs]
                    got = np.array([v[0] for v in ds.sample(pts)], dtype="float32")
                    got = _clean(got, ds.nodata)
            except Exception:                                  # noqa: BLE001
                # A tile that will not open is a missing opinion, never an
                # error: the coarse mosaic has already answered every point.
                continue
            for local, gi in enumerate(idxs):
                v = got[local]
                if np.isfinite(v):
                    out[gi] = float(v)
    return out


def fetch_grid(bbox: tuple[float, float, float, float], width: int, height: int):
    """GLO-30 resampled onto an existing grid, or None if no tile covers it.

    Returns a float32 array shaped (height, width) with NaN wherever GLO-30 has
    no land, aligned to the same north-up bbox the caller's coarse grid uses.
    """
    if not ENABLED:
        return None
    import rasterio
    from rasterio.transform import from_bounds
    from rasterio.warp import Resampling, reproject

    w, s, e, n = bbox
    dst_t = from_bounds(w, s, e, n, width, height)
    dst = np.full((height, width), np.nan, dtype="float32")

    corners = [(la, lo)
               for la in range(int(math.floor(s)), int(math.floor(n)) + 1)
               for lo in range(int(math.floor(w)), int(math.floor(e)) + 1)]
    # Downsampling 30 m into a coarser cell must average, not pick one pixel;
    # a nearest-neighbour peak would read as a cliff that is not there.
    cell_m = ((e - w) / width) * 111_320.0 * max(math.cos(math.radians((s + n) / 2)), 0.01)
    how = Resampling.average if cell_m > RESOLUTION_M else Resampling.bilinear

    hit = False
    with _env():
        for lat_sw, lon_sw in corners:
            if not tile_exists(lat_sw, lon_sw):
                continue
            url = f"/vsicurl/{_tile_url(_tile_id(lat_sw, lon_sw))}"
            try:
                with rasterio.open(url) as ds:
                    part = np.full((height, width), np.nan, dtype="float32")
                    reproject(
                        source=rasterio.band(ds, 1),
                        destination=part,
                        src_transform=ds.transform, src_crs=ds.crs,
                        dst_transform=dst_t, dst_crs="EPSG:4326",
                        src_nodata=ds.nodata, dst_nodata=np.nan,
                        resampling=how,
                    )
                    part = _clean(part, None)
            except Exception:                                  # noqa: BLE001
                continue
            take = np.isfinite(part) & ~np.isfinite(dst)
            if np.any(take):
                dst[take] = part[take]
                hit = True
    return dst if hit else None


def source_info() -> dict:
    return {
        "id": SOURCE_ID,
        "name": SOURCE_NAME,
        "note": "1 arc-sec (~30 m) global land surface model, EGM2008",
        "enabled": ENABLED,
    }
