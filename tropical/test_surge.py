"""Regression tests for the storm-surge inundation product (tc_surge.py).

Storm surge used to be an OVERLAY on the cone slide, drawn by
``tropical_atl.fetch_and_plot_storm_surge`` (+ its epac twin). It is now its own
standalone, coastal-framed product: ``tc_surge.render_storm_surge``, built from a
separable fetch/decode helper (``fetch_inundation_raster``) and a draw helper
(``draw_surge_fill``) so the render logic can be exercised without network or a
full figure.

The 2026-07 bug this file was born to lock down: the contourf ``levels`` ended in
``np.inf``, which with ``extend='max'`` raised "upper_level must be larger than
lower_level" on EVERY draw. The whole thing was wrapped in try/except -> the
layer silently never rendered even when NHC HAD published an inundation product.
Fixed by a finite (100 ft) ceiling. These tests drive the REAL code against a
synthetic in-memory GeoTIFF (network monkeypatched), so a reintroduced np.inf --
or any draw exception -- fails loudly. No network.

Run: ./.venv-1/bin/python3 test_surge.py"""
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
import shutil
import asyncio
import tempfile
import zipfile
from io import BytesIO

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.contour import QuadContourSet
import cartopy.crs as ccrs
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_bounds

import tc_surge as S

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


# --- Build a synthetic inundation product: one .tif inside a .zip -----------
# Surge ramps 0..25 ft across a small Florida-coast box, so it spans every
# legend bin including the >18 ft (red) region the np.inf level was meant for.
# One corner cell is set to a NODATA sentinel to exercise the NaN masking.
NODATA = -9999.0


def make_inundation_zip():
    h = w = 40
    data = np.linspace(0.0, 25.0, h * w, dtype='float32').reshape(h, w)
    data[0, 0] = NODATA
    transform = from_bounds(-82, 24, -78, 28, w, h)
    profile = dict(driver='GTiff', height=h, width=w, count=1,
                   dtype='float32', crs='EPSG:4326', transform=transform,
                   nodata=NODATA)
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(data, 1)
        tif_bytes = mem.read()
    zbuf = BytesIO()
    with zipfile.ZipFile(zbuf, 'w') as z:
        z.writestr('al02_2026_inundation.tif', tif_bytes)
    return zbuf.getvalue()


class FakeResp:
    def __init__(self, status, content=b''):
        self.status_code = status
        self.content = content


def patched_get(zip_bytes, status=200):
    def _get(url, *a, **k):
        return FakeResp(status, zip_bytes if status == 200 else b'')
    return _get


def fresh_ax():
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent([-82, -78, 24, 28])
    return fig, ax


zip_bytes = make_inundation_zip()
_orig_get = S.requests.get

# === 1. fetch/decode happy path: returns grids, nodata -> NaN ==============
try:
    S.requests.get = patched_get(zip_bytes, 200)
    raster = S.fetch_inundation_raster('al022026')
    check("published product -> returns a (lons, lats, depth) triple",
          isinstance(raster, tuple) and len(raster) == 3, f"got {type(raster).__name__}")
    if raster:
        lons, lats, depth = raster
        check("grids share the raster shape",
              lons.shape == depth.shape == lats.shape == (40, 40),
              f"{lons.shape} / {lats.shape} / {depth.shape}")
        check("NODATA cell decoded to NaN (masked, not -9999)",
              np.isnan(depth[0, 0]) and np.isfinite(depth[20, 20]),
              f"corner={depth[0, 0]}")
        check("lons are western-hemisphere degrees in range",
              -82.5 <= np.nanmin(lons) and np.nanmax(lons) <= -77.5,
              f"lon range {np.nanmin(lons):.2f}..{np.nanmax(lons):.2f}")
finally:
    S.requests.get = _orig_get

# === 2. draw helper: real contourf, finite levels, covers >18 ft ===========
try:
    S.requests.get = patched_get(zip_bytes, 200)
    lons, lats, depth = S.fetch_inundation_raster('al022026')
    fig, ax = fresh_ax()
    cf = S.draw_surge_fill(ax, lons, lats, depth, ccrs.PlateCarree())
    check("draw_surge_fill returns a QuadContourSet", isinstance(cf, QuadContourSet),
          f"got {type(cf).__name__}")
    qcs = [c for c in ax.get_children() if isinstance(c, QuadContourSet)]
    check("a filled-contour set was added to the axes", len(qcs) == 1,
          f"{len(qcs)} QuadContourSet child(ren)")
    if cf is not None:
        levels = np.asarray(cf.levels, dtype=float)
        # THE regression lock: every contour level must be finite. np.inf is the bug.
        check("all contour levels are finite (no np.inf)", np.isfinite(levels).all(),
              f"levels={levels}")
        check("bins span 0 through the >18 ft red region",
              levels.min() <= 0 and levels.max() > 18,
              f"min={levels.min()}, max={levels.max()}")
    plt.close(fig)
finally:
    S.requests.get = _orig_get

# === 3. No product published (NHC 404) -> None, no raise ===================
try:
    S.requests.get = patched_get(b'', 404)
    raster = S.fetch_inundation_raster('al992026')
    check("unpublished product (404) -> returns None", raster is None, f"got {raster!r}")
finally:
    S.requests.get = _orig_get

# === 4. Footprint framing: a coastal window around the wet cells ===========
try:
    S.requests.get = patched_get(zip_bytes, 200)
    lons, lats, depth = S.fetch_inundation_raster('al022026')
    ext = S._footprint_extent(lons, lats, depth)
    check("_footprint_extent returns a 4-tuple", isinstance(ext, tuple) and len(ext) == 4,
          f"got {ext!r}")
    if ext:
        lon0, lon1, lat0, lat1 = ext
        check("extent is finite and non-degenerate",
              all(np.isfinite(v) for v in ext) and lon1 > lon0 and lat1 > lat0, f"{ext}")
        check("window is centered on the footprint (~-80, ~26)",
              abs(0.5 * (lon0 + lon1) + 80) < 0.6 and abs(0.5 * (lat0 + lat1) - 26) < 0.6,
              f"center=({0.5*(lon0+lon1):.2f}, {0.5*(lat0+lat1):.2f})")
        aspect = (lon1 - lon0) / (lat1 - lat0)
        check("window matches the figure's target aspect (~1.55)", abs(aspect - 1.55) < 0.1,
              f"aspect={aspect:.3f}")
finally:
    S.requests.get = _orig_get

# === 4b. Huge raster is DECIMATED on read (the OOM regression lock) =========
# Real NHC ResultRasters are ~1.4 Gpx (Bertha adv-08 was 58126x24762); a full
# decode is ~29 GB and OOMs the box. fetch_inundation_raster must subsample to
# <= MAX_INUNDATION_DIM on the long side. Build an oversized synthetic (4000 px
# wide > the 2400 cap) and assert the returned grid came back decimated.
def make_big_zip(h=1600, w=4000):
    data = np.zeros((h, w), dtype='uint8')
    data[600:1000, 1500:2500] = 8  # an 8 ft surge blob (uint8 feet, like NHC)
    transform = from_bounds(-95, 28, -88, 31, w, h)
    profile = dict(driver='GTiff', height=h, width=w, count=1, dtype='uint8',
                   crs='EPSG:4269', transform=transform, nodata=0)
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(data, 1)
        tif_bytes = mem.read()
    zbuf = BytesIO()
    with zipfile.ZipFile(zbuf, 'w') as z:
        z.writestr('AL0925_2025_adv01_e10_ResultRaster.tif', tif_bytes)
    return zbuf.getvalue()


try:
    S.requests.get = patched_get(make_big_zip(), 200)
    res = S.fetch_inundation_raster('AL092025')
    check("oversized raster still decodes", res is not None,
          "None" if res is None else f"grid {res[2].shape}")
    if res:
        lons, lats, depth = res
        check("grid decimated to <= MAX_INUNDATION_DIM on the long side",
              max(depth.shape) <= S.MAX_INUNDATION_DIM,
              f"shape={depth.shape}, cap={S.MAX_INUNDATION_DIM}")
        check("grid actually shrank vs the 4000 px source (step>1)",
              max(depth.shape) < 4000, f"shape={depth.shape}")
        check("lon/lat grids match the decimated depth shape",
              lons.shape == lats.shape == depth.shape, f"{lons.shape}/{depth.shape}")
        check("the 8 ft surge blob survived decimation",
              np.nanmax(depth) == 8, f"max={np.nanmax(depth)}")
finally:
    S.requests.get = _orig_get

# === 4c. URL naming: uppercase 2-digit-year form is tried first ============
# NHC's "latest" file switched to a 2-digit year (AL0226, not AL022026) and the
# server is case-sensitive (al0226 404s). Both the 4-digit and lowercased forms
# never matched a live product -- lock the current form in as the first attempt.
try:
    tried = []

    class _R404:
        status_code = 404
        content = b''

    def _record(url, *a, **k):
        tried.append(url)
        return _R404()

    S.requests.get = _record
    S.fetch_inundation_raster('AL022026')
    check("first URL tried is the uppercase 2-digit form (AL0226)",
          bool(tried) and tried[0].rsplit('/', 1)[-1] == 'AL0226_inundation_latest.zip',
          f"first={tried[0].rsplit('/', 1)[-1] if tried else None}")
    check("every requested token is UPPERCASE (server is case-sensitive)",
          all(u.rsplit('/', 1)[-1][:2] == 'AL' for u in tried),
          f"tried={[u.rsplit('/', 1)[-1] for u in tried]}")
    check("legacy 4-digit form is tried as a fallback",
          any(u.rsplit('/', 1)[-1] == 'AL022026_inundation_latest.zip' for u in tried),
          f"tried={[u.rsplit('/', 1)[-1] for u in tried]}")
finally:
    S.requests.get = _orig_get

# === 5. render_storm_surge control flow (hermetic, no figure built) ========
_tmp = tempfile.mkdtemp(prefix='surge_test_')
try:
    # Non-NHC basin: the storm-id prefix guard returns None BEFORE any fetch.
    S.requests.get = patched_get(b'', 404)
    out = asyncio.run(S.render_storm_surge(
        basin='wpac', storm_id='WP022026', storm_name='Test', storm_type='Typhoon',
        output_dir=_tmp))
    check("JTWC-basin storm (WP) -> no surge product (None)", out is None, f"got {out!r}")

    # NHC basin but nothing published: silently no slide (None), no PNG written.
    out = asyncio.run(S.render_storm_surge(
        basin='atl', storm_id='AL992026', storm_name='Test', storm_type='Hurricane',
        lat=27.0, lon=-80.0, vmax=90, output_dir=_tmp))
    check("NHC basin, unpublished -> no slide (None)", out is None, f"got {out!r}")
    check("no PNG written when there is no surge product",
          not any(f.endswith('.png') for f in os.listdir(_tmp)),
          f"dir={os.listdir(_tmp)}")
finally:
    S.requests.get = _orig_get
    shutil.rmtree(_tmp, ignore_errors=True)

# === 6. Source guard: the surge levels never reintroduce np.inf ============
check("tc_surge.SURGE_LEVELS top is finite",
      np.isfinite(S.SURGE_LEVELS[-1]), f"levels={S.SURGE_LEVELS}")
src = open(_fb_sources.source("tc_surge")).read()
m = re.search(r'SURGE_LEVELS = \[0, 3, 6, 9, 12, 18, ([^\]]+)\]', src)
top = m.group(1).strip() if m else None
check("tc_surge.py source: surge top level literal is finite",
      top is not None and 'inf' not in top, f"top level = {top!r}")

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
