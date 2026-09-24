"""FrostByte terrain shading — ETOPO 2022 hillshade under every map's line work.

One job: give the suite's filled maps real terrain texture without touching
their colors. `draw_terrain_shading(ax)` lays a signed-alpha hillshade overlay
over LAND only — shadowed slopes darken the data fill, sunlit slopes brighten
it, flat terrain and ocean get alpha 0 and are pixel-identical to a run
without shading. Because it's an overlay (not a multiply into the fill), the
data colormap underneath stays exactly what the colorbar says it is.

DEM source: NOAA NCEI's ETOPO 2022 image service (exportImage, float32
GeoTIFF). One fetch per extent, cached forever as .npz under the shared
FrostByte cache dir — after the first render of a domain there is no network
cost, and a fetch failure (offline, NCEI down) just logs and skips shading,
never breaks a map.

Wired in at the `weather_maps._draw_geo_features` chokepoint (zorder 1.5:
above the contourf data fill at 1, below contour lines at 2 and the
coast/border stack at 3), so every product across every adapter inherits it.
Disable per-run with --no-topo or FB_NO_TOPO=1.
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

import io
import logging
import os
import urllib.request

import numpy as np

# ---------------------------------------------------------------------------
# DEM acquisition + cache
# ---------------------------------------------------------------------------

_NCEI_URL = ("https://gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics/"
             "{svc}/ImageServer/exportImage"
             "?bbox={w},{s},{e},{n}&bboxSR=4326&size={px_w},{px_h}"
             "&imageSR=4326&format=tiff&pixelType=F32&f=image")

# Tried in order, whole-fetch each: the two mosaics render the same ETOPO
# ground but degrade independently server-side (DEM_all has been seen shipping
# sparse tiled exports while DEM_global_mosaic exported clean, and retrying a
# degraded service returns the identical broken bytes).
_NCEI_SERVICES = ("DEM_all", "DEM_global_mosaic")

# The ICE SURFACE, for a question the hillshade never asks. Shading wants the
# look of the ground; boxology's terrain taper wants the height of the floor
# the air actually sits on, and over the ice sheets those two are kilometres
# apart. DEM_all is BEDROCK under the Antarctic ice: a 2026-09-16 export put
# Dome C at -247 m and Vostok at -90 m, where DEM_global_mosaic and
# ETOPO1_ice_surface both read ~3,220 m and ~3,480 m. A taper reading the
# hillshade's cache gets the rock, calls the plateau sea level, and shades it.
#
# ONE service and no fallback: a bedrock answer is the bug this exists to
# prevent, not a degraded version of the right one. A failed fetch returns
# None and the caller skips the taper for that run, as it always has.
_ICE_SURFACE_SERVICES = ("ETOPO1_ice_surface",)

# ~0.017 deg/px (≈ ETOPO 60 arc-sec native); capped so a CONUS-wide box stays
# at the render's own pixel scale (map box ≈ 2300 px at 150 dpi) instead of
# shipping a DEM finer than the figure can show.
_MAX_PX = 2600

# Per-process fetch-failure memo so an offline run pays ONE timeout per
# extent, not one per product.
_FAILED = set()

# The last overlay draw_terrain_shading made, for the next frame of the same
# box (2026-09-21). Every frame of a loop shades one extent under one light,
# and each paid ~0.2 s to re-read the DEM from its .npz and run the hillshade
# again; a render_hours worker inherits frame 0's across the fork. Kept only
# while KEEP_SHADE is on, which weather_maps turns on for the length of a
# range and off (emptying this) after it -- a long-lived process that draws
# one chart must not carry a ~45 MB overlay on. One entry: a range is one box.
KEEP_SHADE = False
_SHADE_MEMO = {}


def _cache_dir():
    try:
        import fb_paths
        d = os.path.join(fb_paths.CACHE_DIR, "topo")
    except Exception:                                        # noqa: BLE001
        d = os.path.join(_fb_sources.ROOT,
                         "cache", "topo")
    os.makedirs(d, exist_ok=True)
    return d


def _norm_extent(extent):
    """Normalize [w, e, s, n] to -180..180 longitudes, quantized to 0.25 deg so
    adapters whose extents wobble by float noise share one cache entry.
    Returns (w, e, s, n) with e possibly > 180 to flag a dateline crossing."""
    w, e, s, n = [float(v) for v in extent]
    if w > 180 and e > 180:                  # pure 0-360 style (e.g. 185..250)
        w, e = w - 360.0, e - 360.0
    s, n = max(s, -89.9), min(n, 89.9)
    q = lambda v: round(v * 4) / 4.0
    w, e, s, n = q(w), q(e), q(s), q(n)
    # A box that already goes all the way round is the WHOLE circle. The
    # global blend pads its seam (-180.5..180.25), which would otherwise read
    # as a dateline crossing and ask NCEI for a panel west of -180 that its
    # services do not cover.
    if e - w >= 360.0:
        w, e = -180.0, 180.0
    return w, e, s, n


def get_dem(extent):
    """Elevation grid (metres, row 0 = north) for [w, e, s, n], or None.
    Fetches from NCEI on first use, then serves the .npz cache. A dateline-
    crossing box (e > 180) is fetched as two panels and stitched.

    The HILLSHADE's ground: bedrock under the Antarctic ice. A question
    about where the air sits wants get_surface_elevation instead."""
    return _fetch_dem(extent, _NCEI_SERVICES, "dem", "terrain shading")


def get_surface_elevation(extent):
    """Top-of-surface elevation (metres, row 0 = north) for [w, e, s, n] --
    the ICE surface over Antarctica and Greenland -- or None. Same grid,
    orientation and dateline handling as get_dem, from ETOPO1's ice-surface
    service only, cached under its own key so neither raster can ever be
    served for the other."""
    return _fetch_dem(extent, _ICE_SURFACE_SERVICES, "icesfc",
                      "the boxology terrain taper")


def _fetch_dem(extent, services, prefix, what):
    """get_dem's body, for whichever services and cache key prefix: the
    first service whose export is clean wins and is cached forever."""
    w, e, s, n = _norm_extent(extent)
    if e <= w or n <= s:
        return None
    key = f"{prefix}_{w:g}_{e:g}_{s:g}_{n:g}"
    if key in _FAILED:
        return None
    path = os.path.join(_cache_dir(), key + ".npz")
    if os.path.exists(path):
        try:
            return np.load(path)["dem"]
        except Exception:                                    # noqa: BLE001
            pass                                             # refetch below

# One deg/px scale for the WHOLE box, shared by both dateline panels — panels
    # sized independently would stitch two different geographic scales into one
    # "uniform" grid and shear the far side of the antimeridian.
    px_total = min(int((e - w) / 0.017), _MAX_PX)
    px_h = max(int(px_total * (n - s) / (e - w)), 8)

    def _panel(pw, pe, svc):
        px_w = max(int(round(px_total * (pe - pw) / (e - w))), 8)
        url = _NCEI_URL.format(svc=svc, w=pw, s=s, e=pe, n=n,
                               px_w=px_w, px_h=px_h)
        with urllib.request.urlopen(url, timeout=90) as r:
            raw = r.read()
        if not raw.startswith(b'II') and not raw.startswith(b'MM'):
            raise RuntimeError("NCEI returned non-TIFF (service error page?)")
        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        # A degraded NCEI export is a tiled GeoTIFF with unrendered tiles left
        # "sparse" (TileOffsets 0). PIL decodes each such tile from file
        # offset 0 — the TIFF's own header bytes as float32 — stamping one
        # identical garbage block per missing tile, which hillshades into a
        # banknote-like grid of noise. Reject the whole export instead.
        offsets = getattr(im, 'tag_v2', {}).get(324, ())     # 324 = TileOffsets
        if any(o == 0 for o in offsets):
            raise RuntimeError("NCEI returned a sparse GeoTIFF "
                               "(unrendered tiles; service degraded)")
        return np.asarray(im).astype(np.float32)

    last_exc = None
    for svc in services:
        try:
            if e > 180.0:                    # dateline: [w,180] + [-180,e-360]
                dem = np.hstack([_panel(w, 180.0, svc),
                                 _panel(-180.0, e - 360.0, svc)])
            else:
                dem = _panel(w, e, svc)
            # Earth spans about -11 km..+9 km; anything outside is decode
            # garbage (sparse tiles, nodata sentinels). Never let it into the
            # forever-cache.
            junk = ~np.isfinite(dem) | (np.abs(dem) > 2e4)
            if junk.any():
                raise RuntimeError(f"implausible elevations in "
                                   f"{junk.mean():.1%} of pixels (corrupt export)")
            np.savez_compressed(path, dem=dem)
            logging.info(f"topo: cached ETOPO {key} "
                         f"{dem.shape[1]}x{dem.shape[0]} ({svc})")
            return dem
        except Exception as exc:                             # noqa: BLE001
            last_exc = exc
            logging.info(f"topo: {svc} export unusable for {key} ({exc}); "
                         + ("trying fallback service"
                            if svc != services[-1] else "giving up"))
    _FAILED.add(key)
    logging.warning(f"topo: DEM fetch failed for {key} ({last_exc}); "
                    f"{what} skipped this run")
    return None


# ---------------------------------------------------------------------------
# Hillshade overlay
# ---------------------------------------------------------------------------

def _shade_rgba(dem, extent, strength, azdeg, altdeg, vert_exag):
    """Signed-alpha RGBA hillshade: black where slopes face away from the
    light, white where they face it, alpha scaled by how far the illumination
    departs from flat terrain. Flat ground and everything at/below sea level
    get alpha 0 — the overlay literally isn't there where there's no relief.
    (Below-sea-level land — Dead Sea rift, Caspian shore — goes unshaded too;
    those basins are flat enough that nothing visible is lost, and the mask is
    what keeps ETOPO's bathymetry from shading the ocean.)"""
    from matplotlib.colors import LightSource
    # Belt-and-braces vs a poisoned cache written before get_dem validated:
    # junk values go to 0 so they take the flat/ocean alpha-0 path instead of
    # overflowing vert_exag * elevation inside hillshade.
    dem = np.where(np.isfinite(dem) & (np.abs(dem) < 2e4), dem, 0.0)
    w, e, s, n = extent
    h_px, w_px = dem.shape
    lat_mid = np.radians((s + n) / 2.0)
    dx = (e - w) * 111320.0 * max(np.cos(lat_mid), 0.05) / w_px
    dy = (n - s) * 111320.0 / h_px
    ls = LightSource(azdeg=azdeg, altdeg=altdeg)
    shade = ls.hillshade(dem, vert_exag=vert_exag, dx=dx, dy=dy)
    flat = float(ls.hillshade(np.zeros((3, 3)), dx=1.0, dy=1.0)[1, 1])
    # hillshade emits NaN where the surface is perfectly flat (zero-magnitude
    # normal, hence the colors.py divide warning); NaN alpha must never reach
    # imshow, and flat means "no shading" anyway.
    shade = np.nan_to_num(shade, nan=flat)
    mod = shade - flat                       # <0 shadow, >0 sunlit
    rgba = np.zeros(dem.shape + (4,), dtype=np.float32)
    rgba[..., :3] = (mod > 0)[..., None]     # white highlights, black shadows
    rgba[..., 3] = np.clip(np.abs(mod) * strength / max(flat, 0.3), 0.0, 0.85)
    rgba[dem <= 0, 3] = 0.0
    return rgba


def draw_terrain_shading(ax, extent=None, strength=0.65, zorder=1.5,
                         azdeg=315, altdeg=45, vert_exag=8.0):
    """Overlay ETOPO hillshading on a cartopy map axes. Land only; no-op (with
    a logged warning at most) when the DEM is unavailable or the axes' extent
    can't be expressed in PlateCarree. Non-PlateCarree projections go through
    cartopy's imshow reprojection.

    strength -- overall opacity scale; 0.65 is the suite default Evan picked
                (ridges/valleys clearly legible under the data fill).
    zorder   -- 1.5 tucks it above contourf fills (1) and below contour lines
                (2), barbs, labels and the coast/border stack (3)."""
    import cartopy.crs as ccrs
    try:
        if extent is None:
            if isinstance(ax.projection, ccrs.PlateCarree):
                # Native coords are degrees offset from central_longitude —
                # recover the true window directly. get_extent(PlateCarree())
                # on a cl=180 axes folds a dateline-crossing box to a bogus
                # global -180..180 span.
                x0, x1, y0, y1 = ax.get_extent()
                cl = ax.projection.proj4_params.get('lon_0', 0.0)
                extent = (x0 + cl, x1 + cl, y0, y1)
            else:
                extent = ax.get_extent(ccrs.PlateCarree())
    except Exception as exc:                                 # noqa: BLE001
        logging.warning(f"topo: no PlateCarree extent for these axes ({exc}); "
                        "terrain shading skipped")
        return None
    w, e, s, n = _norm_extent(extent)
    # get_dem keys its file on this same normalized box, so the key is exact
    key = (w, e, s, n, strength, azdeg, altdeg, vert_exag)
    rgba = _SHADE_MEMO.get(key) if KEEP_SHADE else None
    if rgba is None:
        dem = get_dem(extent)
        if dem is None:
            return None
        rgba = _shade_rgba(dem, (w, e, s, n), strength, azdeg, altdeg,
                           vert_exag)
        if KEEP_SHADE:
            rgba.setflags(write=False)   # shared by every frame that reuses it
            _SHADE_MEMO.clear()
            _SHADE_MEMO[key] = rgba
    # imshow extent must match the fetched panel; a dateline-crossing DEM was
    # stitched on a continuous axis, which PlateCarree handles via e > 180.
    if e <= w:
        e += 360.0
    if KEEP_SHADE and not isinstance(ax.projection, ccrs.PlateCarree):
        try:
            return _imshow_warped(ax, rgba, (w, e, s, n), key, zorder)
        except Exception as exc:                         # noqa: BLE001
            logging.info(f"topo: warp memo skipped ({exc})")
    return ax.imshow(rgba, origin='upper', extent=(w, e, s, n),
                     transform=ccrs.PlateCarree(), zorder=zorder,
                     interpolation='bilinear')


def _imshow_warped(ax, rgba, extent, key, zorder):
    """GeoAxes.imshow's reprojection of the overlay, done here so the next
    frame of the same window can reuse it. Every frame of a NEXRAD loop
    (azimuthal equidistant about the site) re-warped the same hillshade into
    the same window, ~1 s a frame (2026-09-24). The steps are cartopy's own
    (0.25: flip to 'lower', warp_array at its regrid shape, the masked-RGBA
    workaround), so the picture is the one imshow would have drawn. One
    entry, cleared with _SHADE_MEMO: only while KEEP_SHADE is on."""
    import cartopy.crs as ccrs
    target_extent = ax.get_extent(ax.projection)
    shape = ax._regrid_shape_aspect(750, target_extent)
    wkey = (key, ax.projection.proj4_init,
            tuple(round(float(v), 3) for v in target_extent),
            tuple(np.atleast_1d(shape).tolist()))
    hit = _SHADE_MEMO.get(wkey)
    if hit is None:
        from cartopy.img_transform import warp_array
        img, wext = warp_array(rgba[::-1], source_proj=ccrs.PlateCarree(),
                               source_extent=extent,
                               target_proj=ax.projection, target_res=shape,
                               target_extent=target_extent,
                               mask_extrapolated=True)
        if np.ma.is_masked(img) and len(img.shape) > 2:
            old = img
            img = np.ones(old.shape[:2] + (4,), dtype=old.dtype)
            img[:, :, :3] = old[:, :, :3]
            img[:, :, 3] = old[:, :, 3]
            img[np.any(old[:, :, :3].mask, axis=2), 3] = 0
        hit = (img, tuple(wext))
        for k in [k for k in _SHADE_MEMO if len(k) == 4]:
            del _SHADE_MEMO[k]           # one warped window at a time
        _SHADE_MEMO[wkey] = hit
    img, wext = hit
    return ax.imshow(img, origin='lower', extent=wext,
                     transform=ax.projection, zorder=zorder,
                     interpolation='bilinear')
