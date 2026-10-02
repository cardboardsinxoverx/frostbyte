"""FrostByte — Western Pacific Sea Surface Temperature + Surface Currents.

WPac twin of atl_sst_currents.py, on the JTWC basin window (100E–180 / 0–40N)
so it pairs with tropical_outlook_wpac.py / tropical_shear_wpac.py. Same data
sources and styling as the Atlantic product:

  * RTOFS global 2-D surface nowcast (currents + model SST) — fetch_ocean_
    currents is IMPORTED from atl_sst_currents, so both basins share the ONE
    cached download at cache/rtofs_today.nc (the file is global; only the
    extent crop differs).
  * OISST v2.1 daily high-res analysis SST via the PSL THREDDS server. Unlike
    the Atlantic version there is no Greenwich splice: the WPac box lives in
    one monotonic run of OISST's 0..360 lon axis. The last native column sits
    at 179.875E, a hair short of the map's dateline edge, so it is duplicated
    at 180.0 to keep the fill flush with the cyan frame.

Streamlines carry the RTOFS model surface temp on a deliberately different
palette from the OISST fill (clipped nipy_spectral vs the fill's
cyan->green->red), cased in black, width scaling with current speed (the
Kuroshio plays the Gulf Stream's role here) -- so the lines read as "what the
current is carrying" against "what the water around it is".

USAGE:  python3 wpac_sst_currents.py [output.png]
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
import time
import logging
import fb_paths
import numpy as np
import fb_banner        # broadcast banner (shared house header)
import xarray as xr
import matplotlib
matplotlib.use('Agg')  # Headless backend
import matplotlib.pyplot as plt

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
# FrostByte anti-tamper dynamic background (guarded; never fatal).
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None
import matplotlib.colors as mcolors
from matplotlib import patheffects
from matplotlib.patches import FancyBboxPatch, Rectangle
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from datetime import datetime, timezone

# RTOFS fetch shared with the Atlantic product (one global cache file serves
# both basins); FrostByte emblem badge shared with the WPac outlook.
from atl_sst_currents import fetch_ocean_currents
from tropical_outlook_wpac import load_badge_icon, draw_frostbyte_icon, BADGE_SIZE  # noqa: F401

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# Same WPac window as the tropical outlook / shear map, so the products pair up.
EXTENT_LON_MIN = 100
EXTENT_LON_MAX = 180
EXTENT_LAT_MIN = 0
EXTENT_LAT_MAX = 40

# --- FrostByte glass theme accents (matches the rest of the suite) ---
GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'
LAND_FILL = '#1C1F28'


# --- OISST slice cache (fb_oisst_cache) --------------------------------
# Guarded: a missing helper module costs the cache and nothing else, which
# matters because these run as render subprocesses.
_OISST_VARIANT = "wpac"


def _oisst_cache_read(extent):
    try:
        import fb_oisst_cache
        return fb_oisst_cache.read(_OISST_VARIANT, extent)
    except Exception:                                          # noqa: BLE001
        return None


def _oisst_cache_store(extent, sst, analysis_date):
    try:
        import fb_oisst_cache
        fb_oisst_cache.store(_OISST_VARIANT, extent, sst, analysis_date)
    except Exception:                                          # noqa: BLE001
        pass

def fetch_oisst(extent):
    """Latest OISST v2.1 daily analysis SST (°C) over `extent` via PSL THREDDS.
    Returns (sst_DataArray, analysis_date) or (None, None). WPac variant of the
    Atlantic fetch: the box sits entirely inside OISST's 0..360 lon axis, so a
    single slice is monotonic — no meridian splice. The east edge is padded to
    exactly 180.0 (duplicate of the 179.875 column) so contourf reaches the
    map frame instead of stopping a native half-cell short of the dateline."""
    hit = _oisst_cache_read(extent)
    if hit is not None:
        return hit
    year = datetime.now(timezone.utc).year
    for yr in (year, year - 1):     # Jan 1: current-year file may not exist yet
        sst_url = f"https://psl.noaa.gov/thredds/dodsC/Datasets/noaa.oisst.v2.highres/sst.day.mean.{yr}.nc"
        try:
            with xr.open_dataset(sst_url) as ds:
                sst = ds['sst'].isel(time=-1)
                analysis_date = np.datetime_as_string(sst.time.values, unit='D')
                sst = sst.sortby('lat').sortby('lon')
                sst = sst.sel(lat=slice(extent[2] - 5, extent[3] + 5))
                sst = sst.sel(lon=slice(extent[0] - 5, 180.0)).load()
                if sst.lon.size and float(sst.lon[-1]) < 180.0:
                    edge = sst.isel(lon=slice(-1, None)).assign_coords(lon=[180.0])
                    sst = xr.concat([sst, edge], dim='lon')
                _oisst_cache_store(extent, sst, analysis_date)
                return sst, analysis_date
        except Exception as e:
            logging.warning(f"OISST fetch failed for {yr} ({e}).")
    return None, None


def sst_currents_WPAC(output_path):
    out_dir = os.path.dirname(output_path)
    if out_dir and out_dir.strip():
        os.makedirs(out_dir, exist_ok=True)

    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]
    lats, lons, w_temp, w_u, w_v, _sal = fetch_ocean_currents(extent_list)
    sst, oisst_date = fetch_oisst(extent_list)
    if sst is None and w_temp is None:
        raise RuntimeError("Neither OISST (SST) nor RTOFS (currents) is reachable -- nothing to plot.")

    # --- FIGURE / MARGINS (same skeleton as the tropical outlooks) ---
    fig_width = 16.0
    left_margin_in, right_margin_in = 0.5, 0.5
    # Bottom margin holds the lon tick labels AND, below them, the two glass
    # colorbars (moved out of the map so they never cover data or the frame).
    top_margin_in, bottom_margin_in = 1.6, 1.55
    ax_width_in = fig_width - left_margin_in - right_margin_in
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

    # --- SST FILL + CONTOURS (identical palette to the Atlantic product) ---
    sst_fill = None
    if sst is not None:
        color_stops_data = [
            (-100, "#F0F0F0"), (-80, "#000058"), (-60, "#0202BB"), (-40, "#15589B"),
            (-20, "#4180BB"), (-10, "#AD006B"), (-5, "#B6009E"), (0, "#FF01FF"),
            (5, "#7F1BB1"), (10, "#BA55D3"), (15, "#DA70D6"), (20, "#E0B0FF"),
            (25, "#AFEEEE"), (30, "#00FFFF"), (35, "#00FF00"), (40, "#32CD32"),
            (45, "#7CFC00"), (50, "#ADFF2F"), (55, "#FFFF00"), (60, "#FFD700"),
            (65, "#FFA500"), (70, "#FF8C00"), (75, "#FF4500"), (80, "#FF0000"),
            (85, "#DC143C"), (90, "#B22222"), (95, "#8B0000"), (100, "#A52A2A"),
            (105, "#8B4513"), (110, "#A0522D"), (115, "#CD853F"), (120, "#D2B48C"),
            (125, "#FFDDC1"), (130, "#FFFFFF")
        ]
        min_val, max_val = -100, 130
        normalized_stops = [((v - min_val) / (max_val - min_val), c) for v, c in color_stops_data]
        sst_cmap = mcolors.LinearSegmentedColormap.from_list('ga_temp_cmap', normalized_stops)
        sst_norm = mcolors.Normalize(vmin=-73.333, vmax=54.444)
        levels = np.arange(1, 35, 1)

        sst_fill = ax.contourf(sst.lon, sst.lat, sst, transform=ccrs.PlateCarree(),
                               levels=levels, cmap=sst_cmap, norm=sst_norm,
                               alpha=1.0, extend='both', zorder=1)
        # Thin black dashed isotherms every 2 °C (Evan's pick over 4 °C —
        # the dense mesoscale detail is wanted): the old cmap-colored lines
        # dissolved into the identically-colored fill they were drawn over.
        sst_contours = ax.contour(sst.lon, sst.lat, sst, transform=ccrs.PlateCarree(),
                                  levels=np.arange(2, 34, 2), colors='black',
                                  linewidths=0.6, linestyles='dashed',
                                  alpha=0.8, zorder=2.5)
        clabels = ax.clabel(sst_contours, inline=True, fontsize=10, fmt='%1.0f°C',
                            colors='white')
        for label in clabels:
            label.set_path_effects(text_outline)
            label.set_fontweight('bold')

    # --- SURFACE CURRENT STREAMLINES (RTOFS temp along the lines, black casing) ---
    # Palette is deliberately NOT the SST fill's: clipped nipy_spectral (same
    # trim trick as tropical_wpac.py's ensemble MSLP map) -- the black ~8% at
    # the cold end is cut so no line vanishes into its own black casing, and
    # the washed-out white top is cut too. Cold violet -> blue -> green ->
    # warm red, distinct from the fill at every shared temperature.
    curr_cmap = mcolors.LinearSegmentedColormap.from_list(
        'nipy_spectral_currents', plt.cm.nipy_spectral(np.linspace(0.08, 0.92, 256)))
    curr_norm = mcolors.Normalize(vmin=2, vmax=32)
    have_currents = False
    if lats is not None and w_u is not None:
        try:
            stride = 4
            su = w_u[::stride, ::stride]
            sv = w_v[::stride, ::stride]
            st = w_temp[::stride, ::stride] - 273.15      # K -> degC along the lines
            speed = np.hypot(su, sv)
            lw = 0.5 + 2.2 * np.clip(speed / 1.5, 0, 1)   # 1.5 m/s caps the taper (Kuroshio core)
            strm = ax.streamplot(lons[::stride, ::stride], lats[::stride, ::stride],
                                 su, sv, color=st, cmap=curr_cmap, norm=curr_norm,
                                 linewidth=lw, density=1.6, arrowsize=1.2,
                                 transform=ccrs.PlateCarree(), zorder=3)
            strm.lines.set_path_effects([patheffects.Stroke(linewidth=3.2, foreground='black'),
                                         patheffects.Normal()])
            have_currents = True
        except Exception as e:
            logging.error(f"Streamline plotting error: {e}")

    # --- LAND / FEATURES (cyan FrostByte styling over dark land fill) ---
    ax.add_feature(cfeature.LAND.with_scale('10m'), facecolor=LAND_FILL, zorder=4)
    ax.add_feature(cfeature.LAKES.with_scale('10m'), facecolor='#2B2B2B', zorder=4.1)
    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=4.5)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, alpha=0.9, zorder=4.5)
    ax.add_feature(cfeature.STATES.with_scale('10m'), linewidth=0.6,
                   edgecolor=GLASS_ACCENT, alpha=0.8, zorder=4.5)

    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=5,
                      path_effects=line_outline)
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # --- CYAN FROSTBYTE MAP FRAME ---
    mx0, mx1 = ax.get_xlim()
    my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0,
                           transform=ax.transData, fill=False,
                           edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    # --- COLORBARS (glass panels in the bottom margin, below the lon labels,
    # so they never cover map data or clash with the map's cyan frame). ---
    def _glass_bar(mappable, x_frac, w_frac, title, extend=None):
        """One glass-panel horizontal colorbar. x_frac/w_frac position the BAR
        as fractions of the map-axes width; the panel wraps it with padding.
        `extend` only applies to plain ScalarMappables (contourf sets its own).
        Vertical geometry is in inches from the figure bottom: the panel spans
        0.30-1.20 in, leaving the strip above (to the axes at 1.55 in) for the
        gridliner's lon labels."""
        panel_y = 0.30 / fig_height
        panel_h = 0.90 / fig_height
        cax_y = 0.65 / fig_height
        cax_h = 0.19 / fig_height
        fig.add_artist(FancyBboxPatch((ax_x0 + (x_frac - 0.017) * ax_w, panel_y),
                       (w_frac + 0.034) * ax_w, panel_h,
                       boxstyle="round,pad=0,rounding_size=0.008", transform=fig.transFigure,
                       facecolor=GLASS_FILL, alpha=0.85, edgecolor=GLASS_ACCENT,
                       linewidth=1.5, zorder=30.5, mutation_aspect=0.5))
        cax = fig.add_axes([ax_x0 + x_frac * ax_w, cax_y, w_frac * ax_w, cax_h], zorder=31)
        kw = {'extend': extend} if extend else {}
        cb = fig.colorbar(mappable, cax=cax, orientation='horizontal',
                          ticks=range(2, 35, 3), **kw)
        cb.outline.set_edgecolor(GLASS_ACCENT)
        cb.outline.set_linewidth(1.2)
        cax.tick_params(colors='white', labelsize=9)
        for t in cax.get_xticklabels():
            t.set_fontweight('bold'); t.set_path_effects(text_outline)
        cax.set_title(title, color='white', fontsize=10,
                      fontweight='bold', path_effects=text_outline, pad=4)
        return cb

    if sst_fill is not None:
        _glass_bar(sst_fill, 0.065, 0.38, 'Sea Surface Temperature (°C) — OISST')
    if have_currents:
        _glass_bar(plt.cm.ScalarMappable(cmap=curr_cmap, norm=curr_norm),
                   0.555, 0.38, 'Current Temperature (°C) — RTOFS', extend='both')

    # --- TOP BAND: glass title plate (left) + FrostByte emblem (right) ---
    now = datetime.now()
    now_utc = datetime.now(timezone.utc)
    title_main = 'Sea Surface Temperature & Surface Currents — Western Pacific\nOISST v2.1 analysis SST  ·  RTOFS surface currents'
    bits = []
    if oisst_date:
        bits.append(f"OISST analysis {oisst_date}")
    if lats is not None:
        try:
            rtofs_age_h = (time.time() - os.path.getmtime(os.path.join(fb_paths.CACHE_DIR, 'rtofs_today.nc'))) / 3600
            bits.append(f"RTOFS nowcast ({rtofs_age_h:.0f} h old)")
        except OSError:
            bits.append("RTOFS nowcast")
    bits.append(f"Plotted {now_utc.strftime('%d/%H%MZ')} ({now.strftime('%I:%M %p %a %b %d %Y')})")
    valid_str = "   |   ".join(bits)

    # Size the title plate + emblem to FIT the top margin so they clear the map
    # frame; the old fixed fractions sat ~3 px inside the cyan border and
    # overflowed on tall regions (same fix as gfswave_maps._finish).
    top_margin = 1.0 - (ax_y0 + ax_h)
    _band_gap = min(0.012, top_margin * 0.12)
    plate_x = ax_x0 - 0.006
    plate_h = min(0.115, top_margin - 2 * _band_gap)
    plate_bottom = (ax_y0 + ax_h) + _band_gap
    _main_y = plate_bottom + 0.70 * plate_h
    _valid_y = plate_bottom + 0.24 * plate_h
    _hdr_mark = fb_banner.mark(fig)   # legacy header below is swapped for the banner
    t_main = fig.text(ax_x0 + 0.005, _main_y, title_main, fontsize=14, fontweight='bold',
                      color='white', va='center', ha='left', path_effects=text_outline, zorder=9)
    t_valid = fig.text(ax_x0 + 0.005, _valid_y, valid_str, fontsize=11, fontweight='bold',
                       color=GLASS_ACCENT, va='center', ha='left', path_effects=text_outline, zorder=9)
    # Auto-fit the plate to the wider text block: the valid line grows with the
    # OISST date / RTOFS age / plotted stamps and overflowed the old fixed box.
    # Capped short of the badge; drawn after the texts but UNDER them (zorder).
    try:
        rend = fig.canvas.get_renderer()
    except AttributeError:
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
    text_right = max(t.get_window_extent(renderer=rend).x1
                     for t in (t_main, t_valid)) / fig.bbox.width
    # 0.022 pad: the text extent excludes the outline stroke, and the plate's
    # rounded corner curves inward right where the last glyph lands.
    plate_w = min(text_right + 0.022, (ax_x0 + ax_w) - 0.13) - plate_x
    fig.add_artist(FancyBboxPatch((plate_x, plate_bottom), plate_w, plate_h,
                   boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, linewidth=2.0,
                   zorder=8, mutation_aspect=0.5))

    right_edge = ax_x0 + ax_w
    badge_h = min(BADGE_SIZE, top_margin - 2 * _band_gap)
    badge_bottom = (ax_y0 + ax_h) + (top_margin - badge_h) / 2.0
    badge_left = draw_frostbyte_icon(fig, right_edge, badge_bottom, badge_h)
    credit_cy = badge_bottom + badge_h / 2.0
    if badge_left is None:
        banner_w = 0.115
        banner_h = min(0.052, top_margin - 2 * _band_gap)
        badge_left = right_edge - banner_w
        banner_bottom = (ax_y0 + ax_h) + (top_margin - banner_h) / 2.0
        credit_cy = banner_bottom + banner_h / 2.0
        bx = fig.add_axes([badge_left, banner_bottom, banner_w, banner_h], zorder=12)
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

    # Tiny, unobtrusive credit just LEFT of the badge, vertically centered on
    # it -- the same quiet byline tropical_wpac.py stamps on every chart.
    fig.text(badge_left - 0.006, credit_cy, "created by: Evan J. Lane",
             ha='right', va='center', fontsize=7, color='#9AA0A6', zorder=13)

    fb_banner.replace_legacy_header(fig, title_main.split('\n')[0], '   ·   '.join([l for l in title_main.split('\n')[1:]] + [valid_str]), marker=_hdr_mark)

    # --- SAVE (timestamped like the outlooks) ---
    out_dir2, out_file = os.path.split(output_path)
    base_name, ext = os.path.splitext(out_file)
    if not ext:
        ext = ".png"
    timestamp = now_utc.strftime("%Y_%m_%d_%H%MZ")
    final_output_path = os.path.join(out_dir2, f"{base_name}_{timestamp}{ext}")
    # FrostByte watermark, bottom-left inside the map frame.
    if draw_map_watermark:
        draw_map_watermark(ax)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(final_output_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close()
    print(f"✅ Generated {final_output_path}")
    return final_output_path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        force=True, stream=sys.stdout)
    output = sys.argv[1] if len(sys.argv) > 1 else "wpac_sst_currents.png"
    try:
        sst_currents_WPAC(output)
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        raise
