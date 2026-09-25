"""FrostByte — NHC Peak Storm Surge inundation, as a standalone product.

Storm surge used to be an optional OVERLAY on the cone slide (a green->red
inundation blob drawn under the watches/warnings). But the inundation forecast
is a coastal, high-resolution product and the cone is a basin-scale one, so on
the cone the surge footprint was a tiny unreadable blob zoomed way out. It is
also intermittent: NHC only publishes the `<storm>_inundation_latest.zip`
GeoTIFF once surge watches/warnings are in effect, so the old cone toggle did
nothing most of the time.

This module renders it the way NHC ships it -- its OWN map, framed on the
inundation footprint itself (the threatened stretch of coast), with a real
colorbar. It is bundled into every ``spaghetti_*`` run for the NHC basins
(AL/EP/CP) exactly like the deep-layer shear close-up: always attempted, and
silently producing no slide when NHC hasn't published an inundation product for
the storm. JTWC basins (WP/IO/SH) have no analogous NHC product, so they never
bundle it.

Design mirrors ``tc_shear_closeup``: a shared, basin-parameterized module that
draws its own figure/frame/badge/colorbar/legend/watermark, reuses the host
script's ``_draw_base_features`` for the ocean/land fills, saves a timestamped
PNG, and prints the house ``✅ Generated`` line the GUI scrapes. Non-fatal: any
failure is logged and returns None so it can never take down the surrounding
spaghetti run.

Longitude: every NHC basin (Atlantic, E-Pacific, Central Pacific) sits in the
Western Hemisphere on a plain -180..180 axis, and the storm centers handed in by
``tropical_atl``/``tropical_epac`` are already normalized to that frame, so the
inundation raster and the storm marker share one frame with no dateline fold
(unlike the shear close-up's per-basin fold).
"""
import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import fb_paths
# --- end FrostByte paths ---
import logging
import zipfile
from io import BytesIO

import numpy as np
import fb_banner        # broadcast banner (shared house header)
import requests
import matplotlib
matplotlib.use('Agg')  # headless
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib import patheffects
from matplotlib.patches import FancyBboxPatch, Rectangle
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
import matplotlib.image as mpimg
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from datetime import datetime

# Brand badge (shared with every FrostByte product).
from tropical_outlook_wpac import load_badge_icon, draw_frostbyte_icon, BADGE_SIZE  # noqa: F401
# Glass palette + storm-icon dir + Saffir-Simpson colors + legend image handler.
from tropical_outlook_atl import (
    GLASS_ACCENT, GLASS_FILL, icon_dir, get_category_color, ImageHandler,
)
import fb_softfail            # records a layer this file draws but loses

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None

BYLINE_GRAY = "#9AA0A6"

# NHC publishes inundation forecasts only for its own basins, keyed by the ATCF
# storm-id prefix (so a CP storm routed through the epac script still labels
# correctly). JTWC basins (WP/IO/SH) are absent -> the product is skipped.
_BASIN_LABEL = {'AL': 'Atlantic', 'EP': 'Eastern Pacific', 'CP': 'Central Pacific'}

# Inundation depth bins (feet above ground). The finite 100 ft ceiling is
# deliberate: an ``np.inf`` top level raised "upper_level must be larger than
# lower_level" on EVERY draw when this lived on the cone, silently killing the
# layer -- see test_surge.py, which locks this line finite. ``spacing='uniform'``
# on the colorbar keeps the wide 18->100 (>18 ft, red) bin the same visual width
# as the others.
SURGE_LEVELS = [0, 3, 6, 9, 12, 18, 100]
SURGE_COLORS = ['#E6FFE6', '#CCFFCC', '#99FF99', '#66FF66', '#33FF33', 'red']

# NHC inundation ResultRasters are HUGE -- e.g. Bertha adv-08 is 58126x24762
# (~1.4 Gpx of ~30 m cells over a whole coastline). A full decode is ~29 GB and
# OOMs the box. We decimate ON READ (rasterio/GDAL subsamples block-by-block,
# never materializing the full band), capping the long side to this many pixels
# -- far more than the ~2400 px the plot can show anyway.
MAX_INUNDATION_DIM = 2400


def fetch_inundation_raster(storm_id, session=None, timeout=20):
    """Download + decode NHC's Peak Storm Surge inundation GeoTIFF for ``storm_id``.

    Returns ``(lons2d, lats2d, depth_ft2d)`` on success (arrays shaped like the
    raster grid, lon/lat in degrees, depth in feet with nodata as NaN), or
    ``None`` when NHC has not published an inundation product (a 404 is the
    NORMAL case) or on any decode failure. SYNC (requests + rasterio block) --
    call via ``asyncio.to_thread``.
    """
    base = "https://www.nhc.noaa.gov/gis/inundation/forecasts/"
    # NHC's "latest" inundation file is UPPERCASE and, since the 2025 season, tokened
    # with a 2-DIGIT year: AL0226 = AL02 of 2026 (older/archived products used the full
    # 4-digit year, e.g. AL092024). Case matters -- the server 404s on a lowercased
    # token -- and the 4-digit form 404s for current storms. So try the current
    # uppercase 2-digit form first, then fall back to the legacy 4-digit form. (An ATCF
    # id is BBNNYYYY, so [:4] is basin+number and [-2:] is the 2-digit year.)
    sid = str(storm_id).upper()
    cands = []
    if len(sid) >= 6:
        cands.append(f"{sid[:4]}{sid[-2:]}")   # AL02 + 26 -> AL0226 (current convention)
    cands.append(sid)                           # AL022026 (legacy 4-digit year)
    seen = set()
    cands = [c for c in cands if not (c in seen or seen.add(c))]
    try:
        import rasterio
        from rasterio.enums import Resampling
        content = used = None
        for c in cands:
            url = f"{base}{c}_inundation_latest.zip"
            r = requests.get(url, timeout=timeout, headers={'User-Agent': 'Mozilla/5.0'})
            if r.status_code == 200:
                content, used = r.content, url.rsplit('/', 1)[-1]
                break
            logging.info(f"Surge: no product at {url.rsplit('/', 1)[-1]} (status {r.status_code}).")
        if content is None:
            logging.info(f"Surge: inundation not published for {storm_id}.")
            return None
        with zipfile.ZipFile(BytesIO(content)) as z:
            tifs = [f for f in z.namelist() if f.lower().endswith(('.tif', '.tiff'))]
            if not tifs:
                logging.info(f"Surge: no GeoTIFF inside {used}.")
                return None
            with z.open(tifs[0]) as f:
                with rasterio.open(BytesIO(f.read())) as src:
                    # DECIMATE ON READ -- a full decode of these Gpx rasters is ~29 GB
                    # and OOMs. rasterio subsamples to out_shape without materializing
                    # the full band. Nearest keeps exact values (so the 0 = nodata
                    # sentinel survives to be masked, no smearing across the coast).
                    H, W = src.height, src.width
                    step = max(1, int(np.ceil(max(H, W) / MAX_INUNDATION_DIM)))
                    H2, W2 = max(1, H // step), max(1, W // step)
                    depth = src.read(1, out_shape=(H2, W2),
                                     resampling=Resampling.nearest).astype('float32')
                    if src.nodata is not None:
                        depth[depth == src.nodata] = np.nan
                    # Build the decimated lon/lat grid from the geographic bounds
                    # (pixel centers) instead of np.indices on the full shape -- the
                    # latter was the other half of the OOM. Row 0 is north (top).
                    b = src.bounds
                    dx = (b.right - b.left) / W2
                    dy = (b.top - b.bottom) / H2
                    xs = b.left + dx * (np.arange(W2) + 0.5)
                    ys = b.top - dy * (np.arange(H2) + 0.5)
                    lons, lats = np.meshgrid(xs, ys)
        logging.info(f"Surge: decoded inundation raster from {used} "
                     f"({W}x{H} -> {W2}x{H2}, step {step}).")
        return lons, lats, depth
    except Exception as e:  # noqa: BLE001
        logging.info(f"Surge: inundation fetch/decode skipped ({e}).")
        return None


def draw_surge_fill(ax, lons, lats, depth, transform, zorder=3.4, alpha=0.8):
    """Filled inundation contours (feet) on ``ax``. Returns the QuadContourSet, or
    None if the raster held no drawable data. Kept separate from the raster fetch
    and the full figure build so the regression test can drive JUST the draw."""
    if depth is None or not np.isfinite(depth).any():
        return None
    return ax.contourf(lons, lats, depth, levels=SURGE_LEVELS, colors=SURGE_COLORS,
                       alpha=alpha, transform=transform, zorder=zorder)


def _footprint_extent(lons, lats, depth, target_aspect=1.55, pad_frac=0.25,
                      min_lat_span=1.4, max_lat_span=9.0, sig_ft=3.0):
    """Coastal window around the inundation footprint, padded and squared to the
    figure's target aspect. Returns (lon0, lon1, lat0, lat1) or None.

    Two robustness tricks keep it a genuine close-up rather than a basin map:
    frame on the SIGNIFICANT surge (>= sig_ft, the first real category) when
    there's a meaningful amount of it -- else all wet cells for a weak, all-low
    event -- and use 1-99 PERCENTILE bounds, because NHC rasters scatter isolated
    1-ft cells hundreds of miles from the main event that would otherwise blow the
    window out to the whole coastline."""
    finite = np.isfinite(depth)
    wet = finite & (depth > 0.0)
    sig = finite & (depth >= sig_ft)
    ref = sig if int(sig.sum()) >= 50 else (wet if wet.any() else finite)
    if not ref.any():
        return None
    xs = lons[ref]
    ys = lats[ref]
    x0, x1 = (float(v) for v in np.percentile(xs, (1, 99)))
    y0, y1 = (float(v) for v in np.percentile(ys, (1, 99)))
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)

    lat_span = (y1 - y0) * (1.0 + 2.0 * pad_frac)
    lon_span = (x1 - x0) * (1.0 + 2.0 * pad_frac)
    lat_span = min(max(lat_span, min_lat_span), max_lat_span)
    lon_span = max(lon_span, min_lat_span * target_aspect)
    # Enforce the target aspect (lon:lat) by growing whichever axis is deficient.
    if lon_span < lat_span * target_aspect:
        lon_span = lat_span * target_aspect
    else:
        lat_span = lon_span / target_aspect
    return (cx - lon_span / 2.0, cx + lon_span / 2.0,
            cy - lat_span / 2.0, cy + lat_span / 2.0)


async def render_storm_surge(*, basin, storm_id, storm_name, storm_type,
                             lat=None, lon=None, vmax=None,
                             official_forecast=None, obs_lons=None, obs_lats=None,
                             output_dir=None, draw_base_features=None,
                             session=None):
    """Render NHC's Peak Storm Surge inundation as its own coastal-framed map.

    Returns the saved path on success, ``None`` (logged, never raised) when NHC
    has published no inundation product for this storm or on any failure -- so a
    surge miss silently omits the slide and can never take down the surrounding
    spaghetti run. Prints the house '✅ Generated <path>' line the GUI scrapes.
    """
    import asyncio
    _prefix = str(storm_id)[:2].upper()
    if _prefix not in _BASIN_LABEL:
        logging.info(f"Surge: {storm_id} is not an NHC-basin storm; no inundation product. Skipping.")
        return None
    basin_label = _BASIN_LABEL[_prefix]

    # The whole point of a separate product: only render when there IS one.
    raster = await asyncio.to_thread(fetch_inundation_raster, storm_id, session)
    if raster is None:
        return None
    lons, lats, depth = raster

    extent = _footprint_extent(lons, lats, depth)
    if extent is None:
        logging.info("Surge: inundation raster held no wet cells; skipping.")
        return None

    text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]
    line_outline = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]
    legend_outline = [patheffects.Stroke(linewidth=1.2, foreground='black'), patheffects.Normal()]

    # --- figure/margins (shear-closeup layout; aspect from the coastal window) ---
    fig_width = 16.0
    left_margin_in, right_margin_in = 0.5, 0.5
    top_margin_in, bottom_margin_in = 1.6, 1.15
    ax_width_in = fig_width - left_margin_in - right_margin_in
    map_aspect = (extent[1] - extent[0]) / (extent[3] - extent[2])
    ax_height_in = ax_width_in / map_aspect
    fig_height = ax_height_in + top_margin_in + bottom_margin_in

    fig = plt.figure(figsize=(fig_width, fig_height), facecolor='#333333')
    ax_x0 = left_margin_in / fig_width
    ax_y0 = bottom_margin_in / fig_height
    ax_w = ax_width_in / fig_width
    ax_h = ax_height_in / fig_height
    ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=ccrs.PlateCarree())
    ax.set_facecolor('#2B2B2B')
    ax.set_extent(extent, crs=ccrs.PlateCarree())

    # --- base map fills: the host script's _draw_base_features (matches that
    # basin's other storm products); else a self-contained dark fill. The crisp
    # cyan coast/borders/states are ALWAYS drawn over it. ---
    drew_fill = False
    if callable(draw_base_features):
        try:
            draw_base_features(ax)
            drew_fill = True
        except Exception as e:
            logging.info(f"Surge: host base fill failed ({e}); using built-in fill.")
    if not drew_fill:
        try:
            ax.add_feature(cfeature.OCEAN.with_scale('10m'), facecolor='#2B2B2B',
                           edgecolor='none', zorder=0.4)
            ax.add_feature(cfeature.LAND.with_scale('10m'), facecolor='#3A3A3A',
                           edgecolor='none', zorder=0.5)
        except Exception:
            fb_softfail.note_current('map feature (storm surge)')
    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=4.0)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, alpha=0.9, zorder=4.0)
    ax.add_feature(cfeature.STATES.with_scale('10m'), linewidth=0.6,
                   edgecolor=GLASS_ACCENT, alpha=0.8, zorder=4.0)

    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=3,
                      path_effects=line_outline)
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # --- SURGE INUNDATION FILL (the product) ---
    cf = draw_surge_fill(ax, lons, lats, depth, ccrs.PlateCarree(), zorder=3.4)
    if cf is None:
        logging.info("Surge: nothing drawable after decode; skipping.")
        plt.close(fig)
        return None

    def _in_win(x, y):
        return extent[0] <= x <= extent[1] and extent[2] <= y <= extent[3]

    # --- CONTEXT TRACKS/MARKER (only when they fall inside the coastal window;
    # for an offshore storm the footprint IS the subject and the center is off-map) ---
    if obs_lons is not None and obs_lats is not None and len(obs_lons) > 1:
        ox = np.asarray(obs_lons, dtype=float)
        oy = np.asarray(obs_lats, dtype=float)
        ax.plot(ox, oy, transform=ccrs.PlateCarree(), color='#D0D0D0', lw=1.4,
                ls=(0, (1, 1.5)), alpha=0.8, zorder=5.0, path_effects=line_outline)

    fc = official_forecast if (isinstance(official_forecast, dict)
                               and official_forecast.get('lon') is not None) else None
    if fc is not None:
        fx = np.asarray(fc.get('lon', []), dtype=float)
        fy = np.asarray(fc.get('lat', []), dtype=float)
        fv = np.asarray(fc.get('vmax', np.full(fy.shape, 35.0)), dtype=float)
        good = np.isfinite(fx) & np.isfinite(fy)
        if good.sum() >= 2:
            ax.plot(fx[good], fy[good], transform=ccrs.PlateCarree(), color='white',
                    lw=2.0, alpha=0.95, zorder=5.4, path_effects=line_outline)
            for xi, yi, vi in zip(fx[good], fy[good], fv[good]):
                if not _in_win(xi, yi):
                    continue
                col, _mk = get_category_color(vi if np.isfinite(vi) else 35.0)
                ax.scatter(xi, yi, s=42, color=col, edgecolors='black', linewidths=0.9,
                           transform=ccrs.PlateCarree(), zorder=5.6)

    try:
        _vmax = float(vmax) if vmax not in (None, 'N/A') else 0.0
    except (TypeError, ValueError):
        _vmax = 0.0
    tc_type = ('hurricane' if _vmax >= 64 else 'tropical_storm' if _vmax >= 34
               else 'tropical_depression')
    have_center = False
    try:
        cur_lon, cur_lat = float(lon), float(lat)
        have_center = np.isfinite(cur_lon) and np.isfinite(cur_lat) and _in_win(cur_lon, cur_lat)
    except (TypeError, ValueError):
        have_center = False
    if have_center:
        plotted_icon = False
        icon_path = os.path.join(icon_dir, f"{tc_type}.png")
        if os.path.exists(icon_path):
            try:
                arr = mpimg.imread(icon_path)
                ab = AnnotationBbox(OffsetImage(arr, zoom=0.06), (cur_lon, cur_lat),
                                    xycoords='data', frameon=False, box_alignment=(0.5, 0.5),
                                    pad=0, zorder=10)
                ax.add_artist(ab)
                plotted_icon = True
            except Exception as e:
                logging.info(f"Surge: icon draw failed ({e}); using marker.")
        if not plotted_icon:
            col, mk = get_category_color(_vmax)
            ax.scatter(cur_lon, cur_lat, color=col, marker=mk, s=260, edgecolors='black',
                       linewidths=1.5, transform=ccrs.PlateCarree(), zorder=10)
        _vlabel = f"{int(round(_vmax))} kt" if _vmax > 0 else ""
        ax.text(cur_lon, cur_lat - 0.35, f"{storm_name}\n{_vlabel}".strip(), color='white',
                fontweight='bold', ha='center', va='top', transform=ccrs.PlateCarree(),
                zorder=11, path_effects=text_outline)

    # --- cyan FrostByte frame hugging the map window ---
    mx0, mx1 = ax.get_xlim()
    my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0, transform=ax.transData,
                           fill=False, edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    # --- HEADER PLATE ---
    _id = str(storm_id).upper()
    title_main = ('Peak Storm Surge Inundation (ft above ground)\n'
                  f'{storm_type} {storm_name} ({_id})  ·  {basin_label}  ·  NHC P-Surge')
    if official_forecast and official_forecast.get('init') is not None:
        try:
            valid_str = f"Storm advisory: {official_forecast['init']:%H%MZ %a %b %d %Y}"
        except Exception:
            valid_str = "Latest published NHC inundation product"
    else:
        valid_str = "Latest published NHC inundation product"

    _gap_in, _plate_h_in = 0.16, 0.98
    plate_top = 1.0 - _gap_in / fig_height
    plate_bot = 1.0 - (_gap_in + _plate_h_in) / fig_height
    plate_h = plate_top - plate_bot
    title_y = 0.5 * (plate_top + plate_bot)
    plate_x, plate_w = ax_x0 - 0.006, 0.60
    _hdr_mark = fb_banner.mark(fig)   # legacy header below is swapped for the banner
    fig.add_artist(FancyBboxPatch((plate_x, plate_bot), plate_w, plate_h,
                   boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, linewidth=2.0,
                   zorder=8, mutation_aspect=0.5))
    fig.text(ax_x0 + 0.005, title_y + 0.22 / fig_height, title_main, fontsize=13,
             fontweight='bold', color='white', va='center', ha='left',
             path_effects=text_outline, zorder=9)
    fig.text(ax_x0 + 0.005, title_y - 0.30 / fig_height, valid_str, fontsize=12.5,
             fontweight='bold', color=GLASS_ACCENT, va='center', ha='left',
             path_effects=text_outline, zorder=9)

    # --- FrostByte emblem badge (top-right; sized in INCHES so it never overflows) ---
    badge_size_frac = min(BADGE_SIZE, 1.12 / fig_height)
    badge_bottom = plate_top - badge_size_frac
    right_edge = ax_x0 + ax_w
    badge_left = draw_frostbyte_icon(fig, right_edge, badge_bottom, badge_size_frac)
    if badge_left is None:
        banner_w, banner_h = 0.115, 0.052
        badge_left = right_edge - banner_w
        bx = fig.add_axes([badge_left, badge_bottom, banner_w, banner_h], zorder=12)
        base = np.array(mcolors.to_rgb(GLASS_ACCENT))
        grad = np.empty((128, 1, 3))
        for i in range(128):
            grad[i, 0] = np.clip(base * (0.55 + 0.75 * (1 - i / 127.0)), 0, 1)
        bx.imshow(grad, extent=[0, 1, 0, 1], aspect='auto', origin='lower')
        bx.set_xlim(0, 1)
        bx.set_ylim(0, 1)
        bx.axis('off')
        bx.text(0.5, 0.5, "FROSTBYTE", transform=bx.transAxes, ha='center', va='center',
                color='white', fontsize=13, fontweight='bold', path_effects=text_outline)

    fb_banner.replace_legacy_header(fig, title_main.split('\n')[0], '   ·   '.join([l for l in title_main.split('\n')[1:]] + [valid_str]),
                                    marker=_hdr_mark, byline=None)

    # --- LEGEND (storm symbology; the surge scale lives on the colorbar) ---
    legend_elements = [
        plt.Line2D([0], [0], marker='s', color='none', markerfacecolor='#33FF33',
                   markeredgecolor='black', markersize=11, label='Storm surge inundation'),
    ]
    if fc is not None:
        legend_elements.append(
            plt.Line2D([0], [0], color='white', lw=2.0, label='Forecast track'))
    if obs_lons is not None and obs_lats is not None and len(obs_lons) > 1:
        legend_elements.append(
            plt.Line2D([0], [0], color='#D0D0D0', lw=1.4, ls=(0, (1, 1.5)), label='Past track'))
    leg = ax.legend(handles=legend_elements, loc=('upper right' if fb_banner.banner_enabled() else 'upper right'),
                    bbox_to_anchor=((0.995, 0.995) if fb_banner.banner_enabled() else (badge_left - 0.012, plate_top)),
                    bbox_transform=(ax.transAxes if fb_banner.banner_enabled() else fig.transFigure), fontsize=8.0, facecolor=GLASS_FILL,
                    framealpha=0.82, edgecolor=GLASS_ACCENT, fancybox=True,
                    labelspacing=0.3, borderpad=0.6, handletextpad=0.5, handlelength=1.4)
    leg.get_frame().set_linewidth(1.6)
    for text in leg.get_texts():
        text.set_color('white')
        text.set_fontweight('bold')
        text.set_path_effects(legend_outline)

    # --- INUNDATION COLORBAR (bottom margin, glass-styled, equal-width bins) ---
    cb_x_in, cb_w_in = left_margin_in, 5.8
    cb_y_in, cb_h_in = 0.52, 0.18
    cax = fig.add_axes([cb_x_in / fig_width, cb_y_in / fig_height,
                        cb_w_in / fig_width, cb_h_in / fig_height])
    cb = fig.colorbar(cf, cax=cax, orientation='horizontal', spacing='uniform')
    cb.set_ticks([0, 3, 6, 9, 12, 18])
    cb.set_ticklabels(['0', '3', '6', '9', '12', '18'])
    cb.ax.tick_params(colors='white', labelsize=9, length=3)
    for t in cb.ax.get_xticklabels():
        t.set_fontweight('bold')
        t.set_path_effects(legend_outline)
    cb.outline.set_edgecolor(GLASS_ACCENT)
    cb.outline.set_linewidth(1.4)
    cax.set_xlabel('Peak Storm Surge Inundation (ft above ground level)  ·  red bin: >18 ft',
                   fontsize=9.5, fontweight='bold', color=GLASS_ACCENT, labelpad=4)
    cax.xaxis.label.set_path_effects(legend_outline)

    # Data-credit byline + creator credit.
    fig.text(ax_x0 + ax_w, 0.16 / fig_height,
             'Surge: NHC Potential Storm Surge Flooding (P-Surge inundation)  ·  '
             'Track: official forecast',
             ha='right', va='bottom', fontsize=8.5, color=BYLINE_GRAY)
    # The broadcast plate's only credit (it is drawn byline=None). The
    # minimal look's header row already says "Chart by Evan J. Lane ·
    # FROSTBYTE", so there this was the credit twice (Evan, 2026-09-22).
    if not fb_banner.lite():
        fig.text(ax_x0 + ax_w, 0.03 / fig_height, 'created by: Evan J. Lane',
                 ha='right', va='bottom', fontsize=7.5, color=BYLINE_GRAY)

    # --- SAVE (timestamped, house '✅ Generated' line for the GUI scrape) ---
    try:
        # Resolved HERE, not as the default argument: a default is evaluated
        # at import, and made an empty dated folder for whatever imported this.
        output_dir = output_dir or fb_paths.output_dir()
        os.makedirs(output_dir, exist_ok=True)
    except Exception:
        pass
    if draw_map_watermark:
        try:
            draw_map_watermark(ax)
        except Exception:
            pass
    timestamp = datetime.now().strftime("%Y_%m_%d_%H%MZ")
    out_path = os.path.join(output_dir, f"{_id}_surge_{timestamp}.png")
    plt.savefig(out_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close(fig)
    print(f"✅ Generated {out_path}")
    return out_path
