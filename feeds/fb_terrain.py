#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_terrain.py — 30-metre-class elevation, without a key or an account.

WHY THIS EXISTS
---------------
fb_topo's ETOPO 2022 is 60 arc-seconds, about 1.8 km, and that is the right
grid for hillshading a synoptic map. It is the wrong grid for a SKYLINE. A
1.8 km cell does not average a summit, it dilutes one, and measured against
their real heights the damage is not subtle:

    Mount Kaala      ETOPO  752 m     real 1220 m     -468
    Mount Mitchell   ETOPO 1791 m     real 2037 m     -246
    Mount Evans      ETOPO 4040 m     real 4348 m     -308

A horizon built on that is systematically low, and always in the direction
that says a body has cleared a ridge when it has not.

WHERE THIS GETS 30 M
--------------------
AWS's `elevation-tiles-prod` open-data bucket, in Terrarium encoding: ordinary
XYZ PNG tiles, global, no key, no account, no rate limit worth the name. It is
a merge of SRTM, NED, Copernicus and bathymetry, which is why it covers the
poles and the sea floor where SRTM alone stops at 60 degrees.

    elevation_m = R * 256 + G + B / 256 - 32768

ZOOM 10, and the number is argued rather than assumed. Measured against four
summits and one below-sea-level basin:

    z8   475 m/px    -4 to -172 m      6 tiles     1 MB
    z9   238 m/px    -7 to  -52 m     20 tiles     2 MB
    z10  119 m/px   +13 to  -40 m     80 tiles     6 MB
    z11   59 m/px    -0 to  -16 m    320 tiles    45 MB

Forty metres of error at ninety kilometres is 0.025 degrees, which is a
twentieth of the Moon and far below anything the page can draw. Forty-five
megabytes to halve it again is not a trade worth making, and z9 saves four
megabytes at three times the error. The tile cache is shared, so two spots
fifty kilometres apart mostly reuse each other's.

THE GRID IS IN MERCATOR, WHICH IS THE TRAP
------------------------------------------
Tiles are square in Web Mercator, so rows are NOT evenly spaced in latitude --
they stretch toward the poles. Sampling one as though they were is a mistake
that grows from nothing at the equator to kilometres at 60 degrees, and it
looks like a plausible skyline the whole way. `Grid.sample` therefore goes
through the Mercator y explicitly, and the class hands back a sampler rather
than a bare array so no caller can forget.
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

import concurrent.futures
import io
import logging
import math
import os
import urllib.request

import numpy as np

logger = logging.getLogger(__name__)

TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
ZOOM = 10
TILE_PX = 256
WORKERS = 8
TIMEOUT = 30

# A cap, so a bad radius cannot ask for the planet a tile at a time.
MAX_TILES = 600


def _cache_dir():
    try:
        import fb_paths
        base = fb_paths.CACHE_DIR
    except Exception:                                          # noqa: BLE001
        base = os.path.join(os.path.expanduser("~"), ".cache", "frostbyte")
    d = os.path.join(base, "terrain", "terrarium")
    os.makedirs(d, exist_ok=True)
    return d


def _merc_y(lat_deg):
    """Web Mercator y, 0 at the north pole and 1 at the south."""
    lat = max(-85.05112878, min(85.05112878, lat_deg))
    return (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0


def _inv_merc_y(y):
    return math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y))))


def _fetch_tile(z, x, y):
    """One tile as a (256, 256) float array of metres, or None.

    Cached on disk as the PNG the bucket served, so a second location nearby
    costs nothing and an offline session still draws what it has seen.
    """
    n = 2 ** z
    if not (0 <= y < n):
        return None                       # off the top or bottom of the world
    x %= n                                # the dateline wraps rather than ends
    path = os.path.join(_cache_dir(), str(z), str(x), "%d.png" % y)
    raw = None
    if os.path.exists(path):
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError:
            raw = None
    if raw is None:
        try:
            with urllib.request.urlopen(TILE_URL.format(z=z, x=x, y=y),
                                        timeout=TIMEOUT) as r:
                raw = r.read()
        except Exception as e:                                 # noqa: BLE001
            logger.info("terrain: tile %d/%d/%d did not come (%s)", z, x, y, e)
            return None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(raw)
        except OSError as e:
            logger.info("terrain: could not cache %s (%s)", path, e)
    try:
        from PIL import Image
        a = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"),
                       dtype=np.float32)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("terrain: tile %d/%d/%d would not decode (%s)", z, x, y, e)
        return None
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0


class Grid:
    """An assembled block of tiles, and the only correct way to read it."""

    __slots__ = ("dem", "z", "x0", "y0", "res_m")

    def __init__(self, dem, z, x0, y0, res_m):
        self.dem = dem          # (rows, cols) of metres, row 0 = north
        self.z = z              # tile zoom
        self.x0 = x0            # tile column of the leftmost tile
        self.y0 = y0            # tile row of the topmost tile
        self.res_m = res_m      # ground metres per pixel at the grid's centre

    def _px(self, lats, lons):
        """Pixel coordinates in this block, unclipped. Mercator-correct."""
        n = 2 ** self.z
        fx = ((np.asarray(lons, dtype=float) + 180.0) / 360.0 * n
              - self.x0) * TILE_PX
        my = (1.0 - np.arcsinh(np.tan(np.radians(
            np.clip(np.asarray(lats, dtype=float), -85.05, 85.05))))
            / np.pi) / 2.0
        return fx, (my * n - self.y0) * TILE_PX

    def covers(self, lats, lons, margin_px=2.0):
        """Which of those points this block actually holds data for.

        sample() CLIPS to the edge rather than refusing, which is right for
        a lone grid — a ray leaving the block should trail off at the last
        real elevation rather than crash. It is wrong for a caller merging
        two grids, which needs to know where one stops being an answer.
        The margin keeps the bilinear stencil off the outermost row.
        """
        fx, fy = self._px(lats, lons)
        h, w = self.dem.shape
        return ((fx >= margin_px) & (fx <= w - 1 - margin_px)
                & (fy >= margin_px) & (fy <= h - 1 - margin_px))

    def sample(self, lats, lons):
        """Bilinear elevation at (lats, lons). Mercator-correct."""
        h, w = self.dem.shape
        fx, fy = self._px(lats, lons)
        fx = np.clip(fx, 0, w - 1.001)
        fy = np.clip(fy, 0, h - 1.001)
        x0 = fx.astype(int)
        y0 = fy.astype(int)
        tx = fx - x0
        ty = fy - y0
        d00 = self.dem[y0, x0]
        d01 = self.dem[y0, x0 + 1]
        d10 = self.dem[y0 + 1, x0]
        d11 = self.dem[y0 + 1, x0 + 1]
        return ((d00 * (1 - tx) + d01 * tx) * (1 - ty)
                + (d10 * (1 - tx) + d11 * tx) * ty)


def get_grid(lat, lon, radius_km, zoom=ZOOM):
    """Tiles covering `radius_km` around (lat, lon), as a Grid, or None.

    None whenever the block would be incomplete: a skyline with a hole in it
    draws a cliff where there is a missing tile, which is worse than falling
    back to the coarse DEM. One missing tile is allowed to fail the whole
    thing on purpose.
    """
    dlat = radius_km / 111.0
    dlon = radius_km / 111.0 / max(math.cos(math.radians(lat)), 0.02)
    n = 2 ** zoom
    x_lo = int(math.floor((lon - dlon + 180.0) / 360.0 * n))
    x_hi = int(math.floor((lon + dlon + 180.0) / 360.0 * n))
    y_lo = int(math.floor(_merc_y(min(85.0, lat + dlat)) * n))
    y_hi = int(math.floor(_merc_y(max(-85.0, lat - dlat)) * n))
    nx, ny = x_hi - x_lo + 1, y_hi - y_lo + 1
    if nx <= 0 or ny <= 0:
        return None
    if nx * ny > MAX_TILES:
        logger.warning("terrain: %d tiles is more than the cap of %d",
                       nx * ny, MAX_TILES)
        return None

    jobs = [(x_lo + i, y_lo + j) for j in range(ny) for i in range(nx)]
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(_fetch_tile, zoom, x, y): (x, y) for x, y in jobs}
        for f in concurrent.futures.as_completed(futs):
            out[futs[f]] = f.result()

    dem = np.zeros((ny * TILE_PX, nx * TILE_PX), dtype=np.float32)
    for (x, y), t in out.items():
        if t is None:
            logger.info("terrain: incomplete block around %.3f, %.3f", lat, lon)
            return None
        j, i = y - y_lo, x - x_lo
        dem[j * TILE_PX:(j + 1) * TILE_PX, i * TILE_PX:(i + 1) * TILE_PX] = t

    res = 156543.03392 * math.cos(math.radians(lat)) / (2 ** zoom)
    return Grid(dem, zoom, x_lo, y_lo, res)


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _la = float(sys.argv[1]) if len(sys.argv) > 2 else 39.8561
    _lo = float(sys.argv[2]) if len(sys.argv) > 2 else -104.6737
    _g = get_grid(_la, _lo, 150.0)
    if _g is None:
        print("no grid")
        raise SystemExit(1)
    print("grid %s at z%d, %.0f m/px, %.1f MB in memory"
          % (_g.dem.shape, _g.z, _g.res_m, _g.dem.nbytes / 1e6))
    print("elevation here: %.0f m"
          % _g.sample(np.array([_la]), np.array([_lo]))[0])
