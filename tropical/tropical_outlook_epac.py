"""Seven-Day Graphical Tropical Weather Outlook -- Eastern & Central North Pacific.

Twin of tropical_outlook_atl.py (same layout, theme, badge and legend); this file
carries only the basin identity. The differences that are NOT cosmetic:

  * Domain. NHC's Pacific TWO covers "the eastern and central North Pacific east
    of 180 longitude", so the window spans the dateline to the Americas rather
    than the Atlantic's -100..+5. CP genesis areas near Johnston Atoll (~170W)
    appear in the outlook text and must be on the map.
  * Basin filter. The GTWO zip carries every basin in ONE shapefile with a BASIN
    attribute; this reads it. Filtering on the map window (what the Atlantic twin
    does) is not safe here -- see fetch_shapefile_data.
  * Background. GOES-West + GOES-East composite, both on public S3, so none of
    the Atlantic's EUMETSAT credential/throttle scaffolding applies.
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
import aiohttp
import asyncio
import matplotlib
matplotlib.use('Agg')  # Headless backend
import matplotlib.pyplot as plt

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
import matplotlib.colors as mcolors
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from matplotlib.patches import Polygon, FancyArrowPatch, FancyBboxPatch, Rectangle
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from datetime import datetime, timedelta, timezone
import re
import zipfile
import shapefile  # Requires pyshp: pip install pyshp
from io import BytesIO
import matplotlib.image as mpimg
from PIL import Image as PILImage
import math
from matplotlib import patheffects
import numpy as np
import fb_banner        # broadcast banner (shared house header)
from matplotlib.legend_handler import HandlerBase

# Import Tropycal for active storm fetching
from tropycal import realtime as realtime_obj

# FrostByte emblem badge -- shared with the WPac/ATL outlooks so every basin
# carries the identical brand mark (SVG rasterizer + degenerate-render guard
# live there).
from tropical_outlook_wpac import load_badge_icon, draw_frostbyte_icon, BADGE_SIZE
# One copy of the GTWO motion-arrow drawing, so the basins cannot drift.
from tropical_outlook_atl import draw_outlook_track

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# Icon directory
icon_dir = _os.path.join(fb_paths.BASE_DIR, 'icons')

# Geostationary projection for GOES-18 / GOES-West (137°W). Used ONLY to warp the
# GeoColor full-disk jpg fallback onto the PlateCarree map axes; every other
# overlay draws in lon/lat directly.
proj = ccrs.Geostationary(central_longitude=-137.0, satellite_height=35786023.0,
                          sweep_axis='x')
sat_height = 35786023.0
half_angle = 0.151844   # GOES-West ABI fixed-grid x half-extent (rad); was 0.151872
# LINEAR: cartopy Geostationary metres = scan-angle(rad)*height, NOT height*tan
# (tan over-sized the disk ~0.77% -> coastlines slid outward from nadir).
x_max = sat_height * half_angle
y_max = x_max
y_min = -x_max
x_min = -x_max

# Map extent (Eastern + Central North Pacific). NHC's Pacific TWO is issued "for
# the eastern and central North Pacific east of 180 longitude" -- all of it is
# drawn, so a CP genesis area near Johnston Atoll is on the map the same day it
# appears in the text. Displayable because the background is the GOES-West +
# GOES-East IR composite: GOES-East alone drops past its limb west of ~156W, and
# GOES-West alone goes limb-oblique over the Central American genesis region.
# East edge at -75 clears the Pacific coast of Panama/Colombia (~-77).
EXTENT_LON_MIN = -180
EXTENT_LON_MAX = -75
EXTENT_LAT_MIN = 0
EXTENT_LAT_MAX = 35

# Reuse a fetched composite grid this long (GOES full-disk cadence is 10 min).
# Key/pad match tropical_epac.py's fetch_composite_ir, so the outlook and the
# storm products share one cached grid per slot instead of fetching twice.
COMPOSITE_IR_TTL_MIN = 20

# GOES-West full-disk GeoColor on the NESDIS/STAR CDN -- the fallback background.
GEOCOLOR_CDN = "https://cdn.star.nesdis.noaa.gov/GOES18/ABI/FD/GEOCOLOR/"
GEOCOLOR_FILE = "{ts}_GOES18-ABI-FD-GEOCOLOR-1808x1808.jpg"
GEOCOLOR_PATTERN = r'(\d{11}_GOES18-ABI-FD-GEOCOLOR-1808x1808\.jpg)'
# Full disks post every 10 min; refuse a listed frame older than this rather than
# render a stale one silently (see fetch_satellite_image).
GEOCOLOR_MAX_AGE_MIN = 90

# --- FrostByte glass theme accents (matches the rest of the suite) ---
GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'


class ImageHandler(HandlerBase):
    def create_artists(self, legend, orig_handle, xdescent, ydescent, width, height, fontsize, trans):
        img_path = orig_handle.get_label()

        fallback_artist = plt.Line2D([0], [0], marker='none', linestyle='none')

        if not img_path or not os.path.exists(img_path):
            return [fallback_artist]

        try:
            img = mpimg.imread(img_path)
            # Dropped zoom from 0.0267 to 0.018 to prevent vertical collision
            imagebox = OffsetImage(img, zoom=0.018)
            center = 0.5 * width - 0.5 * xdescent, 0.5 * height - 0.5 * ydescent
            ab = AnnotationBbox(imagebox, center,
                                xycoords=trans,
                                box_alignment=(0.5, 0.5),
                                frameon=False,
                                pad=0)
            return [ab]
        except Exception as e:
            logging.warning(f"Failed to render icon inside legend handler for path '{img_path}': {e}")
            return [fallback_artist]


async def fetch_satellite_image(session):
    """Latest GOES-West (GOES-18) full-disk GeoColor jpg -> (PIL RGB image, valid_dt),
    or (None, None). The fallback background for when the IR composite is missing.

    Two deliberate departures from the Atlantic twin, both of which are live bugs
    there that the 2026-07-15 GOES-19 outage exposed:
      * the direct waterfall steps the CDN's real 10-min full-disk cadence (the
        twin steps 15, so its :15/:45 attempts can never exist -- verified against
        the live listing: ...0830, 0840, 0850, 0900);
      * the directory-listing fallback caps staleness and says what it served,
        instead of silently rendering an hours-old frame during an outage.
    """
    current_utc = datetime.now(timezone.utc)
    slot = current_utc.replace(minute=(current_utc.minute // 10) * 10,
                               second=0, microsecond=0)

    async def _get_image(url):
        try:
            async with session.get(url) as response:
                if response.status != 200:
                    return None
                if not response.headers.get('Content-Type', '').startswith('image/'):
                    return None
                return PILImage.open(BytesIO(await response.read())).convert('RGB')
        except Exception as e:
            logging.warning(f"GeoColor fetch error for {url}: {e}")
            return None

    # Direct waterfall over the last hour of 10-min slots.
    for delta in range(0, 60, 10):
        try_time = slot - timedelta(minutes=delta)
        img = await _get_image(GEOCOLOR_CDN + GEOCOLOR_FILE.format(
            ts=try_time.strftime('%Y%j%H%M')))
        if img is not None:
            logging.info(f"GeoColor: GOES-West full disk {try_time:%Y-%m-%d %H:%M} UTC.")
            return img, try_time

    # Directory listing: newest frame that is still fresh enough to be honest.
    try:
        async with session.get(GEOCOLOR_CDN) as response:
            if response.status == 200:
                html_content = await response.text()
                available = []
                for filename in set(re.findall(GEOCOLOR_PATTERN, html_content)):
                    try:
                        ts = datetime.strptime(filename.split('_')[0], '%Y%j%H%M').replace(
                            tzinfo=timezone.utc)
                    except ValueError:
                        continue
                    if ts <= current_utc:
                        available.append((ts, filename))
                if available:
                    available.sort(reverse=True)
                    ts, filename = available[0]
                    age_min = (current_utc - ts).total_seconds() / 60.0
                    if age_min > GEOCOLOR_MAX_AGE_MIN:
                        logging.error(
                            f"GeoColor: newest listed frame is {age_min:.0f} min old "
                            f"({ts:%Y-%m-%d %H:%M} UTC), past the {GEOCOLOR_MAX_AGE_MIN}-min "
                            "cap -- GOES-West feed looks down; drawing the base map instead.")
                        return None, None
                    img = await _get_image(GEOCOLOR_CDN + filename)
                    if img is not None:
                        logging.warning(f"GeoColor: directory fallback served "
                                        f"{ts:%Y-%m-%d %H:%M} UTC ({age_min:.0f} min old).")
                        return img, ts
    except Exception as e:
        logging.error(f"GeoColor directory fallback failed: {e}")

    logging.warning("All GeoColor fetch attempts failed; no satellite background.")
    return None, None


def fetch_composite_ir(extent, timeout=420):
    """GOES-West + GOES-East blended Ch14 IR (°C) over `extent` via sat.py's
    composite -- the EPac twin of tropical_atl.fetch_composite_ir, kept in sync BY
    KEY with tropical_epac.py (identical cache-filename derivation + pad, so the
    outlook and the storm products share one cached grid per satellite slot).
    Returns (lon_1d, lat_1d, ir_degC_2d, valid_dt_or_None) with lat ascending, or
    None -> caller falls back to the GeoColor jpg.

    Both birds are GOES on public S3, so unlike the Atlantic twin there is no
    EUMETSAT credential gate, no Data-Tailor 403 throttle memo and no "all-GOES
    east of the seam" bail-out -- those exist only because the Atlantic
    composite's eastern half is Meteosat. This just fetches (~16 s cold).

    Runs sat.build_composite_grid in a SUBPROCESS on purpose: this process's
    import graph pulls netCDF4, sat.py reads S3 with h5netcdf/h5py, and the two
    bundle different libhdf5 copies -- mixing them in one process corrupts HDF5
    state.
    """
    import sys as _sys, time as _time, subprocess, json, hashlib, tempfile
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    if lon0 < -180.0 or lon1 > 180.0 or lon1 <= lon0:
        return None

    # Pad the FETCH window: cartopy aspect-pads the view beyond extent_list and the
    # grid covers only what's asked, so without a pad you get bare strips at the
    # frame edges. Pad after the gates, before the cache key.
    _PAD = 4.0
    lon0, lon1 = max(-180.0, lon0 - _PAD), min(180.0, lon1 + _PAD)
    lat0, lat1 = max(-70.0, lat0 - _PAD), min(70.0, lat1 + _PAD)

    def _ts_dt(s):
        for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC"):
            try:
                return datetime.strptime(str(s), fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    temp_dir = tempfile.gettempdir()
    _key = hashlib.sha1(f"ir14|composite_epac|{lon0:.2f},{lon1:.2f},{lat0:.2f},{lat1:.2f}"
                        .encode()).hexdigest()[:12]
    cache_path = os.path.join(temp_dir, f"fb_comp_ir_{_key}.npz")
    try:
        if os.path.exists(cache_path) and (_time.time() - os.path.getmtime(cache_path)
                                           < COMPOSITE_IR_TTL_MIN * 60):
            d = np.load(cache_path)
            res = (d['lon'].copy(), d['lat'].copy(), d['ir'].copy(), _ts_dt(str(d['ts'])))
            d.close()
            logging.info(f"Composite IR: grid cache hit ({os.path.basename(cache_path)}).")
            return res
    except Exception as e:
        logging.info(f"Composite IR: unreadable grid cache ({e}); refetching.")

    # wts = bird1's stamp = the WEST-of-seam bird = GOES-West for this sector
    # (it is GOES-East for the Atlantic sectors -- the pair order flips).
    prog = (
        _fb_sources.C_PRELUDE +
        "import sys, json, logging; logging.disable(logging.CRITICAL);"
        "import numpy as np, sat;"
        "ext = json.loads(sys.argv[1]); out = sys.argv[2];"
        "lon, lat, ir, chn, wts, ets, e = sat.build_composite_grid(14, 'composite_epac', extent=ext);"
        "np.savez_compressed(out, lon=lon, lat=lat, ir=ir.astype(np.float32), ts=np.array(str(wts)))"
    )
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.npz', delete=False) as tf:
            out_path = tf.name
        proj_dir = _fb_sources.ROOT
        logging.info("Composite IR: building GOES-West + GOES-East grid (isolated subprocess)...")
        r = subprocess.run([_sys.executable, '-c', prog,
                            json.dumps([lon0, lon1, lat0, lat1]), out_path],
                           cwd=proj_dir, timeout=timeout, capture_output=True, text=True)
        if r.returncode != 0:
            # Last non-empty stderr line: a fixed tail slice starts mid-traceback on
            # 3.12's caret lines and reads as garbage.
            _tail = [ln for ln in (r.stderr or '').strip().splitlines() if ln.strip()]
            logging.error(f"The infrared composite step failed: "
                          f"{_tail[-1] if _tail else 'no details reported'}")
            return None
        d = np.load(out_path)
        lon, lat, ir, ts = d['lon'].copy(), d['lat'].copy(), d['ir'].copy(), str(d['ts'])
        d.close()
        try:
            os.replace(out_path, cache_path)
            out_path = None
            _now = _time.time()
            for _fn in os.listdir(temp_dir):
                if _fn.startswith("fb_comp_ir_") and _fn.endswith(".npz"):
                    _p = os.path.join(temp_dir, _fn)
                    if _now - os.path.getmtime(_p) > 6 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        logging.info(f"Composite IR fetched (valid {ts}).")
        return lon, lat, ir, _ts_dt(ts)
    except Exception as e:
        logging.error(f"Composite IR fetch failed: {e}")
        return None
    finally:
        if out_path and os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass


def _pct(value):
    """GTWO probability field -> int percent ('60%' / 60 / '' / None -> 0)."""
    try:
        if isinstance(value, str):
            value = value.replace('%', '').strip()
            return int(value) if value else 0
        return int(value)
    except (ValueError, TypeError):
        return 0


def _read_layer(zf, namelist, prefix):
    """Open the gtwo_<prefix><stamp> layer -> (Reader, field_names), or (None, [])."""
    files = [f for f in namelist if f.startswith(prefix) and f.endswith('.shp')]
    if not files:
        return None, []
    base = files[0].rsplit('.', 1)[0]
    sf = shapefile.Reader(shp=BytesIO(zf.read(base + '.shp')),
                          dbf=BytesIO(zf.read(base + '.dbf')),
                          shx=BytesIO(zf.read(base + '.shx')))
    return sf, [field[0] for field in sf.fields[1:]]


async def fetch_shapefile_data(session):
    """NHC GTWO genesis areas + points, filtered to the PACIFIC basin.
    Returns (disturbances, zero_percent_points).

    The zip carries every basin in ONE shapefile, tagged with a BASIN attribute
    ('Atlantic' / 'Pacific'), so we filter on that. Filtering on the map window
    instead -- what the Atlantic twin does -- is not safe in this basin: the two
    basins overlap in longitude across Central America, so a Pacific area off the
    Gulf of Tehuantepec (~95W) sits inside the Atlantic script's lon window and
    would be drawn there as a phantom Atlantic disturbance (and the mirror of that
    would put Atlantic areas on this map).

    Points are joined to their polygon on the shapefile's own (BASIN, AREA) key
    rather than by matching formation percentages, which collide as soon as two
    areas in a basin share a probability.
    """
    url = "https://www.nhc.noaa.gov/xgtwo/gtwo_shapefiles.zip"
    disturbances = []
    zero_percent_points = []
    try:
        async with session.get(url) as response:
            if response.status != 200:
                logging.error(f"GTWO shapefile fetch returned HTTP {response.status}.")
                return [], []
            zip_data = await response.read()

        with zipfile.ZipFile(BytesIO(zip_data)) as zf:
            namelist = zf.namelist()

            sf, field_names = _read_layer(zf, namelist, 'gtwo_areas_')
            if sf is None:
                logging.error("GTWO zip has no gtwo_areas_ layer.")
                return [], []
            if 'PROB7DAY' not in field_names:
                logging.error("GTWO areas layer has no PROB7DAY field.")
                return [], []
            prob7_index = field_names.index('PROB7DAY')
            basin_index = field_names.index('BASIN') if 'BASIN' in field_names else None
            area_index = field_names.index('AREA') if 'AREA' in field_names else None
            if basin_index is None:
                logging.warning("GTWO areas layer has no BASIN field; falling back to the "
                                "map window, which can admit Atlantic areas near Central "
                                "America.")

            by_area = {}
            for i, shape in enumerate(sf.shapes()):
                record = sf.records()[i]
                if basin_index is not None and \
                        str(record[basin_index]).strip().lower() != 'pacific':
                    continue

                chance = _pct(record[prob7_index])
                if chance == 0:
                    continue

                coords = [(point[0], point[1]) for point in shape.points]
                if not coords:
                    continue
                center_lon = sum(c[0] for c in coords) / len(coords)
                center_lat = sum(c[1] for c in coords) / len(coords)
                if not is_within_extent(center_lon, center_lat):
                    logging.info(f"GTWO Pacific area centered {center_lon:.1f},{center_lat:.1f} "
                                 "is outside the map window; skipped.")
                    continue

                dist = {'polygon': coords, 'formation_chance': chance, 'x_marker': None}
                disturbances.append(dist)
                if area_index is not None:
                    by_area[str(record[area_index]).strip()] = dist

            p_sf, p_field_names = _read_layer(zf, namelist, 'gtwo_points_')
            if p_sf is not None and 'PROB7DAY' in p_field_names:
                p_prob7_index = p_field_names.index('PROB7DAY')
                p_basin_index = (p_field_names.index('BASIN')
                                 if 'BASIN' in p_field_names else None)
                p_area_index = (p_field_names.index('AREA')
                                if 'AREA' in p_field_names else None)

                for j, p_shape in enumerate(p_sf.shapes()):
                    p_record = p_sf.records()[j]
                    if p_basin_index is not None and \
                            str(p_record[p_basin_index]).strip().lower() != 'pacific':
                        continue
                    if not p_shape.points:
                        continue

                    p_chance = _pct(p_record[p_prob7_index])
                    x_lon, x_lat = p_shape.points[0]
                    if not is_within_extent(x_lon, x_lat):
                        continue

                    if p_chance > 0:
                        key = (str(p_record[p_area_index]).strip()
                               if p_area_index is not None else None)
                        dist = by_area.get(key)
                        if dist is not None:
                            dist['x_marker'] = (x_lon, x_lat)
                        else:
                            # No polygon carries this AREA -- draw the point on its
                            # own rather than dropping the disturbance entirely.
                            logging.info(f"GTWO Pacific point AREA={key} has no matching "
                                         "area polygon; drawing it standalone.")
                            zero_percent_points.append({'lon': x_lon, 'lat': x_lat,
                                                        'chance': p_chance})
                    else:
                        zero_percent_points.append({'lon': x_lon, 'lat': x_lat,
                                                    'chance': p_chance})

            # NHC's own motion track. They ship one only for areas they mean to
            # mark, so no line means no arrow -- see tropical_outlook_atl.py.
            l_sf, l_field_names = _read_layer(zf, namelist, 'gtwo_lines_')
            if l_sf is not None and by_area:
                l_basin_index = (l_field_names.index('BASIN')
                                 if 'BASIN' in l_field_names else None)
                l_area_index = (l_field_names.index('AREA')
                                if 'AREA' in l_field_names else None)

                for k, l_shape in enumerate(l_sf.shapes()):
                    l_record = l_sf.records()[k]
                    if l_basin_index is not None and \
                            str(l_record[l_basin_index]).strip().lower() != 'pacific':
                        continue
                    if not l_shape.points or l_area_index is None:
                        continue

                    dist = by_area.get(str(l_record[l_area_index]).strip())
                    if dist is None:
                        continue

                    track = [(pt[0], pt[1]) for pt in l_shape.points]
                    if dist.get('x_marker'):
                        xl, xt = dist['x_marker']
                        d_head = (track[0][0] - xl) ** 2 + (track[0][1] - xt) ** 2
                        d_tail = (track[-1][0] - xl) ** 2 + (track[-1][1] - xt) ** 2
                        if d_tail < d_head:
                            track.reverse()
                    dist['track'] = track

        logging.info(f"GTWO: {len(disturbances)} Pacific area(s), "
                     f"{len(zero_percent_points)} standalone point(s).")
        return disturbances, zero_percent_points
    except Exception as e:
        logging.error(f"An unexpected error occurred in fetch_shapefile_data: {e}")
        return [], []


def get_color_from_chance(chance):
    if chance < 40: return 'yellow'
    elif chance <= 60: return 'orange'
    else: return 'red'


def get_category_color(vmax_kt):
    if vmax_kt < 34: return '#00BFFF', '^'
    elif vmax_kt < 64: return '#00FA9A', 'o'
    elif vmax_kt < 83: return '#FFD700', 'o'
    elif vmax_kt < 96: return '#FFA500', 'o'
    elif vmax_kt < 113: return '#FF4500', 'o'
    elif vmax_kt < 130: return '#DA70D6', 'o'
    else: return '#FF00FF', 'o'


def is_within_extent(lon, lat):
    return (EXTENT_LON_MIN <= lon <= EXTENT_LON_MAX and EXTENT_LAT_MIN <= lat <= EXTENT_LAT_MAX)


def format_latlon(lon, lat):
    """'18.4N 108.2W' -- plain-language fix for the declutter leader line."""
    ns = 'N' if lat >= 0 else 'S'
    ew = 'E' if lon >= 0 else 'W'
    return f"{abs(lat):.1f}°{ns} {abs(lon):.1f}°{ew}"


def leader_target(lon, lat, away_lon, away_lat, avoid_polygons=None, dx=3.2, dy=3.0, max_steps=4):
    """Decluttered label anchor near (lon, lat), leaning away from the genesis
    area's centroid (away_lon, away_lat), clear of the map edge, and -- when
    two areas overlap (adjacent invests can share one continuous hatch blob) --
    stepped further out until it clears every polygon in avoid_polygons."""
    from matplotlib.path import Path as _MplPath
    avoid_paths = [_MplPath(p) for p in (avoid_polygons or [])]

    def _in_any(x, y):
        return any(p.contains_point((x, y)) for p in avoid_paths)

    tlon, tlat = lon, lat
    for step in range(1, max_steps + 1):
        tlon = lon + (dx if away_lon < lon else -dx) * step
        tlat = lat + dy * step
        if not is_within_extent(tlon, tlat):
            tlat = lat - dy * step
        if not is_within_extent(tlon, tlat):
            tlon = lon
        if not _in_any(tlon, tlat):
            break
    return tlon, tlat


# --- Storm labelling -------------------------------------------------------------
# The ATCF id carries the number/basin tag ('EP072026' -> '07E') that NHC/CPHC keep
# quoting alongside the name for the whole life of the system, so the map label
# keeps it too instead of dropping it the moment the storm is named.
_ATCF_BASIN_TAG = {'AL': 'L', 'EP': 'E', 'CP': 'C', 'WP': 'W', 'IO': 'W', 'SH': 'S'}


def atcf_tag(atcf_id):
    """'EP072026' -> '07E'. None when the id isn't a recognizable ATCF id."""
    m = re.match(r'([A-Za-z]{2})(\d{2})\d{4}$', str(atcf_id or '').strip())
    if not m:
        return None
    tag = _ATCF_BASIN_TAG.get(m.group(1).upper())
    return f"{m.group(2)}{tag}" if tag else None


def storm_map_label(name, atcf_id):
    """Marker label for a designated TC: 'GENEVIEVE (07E)'. An unnamed system falls
    back to the bare tag, and a name that already IS the tag isn't doubled up."""
    nm = str(name or '').strip()
    tag = atcf_tag(atcf_id)
    if not nm or nm.upper() in ('INVEST', 'NONE', 'UNNAMED', 'NAMELESS'):
        return tag or nm or str(atcf_id or '')
    if tag and tag.upper() not in nm.upper():
        return f"{nm} ({tag})"
    return nm


def _make_label_placer(min_dx=5.0, min_dy=1.9, step=2.0, tries=6):
    """Greedy vertical declutter for the formation-chance labels -> place(lon, lat).

    EPac genesis areas string out along the ITCZ, so one area's point marker
    routinely lands within a degree of the next area's centroid marker: on
    2026-07-17 NHC's 90% point sat 0.9° from the 20% area's centroid and the two
    percentages overprinted into unreadable mush. Nudge each label up until it
    clears the ones already drawn. Thresholds are in degrees, which works because
    the axes is PlateCarree at 1:1 -- 1° lon and 1° lat are the same distance on
    screen (~7°/inch at this basin's framing), so min_dx/min_dy are just the label
    box in map units.
    """
    placed = []

    def place(lon, lat):
        tlon, tlat = lon + 1.0, lat
        for _ in range(tries):
            if all(abs(tlon - px) > min_dx or abs(tlat - py) > min_dy for px, py in placed):
                break
            tlat += step
        placed.append((tlon, tlat))
        return tlon, tlat

    return place


async def seven_day_outlook_EPAC(output_path):
    try:
        out_dir = os.path.dirname(output_path)
        if out_dir and out_dir.strip() != "":
            os.makedirs(out_dir, exist_ok=True)
            logging.info(f"Output directory ensured: {out_dir}")
    except Exception as e:
        logging.error(f"Error creating output directory: {e}")
        raise e

    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]

    async with aiohttp.ClientSession() as session:
        try:
            disturbances, zero_percent_points = await fetch_shapefile_data(session)
            # Prefer the GOES-West + GOES-East IR composite (near-nadir quality
            # across the whole basin); only fetch the GeoColor jpg when the
            # composite is unavailable.
            comp_ir = await asyncio.to_thread(fetch_composite_ir, extent_list)
            img = None
            if comp_ir is None:
                img, _img_dt = await fetch_satellite_image(session)

            # --- EXPLICIT MARGIN CALCULATIONS ---
            fig_width = 16.0
            left_margin_in = 0.5
            right_margin_in = 0.5
            top_margin_in = 1.6  # Room for title, legend, and logo
            # The key comes off the map and into the strip beneath it (same move
            # the shear plates got in b245e20). There is no colorbar down here to
            # hang it beside, so the strip is sized for the key itself: the
            # creator credit keeps the floor, the key sits above it, and the
            # CANVAS grows by the difference. The map keeps every inch it had.
            #
            # key_h_in is this chart's key as DRAWN -- six entries in two columns
            # at 7.5 pt, measured on Agg, not guessed -- plus 0.18 in of clear air
            # above it.
            #
            # That clear air is measured from the LONGITUDE LABELS, not the map
            # frame: cartopy hangs the bottom gridline labels outside the axes,
            # and at 10 pt they reach lon_label_h_in below it. Budgeting only to
            # the frame put the key's top edge through the easternmost label
            # (80°W on EPAC, 0°W on ATL).
            key_fs, key_ncol = 7.5, 2
            key_h_in = 0.49
            key_floor_in = 0.34          # clear of the creator credit at 0.03
            lon_label_h_in = 0.21        # 10 pt bottom labels, measured on Agg
            bottom_margin_in = key_floor_in + key_h_in + lon_label_h_in + 0.18

            ax_width_in = fig_width - left_margin_in - right_margin_in
            # Axes box shaped exactly to the extent's lon:lat span ratio (the map
            # is PlateCarree, where 1° lon == 1° lat on screen), so cartopy's
            # aspect-fit doesn't pad the view beyond the configured basin window.
            map_aspect = (EXTENT_LON_MAX - EXTENT_LON_MIN) / (EXTENT_LAT_MAX - EXTENT_LAT_MIN)
            ax_height_in = ax_width_in / map_aspect

            fig_height = ax_height_in + top_margin_in + bottom_margin_in

            fig = plt.figure(figsize=(fig_width, fig_height), facecolor='#333333')

            ax_x0 = left_margin_in / fig_width
            ax_y0 = bottom_margin_in / fig_height
            ax_w = ax_width_in / fig_width
            ax_h = ax_height_in / fig_height

            # PlateCarree map axes: the basin spans 105° of longitude, far wider
            # than a single geostationary frame can represent. All overlays draw
            # with transform=PlateCarree; the GeoColor fallback jpg is warped from
            # `proj` by its imshow transform instead.
            ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=ccrs.PlateCarree())
            ax.set_facecolor('#2B2B2B')
            ax.set_extent([EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX],
                          crs=ccrs.PlateCarree())

            text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]

            # Satellite background: composite IR (lon/lat grid, drawn natively) or
            # the GeoColor full-disk jpg (warped from its geostationary frame;
            # regrid_shape keeps the warp sharp on the PlateCarree axes).
            if comp_ir is not None:
                try:
                    _clon, _clat, _cir = comp_ir[0], comp_ir[1], comp_ir[2]
                    _cmap = plt.cm.gray_r.copy()
                    _cmap.set_bad(alpha=0.0)   # NaN (outside either disk) -> base color through
                    ax.imshow(np.ma.masked_invalid(_cir), origin='lower',
                              extent=[_clon[0], _clon[-1], _clat[0], _clat[-1]],
                              transform=ccrs.PlateCarree(), cmap=_cmap, vmin=-90, vmax=35,
                              zorder=1, interpolation='bilinear', alpha=0.8)
                except Exception as e:
                    logging.error(f"Failed to plot composite IR background: {e}")
            elif img is not None:
                ax.imshow(img, origin='upper', extent=(x_min, x_max, y_min, y_max),
                          transform=proj, zorder=1, interpolation='bilinear',
                          alpha=0.8, regrid_shape=1600)

            # Cyan FrostByte coastlines / borders (same style as the other outlooks).
            ax.add_feature(cfeature.COASTLINE.with_scale('10m'), linewidth=1.2,
                           edgecolor=GLASS_ACCENT, zorder=2)
            ax.add_feature(cfeature.BORDERS.with_scale('10m'), linewidth=0.9,
                           edgecolor=GLASS_ACCENT, alpha=0.9, zorder=2)
            ax.add_feature(cfeature.STATES.with_scale('10m'), linewidth=0.6,
                           edgecolor=GLASS_ACCENT, alpha=0.8, zorder=2)

            line_outline = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]

            gl = ax.gridlines(
                draw_labels=True,
                alpha=0.45,
                color='#8FA6FF',
                linestyle=(0, (4, 4)),
                linewidth=0.6,
                zorder=3,
                path_effects=line_outline
            )
            gl.top_labels = False
            gl.right_labels = False

            gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
            gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

            place_label = _make_label_placer()

            # --- ACTIVE STORMS (resolved UP-FRONT so a designated TC can supersede
            # its own stale GTWO formation area) ---
            # NHC's graphical outlook (gtwo_shapefiles.zip) only refreshes at the
            # scheduled outlook times, so when a disturbance is upgraded to a
            # depression off-cycle the "near 100%" formation area keeps hatching
            # right on top of the brand-new TD until the next outlook (e.g. TD SEVEN
            # at 30 kt still wearing its red 100% area). The active-storm feed already
            # carries the designated system, so pull the numbered-TC fixes first and
            # drop any formation area sitting on one. (Mirrors the WPac invest->TD
            # fix; EPAC/ATL read GTWO shapefiles, not the ABPW text, so there is no
            # bulletin wording to guard -- the positional check is the entire fix.)
            active_storms = []
            rt = None
            try:
                rt = realtime_obj.Realtime()
                active_storms = rt.list_active_storms(basin='east_pacific')
            except Exception as e:
                logging.error(f"Could not list active east_pacific storms: {e}")

            active_tc_fixes = []   # (lon, lat) of warned, NUMBERED cyclones (invests excluded)
            invest_fixes = []      # (lon, lat) of live invests, for the area-collision declutter below
            for storm_id in active_storms:
                try:
                    s = rt.get_storm(storm_id)
                    sid = str(getattr(s, 'id', storm_id) or storm_id)
                    m = re.match(r'[A-Za-z]{2}(\d{2})\d{4}', sid)
                    snum = int(m.group(1)) if m else None
                    slat = s.lat[-1] if isinstance(s.lat, (list, np.ndarray)) else s.lat
                    slon = s.lon[-1] if isinstance(s.lon, (list, np.ndarray)) else s.lon
                    # Invests carry ATCF numbers 90-99; a numbered TC is <90. Only a
                    # designated TC should silence its formation area -- a live invest
                    # is a genuine separate disturbance that SHOULD still hatch.
                    if bool(getattr(s, 'invest', False)) or (snum is not None and snum >= 90):
                        if slat is not None and slon is not None:
                            invest_fixes.append((float(slon), float(slat)))
                        continue
                    if slat is None or slon is None:
                        continue
                    active_tc_fixes.append((float(slon), float(slat)))
                except Exception:
                    continue

            def _superseded_by_tc(dist):
                """A formation area sitting on a warned, numbered TC is that storm's
                own pre-designation GTWO area -> hatch it and the system double-plots.
                Supersede if a TC fix is inside the area, or within ~3.5 deg of its
                formation point (the X marker, else the polygon centroid)."""
                if not active_tc_fixes:
                    return False
                lons = [c[0] for c in dist['polygon']]
                lats = [c[1] for c in dist['polygon']]
                if dist.get('x_marker'):
                    rlon, rlat = dist['x_marker']
                else:
                    rlon, rlat = sum(lons) / len(lons), sum(lats) / len(lats)
                try:
                    from matplotlib.path import Path as _MplPath
                    poly = _MplPath(dist['polygon'])
                except Exception:
                    poly = None
                for flon, flat in active_tc_fixes:
                    if abs(flon - rlon) <= 3.5 and abs(flat - rlat) <= 3.5:
                        return True
                    if poly is not None and poly.contains_point((flon, flat)):
                        return True
                return False

            def _match_invest_areas(dists, fixes):
                """Pair each live invest with ITS OWN GTWO area -- the one whose
                own X marker/centroid actually sits closest to the invest -- not
                just any polygon whose outline happens to reach the invest's fix.
                A broad, lower-probability cone routinely stretches out and
                swallows a neighboring, much closer higher-probability area (e.g.
                2026-08-13: a 50% cone reaching west over 92L's own 80% area 16
                degrees away), so nearest-marker wins and 'my polygon merely
                contains the point' is only used as a last resort, and always
                loses to a real marker match. Returns {(lon,lat) rounded -> dist}."""
                if not fixes:
                    return {}
                from matplotlib.path import Path as _MplPath
                matches = {}
                for ilon, ilat in fixes:
                    best, best_score = None, None
                    for dist in dists:
                        lons = [c[0] for c in dist['polygon']]
                        lats = [c[1] for c in dist['polygon']]
                        if dist.get('x_marker'):
                            mlon, mlat = dist['x_marker']
                        else:
                            mlon, mlat = sum(lons) / len(lons), sum(lats) / len(lats)
                        d = ((mlon - ilon) ** 2 + (mlat - ilat) ** 2) ** 0.5
                        if d <= 3.5:
                            score = d
                        else:
                            try:
                                score = 3.5 + d if _MplPath(dist['polygon']).contains_point((ilon, ilat)) else None
                            except Exception:
                                score = None
                        if score is not None and (best_score is None or score < best_score):
                            best, best_score = dist, score
                    if best is not None:
                        matches[(round(ilon, 2), round(ilat, 2))] = best
                return matches

            live_dists = [d for d in disturbances if not _superseded_by_tc(d)]
            invest_area_matches = _match_invest_areas(live_dists, invest_fixes)
            matched_dist_ids = {id(d) for d in invest_area_matches.values()}

            colocated_areas = {}   # (round(lon,2), round(lat,2)) of an invest -> its area's chance/centroid
            for key, d in invest_area_matches.items():
                lons = [c[0] for c in d['polygon']]
                lats = [c[1] for c in d['polygon']]
                colocated_areas[key] = {
                    'chance': d['formation_chance'],
                    'centroid': (sum(lons) / len(lons), sum(lats) / len(lats)),
                }

            hatched_polygons = []  # every still-hatching GTWO area, so a leader line can dodge them all

            for dist in disturbances:
                if _superseded_by_tc(dist):
                    logging.info("GTWO area superseded by a nearby designated TC; "
                                 "skipping formation hatch.")
                    continue
                color = get_color_from_chance(dist['formation_chance'])
                polygon_shape = Polygon(dist['polygon'], facecolor=color, alpha=0.4, hatch='////',
                                        edgecolor='black', linewidth=0.5,
                                        transform=ccrs.PlateCarree(), zorder=4)
                ax.add_patch(polygon_shape)
                hatched_polygons.append(dist['polygon'])

                lons = [c[0] for c in dist['polygon']]
                lats = [c[1] for c in dist['polygon']]
                marker_lon = dist['x_marker'][0] if dist.get('x_marker') else (sum(lons) / len(lons))
                marker_lat = dist['x_marker'][1] if dist.get('x_marker') else (sum(lats) / len(lats))

                if is_within_extent(marker_lon, marker_lat):
                    draw_outlook_track(ax, dist, color)

                    if id(dist) not in matched_dist_ids:
                        ax.text(marker_lon, marker_lat, 'X', transform=ccrs.PlateCarree(), fontsize=18,
                                fontweight='bold', ha='center', va='center', color=color, zorder=5,
                                path_effects=text_outline)
                        _lx, _ly = place_label(marker_lon, marker_lat)
                        ax.text(_lx, _ly, f"{dist['formation_chance']}%",
                                transform=ccrs.PlateCarree(), fontsize=14, ha='left', va='center',
                                fontweight='bold', color='white', zorder=6, path_effects=text_outline)

            for point in zero_percent_points:
                if is_within_extent(point['lon'], point['lat']):
                    color = get_color_from_chance(point['chance'])
                    ax.text(point['lon'], point['lat'], 'X', transform=ccrs.PlateCarree(), fontsize=18,
                            fontweight='bold', ha='center', va='center', color=color, zorder=5,
                            path_effects=text_outline)
                    _lx, _ly = place_label(point['lon'], point['lat'])
                    ax.text(_lx, _ly, f"{point['chance']}%",
                            transform=ccrs.PlateCarree(), fontsize=14, ha='left', va='center',
                            fontweight='bold', color='white', zorder=6, path_effects=text_outline)

            # --- CHECK FOR & PLOT ACTIVE STORMS ---
            # tropycal folds NHC's EP storms and CPHC's CP storms into one
            # 'east_pacific' basin, which is exactly this map's domain. (active_storms
            # / rt were resolved up-front, above the GTWO areas, so a designated TC
            # could supersede its own stale formation hatch.)
            for storm_id in active_storms:
                try:
                    storm = rt.get_storm(storm_id)
                    # Handle cases where the coordinates/winds might be lists or single values
                    lat = storm.lat[-1] if isinstance(storm.lat, (list, np.ndarray)) else storm.lat
                    lon = storm.lon[-1] if isinstance(storm.lon, (list, np.ndarray)) else storm.lon
                    vmax = storm.vmax[-1] if isinstance(storm.vmax, (list, np.ndarray)) else storm.vmax

                    if not is_within_extent(lon, lat):
                        logging.info(f"Active storm {storm_id} at {lon:.1f},{lat:.1f} is "
                                     "outside the map window; skipped.")
                        continue

                    # A still-hatching GTWO area sitting right on this invest's true
                    # fix swallows the red L into its own hatching -- move the icon
                    # (and its label) off the area on a leader line so it can actually
                    # be seen, and mark the true fix with a small anchor dot instead.
                    area = colocated_areas.get((round(lon, 2), round(lat, 2)))
                    if area is not None:
                        clon, clat = area['centroid']
                        icon_lon, icon_lat = leader_target(lon, lat, clon, clat, avoid_polygons=hatched_polygons)
                    else:
                        icon_lon, icon_lat = lon, lat

                    # Map vmax to the correct custom icon. An invest hasn't been
                    # designated a tropical cyclone yet -- NHC always plots it as a
                    # red L (surface low), no matter what the intensity estimate
                    # says, so only a numbered/designated system earns the TS or
                    # hurricane icon.
                    sid = str(getattr(storm, 'id', storm_id) or storm_id)
                    m = re.match(r'[A-Za-z]{2}(\d{2})\d{4}', sid)
                    snum = int(m.group(1)) if m else None
                    is_invest = bool(getattr(storm, 'invest', False)) or (snum is not None and snum >= 90)

                    if is_invest:
                        tc_type = 'tropical_depression'
                    elif vmax < 34:
                        tc_type = 'tropical_depression'
                    elif vmax < 64:
                        tc_type = 'tropical_storm'
                    else:
                        tc_type = 'hurricane'

                    icon_path = os.path.join(icon_dir, f"{tc_type}.png")
                    plotted_icon = False

                    # Attempt to plot the custom image
                    if os.path.exists(icon_path) and is_within_extent(icon_lon, icon_lat):
                        try:
                            arr = mpimg.imread(icon_path)
                            zoom = 0.05  # Adjust this if the icons are too big/small

                            # The axes are PlateCarree, so data coords ARE lon/lat
                            # degrees -- place the icon directly (a geostationary
                            # transform here strands it millions of units off-map).
                            imagebox = OffsetImage(arr, zoom=zoom)
                            ab = AnnotationBbox(imagebox, (icon_lon, icon_lat), xycoords='data',
                                                frameon=False, box_alignment=(0.5, 0.5),
                                                pad=0, zorder=10)
                            ax.add_artist(ab)
                            plotted_icon = True
                        except Exception as e:
                            logging.warning(f"Error plotting custom icon for {storm_id}: {e}")

                    # Fallback to the standard dot if the icon is missing or fails to load
                    if not plotted_icon:
                        color, marker = get_category_color(vmax)
                        ax.scatter(icon_lon, icon_lat, color=color, marker=marker, s=250, edgecolors='black',
                                   linewidths=1.5, transform=ccrs.PlateCarree(), zorder=10)

                    # Add the storm label below it ('GENEVIEVE (07E)' -- name AND ATCF tag)
                    _label = storm_map_label(getattr(storm, 'name', None),
                                             getattr(storm, 'id', storm_id) or storm_id)

                    if area is None:
                        ax.text(lon, lat - 1.5, f"{_label}\n{vmax} kt", color='white',
                                fontweight='bold', ha='center', path_effects=text_outline,
                                transform=ccrs.PlateCarree(), zorder=11)
                    else:
                        ax.scatter(lon, lat, s=28, color='red', edgecolors='black', linewidths=0.8,
                                   transform=ccrs.PlateCarree(), zorder=9)
                        ax.plot([lon, icon_lon], [lat, icon_lat], color='white', linewidth=1.1,
                                solid_capstyle='round', transform=ccrs.PlateCarree(),
                                zorder=9, path_effects=line_outline)
                        ax.text(icon_lon, icon_lat - 1.5,
                                f"{_label}  {area['chance']}%\n{vmax} kt\n{format_latlon(lon, lat)}",
                                color='white', fontweight='bold', ha='center', va='top',
                                path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=11)
                except Exception as e:
                    logging.error(f"Could not plot active storm {storm_id}: {e}")

            # Silence text if storms are active OR disturbances are present
            if len(disturbances) == 0 and len(zero_percent_points) == 0 and len(active_storms) == 0:
                ax.text(0.5, 0.5, 'Tropical cyclone formation is not expected during the next 7 days.',
                        transform=ax.transAxes, fontsize=16, ha='center', va='center',
                        fontweight='bold', color='white', zorder=10)

            # --- CYAN FROSTBYTE MAP FRAME (hugs the data extent exactly) ---
            mx0, mx1 = ax.get_xlim()
            my0, my1 = ax.get_ylim()
            ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0,
                                   transform=ax.transData, fill=False,
                                   edgecolor=GLASS_ACCENT, linewidth=2.5,
                                   zorder=30, clip_on=False))

            # Stamp the wall clock labelled with whatever zone this box is actually
            # in (%Z self-labels, so the string can't claim a zone it isn't), and
            # timestamp the FILE in UTC.
            now_utc = datetime.now(timezone.utc)
            now_local = now_utc.astimezone()
            time_str = now_local.strftime("%I:%M %p %Z %a %b %d %Y")
            title_main = ('Seven-Day Graphical Tropical Weather Outlook\n'
                          'Eastern & Central N. Pacific  |  NHC Miami, FL')
            valid_str = f'Valid: {time_str}'

            # Place title dynamically in the top margin, aligned left with the axes
            title_y = ax_y0 + ax_h + (top_margin_in / 2.5) / fig_height

            # Frosted glass header plate behind the title (figure coords)
            plate_x = ax_x0 - 0.006
            plate_w = 0.40
            plate_h = 0.115
            _hdr_mark = fb_banner.mark(fig)   # legacy header below is swapped for the banner
            fig.add_artist(FancyBboxPatch((plate_x, title_y - plate_h / 2), plate_w, plate_h,
                           boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                           facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, linewidth=2.0,
                           zorder=8, mutation_aspect=0.5))
            fig.text(ax_x0 + 0.005, title_y + 0.024, title_main, fontsize=14, fontweight='bold',
                     color='white', va='center', ha='left', path_effects=text_outline, zorder=9)
            fig.text(ax_x0 + 0.005, title_y - 0.032, valid_str, fontsize=12.5, fontweight='bold',
                     color=GLASS_ACCENT, va='center', ha='left', path_effects=text_outline, zorder=9)

            # --- FROSTBYTE EMBLEM BADGE (right edge flush with the map) ---
            # Same emblem/loader as the other outlooks; falls back to the drawn
            # gradient banner if the SVG can't be rasterized cleanly.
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

            td_icon_path = os.path.join(icon_dir, 'tropical_depression.png')
            ts_icon_path = os.path.join(icon_dir, 'tropical_storm.png')
            hu_icon_path = os.path.join(icon_dir, 'hurricane.png')

            td_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=td_icon_path)
            ts_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=ts_icon_path)
            hu_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=hu_icon_path)

            legend_labels = {td_handle: 'Tropical Depression', ts_handle: 'Tropical Storm',
                             hu_handle: 'Hurricane'}
            handler_map = {td_handle: ImageHandler(), ts_handle: ImageHandler(),
                           hu_handle: ImageHandler()}

            # --- LEGEND & LOGO ALIGNMENT ---
            legend_elements = [
                plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='yellow',
                           markerfacecolor='black', markersize=8, label='Formation chance <40%'),
                plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='orange',
                           markerfacecolor='black', markersize=8, label='Formation chance 40-60%'),
                plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='red',
                           markerfacecolor='black', markersize=8, label='Formation chance >60%'),
                td_handle, ts_handle, hu_handle
            ]

            # --- KEY (bottom strip, flush right against the map) ---
            leg = ax.legend(handles=legend_elements,
                      labels=[h.get_label() if h not in legend_labels else legend_labels[h]
                              for h in legend_elements],
                      handler_map=handler_map, loc='lower right', ncol=key_ncol,
                      bbox_to_anchor=(ax_x0 + ax_w, key_floor_in / fig_height),
                      bbox_transform=fig.transFigure,
                      fontsize=key_fs, facecolor=GLASS_FILL, framealpha=0.82, edgecolor=GLASS_ACCENT,
                      fancybox=True, labelspacing=0.25, borderpad=0.6, handletextpad=0.4,
                      handlelength=1.0)
            leg.get_frame().set_linewidth(1.6)

            # Use a thinner outline for the smaller text
            legend_outline = [patheffects.Stroke(linewidth=1.2, foreground='black'), patheffects.Normal()]

            for text in leg.get_texts():
                text.set_color('white')
                text.set_fontweight('bold')
                text.set_path_effects(legend_outline)

            # Creator credit, bottom right: the badge-left slot the other FrostByte
            # charts use is occupied by the legend on this layout.
            # The broadcast plate's only credit (it is drawn byline=None). The
            # minimal look's header row already says "Chart by Evan J. Lane ·
            # FROSTBYTE", so there this was the credit twice (Evan, 2026-09-22).
            if not fb_banner.lite():
                fig.text(ax_x0 + ax_w, 0.03 / fig_height, 'created by: Evan J. Lane',
                         ha='right', va='bottom', fontsize=7.5, color='#9AA0A6')

            out_dir, out_file = os.path.split(output_path)
            base_name, ext = os.path.splitext(out_file)
            if not ext:
                ext = ".png"

            timestamp = now_utc.strftime("%Y_%m_%d_%H%MZ")
            dynamic_filename = f"{base_name}_{timestamp}{ext}"
            final_output_path = os.path.join(out_dir, dynamic_filename)

            # FrostByte watermark, bottom-left inside the map frame.
            if draw_map_watermark:
                draw_map_watermark(ax)
            plt.savefig(final_output_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
            plt.close()
            print(f"✅ Generated {final_output_path}")

        except Exception as e:
            logging.error(f"Error processing seven-day outlook: {e}")
            raise e


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        force=True, stream=sys.stdout)

    output = (sys.argv[1] if len(sys.argv) > 1
              else os.path.join(fb_paths.output_dir(), "epac_seven_day_outlook.png"))

    try:
        asyncio.run(seven_day_outlook_EPAC(output))
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        sys.exit(1)
