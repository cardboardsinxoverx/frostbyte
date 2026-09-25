"""FrostByte — storm-centered deep-layer wind-shear CLOSE-UP.

The per-storm twin of the basin ``tropical_shear_*`` maps: the SAME CIMSS-style
200-850 hPa deep-layer shear streamlines colored by TC-development favorability
(green = low shear = favorable, orange/red = hostile), but zoomed to a single
storm/invest so the shear over the system and along its near-term forecast
track can be read at a glance. Bundled into every ``spaghetti_*`` run so a
product set for e.g. AL91 automatically carries a shear close-up.

Design notes / why it is cheap:

  * ONE shear fetch per basin per cycle. ``fetch_gfs_shear``'s per-cycle npz
    cache keys on (cache_tag, cycle) only -- NOT on the requested box -- so this
    close-up asks for the SAME full-basin box the basin ``tropical_shear_*`` map
    uses. Whoever runs first that cycle pays the ~60 s grib-filter fetch; every
    other shear product (basin map + every storm close-up) reuses the cached
    grid for free. (Passing a storm-sized box here would poison that shared
    cache and starve the basin map -- so we always pass the basin box and crop
    afterwards.)
  * The favorability bins/colormap come from ``tropical_shear_atl`` (which pulls
    them from ``tc_diagnostics``), so the close-up, the basin map and the
    per-storm shear TREND all bin identically and can never drift.

Longitude conventions differ per basin (same gotcha the basin maps document):
NOMADS grib-filter returns the Atlantic's prime-meridian-crossing box directly
as -104..9, the E-Pacific's box as a 180..289 (0-360) grid that must fold to
-180..-71 for streamplot, and the W-Pacific's box as 96..180. ``_to_disp_lon``
folds grid AND storm longitudes into one consistent per-basin display frame.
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
import numpy as np
import fb_banner        # broadcast banner (shared house header)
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
from scipy.ndimage import gaussian_filter

# Shared shear grid fetch + favorability colormap -- single source of truth so
# this close-up, the basin shear map and the shear trend never disagree.
from tropical_shear_atl import fetch_gfs_shear, _favorability_cmap, vortex_note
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

# Close-up framing knobs (degrees). A real close-up, never a pinhole and never
# zoomed back out to basin scale even when a recurving 5-day track is long.
_MIN_LAT_SPAN = 15.0
_MAX_LAT_SPAN = 30.0
_TARGET_ASPECT = 1.6          # lon-span : lat-span of the close-up window
_EXTENT_HORIZON_H = 72.0      # only frame to the first 3 days of the forecast


def _basin_box_and_tag(basin):
    """(basin box, cache_tag, basin label) for `basin`. The box is imported
    from the matching outlook module so it stays identical to the basin shear
    map's box (they must share the per-cycle grid cache)."""
    b = basin.lower()
    if b == 'atl':
        from tropical_outlook_atl import (
            EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX)
        label = 'Tropical Atlantic'
    elif b == 'epac':
        from tropical_outlook_epac import (
            EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX)
        label = 'Eastern Pacific'
    elif b == 'wpac':
        from tropical_outlook_wpac import (
            EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX)
        label = 'Western Pacific'
    else:
        raise ValueError(f"unknown basin {basin!r}")
    return ([float(EXTENT_LON_MIN), float(EXTENT_LON_MAX),
             float(EXTENT_LAT_MIN), float(EXTENT_LAT_MAX)], b, label)


def _to_disp_lon(x, basin):
    """Fold longitude(s) into `basin`'s continuous display frame (see module
    docstring). ATL/EPac use -180..180; WPac uses a positive 0..360 frame so its
    96..180 grid and 100-180E storms stay monotonic across the window."""
    x = np.asarray(x, dtype=float)
    if basin == 'wpac':
        return np.where(x < 0.0, x + 360.0, x)          # -179 -> 181, 135 -> 135
    return ((x + 180.0) % 360.0) - 180.0                # 180..289 -> -180..-71


def _pick_forecast(official_forecast, consensus_forecast):
    """The track to overlay/frame to: the official NHC/JTWC forecast when it
    carries real points, else the multi-model consensus, else None."""
    for fc in (official_forecast, consensus_forecast):
        if isinstance(fc, dict):
            lons = np.asarray(fc.get('lon', []), dtype=float)
            lats = np.asarray(fc.get('lat', []), dtype=float)
            if lons.size and lats.size and np.isfinite(lons).any() and np.isfinite(lats).any():
                return fc
    return None


def _closeup_extent(lat, lon, fc, obs_lons, obs_lats, basin, basin_box=None):
    """Storm-centered window [lon0, lon1, lat0, lat1] in `basin`'s display frame,
    fit to _TARGET_ASPECT and framed to the current fix + first _EXTENT_HORIZON_H
    of the forecast + a little recent history, then clamped to a sane close-up
    size AND to the basin shear domain (so a recurving track that leaves the box
    never opens an empty band above the data -- the layout is aspect-driven and
    adapts to the clamped window)."""
    clat = float(lat)
    clon = float(_to_disp_lon(lon, basin))
    pts_lon, pts_lat = [clon], [clat]

    if fc is not None:
        f_lon = _to_disp_lon(fc.get('lon', []), basin)
        f_lat = np.asarray(fc.get('lat', []), dtype=float)
        f_fhr = np.asarray(fc.get('fhr', np.full(f_lat.shape, 0.0)), dtype=float)
        for i in range(min(len(f_lon), len(f_lat))):
            h = f_fhr[i] if i < len(f_fhr) else 0.0
            if np.isfinite(h) and h > _EXTENT_HORIZON_H:
                continue
            if np.isfinite(f_lon[i]) and np.isfinite(f_lat[i]):
                pts_lon.append(float(f_lon[i])); pts_lat.append(float(f_lat[i]))

    if obs_lons is not None and obs_lats is not None and len(obs_lons):
        o_lon = _to_disp_lon(obs_lons, basin)
        o_lat = np.asarray(obs_lats, dtype=float)
        for x, y in list(zip(o_lon, o_lat))[-4:]:           # last ~24 h of track
            if np.isfinite(x) and np.isfinite(y):
                pts_lon.append(float(x)); pts_lat.append(float(y))

    # Unwrap the gathered lons to within +/-180 of the center so a track that
    # brushes the dateline doesn't blow the span open.
    ulon = ((np.asarray(pts_lon) - clon + 180.0) % 360.0) - 180.0 + clon
    min_lon, max_lon = float(ulon.min()), float(ulon.max())
    min_lat, max_lat = float(min(pts_lat)), float(max(pts_lat))

    min_lon -= 4.0; max_lon += 4.0                          # breathing pad
    min_lat -= 3.0; max_lat += 3.0
    cx = (min_lon + max_lon) / 2.0
    cy = (min_lat + max_lat) / 2.0

    lat_span = min(max(max_lat - min_lat, _MIN_LAT_SPAN), _MAX_LAT_SPAN)
    lon_span = lat_span * _TARGET_ASPECT
    data_lon_span = max_lon - min_lon
    if lon_span < data_lon_span:                            # track wider than the fit
        lon_span = min(data_lon_span, _MAX_LAT_SPAN * _TARGET_ASPECT)
        lat_span = lon_span / _TARGET_ASPECT

    cy = float(np.clip(cy, -55.0, 60.0))
    x0, x1 = cx - lon_span / 2.0, cx + lon_span / 2.0
    y0, y1 = cy - lat_span / 2.0, cy + lat_span / 2.0

    # Clamp to the basin shear domain (+ a small margin matching the grid pad) so
    # the window never extends past where shear data exists.
    if basin_box is not None:
        bx0, bx1, by0, by1 = basin_box
        d_edges = _to_disp_lon([bx0, bx1], basin)
        lo, hi = float(min(d_edges)), float(max(d_edges))
        m = 3.0
        x0, x1 = max(x0, lo - m), min(x1, hi + m)
        y0, y1 = max(y0, by0 - m), min(y1, by1 + m)
    return [x0, x1, y0, y1]


def _crop_grid(shear, disp_lon, extent, margin=2.5):
    """Slice the (folded) basin grid to the close-up window + margin so
    streamplot's density refers to the zoomed window, not the whole basin.
    Returns (lon1d, lat1d, du2d, dv2d) or None if the window falls off-grid."""
    lon0, lon1, lat0, lat1 = extent
    glon = np.asarray(disp_lon, dtype=float)
    glat = np.asarray(shear['lat'], dtype=float)
    lon_m = (glon >= lon0 - margin) & (glon <= lon1 + margin)
    lat_m = (glat >= lat0 - margin) & (glat <= lat1 + margin)
    if lon_m.sum() < 4 or lat_m.sum() < 4:
        return None
    du = np.asarray(shear['du'], dtype=float)[np.ix_(lat_m, lon_m)]
    dv = np.asarray(shear['dv'], dtype=float)[np.ix_(lat_m, lon_m)]
    return glon[lon_m], glat[lat_m], du, dv


async def render_storm_shear_closeup(*, basin, storm_id, storm_name, storm_type,
                                     lat, lon, vmax,
                                     official_forecast=None, consensus_forecast=None,
                                     obs_lons=None, obs_lats=None,
                                     output_dir=None, draw_base_features=None,
                                     session=None):
    """Render a storm-centered deep-layer shear favorability close-up.

    Returns the saved path on success, or None (logged, never raised) so a
    failure here can never take down the surrounding spaghetti run. Prints the
    house '✅ Generated <path>' line the GUI scrapes to surface the image.
    """
    import asyncio
    try:
        if lat is None or lon is None or not (np.isfinite(float(lat)) and np.isfinite(float(lon))):
            logging.info("Shear close-up: no finite storm center; skipping.")
            return None
    except (TypeError, ValueError):
        logging.info("Shear close-up: non-numeric storm center; skipping.")
        return None

    basin_box, cache_tag, basin_label = _basin_box_and_tag(basin)

    # The favorability map is only defined over the basin shear domain. A storm
    # outside it (e.g. a recurved/extratropical remnant north of the box) would
    # render a half-empty grid, so skip -- and skip BEFORE the GFS fetch. A 3°
    # margin lets a storm right at the domain edge still get one.
    bx0, bx1, by0, by1 = basin_box
    d_center = float(_to_disp_lon(lon, basin))
    d_edges = _to_disp_lon([bx0, bx1], basin)
    lo, hi = float(min(d_edges)), float(max(d_edges))
    if not (by0 - 3.0 <= float(lat) <= by1 + 3.0) or not (lo - 3.0 <= d_center <= hi + 3.0):
        logging.info(f"Shear close-up: storm center ({float(lat):.1f}, {float(lon):.1f}) "
                     f"outside the {basin} shear domain; skipping.")
        return None

    # Forecast track is drawn ONLY when an OFFICIAL cone exists (NHC/JTWC). The
    # multi-model consensus centerline is deliberately NOT drawn -- an invest with
    # no advisory yet should show no forecast line, only its shear + observed
    # track. Once an official forecast lands it is drawn (and framed to). The
    # observed/past track is always shown, independent of this.
    fc = _pick_forecast(official_forecast, None)
    extent = _closeup_extent(lat, lon, fc, obs_lons, obs_lats, basin, basin_box)

    # ONE basin-box fetch, shared with the basin shear map via the per-cycle cache.
    shear = await asyncio.to_thread(fetch_gfs_shear, basin_box, 90, cache_tag)
    if shear is None:
        logging.warning("Shear close-up: no GFS 200-850 hPa analysis available; skipping.")
        return None

    disp_lon_full = _to_disp_lon(shear['lon'], basin)
    crop = _crop_grid(shear, disp_lon_full, extent)
    if crop is None:
        logging.warning("Shear close-up: storm window fell outside the shear grid; skipping.")
        return None
    lon1d, lat1d, du, dv = crop

    # Smooth so streamlines read as synoptic flow; magnitude AFTER smoothing so
    # the color matches the line the streamplot actually traces.
    du = gaussian_filter(du, sigma=1.5)
    dv = gaussian_filter(dv, sigma=1.5)
    mag_kt = np.hypot(du, dv) * 1.94384
    cmap, norm, bounds, fav_labels, fav_colors = _favorability_cmap()

    # --- figure/margins (basin-shear layout; aspect from the close-up window) ---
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

    text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]
    line_outline = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]

    # --- base map (dark; CIMSS-style plain backdrop keeps the streamlines the
    # star). Ocean/land FILLS come from the host script's _draw_base_features
    # when handed one so the close-up matches that basin's storm products (it
    # draws fills only -- coastlines go on top here); else a self-contained
    # dark fill. The crisp cyan coast/borders/states are ALWAYS drawn over it. ---
    drew_fill = False
    if callable(draw_base_features):
        try:
            draw_base_features(ax)
            drew_fill = True
        except Exception as e:
            logging.info(f"Shear close-up: host base fill failed ({e}); using built-in fill.")
    if not drew_fill:
        try:
            ax.add_feature(cfeature.OCEAN.with_scale('50m'), facecolor='#2B2B2B',
                           edgecolor='none', zorder=0.4)
            ax.add_feature(cfeature.LAND.with_scale('50m'), facecolor='#3A3A3A',
                           edgecolor='none', zorder=0.5)
        except Exception:
            fb_softfail.note_current('map feature (storm shear closeup)')
    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=2)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, alpha=0.9, zorder=2)
    ax.add_feature(cfeature.STATES.with_scale('10m'), linewidth=0.6,
                   edgecolor=GLASS_ACCENT, alpha=0.8, zorder=2)

    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=3,
                      path_effects=line_outline)
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # --- SHEAR STREAMLINES (the product) ---
    lw = 0.7 + 1.6 * np.clip(mag_kt / 35.0, 0.0, 1.0)
    try:
        strm = ax.streamplot(lon1d, lat1d, du, dv, color=mag_kt, cmap=cmap, norm=norm,
                             linewidth=lw, density=(2.0, 1.5), arrowsize=1.4,
                             arrowstyle='-|>', transform=ccrs.PlateCarree(), zorder=3.4)
        strm.lines.set_path_effects(
            [patheffects.Stroke(linewidth=3.0, foreground='#000000'), patheffects.Normal()])
    except Exception as e:
        logging.error(f"Shear close-up streamplot failed: {e}")
        plt.close(fig)
        return None

    def _in_win(x, y):
        return extent[0] <= x <= extent[1] and extent[2] <= y <= extent[3]

    # --- OBSERVED (past) TRACK -- faint dotted grey ---
    if obs_lons is not None and obs_lats is not None and len(obs_lons) > 1:
        ox = _to_disp_lon(obs_lons, basin)
        oy = np.asarray(obs_lats, dtype=float)
        ox = ((ox - _to_disp_lon(lon, basin) + 180.0) % 360.0) - 180.0 + float(_to_disp_lon(lon, basin))
        ax.plot(ox, oy, transform=ccrs.PlateCarree(), color='#D0D0D0', lw=1.4,
                ls=(0, (1, 1.5)), alpha=0.8, zorder=5.0, path_effects=line_outline)

    # --- FORECAST TRACK -- white centerline + category-colored fix dots ---
    if fc is not None:
        fx = np.asarray(_to_disp_lon(fc.get('lon', []), basin), dtype=float)
        fy = np.asarray(fc.get('lat', []), dtype=float)
        fv = np.asarray(fc.get('vmax', np.full(fy.shape, vmax if vmax != 'N/A' else 35.0)),
                        dtype=float)
        # Taus at/behind the CURRENT fix are trimmed and the fix itself leads the line
        # (the same splice the cone product applies): at an intermediate advisory the
        # OFCL's early taus (tau-0/tau-3) sit BEHIND the storm, so the first fix dot
        # drew behind the storm icon -- the icon looked parked one tau up the line --
        # and the centerline hooked backward through water already covered.
        ffh = np.asarray(fc.get('fhr', []), dtype=float)
        try:
            _cur_x, _cur_y = float(_to_disp_lon(lon, basin)), float(lat)
        except (TypeError, ValueError):
            _cur_x = _cur_y = np.nan
        if (np.isfinite(_cur_x) and np.isfinite(_cur_y) and fv.shape == fy.shape
                and ffh.shape == fy.shape and ffh.size and np.isfinite(ffh).all()):
            _off_h = 0.0
            _fv_t, _ci_t = fc.get('fix_valid'), fc.get('init')
            if _fv_t is not None and _ci_t is not None:
                try:
                    # Cap at 9 h so a bad timestamp can never trim away the whole forecast.
                    _off_h = min(9.0, max(0.0, (_fv_t - _ci_t).total_seconds() / 3600.0))
                except (TypeError, AttributeError):
                    _off_h = 0.0
            _keep = ffh > _off_h
            try:
                _vm0 = float(vmax) if vmax not in (None, 'N/A') else np.nan
            except (TypeError, ValueError):
                _vm0 = np.nan
            fx = np.concatenate(([_cur_x], fx[_keep]))
            fy = np.concatenate(([_cur_y], fy[_keep]))
            fv = np.concatenate(([_vm0 if np.isfinite(_vm0) else 35.0], fv[_keep]))
        ref = float(_to_disp_lon(lon, basin))
        fx = ((fx - ref + 180.0) % 360.0) - 180.0 + ref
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

    # --- CURRENT POSITION -- storm icon (falls back to a category marker) ---
    try:
        _vmax = float(vmax) if vmax not in (None, 'N/A') else 0.0
    except (TypeError, ValueError):
        _vmax = 0.0
    tc_type = ('hurricane' if _vmax >= 64 else 'tropical_storm' if _vmax >= 34
               else 'tropical_depression')
    cur_lon = float(_to_disp_lon(lon, basin))
    cur_lat = float(lat)
    plotted_icon = False
    icon_path = os.path.join(icon_dir, f"{tc_type}.png")
    if os.path.exists(icon_path) and _in_win(cur_lon, cur_lat):
        try:
            arr = mpimg.imread(icon_path)
            ab = AnnotationBbox(OffsetImage(arr, zoom=0.06), (cur_lon, cur_lat),
                                xycoords='data', frameon=False, box_alignment=(0.5, 0.5),
                                pad=0, zorder=10)
            ax.add_artist(ab)
            plotted_icon = True
        except Exception as e:
            logging.info(f"Shear close-up: icon draw failed ({e}); using marker.")
    if not plotted_icon and _in_win(cur_lon, cur_lat):
        col, mk = get_category_color(_vmax)
        ax.scatter(cur_lon, cur_lat, color=col, marker=mk, s=260, edgecolors='black',
                   linewidths=1.5, transform=ccrs.PlateCarree(), zorder=10)
    _vlabel = f"{int(round(_vmax))} kt" if _vmax > 0 else ""
    ax.text(cur_lon, cur_lat - 1.4, f"{storm_name}\n{_vlabel}".strip(), color='white',
            fontweight='bold', ha='center', va='top', transform=ccrs.PlateCarree(),
            zorder=11, path_effects=text_outline)

    # --- cyan FrostByte frame hugging the data extent ---
    mx0, mx1 = ax.get_xlim(); my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0, transform=ax.transData,
                           fill=False, edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    # --- HEADER PLATE ---
    cyc = shear['cycle']
    _id = str(storm_id).upper()
    title_main = ('Deep-Layer Wind Shear (200–850 hPa) & TC Development Favorability\n'
                  f'{storm_type} {storm_name} ({_id})  ·  {basin_label}  ·  GFS Analysis')
    valid_str = f"Valid: {cyc:%H%MZ %a %b %d %Y} (GFS f000)"

    # Anchor the whole header band to the FIGURE TOP in inches so it always sits
    # in the top margin. The old "map top + fixed fraction" anchor drifted DOWN
    # into the map for the taller, near-square close-up figures (which is what
    # collided the title plate and legend with the streamlines).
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

    # --- FrostByte emblem badge (top-right; sized in INCHES so it never overflows
    # the top margin on a tall figure) ---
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
        bx.set_xlim(0, 1); bx.set_ylim(0, 1); bx.axis('off')
        bx.text(0.5, 0.5, "FROSTBYTE", transform=bx.transAxes, ha='center', va='center',
                color='white', fontsize=13, fontweight='bold', path_effects=text_outline)

    fb_banner.replace_legacy_header(fig, title_main.split('\n')[0], '   ·   '.join([l for l in title_main.split('\n')[1:]] + [valid_str]),
                                    marker=_hdr_mark, byline=None)

    # --- STORM SYMBOLOGY KEY (bottom strip, flush right against the map) ---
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

    legend_outline = [patheffects.Stroke(linewidth=1.2, foreground='black'), patheffects.Normal()]
    td_h = plt.Line2D([0], [0], marker='none', linestyle='none',
                      label=os.path.join(icon_dir, 'tropical_depression.png'))
    ts_h = plt.Line2D([0], [0], marker='none', linestyle='none',
                      label=os.path.join(icon_dir, 'tropical_storm.png'))
    hu_h = plt.Line2D([0], [0], marker='none', linestyle='none',
                      label=os.path.join(icon_dir, 'hurricane.png'))
    legend_labels = {td_h: 'Tropical Depression', ts_h: 'Tropical Storm', hu_h: 'Hurricane'}
    handler_map = {td_h: ImageHandler(), ts_h: ImageHandler(), hu_h: ImageHandler()}
    legend_elements = [
        plt.Line2D([0], [0], color='#7CFC00', lw=2.4,
                   label='Shear streamline (colored by favorability)'),
    ]
    # Only advertise the forecast track when one is actually drawn (official cone).
    if fc is not None:
        legend_elements.append(
            plt.Line2D([0], [0], color='white', lw=2.0, label='Forecast track'))
    legend_elements += [
        plt.Line2D([0], [0], color='#D0D0D0', lw=1.4, ls=(0, (1, 1.5)), label='Past track'),
        td_h, ts_h, hu_h,
    ]
    # Top-align the legend with the title plate (and badge): its upper-right
    # corner sits at the plate top, so the whole header band tops out on one line.
    leg = ax.legend(handles=legend_elements,
                    labels=[legend_labels.get(h, h.get_label()) for h in legend_elements],
                    handler_map=handler_map, loc='center right', ncol=2,
                    bbox_to_anchor=(ax_x0 + ax_w, key_mid_in / fig_height),
                    bbox_transform=fig.transFigure, fontsize=7.5, facecolor=GLASS_FILL,
                    framealpha=0.82, edgecolor=GLASS_ACCENT, fancybox=True,
                    labelspacing=0.25, borderpad=0.6, handletextpad=0.4, handlelength=1.0)
    leg.get_frame().set_linewidth(1.6)
    for text in leg.get_texts():
        text.set_color('white'); text.set_fontweight('bold')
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
        t.set_fontweight('bold'); t.set_path_effects(legend_outline)
    cb.outline.set_edgecolor(GLASS_ACCENT); cb.outline.set_linewidth(1.4)
    cax.set_xlabel('Deep-Layer Shear Magnitude (kt)', fontsize=9.5, fontweight='bold',
                   color=GLASS_ACCENT, labelpad=4)
    cax.xaxis.label.set_path_effects(legend_outline)
    n = len(fav_labels)
    for i, (lab, col) in enumerate(zip(fav_labels, fav_colors)):
        fig.text((cb_x_in + cb_w_in * (i + 0.5) / n) / fig_width,
                 (cb_y_in + cb_h_in + 0.10) / fig_height, lab, ha='center', va='bottom',
                 fontsize=8, fontweight='bold', color=col, path_effects=legend_outline)

    # Data-credit byline + creator credit (badge-left slot is taken by the legend).
    fig.text(ax_x0 + ax_w, 0.16 / fig_height,
             f'Shear: GFS 0.25° analysis (200–850 hPa){vortex_note(shear)}  ·  '
             'Track: official/consensus forecast',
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
    out_path = os.path.join(output_dir, f"{_id}_shear_closeup_{timestamp}.png")
    plt.savefig(out_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close(fig)
    print(f"✅ Generated {out_path}")
    return out_path
