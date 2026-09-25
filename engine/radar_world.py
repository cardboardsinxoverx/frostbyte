#!/usr/bin/env python3
"""FrostByte worldwide radar — themed frames from the RainViewer global composite.

Extends the radar suite beyond the MRMS US/territory domains: RainViewer
aggregates 1000+ radars across 150+ countries into a single keyless tiled
composite (https://www.rainviewer.com/api.html). We pull the map tiles, DECODE
the served palette back into estimated dBZ, and re-render through the exact
same FrostByte pipeline radar_mrms uses (dark bed, NEXRAD ramp, glass header,
cities, watermark, flip-player animation manifest) — so a Tokyo frame reads
like a Tulsa frame.

Decode provenance (2026-07-26): the free tile endpoint now serves ONE frozen
rendering (color/options URL params are ignored, verified: byte-identical
tiles for color 0/1/2/4/8), so the old "black & white = raw dBZ" trick is
gone. The palette below was calibrated EMPIRICALLY against MRMS
MergedReflectivityQCComposite over an active CONUS storm cluster at a matched
timestamp (~156k px): per-color MRMS medians are monotone along each hue ramp
(tan≈4-14, cyan→blue 15-30, yellow→orange 30-40) and the mapping is pinned to
those; the red→dark-red top end is mildly de-attenuated (medians compress to
~38-43 under the ~10-min slot offset — moving cores smear their own colors) to
design stops 40→50, pink = hail ≥53. Decoded-vs-MRMS: r=0.62 pixelwise,
bias −2 dBZ, bin medians land in-bin. Estimated intensity, honest labeling.

TOS note: the RainViewer public API is free for personal/educational use with
attribution (rendered into every frame's byline); commercial use requires a
RainViewer license. Rate limit 100 tile requests/IP/min and zoom capped at 7
since the 2026-01-01 API cut-back (which also removed nowcast frames, the
satellite IR layer, and every color scheme but Universal Blue — the palette
decode below targets what is actually served, so it was unaffected). The
fetcher watches the x-ratelimit headers, backs off on 429, paces itself
against the ceiling, and slot-caches every tile on disk (tile URLs are
immutable per 10-min frame), so re-renders and animation reruns are nearly
network-free.

Usage:
    .venv-1/bin/python radar_world.py europe
    .venv-1/bin/python radar_world.py japan --animate --frames 12 --fps 5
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
import os
import re
import io
import sys
import math
import time
import shutil
import hashlib
import tempfile
import logging
import argparse
import threading
from collections import deque
import subprocess
import multiprocessing
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from datetime import datetime, timezone

import numpy as np
import requests
from PIL import Image

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.cm import ScalarMappable
from matplotlib.colors import ListedColormap
import cartopy.crs as ccrs

logging.basicConfig(level=logging.INFO, format='%(message)s')
log = logging.getLogger('radar_world')

# The MRMS module is the style/theme chokepoint: reflectivity ramp + product
# style dict, MAP_BG, the PROGRESS/_emit contract, the spawn-pool helpers and
# (via its own guarded import) the sat.py glass theme. Importing it keeps the
# two radar engines pixel-identical by construction.
import radar_mrms as rm

try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

# Worldwide reference layers (sat.py): NE major highways + the shared cities
# declutter. draw_us_overlays comes via rm (it has a no-op fallback there).
try:
    from sat import draw_major_roads_intl
except Exception:                                          # pragma: no cover
    def draw_major_roads_intl(*_a, **_k):
        pass

MANIFEST_URL = "https://api.rainviewer.com/public/weather-maps.json"
TILE_SIZE = 512
USER_AGENT = "FrostByte (worldwide radar; personal/educational)"
RV_CACHE_TTL_S = 6 * 3600          # matches the fb_mrms_* slot-cache lifetime
RV_FRAME_COUNT = 13                # RainViewer keeps ~13 past frames (10-min steps)

# Region crops: (lon_min, lon_max, lat_min, lat_max). All chosen to sit over
# real member networks of the composite (Europe/E.Asia/Oceania/Americas/...);
# 'world' is the whole-composite overview. Coverage inside a box can still be
# partial (the faint coverage tint marks where radars actually see).
WORLD_REGIONS = {
    "world":     (-179.9, 179.9, -60.0, 72.0),
    "europe":    (-11.5, 32.0, 34.5, 61.5),
    "uk":        (-11.0, 3.5, 49.0, 59.8),
    "centeuro":  (2.0, 25.0, 44.0, 55.5),
    "iberia":    (-10.5, 5.0, 35.0, 44.5),
    "italy":     (6.0, 20.0, 36.0, 47.5),
    "balkans":   (13.0, 30.0, 34.5, 48.5),
    "nordics":   (2.0, 32.0, 54.0, 71.5),
    "japan":     (127.0, 148.0, 29.0, 46.5),
    # The Ryukyus sit south of the japan box's 29N floor. Their own frame runs
    # Yonaguni to Amami on the JMA sites in the composite (Itokazu, Nago,
    # Miyako, Ishigaki), with Okinawa itself mid-box.
    "okinawa":   (122.5, 132.0, 23.5, 29.5),
    "korea":     (123.0, 132.5, 32.0, 40.0),
    "taiwan":    (117.0, 124.5, 20.5, 26.5),
    # China: national overview + SPC-style subsectors. The CMA network is real
    # ground radar in the composite (coverage layer confirms ~70% of the east;
    # the far west is sparse site circles — the fog layer shows exactly where).
    "china":     (73.0, 135.0, 17.5, 54.0),
    "nechina":   (118.0, 135.5, 38.0, 53.5),
    "nchina":    (105.0, 122.5, 32.0, 43.0),
    "echina":    (112.0, 123.5, 24.5, 34.5),
    "schina":    (103.5, 118.0, 17.5, 26.5),
    "swchina":   (96.5, 110.5, 20.5, 34.5),
    "sea":       (95.0, 122.0, -9.0, 22.0),
    "india":     (66.0, 94.0, 5.5, 30.0),
    "mideast":   (25.0, 60.0, 12.0, 42.0),
    "australia": (111.0, 155.5, -45.0, -9.0),
    "seaus":     (137.0, 155.5, -40.5, -25.0),
    "nz":        (164.0, 179.5, -48.5, -33.0),
    "canada":    (-131.0, -52.0, 41.5, 62.0),
    "mexico":    (-118.5, -85.0, 13.0, 33.5),
    "samerica":  (-76.0, -33.0, -45.0, 3.0),
    "safrica":   (14.0, 34.5, -36.0, -21.0),
}

REGION_TITLE = {
    "world": "Global Composite", "europe": "Europe", "uk": "UK & Ireland",
    "centeuro": "Central Europe", "iberia": "Iberia", "italy": "Italy",
    "balkans": "Balkans & Greece", "nordics": "Nordics & Baltics",
    "japan": "Japan", "okinawa": "Okinawa & Ryukyus",
    "korea": "Korean Peninsula", "taiwan": "Taiwan",
    "china": "China", "nechina": "Northeast China", "nchina": "North China",
    "echina": "East China", "schina": "South China", "swchina": "Southwest China",
    "sea": "SE Asia", "india": "India", "mideast": "Middle East",
    "australia": "Australia", "seaus": "SE Australia", "nz": "New Zealand",
    "canada": "Canada", "mexico": "Mexico", "samerica": "South America",
    "safrica": "Southern Africa",
}

# RainViewer's published ceiling since the 2026-01-01 cut-back. It was ~500/min
# before, and the tile budget below was sized against that: 26 tiles a frame,
# which put a 13-frame loop at ~340 requests in a burst — over the new window by
# three times, and paid for in 429 backoff.
RV_RATE_LIMIT = 100          # requests / IP / minute
RV_RATE_BUDGET = 90          # what we'll actually spend of it, leaving headroom
# A STILL can have the whole window; only a loop has to share it. Keeping these
# separate is the point: dropping every render to a loop-sized budget would
# have cost the single-frame products a zoom level for a ceiling they were
# never near.
SINGLE_FRAME_TILES = 40
MIN_TILES_PER_FRAME = 8      # floor: below this the frame is too coarse to read
ZOOM_OVERRIDE = {"world": 3}


def _tiles_per_frame(n_frames=1):
    """Tile budget for one frame of an `n_frames` render, against the rate
    ceiling. A 13-frame loop lands near the window; a still gets the lot."""
    n = max(1, int(n_frames))
    if n == 1:
        return SINGLE_FRAME_TILES
    return max(MIN_TILES_PER_FRAME, min(SINGLE_FRAME_TILES, RV_RATE_BUDGET // n))


def _region_extent(region):
    if region not in WORLD_REGIONS:
        raise ValueError(f"Unknown region '{region}'. Choose: {', '.join(WORLD_REGIONS)}")
    return WORLD_REGIONS[region]


# ==========================================================================
# Palette decode (see module docstring for calibration provenance)
# ==========================================================================
def _anchor_table():
    """(rgba, dbz) anchors for the served RainViewer rendering."""
    anchors = []
    # translucent tan 'drizzle' ramp — alpha carries the intensity (20..190)
    tan = [(99, 97, 89, 20), (102, 99, 90, 25), (105, 102, 92, 30), (108, 104, 93, 36),
           (111, 107, 95, 41), (114, 110, 97, 46), (117, 112, 98, 52), (120, 115, 100, 57),
           (124, 117, 101, 62), (127, 120, 103, 68), (130, 123, 105, 73), (133, 125, 106, 78),
           (136, 128, 108, 84), (139, 130, 109, 89), (142, 133, 111, 94), (146, 136, 113, 100),
           (158, 147, 117, 110), (170, 158, 121, 120), (182, 169, 126, 130), (194, 180, 130, 140),
           (206, 192, 135, 150), (210, 196, 139, 160), (214, 200, 143, 170), (218, 204, 147, 180),
           (222, 208, 151, 190)]
    for i, c in enumerate(tan):
        anchors.append((c, 4.0 + 10.0 * i / (len(tan) - 1)))
    # cyan -> deep blue: 15..30 dBZ (empirical medians, monotone)
    blues = [(136, 221, 238), (108, 209, 235), (81, 197, 232), (54, 186, 229),
             (27, 174, 226), (0, 163, 224), (0, 154, 213), (0, 145, 202),
             (0, 136, 191), (0, 127, 180), (0, 119, 170), (0, 112, 163),
             (0, 105, 156), (0, 98, 149), (0, 91, 142), (0, 85, 136),
             (0, 81, 128), (0, 78, 120), (0, 74, 112), (0, 71, 104)]
    for i, c in enumerate(blues):
        anchors.append((c + (255,), 15.0 + 15.0 * i / (len(blues) - 1)))
    # yellow -> orange: 30..40
    yell = [(255, 238, 0), (255, 224, 0), (255, 210, 0), (255, 197, 0), (255, 183, 0),
            (255, 170, 0), (255, 159, 0), (255, 149, 0), (255, 139, 0), (255, 129, 0)]
    for i, c in enumerate(yell):
        anchors.append((c + (255,), 30.0 + 10.0 * i / (len(yell) - 1)))
    # red -> dark red: 40..50 (de-attenuated; see docstring)
    reds = [(255, 68, 0), (242, 54, 0), (230, 40, 0), (217, 27, 0), (205, 13, 0),
            (193, 0, 0), (168, 0, 0), (143, 0, 0), (118, 0, 0), (93, 0, 0)]
    for i, c in enumerate(reds):
        anchors.append((c + (255,), 40.0 + 10.0 * i / (len(reds) - 1)))
    # pink = hail / extreme top of their scale
    for c, d in [((255, 170, 255, 255), 53.0), ((255, 159, 255, 255), 55.0),
                 ((255, 148, 255, 255), 57.0)]:
        anchors.append((c, d))
    return anchors


_DECODER = None            # (KDTree over weighted RGBA, dbz array) — lazy


def _decoder():
    global _DECODER
    if _DECODER is None:
        from scipy.spatial import cKDTree
        anchors = _anchor_table()
        cols = np.array([c for c, _ in anchors], dtype=float)
        dbz = np.array([d for _, d in anchors], dtype=float)
        # alpha weighted half a color channel: it separates the tan ramp's
        # levels without letting opacity dominate hue for the solid colors.
        _DECODER = (cKDTree(np.column_stack([cols[:, :3], cols[:, 3] * 0.5])), dbz)
    return _DECODER


def decode_rgba(rgba):
    """RainViewer served-palette RGBA image (H,W,4 uint8) -> float32 estimated
    dBZ (NaN where transparent = no echo / no data). Nearest-anchor lookup on
    the image's UNIQUE colors (smoothing blends stay on-ramp)."""
    tree, dbz = _decoder()
    flat = rgba.reshape(-1, 4)
    vis = flat[:, 3] > 0
    out = np.full(flat.shape[0], np.nan, dtype=np.float32)
    if vis.any():
        uniq, inv = np.unique(flat[vis], axis=0, return_inverse=True)
        q = np.column_stack([uniq[:, :3].astype(float), uniq[:, 3].astype(float) * 0.5])
        _, idx = tree.query(q)
        out[vis] = dbz[idx][inv].astype(np.float32)
    return out.reshape(rgba.shape[:2])


# ==========================================================================
# Tile fetch (slippy-map Web Mercator, size 512, zoom <= 7)
# ==========================================================================
_SESSION = None
_SESSION_LOCK = threading.Lock()


def _session():
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            s = requests.Session()
            s.headers["User-Agent"] = USER_AGENT
            _SESSION = s
    return _SESSION


def fetch_manifest():
    r = _session().get(MANIFEST_URL, timeout=20)
    r.raise_for_status()
    return r.json()


def _tile_xy(lon, lat, z):
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


def tile_count(extent, z):
    """Tiles one frame of `extent` takes at zoom `z`."""
    lon0, lon1, lat0, lat1 = extent
    x0, _ = _tile_xy(lon0, lat0, z); x1, _ = _tile_xy(lon1, lat0, z)
    _, y0 = _tile_xy(lon0, lat1, z); _, y1 = _tile_xy(lon0, lat0, z)
    return (int(x1) - int(x0) + 1) * (int(y1) - int(y0) + 1)


def _pick_zoom(extent, region=None, n_frames=1):
    """Highest zoom (3..7) whose tile count fits the per-frame budget.

    7 is also RainViewer's own ceiling since the 2026-01-01 cut-back, so the
    range doubles as the served limit.
    """
    if region in ZOOM_OVERRIDE:
        return ZOOM_OVERRIDE[region]
    budget = _tiles_per_frame(n_frames)
    best = 3
    for z in range(3, 8):
        if tile_count(extent, z) <= budget:
            best = z
    return best


def loop_budget(extent, zoom, n_frames):
    """(zoom, n_frames) for a loop over `extent` that fits the rate window.

    FRAMES give way before RESOLUTION, which is the opposite of what the
    rendered products do and right for the caller this exists for: the GUI's
    picker map, where the imagery is the thing you aim at. A globe at zoom 3 is
    ~32 tiles, so 12 frames of it is 384 requests against a 100/min ceiling --
    four minutes of paced fetching for a map that refetches itself every five.
    Trimming to what the window holds gives a short loop now instead of a long
    one after the next refresh has already started.

    It also self-corrects in the direction people actually work: drilling into
    a box shrinks the frame, which cuts the tiles per frame, which buys the
    frames back. A drilled-in sector runs the full loop.
    """
    z = max(3, min(7, int(zoom)))
    # Step down only if even a STILL would be extravagant at this zoom.
    while z > 3 and tile_count(extent, z) > SINGLE_FRAME_TILES:
        z -= 1
    per = max(1, tile_count(extent, z))
    return z, max(1, min(int(n_frames), RV_RATE_BUDGET // per))


# Request pacing. The budget above is what a render PLANS to spend; this is
# what stops it spending faster than the window refills. A 13-frame loop is
# ~104 requests, so without pacing the tail of it lands past the ceiling and
# takes a 15 s backoff to learn that. The bucket is per process and shared by
# the tile ThreadPoolExecutors, which is where every request actually comes
# from -- animate() fetches all its grids in the parent before the render pool
# forks.
_rv_calls = deque()
_rv_pace_lock = threading.Lock()


class Cancelled(Exception):
    """The caller's `keep_going()` said no: nobody wants this tile any more."""


def _still_wanted(keep_going):
    """False once `keep_going()` says the fetch has been abandoned. A check
    that raises counts as still wanted, so a broken one never blanks a map."""
    if keep_going is None:
        return True
    try:
        return bool(keep_going())
    except Exception:                                        # noqa: BLE001
        return True


def _rv_pace(keep_going=None):
    """Block until another request fits inside the trailing 60 s window.

    `keep_going()`, if given, is asked again every half second of the wait,
    and a no raises Cancelled WITHOUT taking a slot. The window is one deque
    for the whole process, and the GUI's radar map sizes each loop to fill it
    on its own (loop_budget): a loop the reader has already clicked away from
    used to sit here and spend the next minute's requests on frames nobody
    would see, while the loop they clicked through to waited behind it."""
    logged = False
    while True:
        with _rv_pace_lock:
            now = time.monotonic()
            while _rv_calls and now - _rv_calls[0] >= 60.0:
                _rv_calls.popleft()
            if len(_rv_calls) < RV_RATE_BUDGET:
                _rv_calls.append(now)
                return
            wait = 60.0 - (now - _rv_calls[0])
        if not _still_wanted(keep_going):
            raise Cancelled()
        if keep_going is None or not logged:
            log.info("Pacing against RainViewer's %d/min ceiling; %.0fs...",
                     RV_RATE_LIMIT, wait)
            logged = True
        time.sleep(max(0.1, min(wait, 60.0 if keep_going is None else 0.5)))


def _rv_get(url, keep_going=None):
    """GET a tile, paced under the rate ceiling, with 429 backoff on top.
    Returns response bytes. Raises Cancelled once `keep_going()` says no
    (see _rv_pace)."""
    s = _session()
    for attempt in range(4):
        if not _still_wanted(keep_going):
            raise Cancelled()
        _rv_pace(keep_going)
        r = s.get(url, timeout=30)
        if r.status_code == 429:
            wait = 15 * (attempt + 1)
            log.warning("RainViewer rate limit hit; backing off %ds...", wait)
            time.sleep(wait)
            continue
        r.raise_for_status()
        try:
            used = int(r.headers.get("x-ratelimit-used", "0"))
            limit = int(r.headers.get("x-ratelimit-limit", "100"))
            if used > limit - 12:
                log.info("Nearing RainViewer rate ceiling (%d/%d); easing off 20s.",
                         used, limit)
                time.sleep(20)
        except ValueError:
            pass
        return r.content
    raise RuntimeError("RainViewer tile fetch kept hitting the rate limit (429).")


def _fetch_tile(host, path, z, x, y, keep_going=None):
    """One tile as (512,512,4) uint8, slot-cached on disk. Tile URLs are
    immutable (the frame path embeds its timestamp hash), so the cache never
    goes stale inside its TTL; the color/options segment is fixed since the
    server ignores it anyway. `keep_going` reaches the download only (see
    _rv_pace); a tile already on disk costs nothing to read."""
    url = f"{host}{path}/{TILE_SIZE}/{z}/{x}/{y}/2/1_1.png"
    cache_dir = tempfile.gettempdir()
    key = hashlib.sha1(url.encode()).hexdigest()[:12]
    cpath = os.path.join(cache_dir, f"fb_rvtile_{key}.png")
    data = None
    try:
        if os.path.getsize(cpath) > 0:
            with open(cpath, 'rb') as f:
                data = f.read()
    except OSError:
        pass
    if data is None:
        data = _rv_get(url, keep_going=keep_going)
        part = f"{cpath}.part{os.getpid()}"
        try:
            with open(part, 'wb') as f:
                f.write(data)
            os.replace(part, cpath)
        except OSError:
            pass
    im = Image.open(io.BytesIO(data)).convert("RGBA")
    return np.asarray(im)


def _sweep_tile_cache():
    cache_dir = tempfile.gettempdir()
    try:
        now = time.time()
        for fn in os.listdir(cache_dir):
            if fn.startswith("fb_rvtile_"):
                p = os.path.join(cache_dir, fn)
                if now - os.path.getmtime(p) > RV_CACHE_TTL_S:
                    os.remove(p)
    except OSError:
        pass


def _stitch_tiles(host, path, extent, z, workers=6, keep_going=None):
    """Stitch all tiles covering `extent` at zoom `z` into one RGBA mosaic.
    Returns (lon_centers, lat_centers, rgba) cropped to the extent. Longitude
    centers are exactly linear; latitude centers follow the Mercator row
    positions, so a PlateCarree pcolormesh is an EXACT reprojection (nonuniform
    cell edges, no resampling).

    `keep_going()`, if given, is asked before every tile and while a tile
    waits on the pacer; once it says no, no further tile is read or requested
    and this raises Cancelled rather than hand back a mosaic with holes."""
    lon0, lon1, lat0, lat1 = extent
    n = 2 ** z
    fx0, _ = _tile_xy(lon0, lat0, z); fx1, _ = _tile_xy(lon1, lat0, z)
    _, fy0 = _tile_xy(lon0, lat1, z); _, fy1 = _tile_xy(lon0, lat0, z)
    tx0, tx1 = max(0, int(fx0)), min(n - 1, int(fx1))
    ty0, ty1 = max(0, int(fy0)), min(n - 1, int(fy1))
    nx, ny = tx1 - tx0 + 1, ty1 - ty0 + 1

    mosaic = np.zeros((ny * TILE_SIZE, nx * TILE_SIZE, 4), dtype=np.uint8)
    jobs = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]

    def _one(txy_):
        tx, ty = txy_
        if not _still_wanted(keep_going):
            raise Cancelled()
        return tx, ty, _fetch_tile(host, path, z, tx, ty,
                                   keep_going=keep_going)

    with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as ex:
        for tx, ty, arr in ex.map(_one, jobs):
            j, i = ty - ty0, tx - tx0
            mosaic[j * TILE_SIZE:(j + 1) * TILE_SIZE,
                   i * TILE_SIZE:(i + 1) * TILE_SIZE] = arr

    px0, px1 = tx0 * TILE_SIZE, (tx1 + 1) * TILE_SIZE
    lon_edges = np.arange(px0, px1 + 1) / TILE_SIZE / n * 360.0 - 180.0
    lon_c = 0.5 * (lon_edges[:-1] + lon_edges[1:])
    ys = np.arange(ty0 * TILE_SIZE, (ty1 + 1) * TILE_SIZE + 1) / TILE_SIZE
    lat_edges = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * ys / n))))
    lat_c = 0.5 * (lat_edges[:-1] + lat_edges[1:])

    jx = np.where((lon_c >= lon0) & (lon_c <= lon1))[0]
    iy = np.where((lat_c >= lat0) & (lat_c <= lat1))[0]
    return (lon_c[jx.min():jx.max() + 1], lat_c[iy.min():iy.max() + 1],
            mosaic[iy.min():iy.max() + 1, jx.min():jx.max() + 1])


def fetch_frame_grid(host, path, extent, z, workers=6):
    """One radar frame decoded to estimated dBZ on the stitched grid."""
    lon_c, lat_c, rgba = _stitch_tiles(host, path, extent, z, workers=workers)
    return lon_c, lat_c, decode_rgba(rgba)


def fetch_coverage_grid(host, extent, z, workers=6):
    """Boolean GROUND-RADAR coverage mask (True = a radar sees this cell) from
    the static /v2/coverage/0 tiles. Encoding (verified 2026-07-26 vs known
    networks: CMA east China ~70% covered, Xinjiang sparse site circles, Hawaii
    ring, central Africa 0%): TRANSPARENT px = radar-covered, opaque BLACK px =
    no coverage — the app uses it to dim data voids, so the polarity is the
    reverse of what you'd guess. Echoes outside this mask are RainViewer's
    satellite-estimated fill, not ground radar. Best-effort: returns None on
    any failure so a frame never dies over the fog layer."""
    try:
        lon_c, lat_c, rgba = _stitch_tiles(host, "/v2/coverage/0", extent, z,
                                           workers=workers)
        return lon_c, lat_c, rgba[..., 3] == 0
    except Exception as e:
        log.warning("Coverage layer unavailable (%s); rendering without it.", e)
        return None


# ==========================================================================
# Render (mirrors radar_mrms.render_from_grib, minus the US-only layers)
# ==========================================================================
def render_from_grid(lon_c, lat_c, dbz, region, out_path, valid,
                     cities=True, coverage=None):
    extent = _region_extent(region)
    style = rm._product_style(rm.DEFAULT_PRODUCT)      # the reflectivity style
    sub = np.ma.masked_where(~np.isfinite(dbz) | (dbz < style['mask_below']), dbz)

    lon_span = extent[1] - extent[0]
    lat_span = extent[3] - extent[2]
    fig_w = 12.0
    map_frac_w, map_frac_h, map_bottom = 0.94, 0.78, 0.10
    fig_h = (fig_w * map_frac_w * (lat_span / lon_span)) / map_frac_h

    fig = plt.figure(figsize=(fig_w, fig_h), facecolor='black')
    ax = fig.add_axes([(1 - map_frac_w) / 2, map_bottom, map_frac_w, map_frac_h],
                      projection=ccrs.PlateCarree())
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ax.set_facecolor(rm.MAP_BG)
    # ETOPO terrain + land tint under the echoes (shared with radar_mrms;
    # sits at 1.35, above the coverage fog below so relief still reads in
    # radar-void zones). FB_NO_TOPO / --no-topo disables.
    rm.draw_radar_terrain(ax)

    # Faint steel FOG over the zones no ground radar sees: "clear skies" stays
    # dark bed, "no radar for 2000 km" reads as fog. Echoes inside fog zones are
    # RainViewer's satellite-estimated fill (see fetch_coverage_grid).
    if coverage is not None:
        cov_lon, cov_lat, cov = coverage
        fog = np.ma.masked_where(cov, np.ones_like(cov, dtype=np.float32))
        ax.pcolormesh(cov_lon, cov_lat, fog,
                      cmap=ListedColormap(['#20303e']), transform=ccrs.PlateCarree(),
                      shading='nearest', zorder=1.2, alpha=0.45)

    ax.pcolormesh(lon_c, lat_c, sub, cmap=style['cmap'], norm=style['norm'],
                  transform=ccrs.PlateCarree(), shading='nearest', zorder=1.5)

    # Geography: 10m + admin_1 states on tight crops, 50m country-level wide.
    res = '10m' if lon_span <= 25 else '50m'
    if rm._HAVE_THEME:
        rm._add_frost_map_features(ax, res=res, states=(lon_span <= 25), borders=True)
        rm._style_map_frame(ax, color=rm.GLASS_ACCENT, lw=2.0)
        if cities:
            draw_major_roads_intl(ax, extent)
            rm.draw_us_overlays(ax, extent, roads=False)   # shared cities layer
    else:                                                  # pragma: no cover
        import cartopy.feature as cfeature
        ax.add_feature(cfeature.COASTLINE.with_scale(res), edgecolor=rm.GLASS_ACCENT, lw=1.0)
        ax.add_feature(cfeature.BORDERS.with_scale(res), edgecolor=rm.GLASS_ACCENT,
                       linestyle=':', lw=0.9, alpha=0.85)

    cax = fig.add_axes([0.5 - 0.30, 0.045, 0.60, 0.020])
    _sm = ScalarMappable(cmap=style['cmap'], norm=style['norm']); _sm.set_array([])
    cb = fig.colorbar(_sm, cax=cax, orientation='horizontal',
                      boundaries=style['bounds'], ticks=style['ticks'],
                      extend=style['extend'])
    cb.set_label('Radar Reflectivity (dBZ, estimated)', color=rm.GLASS_ACCENT,
                 fontsize=10,
                 path_effects=[pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()])
    cb.ax.xaxis.set_tick_params(color=rm.GLASS_ACCENT, labelcolor='white', labelsize=8)
    cb.outline.set_edgecolor(rm.GLASS_ACCENT)

    vstr = valid.strftime('%Y-%m-%d %H:%M UTC') if valid else 'valid time n/a'
    title_top = f"Worldwide Radar — {REGION_TITLE.get(region, region.upper())}"
    title_bot = f"{vstr}  ·  global composite  ·  Data: RainViewer.com"
    if rm._HAVE_THEME:
        rm._frost_title_header(ax, title_top, title_bot)
    else:                                                  # pragma: no cover
        fig.suptitle(title_top + "\n" + title_bot, color='white')

    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    fig.savefig(out_path, dpi=140, facecolor=fig.get_facecolor(),
                bbox_inches='tight', pad_inches=0)
    plt.close(fig)
    log.info("Saved %s", out_path)
    return out_path


def render_frame(region, out_path, cities=True, coverage=True):
    """Fetch the newest RainViewer frame and render a single themed still."""
    extent = _region_extent(region)
    _sweep_tile_cache()
    man = fetch_manifest()
    host = man["host"]
    frame = man["radar"]["past"][-1]
    valid = datetime.fromtimestamp(frame["time"], tz=timezone.utc)
    z = _pick_zoom(extent, region)
    log.info("Newest RainViewer frame %s UTC, zoom %d", valid.strftime('%H:%M'), z)
    lon_c, lat_c, dbz = fetch_frame_grid(host, frame["path"], extent, z)
    cov = fetch_coverage_grid(host, extent, z) if coverage else None
    return render_from_grid(lon_c, lat_c, dbz, region, out_path, valid,
                            cities=cities, coverage=cov)


# ==========================================================================
# Animate — same shape (and ANIM_* manifest) as radar_mrms.animate
# ==========================================================================
def _render_frame_task(payload):
    """Spawn-pool worker: load one pre-decoded grid npz and render it."""
    WORLD_REGIONS.setdefault(payload['region'], tuple(payload['region_spec']))
    try:
        z = np.load(payload['npz'])
        cov = None
        if payload.get('cov_npz'):
            c = np.load(payload['cov_npz'])
            cov = (c['lon'], c['lat'], c['cov'])
        valid = datetime.fromtimestamp(payload['valid_epoch'], tz=timezone.utc)
        render_from_grid(z['lon'], z['lat'], z['dbz'], payload['region'],
                         payload['out'], valid, cities=payload['cities'],
                         coverage=cov)
        return payload['i'], payload['out'], None
    except Exception as e:
        return payload['i'], None, str(e)


def animate(region, out_dir, n_frames=12, fps=5, make_mp4=True,
            cities=True, coverage=True):
    extent = _region_extent(region)
    n_frames = max(2, min(int(n_frames), RV_FRAME_COUNT))
    fps = max(1, int(fps))
    _sweep_tile_cache()
    # DEM into the shared cache BEFORE the pool spawns (see rm.warm_terrain_cache).
    rm.warm_terrain_cache(extent)

    run_stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base_tag = f"{region}_{run_stamp}"
    run_dir = f"{out_dir.rstrip('/').rstrip(os.sep)}_{run_stamp}"
    os.makedirs(run_dir, exist_ok=True)

    rm._emit(0.02, f"Fetching RainViewer frame list for {region.upper()}...")
    man = fetch_manifest()
    host = man["host"]
    frames = man["radar"]["past"][-n_frames:]
    if len(frames) < 2:
        raise RuntimeError("RainViewer manifest returned <2 past frames.")
    z = _pick_zoom(extent, region, n_frames=len(frames))
    if int(n_frames) != len(frames):
        log.info("RainViewer keeps %d past frames; using %d.", RV_FRAME_COUNT, len(frames))

    # Download + decode every frame's grid up front (tiles slot-cache on disk,
    # so a rerun is nearly network-free), then fan the renders across the pool.
    cov_npz = ""
    if coverage:
        cov = fetch_coverage_grid(host, extent, z)
        if cov is not None:
            cov_npz = os.path.join(run_dir, "_coverage.npz")
            np.savez_compressed(cov_npz, lon=cov[0], lat=cov[1], cov=cov[2])

    n = len(frames)
    payloads = []
    for i, fr in enumerate(frames):
        rm._emit(0.03 + 0.40 * (i / n), f"Fetching frame {i + 1}/{n} tiles...")
        lon_c, lat_c, dbz = fetch_frame_grid(host, fr["path"], extent, z)
        npz = os.path.join(run_dir, f"_grid_{i:03d}.npz")
        np.savez_compressed(npz, lon=lon_c, lat=lat_c, dbz=dbz)
        payloads.append(dict(i=i, npz=npz, cov_npz=cov_npz, region=region,
                             region_spec=WORLD_REGIONS[region],
                             out=os.path.join(run_dir, f"_off_{i:03d}.png"),
                             valid_epoch=fr["time"], cities=cities))

    rendered = {}
    workers = rm._radar_worker_count(n)
    used_parallel = False
    if workers > 1:
        ctx = multiprocessing.get_context("spawn")
        _blas_prior = rm._pin_worker_blas_threads(1)
        ex = ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                                 initializer=rm._anim_pool_init)
        try:
            rm._emit(0.45, f"Rendering {n} frames on {workers} workers...")
            futs = [ex.submit(_render_frame_task, p) for p in payloads]
            done = 0
            for fut in as_completed(futs, timeout=max(600, 60 * n)):
                i, out, err = fut.result()
                done += 1
                if out:
                    rendered[i] = out
                else:
                    log.warning("Frame %d failed (%s); skipping.", i, err)
                rm._emit(0.45 + 0.45 * (done / n), f"Rendered {done}/{n} frames...")
            used_parallel = True
        except Exception as e:
            log.warning("Parallel world-radar render unavailable (%s); sequential.", e)
            rendered = {}
        finally:
            ex.shutdown(wait=used_parallel, cancel_futures=not used_parallel)
            rm._restore_worker_thread_env(_blas_prior)

    if not used_parallel:
        for p in payloads:
            i, out, err = _render_frame_task(p)
            if out:
                rendered[i] = out
            else:
                log.warning("Frame %d failed (%s); skipping.", i, err)
            rm._emit(0.45 + 0.45 * ((i + 1) / n), f"Rendered {i + 1}/{n} frames...")

    frames_out = []
    for j, i in enumerate(sorted(rendered)):
        final = os.path.join(run_dir, f"{base_tag}_{j:03d}.png")
        try:
            os.replace(rendered[i], final)
        except OSError:
            shutil.copyfile(rendered[i], final)
        frames_out.append(final)
    for p in payloads:                     # grids served their purpose
        try:
            os.remove(p['npz'])
        except OSError:
            pass

    if len(frames_out) < 2:
        raise RuntimeError(f"Only {len(frames_out)} frames rendered; need >=2.")
    count = len(frames_out)

    mp4_path, mp4_note = "", ""
    if make_mp4:
        ffmpeg_exe = rm._find_ffmpeg()
        if not ffmpeg_exe:
            mp4_note = "ffmpeg not found. Install ffmpeg, or: pip install imageio-ffmpeg"
            log.warning(mp4_note)
            print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
        else:
            mp4_path = os.path.join(run_dir, f"anim_{base_tag}.mp4")
            rm._emit(0.95, "Encoding MP4 (ffmpeg, crf 18)...")
            import matplotlib.image as mpimg
            try:
                h0, w0 = mpimg.imread(frames_out[0]).shape[:2]
            except Exception:
                h0, w0 = 0, 0
            if w0 >= 2 and h0 >= 2:
                w0 -= w0 % 2; h0 -= h0 % 2
                vf = (f"scale={w0}:{h0}:force_original_aspect_ratio=decrease,"
                      f"pad={w0}:{h0}:(ow-iw)/2:(oh-ih)/2:color=#1A1A1A")
            else:
                vf = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
            cmd = [ffmpeg_exe, "-y", "-framerate", str(fps),
                   "-i", os.path.join(run_dir, f"{base_tag}_%03d.png"),
                   "-vf", vf, "-c:v", "libx264", "-crf", "18",
                   "-pix_fmt", "yuv420p", mp4_path]
            try:
                subprocess.run(cmd, check=True, capture_output=True, text=True)
                log.info("Encoded MP4: %s", mp4_path)
            except subprocess.CalledProcessError as e:
                mp4_note = f"ffmpeg failed: {((e.stderr or '').strip()[-300:]) or 'unknown'}"
                log.warning(mp4_note)
                print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
                mp4_path = ""

    rm._emit(1.0, "Done")
    print(f"ANIM_FRAMES_DIR {os.path.abspath(run_dir)}")
    print(f"ANIM_FRAME_COUNT {count}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {os.path.abspath(mp4_path) if mp4_path else 'NONE'}")
    print(f"Success: world radar animation with {count} frames for {region.upper()} -> {run_dir}"
          + (f" (MP4: {mp4_path})" if mp4_path else f" (MP4: none - {mp4_note})"))
    return run_dir


def main(argv=None):
    p = argparse.ArgumentParser(
        description="FrostByte worldwide radar (RainViewer global composite)")
    p.add_argument('region', nargs='?', default='europe',
                   choices=list(WORLD_REGIONS), help="Region crop (default: europe)")
    p.add_argument('--out', default=None, help="Output PNG path (single frame)")
    p.add_argument('--animate', action='store_true',
                   help=f"Render a loop + MP4 (RainViewer keeps {RV_FRAME_COUNT} "
                        f"past frames at 10-min steps ≈ 2 h)")
    p.add_argument('--frames', type=int, default=12,
                   help="Frames in the loop (default: 12, max %d)" % RV_FRAME_COUNT)
    p.add_argument('--fps', type=int, default=5, help="Playback fps (default: 5)")
    p.add_argument('--no-mp4', action='store_true', help="Skip MP4 encode (frames only)")
    p.add_argument('--extent', nargs=4, type=float,
                   metavar=('LON_W', 'LON_E', 'LAT_S', 'LAT_N'),
                   help="Custom crop box (degrees, lon -180..180, lat -85..85; "
                        "no dateline crossing). Overrides the region positional.")
    p.add_argument('--label', default='custom',
                   help="Region name for titles/filenames with --extent")
    p.add_argument('--no-cities', dest='cities', action='store_false', default=True,
                   help="Disable the city/roads reference overlay")
    p.add_argument('--no-coverage', dest='coverage', action='store_false', default=True,
                   help="Disable the faint radar-coverage tint")
    p.add_argument('--no-topo', action='store_true',
                   help="Disable the ETOPO terrain shading under the echoes "
                        "(default: on; FB_NO_TOPO=1 works too)")
    args = p.parse_args(argv)

    if args.no_topo:
        # Env, not a module flag, so the spawn-pool render workers inherit it.
        os.environ['FB_NO_TOPO'] = '1'

    if args.extent is not None:
        lon0, lon1 = sorted(args.extent[:2])
        lat0, lat1 = sorted(args.extent[2:])
        lat0, lat1 = max(lat0, -85.0), min(lat1, 85.0)    # Mercator poles
        lon0, lon1 = max(lon0, -179.9), min(lon1, 179.9)
        if lon1 - lon0 < 0.5 or lat1 - lat0 < 0.5:
            p.error("--extent box is degenerate (<0.5°) after clamping")
        key = re.sub(r'[^A-Za-z0-9_.-]+', '_', args.label.strip()).strip('_').lower() or 'custom'
        WORLD_REGIONS[key] = (lon0, lon1, lat0, lat1)
        args.region = key

    try:
        if args.animate:
            import fb_paths
            out_dir = args.out or os.path.join(fb_paths.output_dir("radar_world"),
                                               f"anim_radar_world_{args.region}")
            animate(args.region, out_dir, n_frames=args.frames, fps=args.fps,
                    make_mp4=not args.no_mp4, cities=args.cities,
                    coverage=args.coverage)
            return 0
        import fb_paths
        out = args.out or os.path.join(fb_paths.output_dir("radar_world"),
                                       f"radar_world_{args.region}.png")
        render_frame(args.region, out, cities=args.cities, coverage=args.coverage)
    except Exception as e:
        log.error("Failed to render worldwide radar: %s", e)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
