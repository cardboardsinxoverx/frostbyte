"""FrostByte — Tropical Atlantic Deep-Layer Wind Shear & Development Favorability.

CIMSS-style (tropic.ssec.wisc.edu) deep-layer shear analysis rendered in the
FrostByte theme: streamlines of the 200–850 hPa shear vector (direction =
where the shear points, arrowheads included) colored by magnitude with the
SAME favorability bins tc_diagnostics.py uses for its per-storm shear trend
(green = low shear = favorable for TC development, yellow = neutral,
orange/red = hostile), over the identical Atlantic window, composite-IR
satellite background, and NHC seven-day outlook overlays as
tropical_outlook_atl.py — the two products are meant to be read side by side.

Shared with the outlook (imported, not copied, so they can't drift):

  * map window        : 100W–5E / 5N–50N, same explicit-margin figure layout.
  * satellite backdrop: GOES-East + Meteosat-0° blended Ch14 IR via
                        fetch_composite_ir — SAME cache key, so running the
                        outlook and this map costs ONE composite fetch per
                        satellite slot; falls back to the GeoColor full-disk
                        jpg warp when the composite is unavailable.
  * NHC overlays      : gtwo shapefile genesis areas + X markers, and active
                        TD/TS/hurricane icons from Tropycal realtime.

Shear data: latest GFS 0.25° analysis (f000) u/v at 200 and 850 hPa in one
NOMADS grib-filter subset (the filter accepts the negative-lon basin box
directly and returns a monotonic -104..9° grid — no 0-360 wrap handling
needed). Cached per cycle in the temp dir (fb_shear_atl_<cycle>.npz), and the
fetch walks back up to 5 synoptic cycles when the newest f000 isn't posted yet.

USAGE:  python3 tropical_shear_atl.py [output.png]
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
import asyncio
import tempfile
import aiohttp
import requests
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
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from datetime import datetime, timedelta, timezone
from scipy.ndimage import gaussian_filter

from tropycal import realtime as realtime_obj

# Everything layout/background/overlay-shaped comes from the outlook so the two
# charts stay pixel-consistent (and share the composite-IR grid cache).
from tropical_outlook_atl import (
    EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX,
    GLASS_ACCENT, GLASS_FILL, icon_dir, proj, x_min, x_max, y_min, y_max,
    fetch_composite_ir, fetch_satellite_image, fetch_shapefile_data,
    get_color_from_chance, get_category_color, is_within_extent, ImageHandler,
    draw_outlook_track,
)

# FrostByte emblem badge -- shared with the WPac outlook so every product
# carries the identical brand mark.
from tropical_outlook_wpac import load_badge_icon, draw_frostbyte_icon, BADGE_SIZE  # noqa: F401

# EUMETSAT licence para. 6 attribution (mandatory on any published image that
# contains Meteosat pixels).
from fb_attribution import with_eumetsat_credit

# Favorability bins (deep-layer shear, kt) -- single source of truth lives in
# tc_diagnostics so the per-storm shear TREND and this basin shear MAP always
# bin/color identically.
from tc_diagnostics import _SHEAR_BINS

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

NOMADS_FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
BYLINE_GRAY = "#9AA0A6"


def _favorability_cmap():
    """(cmap, norm, boundaries) from tc_diagnostics' shear bins, low->high kt.
    The open-ended top bin is drawn as a 40+ 'extend' arrow on the colorbar."""
    bins = sorted(_SHEAR_BINS, key=lambda b: b[0])          # ascending magnitude
    colors = [b[2] for b in bins]
    bounds = [max(0.0, bins[0][0])] + [b[1] for b in bins[:-1]] + [40.0]
    cmap = mcolors.ListedColormap(colors, name='shear_favorability')
    cmap.set_over(colors[-1])
    norm = mcolors.BoundaryNorm(bounds, cmap.N)
    labels = [b[3] for b in bins]
    return cmap, norm, bounds, labels, colors


def _devortex(res):
    """Each live tropical system's own circulation out of the grid (in place).

    Raw 200-850 shear around a hurricane IS the hurricane -- a cyclone at 850
    under an outflow anticyclone at 200 -- and the streamlines wrap round the
    eye as a closed loop (Fay, 2026-09-24) that says nothing about the shear
    ON the storm. fb_tc_vortex puts each system's 180-420 nmi ring mean (what
    SHIPS, CIMSS and the shear trend quote) inside 500 km, re-centered on
    GFS's own 850 mb vortex, blended out by 650 km. Done on every return and
    never cached: the grid is a cycle's, the storm list moves on its own.
    No storms, or their feeds down: the raw grid, as before."""
    try:
        import fb_tc_vortex
        cen = fb_tc_vortex.storm_centers(res['cycle'])
        if cen:
            du, dv, found = fb_tc_vortex.remove(
                res['lon'], res['lat'], res['du'], res['dv'], cen,
                res.get('u850'), res.get('v850'))
            res['du'], res['dv'] = du.astype(np.float32), dv.astype(np.float32)
            res['vortex'] = found
            if found:
                logging.info(f"GFS shear: vortex removed around {len(found)} "
                             f"system(s).")
    except Exception as e:                                   # noqa: BLE001
        logging.warning(f"GFS shear: no vortex removal ({e}).")
    return res


def vortex_note(shear):
    """The byline's say-so when _devortex changed the grid: a straight run of
    streamlines through a hurricane is its environment, not what GFS has at
    those grid points, and the chart should not leave that to be guessed."""
    return ("  ·  Storm circulations removed (500 km)"
            if shear and shear.get('vortex') else "")


def fetch_gfs_shear(extent, timeout=90, cache_tag="atl"):
    """200–850 hPa shear-vector grid (du, dv in m/s; lat ascending) over
    `extent` (+4° fetch pad, same idea as the composite pad: aspect padding
    must never expose bare strips) from the newest GFS f000 on NOMADS.
    Returns {'lon', 'lat', 'du', 'dv', 'cycle'} or None. Cached per cycle in
    <tmp>/fb_shear_<cache_tag>_<YYYYMMDDHH>.npz; stale cycles are swept after
    24 h. The cache does NOT key on extent, so every distinct basin caller
    (tropical_shear_wpac.py imports this) must pass its own cache_tag."""
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    _PAD = 4.0
    lon0, lon1 = max(-180.0, lon0 - _PAD), min(180.0, lon1 + _PAD)
    lat0, lat1 = max(-85.0, lat0 - _PAD), min(85.0, lat1 + _PAD)

    temp_dir = tempfile.gettempdir()
    now = datetime.now(timezone.utc)
    # GFS f000 lands on NOMADS ~3.5 h after cycle time; start from the newest
    # cycle that should be up and walk back (grib-filter 404s the not-yet ones).
    base = (now - timedelta(hours=3, minutes=30)).replace(minute=0, second=0, microsecond=0)
    newest = base.replace(hour=(base.hour // 6) * 6)
    lev_q = "".join(f"&lev_{l}_mb=on" for l in (200, 850))
    box_q = (f"&subregion=&leftlon={lon0:.1f}&rightlon={lon1:.1f}"
             f"&toplat={lat1:.1f}&bottomlat={lat0:.1f}")

    throttle_retry_left = 1    # one quiet backoff per call; requests inside the window extend it
    net_ok = True              # once persistently throttled, stop issuing requests (cache only)
    k = 0
    while k < 5:
        cyc = newest - timedelta(hours=6 * k)
        key = cyc.strftime("%Y%m%d%H")
        cache_path = os.path.join(temp_dir, f"fb_shear_{cache_tag}_{key}.npz")
        try:
            if os.path.exists(cache_path):
                d = np.load(cache_path)
                res = {'lon': d['lon'].copy(), 'lat': d['lat'].copy(),
                       'du': d['du'].copy(), 'dv': d['dv'].copy(), 'cycle': cyc}
                # the 850 mb wind re-centers the vortex removal; a cache
                # written before it was kept removes without re-centering
                if 'u850' in d.files:
                    res['u850'], res['v850'] = d['u850'].copy(), d['v850'].copy()
                d.close()
                logging.info(f"GFS shear: grid cache hit ({os.path.basename(cache_path)}).")
                return _devortex(res)
        except Exception as e:
            logging.info(f"GFS shear: unreadable grid cache ({e}); refetching.")
        if not net_ok:
            k += 1
            continue

        q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
             f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f000&var_UGRD=on&var_VGRD=on"
             f"{lev_q}{box_q}")
        logging.info(f"GFS shear: trying {key} f000 via grib filter...")
        try:
            # allow_redirects=False: a NOMADS rate-limit answers 302 -> an HTML holding
            # page; followed silently it would read as a short body and the posted cycle
            # would be mislabeled 'not available'.
            r = requests.get(NOMADS_FILTER + q,
                             headers={"User-Agent": "FrostByte/1.0"}, timeout=timeout,
                             allow_redirects=False)
        except Exception as e:
            logging.warning(f"GFS shear: {key} request failed ({e}).")
            k += 1
            continue
        if (300 <= r.status_code < 400 or r.status_code in (403, 429)
                or r.status_code >= 500
                or (r.status_code == 200 and r.content[:1] == b"<")):
            # NOMADS is refusing us (rate-limit holding page / server-side error), NOT a
            # missing cycle -- this fetch runs at the tail of a NOMADS-heavy product run.
            # One quiet backoff, then retry this same cycle; still blocked -> walk the
            # older cycles on cached grids only instead of hammering the block.
            if throttle_retry_left:
                throttle_retry_left -= 1
                logging.info(f"GFS shear: NOMADS is throttling us (HTTP {r.status_code}), "
                             f"not a missing cycle; going quiet 25s, then retrying {key}.")
                time.sleep(25)
                continue
            logging.info(f"GFS shear: still throttled (HTTP {r.status_code}); "
                         f"checking older cycles' cached grids only.")
            net_ok = False
            k += 1
            continue
        if r.status_code != 200 or len(r.content) < 1500:
            logging.info(f"GFS shear: {key} not available (HTTP {r.status_code}).")
            k += 1
            continue

        import xarray as xr
        tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
        tf.write(r.content)
        tf.close()
        try:
            ds = xr.open_dataset(tf.name, engine="cfgrib", backend_kwargs=dict(
                indexpath="", filter_by_keys={"typeOfLevel": "isobaricInhPa"}))
            lat = ds["latitude"].values.astype(np.float64)
            lon = ds["longitude"].values.astype(np.float64)
            du = (ds["u"].sel(isobaricInhPa=200).values
                  - ds["u"].sel(isobaricInhPa=850).values).astype(np.float32)
            dv = (ds["v"].sel(isobaricInhPa=200).values
                  - ds["v"].sel(isobaricInhPa=850).values).astype(np.float32)
            u850 = ds["u"].sel(isobaricInhPa=850).values.astype(np.float32)
            v850 = ds["v"].sel(isobaricInhPa=850).values.astype(np.float32)
            ds.close()
        except Exception as e:
            logging.warning(f"Couldn't read the {key} GFS wind file ({e}); "
                            f"trying an earlier run.")
            k += 1
            continue
        finally:
            try:
                os.unlink(tf.name)
            except OSError:
                pass

        if lat.size > 1 and lat[0] > lat[-1]:          # GRIB lats run N->S -> flip
            lat = lat[::-1]
            du, dv = du[::-1], dv[::-1]
            u850, v850 = u850[::-1], v850[::-1]

        try:
            np.savez_compressed(cache_path, lon=lon, lat=lat, du=du, dv=dv,
                                u850=u850, v850=v850)
            import time as _time
            _now = _time.time()
            for _fn in os.listdir(temp_dir):
                if _fn.startswith(f"fb_shear_{cache_tag}_") and _fn.endswith(".npz"):
                    _p = os.path.join(temp_dir, _fn)
                    if _now - os.path.getmtime(_p) > 24 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        logging.info(f"GFS shear fetched (cycle {key}, grid {du.shape}).")
        return _devortex({'lon': lon, 'lat': lat, 'du': du, 'dv': dv,
                          'u850': u850, 'v850': v850, 'cycle': cyc})

    logging.error("None of the last five GFS runs had usable wind data for "
                  "the shear analysis; try again in a little while.")
    return None


async def shear_map_ATL(output_path):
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
        img = None if comp_ir is not None else await fetch_satellite_image(session)
        shear = await asyncio.to_thread(fetch_gfs_shear, extent_list)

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
    used_seviri = False          # EUMETSAT pixels actually on the canvas?
    if comp_ir is not None:
        try:
            _clon, _clat, _cir, sat_valid = comp_ir
            _cmap = plt.cm.gray_r.copy()
            _cmap.set_bad(alpha=0.0)
            ax.imshow(np.ma.masked_invalid(_cir), origin='lower',
                      extent=[_clon[0], _clon[-1], _clat[0], _clat[-1]],
                      transform=ccrs.PlateCarree(), cmap=_cmap, vmin=-90, vmax=35,
                      zorder=1, interpolation='bilinear', alpha=0.8)
            used_seviri = True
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
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # --- SHEAR STREAMLINES (the product) ---
    # Width also scales with magnitude so hostile flow reads at a glance even
    # where the favorability color is ambiguous over bright cloud tops.
    lw = 0.7 + 1.6 * np.clip(mag_kt / 35.0, 0.0, 1.0)
    try:
        strm = ax.streamplot(shear['lon'], shear['lat'], du, dv,
                             color=mag_kt, cmap=cmap, norm=norm, linewidth=lw,
                             density=(2.6, 1.2), arrowsize=1.5, arrowstyle='-|>',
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
    # which IS the PlateCarree axes' data space -- no geos projection step) ---
    active_storms = []
    try:
        rt = realtime_obj.Realtime()
        active_storms = rt.list_active_storms(basin='north_atlantic')
    except Exception as e:
        logging.warning(f"Tropycal realtime unavailable ({e}); skipping active storms.")

    for storm_id in active_storms:
        try:
            storm = rt.get_storm(storm_id)
            lat = storm.lat[-1] if isinstance(storm.lat, (list, np.ndarray)) else storm.lat
            lon = storm.lon[-1] if isinstance(storm.lon, (list, np.ndarray)) else storm.lon
            vmax = storm.vmax[-1] if isinstance(storm.vmax, (list, np.ndarray)) else storm.vmax

            if vmax < 34:
                tc_type = 'tropical_depression'
            elif vmax < 64:
                tc_type = 'tropical_storm'
            else:
                tc_type = 'hurricane'

            icon_path = os.path.join(icon_dir, f"{tc_type}.png")
            plotted_icon = False
            if os.path.exists(icon_path) and is_within_extent(lon, lat):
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
                  'Tropical Atlantic  ·  GFS Analysis + NHC Seven-Day Outlook')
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

    # Data-credit byline, bottom right, with the creator credit stacked under
    # it (the badge-left slot the other charts use is occupied by the legend).
    # Background credit tracks what ACTUALLY drew: the cross-agency composite, or
    # the NOAA/CIRA GeoColor jpg the fetcher falls back to. Crediting Meteosat for
    # a frame it didn't contribute was both wrong and a licence-attribution miss.
    _bg = ('GOES-East + Meteosat-0° IR composite' if used_seviri
           else 'NOAA/CIRA GeoColor' if img is not None else 'none')
    _byline = (f'Shear: GFS 0.25° analysis{vortex_note(shear)}  ·  Areas: NHC 7-day outlook  ·  '
               f'Background: {_bg}')
    if used_seviri:
        _byline = with_eumetsat_credit(_byline)
    fig.text(ax_x0 + ax_w, 0.16 / fig_height, _byline,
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
    output = sys.argv[1] if len(sys.argv) > 1 else "atl_shear_map.png"
    try:
        ok = asyncio.run(shear_map_ATL(output))
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        sys.exit(1)
    sys.exit(0 if ok else 1)
