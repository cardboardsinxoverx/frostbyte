"""FrostByte — Eastern & Central North Pacific Deep-Layer Wind Shear & Favorability.

EPac twin of tropical_shear_atl.py: streamlines of the 200–850 hPa shear vector
(direction = where the shear points, arrowheads included) colored by magnitude
with the SAME favorability bins tc_diagnostics.py uses for its per-storm shear
trend (green = low shear = favorable for TC development, yellow = neutral,
orange/red = hostile), over the identical Eastern/Central Pacific window
(180W–75W / 0–35N), composite-IR background, and NHC seven-day Pacific outlook
overlays as tropical_outlook_epac.py — the two products are meant to be read
side by side.

Shared with the EPac outlook (imported, not copied, so they can't drift):

  * map window        : 180W–75W / 0–35N, same explicit-margin figure layout.
  * satellite backdrop: GOES-West + GOES-East blended Ch14 IR via
                        fetch_composite_ir — SAME cache key, so running the
                        outlook and this map costs ONE composite fetch per
                        satellite slot; falls back to the GOES-West GeoColor
                        full-disk jpg warp when the composite is unavailable.
  * NHC overlays      : gtwo shapefile Pacific genesis areas + X markers, and
                        active TD/TS/hurricane icons from Tropycal realtime.

Shear data: latest GFS 0.25° analysis (f000) u/v at 200 and 850 hPa in one
NOMADS grib-filter subset via the shared fetch_gfs_shear from tropical_shear_atl
(cache_tag='epac' keeps the basins' per-cycle .npz caches apart). The EPac box
is one monotonic run of negative longitudes (-180..-71 after pad), so the
grib-filter subset comes back monotonic with no wrap handling.

USAGE:  python3 tropical_shear_epac.py [output.png]
Output filename gets a _YYYY_MM_DD_HHMMZ timestamp like the outlooks.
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
import sys
import logging
import asyncio
import aiohttp
import numpy as np
import fb_banner        # broadcast banner (shared house header)
import matplotlib
matplotlib.use('Agg')  # Headless backend
import matplotlib.pyplot as plt

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
import matplotlib.colors as mcolors
from matplotlib import patheffects
from matplotlib.patches import Polygon, FancyArrowPatch, FancyBboxPatch, Rectangle
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
import matplotlib.image as mpimg
import matplotlib.ticker as mticker
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from datetime import datetime, timezone
from scipy.ndimage import gaussian_filter

from tropycal import realtime as realtime_obj

# Everything layout/background/overlay-shaped comes from the EPac outlook so the
# two charts stay pixel-consistent (and share the composite-IR grid cache).
from tropical_outlook_epac import (
    EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX,
    GLASS_ACCENT, GLASS_FILL, icon_dir, proj, x_min, x_max, y_min, y_max,
    fetch_composite_ir, fetch_satellite_image, fetch_shapefile_data,
    get_color_from_chance, get_category_color, is_within_extent, ImageHandler,
    draw_outlook_track,
)

# FrostByte emblem badge -- shared with the WPac outlook so every product carries
# the identical brand mark.
from tropical_outlook_wpac import load_badge_icon, draw_frostbyte_icon, BADGE_SIZE  # noqa: F401

# GFS 200-850 hPa fetch + favorability palette shared with the ATL shear map
# (single source of truth: the palette itself comes from tc_diagnostics).
from tropical_shear_atl import fetch_gfs_shear, _favorability_cmap, vortex_note

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

BYLINE_GRAY = "#9AA0A6"


async def shear_map_EPAC(output_path):
    try:
        out_dir = os.path.dirname(output_path)
        if out_dir and out_dir.strip() != "":
            os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        logging.error(f"Error creating output directory: {e}")
        raise e

    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]

    async with aiohttp.ClientSession() as session:
        disturbances, zero_percent_points = await fetch_shapefile_data(session)
        comp_ir = await asyncio.to_thread(fetch_composite_ir, extent_list)
        # The EPac outlook's fetch_satellite_image returns (img, valid_dt), unlike
        # the ATL outlook's single-value return -- unpack it.
        img = None
        if comp_ir is None:
            img, _img_dt = await fetch_satellite_image(session)
        shear = await asyncio.to_thread(fetch_gfs_shear, extent_list, 90, "epac")

    if shear is None:
        print("SCRIPT FAILED: no GFS 200-850 hPa analysis could be fetched "
              "(NOMADS grib filter down or last 5 cycles missing).")
        return False

    # Smooth the shear vector (sigma=2 grid pts ~ 0.5 deg) so streamlines read as
    # a synoptic flow instead of grid noise; magnitude is computed AFTER smoothing
    # so line color matches the field the lines actually trace.
    du = gaussian_filter(shear['du'], sigma=2.0)
    dv = gaussian_filter(shear['dv'], sigma=2.0)
    mag_kt = np.hypot(du, dv) * 1.94384

    cmap, norm, bounds, fav_labels, fav_colors = _favorability_cmap()

    # --- EXPLICIT MARGIN CALCULATIONS (outlook layout + colorbar strip) ---
    fig_width = 16.0
    left_margin_in = 0.5
    right_margin_in = 0.5
    top_margin_in = 1.6      # Room for title, legend, and logo
    bottom_margin_in = 1.15  # Room for the favorability colorbar + byline

    ax_width_in = fig_width - left_margin_in - right_margin_in
    # Axes box shaped exactly to the extent's lon:lat span ratio (PlateCarree,
    # 1 deg lon == 1 deg lat on screen) so cartopy doesn't pad the basin window.
    map_aspect = (EXTENT_LON_MAX - EXTENT_LON_MIN) / (EXTENT_LAT_MAX - EXTENT_LAT_MIN)
    ax_height_in = ax_width_in / map_aspect

    fig_height = ax_height_in + top_margin_in + bottom_margin_in

    fig = plt.figure(figsize=(fig_width, fig_height), facecolor='#333333')

    ax_x0 = left_margin_in / fig_width
    ax_y0 = bottom_margin_in / fig_height
    ax_w = ax_width_in / fig_width
    ax_h = ax_height_in / fig_height

    ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=ccrs.PlateCarree())
    ax.set_facecolor('#2B2B2B')
    ax.set_extent([EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX],
                  crs=ccrs.PlateCarree())

    text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]

    # Satellite background: composite IR (lon/lat grid, drawn natively) or the
    # GeoColor full-disk jpg (warped from its geostationary frame).
    sat_valid = None
    if comp_ir is not None:
        try:
            _clon, _clat, _cir, sat_valid = comp_ir
            _cmap = plt.cm.gray_r.copy()
            _cmap.set_bad(alpha=0.0)
            ax.imshow(np.ma.masked_invalid(_cir), origin='lower',
                      extent=[_clon[0], _clon[-1], _clat[0], _clat[-1]],
                      transform=ccrs.PlateCarree(), cmap=_cmap, vmin=-90, vmax=35,
                      zorder=1, interpolation='bilinear', alpha=0.8)
        except Exception as e:
            logging.error(f"Failed to plot composite IR background: {e}")
    elif img is not None:
        ax.imshow(img, origin='upper', extent=(x_min, x_max, y_min, y_max),
                  transform=proj, zorder=1, interpolation='bilinear', alpha=0.8,
                  regrid_shape=1600)

    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=2)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, alpha=0.9, zorder=2)
    ax.add_feature(cfeature.STATES.with_scale('10m'), linewidth=0.6,
                   edgecolor=GLASS_ACCENT, alpha=0.8, zorder=2)

    line_outline = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]

    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=3,
                      path_effects=line_outline)
    gl.top_labels = False
    gl.right_labels = False
    # Fixed 15° lon / 10° lat ticks: the 105°-wide window crowds the auto locator.
    gl.xlocator = mticker.FixedLocator(list(range(-180, -74, 15)))
    gl.ylocator = mticker.FixedLocator(list(range(0, 36, 10)))
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # --- SHEAR STREAMLINES (the product) ---
    # Width also scales with magnitude so hostile flow reads at a glance even
    # where the favorability color is ambiguous over bright cloud tops. Density is
    # the ATL setting scaled to this window's span so per-degree line spacing
    # matches between basins: lon span equals the Atlantic's (105°) so 2.6 holds;
    # the shorter 35° lat span scales 1.2 * 35/45.
    lw = 0.7 + 1.6 * np.clip(mag_kt / 35.0, 0.0, 1.0)
    # NOMADS grib-filter returns THIS basin's box in 0-360 convention -- the
    # -180..-71 request comes back as a monotonic 180..289 grid, because (unlike
    # the Atlantic's -104..9 box) it doesn't wrap the prime meridian, so the
    # filter keeps GFS's native longitudes. streamplot integrates in DATA coords,
    # so on the -180..-75 axis those lines would compute entirely off-screen (the
    # bug that showed as "no streamlines"). Fold to -180..-71: every value is >=180
    # so the fold stays monotonic and evenly spaced, exactly what streamplot needs.
    # (Not fixed in the shared fetch_gfs_shear: WPac's box ends at exactly 180.0,
    # which this fold would send to -180 and break its monotonic 100..180 grid.)
    shear_lon = ((np.asarray(shear['lon'], dtype=float) + 180.0) % 360.0) - 180.0
    try:
        strm = ax.streamplot(shear_lon, shear['lat'], du, dv,
                             color=mag_kt, cmap=cmap, norm=norm, linewidth=lw,
                             density=(2.6, 0.95), arrowsize=1.5, arrowstyle='-|>',
                             transform=ccrs.PlateCarree(), zorder=3.4)
        # Thin dark halo keeps green lines legible over bright cloud tops.
        strm.lines.set_path_effects(
            [patheffects.Stroke(linewidth=3.0, foreground='#000000'), patheffects.Normal()])
    except Exception as e:
        logging.error(f"Streamplot failed: {e}")
        plt.close()
        print(f"SCRIPT FAILED: could not draw shear streamlines ({e}).")
        return False

    # --- NHC SEVEN-DAY OUTLOOK AREAS (same drawing code as the outlook) ---
    for dist in disturbances:
        color = get_color_from_chance(dist['formation_chance'])
        polygon_shape = Polygon(dist['polygon'], facecolor=color, alpha=0.4,
                                hatch='////', edgecolor='black', linewidth=0.5,
                                transform=ccrs.PlateCarree(), zorder=4)
        ax.add_patch(polygon_shape)

        lons = [c[0] for c in dist['polygon']]
        lats = [c[1] for c in dist['polygon']]
        marker_lon = dist['x_marker'][0] if dist.get('x_marker') else (sum(lons) / len(lons))
        marker_lat = dist['x_marker'][1] if dist.get('x_marker') else (sum(lats) / len(lats))

        if is_within_extent(marker_lon, marker_lat):
            draw_outlook_track(ax, dist, color)

            ax.text(marker_lon, marker_lat, 'X', transform=ccrs.PlateCarree(),
                    fontsize=18, fontweight='bold', ha='center', va='center',
                    color=color, zorder=5, path_effects=text_outline)
            ax.text(marker_lon + 1, marker_lat, f"{dist['formation_chance']}%",
                    transform=ccrs.PlateCarree(), fontsize=14, ha='left', va='center',
                    fontweight='bold', color='white', zorder=6, path_effects=text_outline)

    for point in zero_percent_points:
        if is_within_extent(point['lon'], point['lat']):
            color = get_color_from_chance(point['chance'])
            ax.text(point['lon'], point['lat'], 'X', transform=ccrs.PlateCarree(),
                    fontsize=18, fontweight='bold', ha='center', va='center',
                    color=color, zorder=5, path_effects=text_outline)
            ax.text(point['lon'] + 1, point['lat'], f"{point['chance']}%",
                    transform=ccrs.PlateCarree(), fontsize=14, ha='left', va='center',
                    fontweight='bold', color='white', zorder=6, path_effects=text_outline)

    # --- ACTIVE STORMS (Tropycal realtime; icons placed in lon/lat data coords,
    # which IS the PlateCarree axes' data space -- no geos projection step).
    # tropycal folds NHC's EP and CPHC's CP storms into one 'east_pacific' basin. ---
    active_storms = []
    rt = None
    try:
        rt = realtime_obj.Realtime()
        active_storms = rt.list_active_storms(basin='east_pacific')
    except Exception as e:
        logging.warning(f"Tropycal realtime unavailable ({e}); skipping active storms.")

    for storm_id in active_storms:
        try:
            storm = rt.get_storm(storm_id)
            lat = storm.lat[-1] if isinstance(storm.lat, (list, np.ndarray)) else storm.lat
            lon = storm.lon[-1] if isinstance(storm.lon, (list, np.ndarray)) else storm.lon
            vmax = storm.vmax[-1] if isinstance(storm.vmax, (list, np.ndarray)) else storm.vmax

            if not is_within_extent(lon, lat):
                continue

            if vmax < 34:
                tc_type = 'tropical_depression'
            elif vmax < 64:
                tc_type = 'tropical_storm'
            else:
                tc_type = 'hurricane'

            icon_path = os.path.join(icon_dir, f"{tc_type}.png")
            plotted_icon = False
            if os.path.exists(icon_path):
                try:
                    arr = mpimg.imread(icon_path)
                    imagebox = OffsetImage(arr, zoom=0.05)
                    ab = AnnotationBbox(imagebox, (lon, lat), xycoords='data',
                                        frameon=False, box_alignment=(0.5, 0.5),
                                        pad=0, zorder=10)
                    ax.add_artist(ab)
                    plotted_icon = True
                except Exception as e:
                    logging.warning(f"Error plotting custom icon for {storm_id}: {e}")

            if not plotted_icon:
                color, marker = get_category_color(vmax)
                ax.scatter(lon, lat, color=color, marker=marker, s=250,
                           edgecolors='black', linewidths=1.5,
                           transform=ccrs.PlateCarree(), zorder=10)

            ax.text(lon, lat - 1.5, f"{storm.name}\n{vmax} kt", color='white',
                    fontweight='bold', ha='center', path_effects=text_outline,
                    transform=ccrs.PlateCarree(), zorder=11)
        except Exception as e:
            logging.error(f"Could not plot active storm {storm_id}: {e}")

    # --- CYAN FROSTBYTE MAP FRAME (hugs the data extent exactly) ---
    mx0, mx1 = ax.get_xlim()
    my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0,
                           transform=ax.transData, fill=False,
                           edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    # --- HEADER PLATE ---
    cyc = shear['cycle']
    title_main = ('Deep-Layer Wind Shear (200–850 hPa) & TC Development Favorability\n'
                  'Eastern & Central N. Pacific  ·  GFS Analysis + NHC Seven-Day Outlook')
    valid_str = f"Valid: {cyc:%H%MZ %a %b %d %Y} (GFS f000)"
    if sat_valid is not None:
        valid_str += f"  ·  Sat {sat_valid:%H%MZ}"

    title_y = ax_y0 + ax_h + (top_margin_in / 2.5) / fig_height

    plate_x = ax_x0 - 0.006
    plate_w = 0.465
    plate_h = 0.115
    _hdr_mark = fb_banner.mark(fig)   # legacy header below is swapped for the banner
    fig.add_artist(FancyBboxPatch((plate_x, title_y - plate_h / 2), plate_w, plate_h,
                   boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, linewidth=2.0,
                   zorder=8, mutation_aspect=0.5))
    fig.text(ax_x0 + 0.005, title_y + 0.024, title_main, fontsize=13, fontweight='bold',
             color='white', va='center', ha='left', path_effects=text_outline, zorder=9)
    fig.text(ax_x0 + 0.005, title_y - 0.032, valid_str, fontsize=12.5, fontweight='bold',
             color=GLASS_ACCENT, va='center', ha='left', path_effects=text_outline, zorder=9)

    # --- FROSTBYTE EMBLEM BADGE (right edge flush with the map) ---
    band_bottom = title_y - plate_h / 2
    right_edge = ax_x0 + ax_w
    badge_left = draw_frostbyte_icon(fig, right_edge, band_bottom, BADGE_SIZE)
    if badge_left is None:
        banner_w, banner_h = 0.115, 0.052
        badge_left = right_edge - banner_w
        bx = fig.add_axes([badge_left, band_bottom, banner_w, banner_h], zorder=12)
        base = np.array(mcolors.to_rgb(GLASS_ACCENT))
        grad = np.empty((128, 1, 3))
        for i in range(128):
            grad[i, 0] = np.clip(base * (0.55 + 0.75 * (1 - i / 127.0)), 0, 1)
        bx.imshow(grad, extent=[0, 1, 0, 1], aspect='auto', origin='lower')
        bx.set_xlim(0, 1); bx.set_ylim(0, 1); bx.axis('off')
        bx.add_patch(FancyBboxPatch((0.02, 0.10), 0.96, 0.80,
                     boxstyle="round,pad=0,rounding_size=0.16", transform=bx.transAxes,
                     facecolor='none', edgecolor='white', lw=1.8))
        bx.text(0.5, 0.5, "FROSTBYTE", transform=bx.transAxes, ha='center', va='center',
                color='white', fontsize=13, fontweight='bold', path_effects=text_outline)

    fb_banner.replace_legacy_header(fig, title_main.split('\n')[0], '   ·   '.join([l for l in title_main.split('\n')[1:]] + [valid_str]),
                                    marker=_hdr_mark, byline=None)

    # --- NHC SYMBOLOGY KEY (bottom strip, flush right against the map) ---
    # The key used to sit inside the map's upper-right corner, over the flow it
    # was there to explain -- and that corner is open ocean in this basin, so
    # what it covered was streamlines rather than coastline. The bottom margin
    # already carries one piece of plate furniture, the favorability colorbar,
    # so the key joins it there instead: over the canvas background, flush with
    # the map's right edge, and centred on the bar's own line so the strip reads
    # as one band rather than two things that happen to be down there.
    #
    # The colorbar's geometry is declared here rather than beside the colorbar
    # because the key hangs off it; the bar itself is still drawn further down.
    cb_x_in, cb_w_in = left_margin_in, 5.8
    cb_y_in, cb_h_in = 0.52, 0.18
    key_mid_in = cb_y_in + cb_h_in / 2.0

    td_icon_path = os.path.join(icon_dir, 'tropical_depression.png')
    ts_icon_path = os.path.join(icon_dir, 'tropical_storm.png')
    hu_icon_path = os.path.join(icon_dir, 'hurricane.png')

    td_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=td_icon_path)
    ts_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=ts_icon_path)
    hu_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=hu_icon_path)

    legend_labels = {td_handle: 'Tropical Depression', ts_handle: 'Tropical Storm',
                     hu_handle: 'Hurricane'}
    handler_map = {td_handle: ImageHandler(), ts_handle: ImageHandler(), hu_handle: ImageHandler()}

    legend_elements = [
        plt.Line2D([0], [0], color='#7CFC00', lw=2.4,
                   label='Shear streamline (colored by favorability)'),
        plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='yellow',
                   markerfacecolor='black', markersize=8, label='Formation chance <40%'),
        plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='orange',
                   markerfacecolor='black', markersize=8, label='Formation chance 40-60%'),
        plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='red',
                   markerfacecolor='black', markersize=8, label='Formation chance >60%'),
        td_handle, ts_handle, hu_handle
    ]

    leg = ax.legend(handles=legend_elements,
                    labels=[h.get_label() if h not in legend_labels else legend_labels[h]
                            for h in legend_elements],
                    handler_map=handler_map, loc='center right', ncol=2,
                    bbox_to_anchor=(ax_x0 + ax_w, key_mid_in / fig_height),
                    bbox_transform=fig.transFigure,
                    fontsize=7.5, facecolor=GLASS_FILL, framealpha=0.82,
                    edgecolor=GLASS_ACCENT, fancybox=True, labelspacing=0.25,
                    borderpad=0.6, handletextpad=0.4, handlelength=1.0)
    leg.get_frame().set_linewidth(1.6)

    legend_outline = [patheffects.Stroke(linewidth=1.2, foreground='black'), patheffects.Normal()]
    for text in leg.get_texts():
        text.set_color('white')
        text.set_fontweight('bold')
        text.set_path_effects(legend_outline)

    # --- FAVORABILITY COLORBAR (bottom margin, glass-styled) ---
    cax = fig.add_axes([cb_x_in / fig_width, cb_y_in / fig_height,
                        cb_w_in / fig_width, cb_h_in / fig_height])
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    cb = fig.colorbar(sm, cax=cax, orientation='horizontal',
                      spacing='uniform', extend='max', extendfrac=0.06)
    cb.set_ticks(bounds)
    cb.set_ticklabels([f"{b:g}" for b in bounds])
    cb.ax.tick_params(colors='white', labelsize=9, length=3)
    for t in cb.ax.get_xticklabels():
        t.set_fontweight('bold')
        t.set_path_effects(legend_outline)
    cb.outline.set_edgecolor(GLASS_ACCENT)
    cb.outline.set_linewidth(1.4)
    cax.set_xlabel('Deep-Layer Shear Magnitude (kt)', fontsize=9.5, fontweight='bold',
                   color=GLASS_ACCENT, labelpad=4)
    cax.xaxis.label.set_path_effects(legend_outline)
    # Favorability words centered over each (uniformly spaced) segment.
    n = len(fav_labels)
    for i, (lab, col) in enumerate(zip(fav_labels, fav_colors)):
        fig.text((cb_x_in + cb_w_in * (i + 0.5) / n) / fig_width,
                 (cb_y_in + cb_h_in + 0.10) / fig_height, lab,
                 ha='center', va='bottom', fontsize=8, fontweight='bold',
                 color=col, path_effects=legend_outline)

    # Data-credit byline, bottom right, with the creator credit stacked under it
    # (the badge-left slot the other charts use is occupied by the legend).
    fig.text(ax_x0 + ax_w, 0.16 / fig_height,
             f'Shear: GFS 0.25° analysis{vortex_note(shear)}  ·  Areas: NHC 7-day outlook  ·  '
             'Background: GOES-West + GOES-East IR composite',
             ha='right', va='bottom', fontsize=8.5, color=BYLINE_GRAY)
    # The broadcast plate's only credit (it is drawn byline=None). The
    # minimal look's header row already says "Chart by Evan J. Lane ·
    # FROSTBYTE", so there this was the credit twice (Evan, 2026-09-22).
    if not fb_banner.lite():
        fig.text(ax_x0 + ax_w, 0.03 / fig_height, 'created by: Evan J. Lane',
                 ha='right', va='bottom', fontsize=7.5, color=BYLINE_GRAY)

    out_dir, out_file = os.path.split(output_path)
    base_name, ext = os.path.splitext(out_file)
    if not ext:
        ext = ".png"
    timestamp = datetime.now().strftime("%Y_%m_%d_%H%MZ")
    dynamic_filename = f"{base_name}_{timestamp}{ext}"
    final_output_path = os.path.join(out_dir, dynamic_filename)

    # FrostByte watermark, bottom-left inside the map frame.
    if draw_map_watermark:
        draw_map_watermark(ax)
    plt.savefig(final_output_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close()
    print(f"✅ Generated {final_output_path}")
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        force=True, stream=sys.stdout)
    output = sys.argv[1] if len(sys.argv) > 1 else "epac_shear_map.png"
    try:
        ok = asyncio.run(shear_map_EPAC(output))
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        sys.exit(1)
    sys.exit(0 if ok else 1)
