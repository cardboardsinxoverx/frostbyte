"""FrostByte — Western North Pacific Deep-Layer Wind Shear & Development Favorability.

WPac twin of tropical_shear_atl.py: streamlines of the 200–850 hPa shear
vector (direction = where the shear points, arrowheads included) colored by
magnitude with the SAME favorability bins tc_diagnostics.py uses for its
per-storm shear trend (green = low shear = favorable for TC development,
yellow = neutral, orange/red = hostile), over the identical JTWC basin window
(100E–180 / 0–40N) as tropical_outlook_wpac.py — the two products are meant
to be read side by side.

Shared with the WPac outlook (imported, not copied, so they can't drift):

  * map window        : 100E–180 / 0–40N (drawn on PlateCarree here so the
                        shear map family stays layout-consistent with the ATL
                        version; the outlook keeps its geostationary axes).
  * satellite backdrop: Himawari-9 GeoColor full disk from CIRA SLIDER via
                        fetch_himawari_geocolor, inverse-warped onto the
                        lat/lon axes with imshow(transform=geos) — the same
                        registration the ATL shear map uses for its GeoColor
                        fallback (never pcolormesh; see the reprojection-
                        streaks note in the project memory).
  * JTWC overlays     : ABPW10 disturbance rings (LOW/MEDIUM/HIGH) and active
                        TD/TS/typhoon icons from Tropycal realtime, with the
                        outlook's invest guard so nothing double-plots.

Shear data: latest GFS 0.25° analysis (f000) u/v at 200 and 850 hPa via the
shared fetch_gfs_shear from tropical_shear_atl (cache_tag='wpac' keeps the
two basins' per-cycle .npz caches apart). The WPac box lives entirely in
0–180E, so the grib-filter subset comes back monotonic with no wrap handling.

USAGE:  python3 tropical_shear_wpac.py [output.png]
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
import re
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
from matplotlib.patches import Circle, FancyBboxPatch, Rectangle
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
import matplotlib.image as mpimg
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import matplotlib.ticker as mticker
from datetime import datetime, timezone
from scipy.ndimage import gaussian_filter

from tropycal import realtime as realtime_obj

# Everything basin/background/overlay-shaped comes from the WPac outlook so
# the two charts stay consistent (window, GeoColor fetch, ABPW parsing, storm
# classification, icons, badge).
from tropical_outlook_wpac import (
    EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX,
    GLASS_ACCENT, GLASS_FILL, COAST_RES, icon_dir, proj, x_min, x_max, y_min, y_max,
    fetch_himawari_geocolor, fetch_abpw_disturbances, get_color_from_potential,
    get_category_color, category_label, resolve_icon, is_within_extent,
    _last_finite, load_badge_icon, draw_frostbyte_icon, BADGE_SIZE, ImageHandler,  # noqa: F401
)

# GFS 200-850 hPa fetch + favorability palette shared with the ATL shear map
# (single source of truth: the palette itself comes from tc_diagnostics).
from tropical_shear_atl import fetch_gfs_shear, _favorability_cmap, vortex_note

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

BYLINE_GRAY = "#9AA0A6"


async def shear_map_WPAC(output_path):
    try:
        out_dir = os.path.dirname(output_path)
        if out_dir and out_dir.strip() != "":
            os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        logging.error(f"Error creating output directory: {e}")
        raise e

    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]

    sat_img = await asyncio.to_thread(fetch_himawari_geocolor)
    async with aiohttp.ClientSession() as session:
        disturbances, issue_stamp = await fetch_abpw_disturbances(session)
        shear = await asyncio.to_thread(fetch_gfs_shear, extent_list, 90, "wpac")

    if shear is None:
        print("SCRIPT FAILED: no GFS 200-850 hPa analysis could be fetched "
              "(NOMADS grib filter down or last 5 cycles missing).")
        return False

    # Smooth the shear vector (sigma=2 grid pts ~ 0.5 deg) so streamlines read
    # as a synoptic flow instead of grid noise; magnitude is computed AFTER
    # smoothing so line color matches the field the lines actually trace.
    du = gaussian_filter(shear['du'], sigma=2.0)
    dv = gaussian_filter(shear['dv'], sigma=2.0)
    mag_kt = np.hypot(du, dv) * 1.94384

    cmap, norm, bounds, fav_labels, fav_colors = _favorability_cmap()

    # --- EXPLICIT MARGIN CALCULATIONS (ATL shear layout, WPac aspect) ---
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
    ax.set_extent(extent_list, crs=ccrs.PlateCarree())

    text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]
    line_outline = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]

    # Himawari-9 GeoColor full disk, inverse-warped from its geostationary
    # frame onto the PlateCarree axes (imshow + regrid, never pcolormesh).
    if sat_img is not None:
        try:
            ax.imshow(sat_img, origin='upper', extent=(x_min, x_max, y_min, y_max),
                      transform=proj, zorder=1, interpolation='bilinear', alpha=0.8,
                      regrid_shape=1600)
        except Exception as e:
            logging.error(f"Himawari GeoColor render failed: {e}")
    else:
        logging.warning("No satellite layer this run (SLIDER fetch failed).")

    ax.add_feature(cfeature.COASTLINE.with_scale(COAST_RES), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=2)
    ax.add_feature(cfeature.BORDERS.with_scale(COAST_RES), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, alpha=0.9, zorder=2)

    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=3,
                      path_effects=line_outline)
    gl.top_labels = False
    gl.right_labels = False
    gl.xlocator = mticker.FixedLocator(list(range(100, 181, 10)))
    gl.ylocator = mticker.FixedLocator(list(range(0, 41, 10)))
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # --- SHEAR STREAMLINES (the product) ---
    # Width also scales with magnitude so hostile flow reads at a glance even
    # where the favorability color is ambiguous over bright cloud tops.
    # Density is the ATL setting scaled to this window's smaller lon/lat span,
    # so line spacing per degree matches between the two basins' maps.
    lw = 0.7 + 1.6 * np.clip(mag_kt / 35.0, 0.0, 1.0)
    try:
        strm = ax.streamplot(shear['lon'], shear['lat'], du, dv,
                             color=mag_kt, cmap=cmap, norm=norm, linewidth=lw,
                             density=(2.0, 1.1), arrowsize=1.5, arrowstyle='-|>',
                             transform=ccrs.PlateCarree(), zorder=3.4)
        # Thin dark halo keeps green lines legible over bright cloud tops.
        strm.lines.set_path_effects(
            [patheffects.Stroke(linewidth=3.0, foreground='#000000'), patheffects.Normal()])
    except Exception as e:
        logging.error(f"Streamplot failed: {e}")
        plt.close()
        print(f"SCRIPT FAILED: could not draw shear streamlines ({e}).")
        return False

    # --- JTWC ABPW DISTURBANCES (same rings as the outlook) ---
    for d in disturbances:
        color = get_color_from_potential(d['potential'])
        ring = Circle((d['lon'], d['lat']), radius=2.3, transform=ccrs.PlateCarree(),
                      facecolor='none', edgecolor=color, linewidth=3.0,
                      zorder=6, path_effects=line_outline)
        ax.add_patch(ring)
        label = d['invest_id'] if d['invest_id'] else 'INVEST'
        ax.text(d['lon'], d['lat'] + 3.0, label, transform=ccrs.PlateCarree(),
                color=color, fontsize=13, fontweight='bold', ha='center', va='center',
                zorder=7, path_effects=text_outline)

    # --- ACTIVE STORMS (Tropycal realtime with the outlook's invest guard;
    # icons placed in lon/lat data coords, which IS the PlateCarree axes'
    # data space -- no geostationary transform step) ---
    active_storms = []
    rt = None
    try:
        rt = realtime_obj.Realtime(jtwc=True)   # without jtwc=True the WPac list is always empty
        active_storms = rt.list_active_storms(basin='west_pacific')
    except Exception as e:
        logging.warning(f"Tropycal realtime unavailable ({e}); skipping active storms.")

    for storm_id in active_storms:
        try:
            storm = rt.get_storm(storm_id)
            # Invests are owned by the ABPW rings above; Tropycal's realtime
            # list ALSO returns them (with NaN vmax -> phantom typhoon), so
            # skip invest-flagged systems and 90-99 ATCF numbers.
            atcf_id = str(getattr(storm, 'id', storm_id) or storm_id)
            num_m = re.match(r'[A-Za-z]{2}(\d{2})\d{4}', atcf_id)
            storm_num = int(num_m.group(1)) if num_m else None
            if bool(getattr(storm, 'invest', False)) or (storm_num is not None and storm_num >= 90):
                logging.info(f"{storm_id}: invest (id={atcf_id}); handled by ABPW rings, skipping.")
                continue

            lat = _last_finite(getattr(storm, 'lat', None))
            lon = _last_finite(getattr(storm, 'lon', None))
            vmax = _last_finite(getattr(storm, 'vmax', None))
            name = getattr(storm, 'name', None) or storm_id
            if not name or str(name).upper() in ('INVEST', 'NONE', 'UNNAMED', 'NAMELESS'):
                m = re.match(r'([A-Za-z]{2})(\d{2})\d{4}', atcf_id)
                if m:
                    basin_tag = {'WP': 'W', 'IO': 'W', 'SH': 'S', 'EP': 'E',
                                 'CP': 'C', 'AL': 'L'}.get(m.group(1).upper(), 'W')
                    name = f"{m.group(2)}{basin_tag}"
                else:
                    name = str(storm_id)

            if lat is None or lon is None:
                logging.warning(f"{storm_id}: no finite position from Tropycal; skipping.")
                continue
            if lon < 0:
                lon += 360  # keep WPac storms in 0-360 E convention

            # Belt-and-suspenders dedupe: if this storm's number matches an
            # ABPW disturbance already drawn as a ring, don't also drop a badge.
            if storm_num is not None and any(
                    d.get('invest_id') and re.match(rf'0?{storm_num}[WCE]$', d['invest_id'])
                    for d in disturbances):
                logging.info(f"{storm_id}: already drawn as an ABPW ring; skipping duplicate marker.")
                continue

            if not is_within_extent(lon, lat):
                continue

            tc_type, _ = category_label(vmax)
            icon_path = resolve_icon(tc_type)
            plotted_icon = False
            if os.path.exists(icon_path):
                try:
                    arr_i = mpimg.imread(icon_path)
                    ab = AnnotationBbox(OffsetImage(arr_i, zoom=0.05), (lon, lat),
                                        xycoords='data', frameon=False,
                                        box_alignment=(0.5, 0.5), pad=0, zorder=10)
                    ax.add_artist(ab)
                    plotted_icon = True
                except Exception as e:
                    logging.warning(f"Icon plot failed for {storm_id}: {e}")
            if not plotted_icon:
                color, marker = get_category_color(vmax)
                ax.scatter(lon, lat, color=color, marker=marker, s=250,
                           edgecolors='black', linewidths=1.5,
                           transform=ccrs.PlateCarree(), zorder=10)

            if vmax is not None and np.isfinite(vmax):
                label = f"{name}\n{int(round(vmax))} kt"
            else:
                label = f"{name}"
            ax.text(lon, lat - 1.8, label, color='white', fontweight='bold',
                    ha='center', path_effects=text_outline,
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
                  'Western North Pacific  ·  GFS Analysis + JTWC ABPW Disturbances')
    valid_str = f"Valid: {cyc:%H%MZ %a %b %d %Y} (GFS f000)"
    if issue_stamp:
        valid_str += f"  ·  ABPW10 {issue_stamp[:2]}/{issue_stamp[2:]}Z"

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

    # --- JTWC SYMBOLOGY KEY (bottom strip, flush right against the map) ---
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

    td_handle = plt.Line2D([0], [0], marker='none', linestyle='none',
                           label=resolve_icon('tropical_depression'))
    ts_handle = plt.Line2D([0], [0], marker='none', linestyle='none',
                           label=resolve_icon('tropical_storm'))
    ty_handle = plt.Line2D([0], [0], marker='none', linestyle='none',
                           label=resolve_icon('typhoon'))

    legend_labels = {td_handle: 'Tropical Depression', ts_handle: 'Tropical Storm',
                     ty_handle: 'Typhoon'}
    handler_map = {td_handle: ImageHandler(), ts_handle: ImageHandler(), ty_handle: ImageHandler()}

    legend_elements = [
        plt.Line2D([0], [0], color='#7CFC00', lw=2.4,
                   label='Shear streamline (colored by favorability)'),
        plt.Line2D([0], [0], marker='o', color='none', markeredgecolor='yellow',
                   markerfacecolor='none', markeredgewidth=2, markersize=8,
                   label='LOW: formation unlikely (24h)'),
        plt.Line2D([0], [0], marker='o', color='none', markeredgecolor='orange',
                   markerfacecolor='none', markeredgewidth=2, markersize=8,
                   label='MEDIUM: likely, beyond 24h'),
        plt.Line2D([0], [0], marker='o', color='none', markeredgecolor='red',
                   markerfacecolor='none', markeredgewidth=2, markersize=8,
                   label='HIGH: likely within 24h (TCFA)'),
        td_handle, ts_handle, ty_handle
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

    # Data-credit byline, bottom right, with the creator credit stacked under
    # it (the badge-left slot the other charts use is occupied by the legend).
    fig.text(ax_x0 + ax_w, 0.16 / fig_height,
             f'Shear: GFS 0.25° analysis{vortex_note(shear)}  ·  Invests: JTWC ABPW10  ·  '
             'Background: Himawari-9 GeoColor (CIRA SLIDER)',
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
    output = sys.argv[1] if len(sys.argv) > 1 else "wpac_shear_map.png"
    try:
        ok = asyncio.run(shear_map_WPAC(output))
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        sys.exit(1)
    sys.exit(0 if ok else 1)
