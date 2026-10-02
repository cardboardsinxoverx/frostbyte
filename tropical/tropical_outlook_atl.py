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
from matplotlib.path import Path as MplPath
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from datetime import datetime, timedelta, timezone
import re
import requests
from io import BytesIO
import matplotlib.image as mpimg
from bs4 import BeautifulSoup
import zipfile
import shapefile  # Requires pyshp: pip install pyshp
from textwrap import wrap
from PIL import Image as PILImage
import math
import textwrap  
from matplotlib import patheffects
import xml.etree.ElementTree as ET
import numpy as np
import fb_banner        # broadcast banner (shared house header)
from fb_attribution import with_eumetsat_credit   # EUMETSAT license para. 6
from matplotlib.legend_handler import HandlerBase

# Import Tropycal for active storm fetching
from tropycal import realtime as realtime_obj

# FrostByte emblem badge -- shared with the WPac outlook so both basins carry
# the identical brand mark (SVG rasterizer + degenerate-render guard live there).
from tropical_outlook_wpac import load_badge_icon, draw_frostbyte_icon, BADGE_SIZE

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# Icon directory
icon_dir = _os.path.join(fb_paths.BASE_DIR, 'icons')

# Define geostationary projection for GOES-19 (Atlantic)
proj = ccrs.Geostationary(central_longitude=-75.0, satellite_height=35786023.0)
sat_height = 35786023.0
half_angle = 0.151844   # GOES-East ABI fixed-grid x half-extent (rad); was 0.151872
# LINEAR: cartopy Geostationary metres = scan-angle(rad)*height, NOT height*tan
# (tan over-sized the disk ~0.77% -> coastlines slid outward from nadir).
x_max = sat_height * half_angle
y_max = x_max
y_min = -x_max
x_min = -x_max

# Define the map extent for filtering (Atlantic). East edge at +5 (past the
# Greenwich meridian) so outlook areas are tracked from the moment NHC draws
# them off Africa -- displayable because the map background is now the
# GOES-East + Meteosat-0° IR composite (GOES-East alone is limb mush out east,
# and +5E is literally past its horizon at these latitudes).
EXTENT_LON_MIN = -100
EXTENT_LON_MAX = 5
EXTENT_LAT_MIN = 5
EXTENT_LAT_MAX = 50

# Reuse a fetched composite grid this long (GOES full-disk cadence is 10 min).
# Key/pad match tropical_atl.py's fetch_composite_ir, so the outlook and the
# storm products share one cached grid per slot instead of fetching twice.
COMPOSITE_IR_TTL_MIN = 20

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
    current_utc = datetime.now(timezone.utc)
    minutes = current_utc.minute
    rounded_min = (minutes // 15) * 15
    fetch_time = current_utc.replace(minute=rounded_min, second=0, microsecond=0)

    for delta in range(0, 45, 15):
        try_time = fetch_time - timedelta(minutes=delta)
        year = try_time.strftime('%Y')
        julian_day = try_time.strftime('%j')
        hour = try_time.strftime('%H')
        minute = try_time.strftime('%M').zfill(2)
        timestamp = f"{year}{julian_day}{hour}{minute}"

        url = f"https://cdn.star.nesdis.noaa.gov/GOES19/ABI/FD/GEOCOLOR/{timestamp}_GOES19-ABI-FD-GEOCOLOR-1808x1808.jpg"
        logging.info(f"Trying direct fetch: {url}")
        try:
            async with session.get(url) as response:
                if response.status == 200:
                    content = await response.read()
                    if response.headers.get('Content-Type', '').startswith('image/'):
                        img = PILImage.open(BytesIO(content)).convert('RGB')
                        return img
        except Exception as e:
            logging.warning(f"Error in direct fetch for {url}: {e}")

    base_url = "https://cdn.star.nesdis.noaa.gov/GOES19/ABI/FD/GEOCOLOR/"
    pattern = r'(\d{11}_GOES19-ABI-FD-GEOCOLOR-1808x1808\.jpg)'
    try:
        async with session.get(base_url) as response:
            if response.status == 200:
                html_content = await response.text()
                available_files = re.findall(pattern, html_content)
                if available_files:
                    available_times = []
                    for filename in available_files:
                        try:
                            timestamp_str = filename.split('_')[0]
                            ts = datetime.strptime(timestamp_str, '%Y%j%H%M').replace(tzinfo=timezone.utc)
                            if ts <= current_utc:
                                available_times.append((ts, filename))
                        except ValueError:
                            continue
                    if available_times:
                        available_times.sort(reverse=True)
                        latest_filename = available_times[0][1]
                        fallback_url = f"{base_url}{latest_filename}"
                        async with session.get(fallback_url) as resp:
                            if resp.status == 200:
                                content = await resp.read()
                                img = PILImage.open(BytesIO(content)).convert('RGB')
                                return img
    except Exception as e:
        logging.error(f"Directory fallback failed: {e}")

    rammb_url = "https://rammb-data.cira.colostate.edu/tc_realtime/products/general/atl/geocolor/latest.jpg"
    try:
        async with session.get(rammb_url) as response:
            if response.status == 200:
                content = await response.read()
                if response.headers.get('Content-Type', '').startswith('image/'):
                    img = PILImage.open(BytesIO(content)).convert('RGB')
                    return img
    except Exception as e:
        logging.error(f"RAMMB fallback failed: {e}")

    return None


def fetch_composite_ir(extent, timeout=420):
    """GOES-East + Meteosat-0° blended Ch14 IR (°C) over `extent`, reusing sat.py's
    cross-agency composite -- copy of tropical_atl.fetch_composite_ir (kept in sync
    BY KEY: same cache filename derivation + pad, so the outlook and the storm
    products share one cached grid per satellite slot). Returns (lon_1d, lat_1d,
    ir_degC_2d, valid_dt_or_None) with lat ascending, or None -> caller falls back
    to the NESDIS/RAMMB GeoColor jpg. Bails out cheaply (None) when EUMETSAT creds
    are absent, the window is all-GOES (east edge west of the seam feather), or
    the window crosses the antimeridian.

    Runs sat.build_composite_grid in a SUBPROCESS on purpose: this process imports
    netCDF4, sat.py reads S3 with h5netcdf/h5py, and the two bundle different
    libhdf5 copies -- mixing them in one process corrupts HDF5 state."""
    import sys as _sys, time as _time, subprocess, json, hashlib, tempfile
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    if not (os.environ.get('EUMETSAT_KEY') and os.environ.get('EUMETSAT_SECRET')):
        logging.info("Composite IR: EUMETSAT creds not set; keeping GeoColor.")
        return None
    if lon1 <= -41.5:
        logging.info(f"Composite IR: window east edge {lon1:.1f} is all-GOES; keeping GeoColor.")
        return None
    if lon0 < -180.0 or lon1 > 180.0 or lon1 <= lon0:
        return None

    # Pad the FETCH window (see tropical_atl): view aspect-padding must never
    # expose bare strips; pad after gates, before the cache key.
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
    # 403 memo (shared with tropical_atl): after an NRT license-gate 403 (see
    # sat.py fetch_seviri) survives even the aged-slot fallback, skip straight
    # to GeoColor for 15 min instead of burning a doomed DT job per render.
    _memo = os.path.join(temp_dir, "fb_comp_ir_throttled")
    try:
        if os.path.exists(_memo) and (_time.time() - os.path.getmtime(_memo) < 15 * 60):
            logging.info("Composite IR: EUMETSAT 403 memo fresh (NRT license gate); keeping GeoColor.")
            return None
    except OSError:
        pass
    _key = hashlib.sha1(f"ir14|composite_atlantic|{lon0:.2f},{lon1:.2f},{lat0:.2f},{lat1:.2f}"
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

    prog = (
        _fb_sources.C_PRELUDE +
        "import sys, json, logging; logging.disable(logging.CRITICAL);"
        "import numpy as np, sat;"
        "ext = json.loads(sys.argv[1]); out = sys.argv[2];"
        "lon, lat, ir, chn, wts, ets, e = sat.build_composite_grid(14, 'composite_atlantic', extent=ext);"
        "np.savez_compressed(out, lon=lon, lat=lat, ir=ir.astype(np.float32), ts=np.array(str(wts)))"
    )
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.npz', delete=False) as tf:
            out_path = tf.name
        proj_dir = _fb_sources.ROOT
        logging.info("Composite IR: building GOES-East + Meteosat grid (isolated subprocess)...")
        r = subprocess.run([_sys.executable, '-c', prog,
                            json.dumps([lon0, lon1, lat0, lat1]), out_path],
                           cwd=proj_dir, timeout=timeout, capture_output=True, text=True)
        if r.returncode != 0:
            logging.error(f"The infrared composite step failed: "
                          f"{r.stderr.strip()[-300:]}")
            if '403' in (r.stderr or ''):
                try:
                    with open(_memo, 'w') as _mf:
                        _mf.write('403')
                except OSError:
                    pass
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


async def fetch_shapefile_data(session):
    url = "https://www.nhc.noaa.gov/xgtwo/gtwo_shapefiles.zip"
    disturbances = []
    zero_percent_points = []
    try:
        async with session.get(url) as response:
            if response.status != 200:
                return [], []
            zip_data = await response.read()

        with zipfile.ZipFile(BytesIO(zip_data)) as zf:
            namelist = zf.namelist()
            area_files = [f for f in namelist if f.startswith('gtwo_areas_') and f.endswith('.shp')]
            if not area_files:
                return [], []

            area_base = area_files[0].rsplit('.', 1)[0]
            shp_data = zf.read(area_base + '.shp')
            dbf_data = zf.read(area_base + '.dbf')
            shx_data = zf.read(area_base + '.shx')

            sf = shapefile.Reader(shp=BytesIO(shp_data), dbf=BytesIO(dbf_data), shx=BytesIO(shx_data))

            field_names = [field[0] for field in sf.fields[1:]]
            prob7_index = field_names.index('PROB7DAY') if 'PROB7DAY' in field_names else None
            # The GTWO zip carries EVERY basin in one shapefile, tagged with BASIN
            # ('Atlantic' / 'Pacific'). Filtering on the map window alone is not
            # enough: the basins overlap in longitude across Central America, so a
            # Pacific area off the Gulf of Tehuantepec (~95W) or south of Mexico
            # falls inside this map's -100..+5 window and renders as a phantom
            # Atlantic disturbance. (2026-07-17 came within ~3° of exactly that:
            # NHC's Pacific area 3 was centred at -102.8.) See tropical_outlook_epac.py.
            basin_index = field_names.index('BASIN') if 'BASIN' in field_names else None
            # AREA ('1', '2', '3'...) is what ties a point to its own area polygon.
            # Two areas routinely share a formation chance, so the odds alone can't
            # pair them. See the point loop below.
            area_index = field_names.index('AREA') if 'AREA' in field_names else None
            by_area = {}

            for i in range(len(sf.shapes())):
                shape = sf.shapes()[i]
                record = sf.records()[i]

                if prob7_index is None:
                    continue
                if basin_index is not None and \
                        str(record[basin_index]).strip().lower() != 'atlantic':
                    continue

                chance_str = record[prob7_index]
                
                try:
                    if isinstance(chance_str, str):
                        chance_clean = chance_str.replace('%', '').strip()
                        chance = int(chance_clean) if chance_clean else 0
                    else:
                        chance = int(chance_str)
                except (ValueError, TypeError):
                    chance = 0

                if chance == 0:
                    continue

                coords = [(point[0], point[1]) for point in shape.points]
                lons = [c[0] for c in coords]
                lats = [c[1] for c in coords]
                center_lon = sum(lons) / len(lons)
                center_lat = sum(lats) / len(lats)

                if EXTENT_LON_MIN <= center_lon <= EXTENT_LON_MAX and EXTENT_LAT_MIN <= center_lat <= EXTENT_LAT_MAX:
                    dist = {
                        'polygon': coords,
                        'formation_chance': chance,
                        'x_marker': None,
                    }
                    disturbances.append(dist)
                    if area_index is not None:
                        by_area[str(record[area_index]).strip()] = dist

            point_files = [f for f in namelist if f.startswith('gtwo_points_') and f.endswith('.shp')]
            if point_files:
                point_base = point_files[0].rsplit('.', 1)[0]
                p_shp_data = zf.read(point_base + '.shp')
                p_dbf_data = zf.read(point_base + '.dbf')
                p_shx_data = zf.read(point_base + '.shx')

                p_sf = shapefile.Reader(shp=BytesIO(p_shp_data), dbf=BytesIO(p_dbf_data), shx=BytesIO(p_shx_data))
                p_field_names = [field[0] for field in p_sf.fields[1:]]
                p_prob7_index = p_field_names.index('PROB7DAY') if 'PROB7DAY' in p_field_names else None
                p_basin_index = p_field_names.index('BASIN') if 'BASIN' in p_field_names else None
                p_area_index = p_field_names.index('AREA') if 'AREA' in p_field_names else None

                for j in range(len(p_sf.shapes())):
                    p_shape = p_sf.shapes()[j]
                    p_record = p_sf.records()[j]

                    if p_prob7_index is None:
                        continue
                    if p_basin_index is not None and \
                            str(p_record[p_basin_index]).strip().lower() != 'atlantic':
                        continue

                    p_chance_str = p_record[p_prob7_index]
                    
                    try:
                        if isinstance(p_chance_str, str):
                            p_chance_clean = p_chance_str.replace('%', '').strip()
                            p_chance = int(p_chance_clean) if p_chance_clean else 0
                        else:
                            p_chance = int(p_chance_str)
                    except (ValueError, TypeError):
                        p_chance = 0
                        
                    x_lon, x_lat = p_shape.points[0]

                    if EXTENT_LON_MIN <= x_lon <= EXTENT_LON_MAX and EXTENT_LAT_MIN <= x_lat <= EXTENT_LAT_MAX:
                        if p_chance > 0:
                            # Pair on AREA. Matching on the odds instead put a point
                            # on whichever area first carried the same percentage --
                            # with two 10% areas that handed the northern X to the
                            # southern polygon and drew a basin-long arrow between
                            # two unrelated disturbances (2026-08-10 12Z).
                            key = (str(p_record[p_area_index]).strip()
                                   if p_area_index is not None else None)
                            dist = by_area.get(key)
                            if dist is None:
                                # No AREA field (older zips): fall back to the odds,
                                # but never overwrite a point already placed.
                                dist = next((d for d in disturbances
                                             if d['formation_chance'] == p_chance
                                             and d['x_marker'] is None), None)
                            if dist is not None:
                                dist['x_marker'] = (x_lon, x_lat)
                            else:
                                # No polygon owns this point -- draw it on its own
                                # rather than dropping the disturbance entirely.
                                logging.info(f"GTWO Atlantic point AREA={key} has no "
                                             "matching area polygon; drawing it standalone.")
                                zero_percent_points.append({'lon': x_lon, 'lat': x_lat,
                                                            'chance': p_chance})
                        else:
                            zero_percent_points.append({
                                'lon': x_lon,
                                'lat': x_lat,
                                'chance': p_chance
                            })

            # gtwo_lines is NHC's own motion track, and they only draw one when
            # they mean it -- most areas of concern ship no line at all. Anything
            # we synthesize instead (the old X-to-centroid arc) is a forecast
            # movement NHC never issued, so a missing line means NO arrow.
            line_files = [f for f in namelist if f.startswith('gtwo_lines_') and f.endswith('.shp')]
            if line_files and by_area:
                line_base = line_files[0].rsplit('.', 1)[0]
                l_sf = shapefile.Reader(shp=BytesIO(zf.read(line_base + '.shp')),
                                        dbf=BytesIO(zf.read(line_base + '.dbf')),
                                        shx=BytesIO(zf.read(line_base + '.shx')))
                l_field_names = [field[0] for field in l_sf.fields[1:]]
                l_basin_index = (l_field_names.index('BASIN')
                                 if 'BASIN' in l_field_names else None)
                l_area_index = (l_field_names.index('AREA')
                                if 'AREA' in l_field_names else None)

                for k, l_shape in enumerate(l_sf.shapes()):
                    l_record = l_sf.records()[k]
                    if l_basin_index is not None and \
                            str(l_record[l_basin_index]).strip().lower() != 'atlantic':
                        continue
                    if not l_shape.points or l_area_index is None:
                        continue

                    dist = by_area.get(str(l_record[l_area_index]).strip())
                    if dist is None:
                        continue

                    track = [(pt[0], pt[1]) for pt in l_shape.points]
                    # Point the head downstream: whichever end starts at the X is
                    # the tail. NHC's vertex order is not guaranteed.
                    if dist.get('x_marker'):
                        xl, xt = dist['x_marker']
                        d_head = (track[0][0] - xl) ** 2 + (track[0][1] - xt) ** 2
                        d_tail = (track[-1][0] - xl) ** 2 + (track[-1][1] - xt) ** 2
                        if d_tail < d_head:
                            track.reverse()
                    dist['track'] = track

        return disturbances, zero_percent_points
    except Exception as e:
        logging.error(f"An unexpected error occurred in fetch_shapefile_data: {e}")
        return [], []

def get_color_from_chance(chance):
    if chance < 40: return 'yellow'
    elif chance <= 60: return 'orange'
    else: return 'red'


def draw_outlook_track(ax, dist, color, zorder=4.5):
    """Draw NHC's motion arrow for one outlook area, if they issued one.

    The arrow follows the gtwo_lines geometry -- we do not invent a direction
    for an area NHC left unmarked. Returns True if an arrow was drawn.
    """
    track = dist.get('track')
    if not track or len(track) < 2:
        return False

    # 300 vertices is far more than an 8pt shaft can show; thin them out but
    # always keep the last one so the head lands where NHC put it.
    step = max(1, len(track) // 24)
    pts = track[::step]
    if pts[-1] != track[-1]:
        pts.append(track[-1])

    ax.add_patch(FancyArrowPatch(
        path=MplPath(pts), arrowstyle="->,head_width=0.9,head_length=1.2",
        mutation_scale=15, color=color, linewidth=8,
        transform=ccrs.PlateCarree(), zorder=zorder))
    return True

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
    """'18.4N 55.2W' -- plain-language fix for the declutter leader line."""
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
# The ATCF id carries the number/basin tag ('AL072026' -> '07L') that NHC keeps
# quoting alongside the name for the whole life of the system, so the map label
# keeps it too instead of dropping it the moment the storm is named.
_ATCF_BASIN_TAG = {'AL': 'L', 'EP': 'E', 'CP': 'C', 'WP': 'W', 'IO': 'W', 'SH': 'S'}

def atcf_tag(atcf_id):
    """'AL072026' -> '07L'. None when the id isn't a recognizable ATCF id."""
    m = re.match(r'([A-Za-z]{2})(\d{2})\d{4}$', str(atcf_id or '').strip())
    if not m:
        return None
    tag = _ATCF_BASIN_TAG.get(m.group(1).upper())
    return f"{m.group(2)}{tag}" if tag else None

def storm_map_label(name, atcf_id):
    """Marker label for a designated TC: 'ERIN (07L)'. An unnamed system falls back
    to the bare tag, and a name that already IS the tag isn't doubled up."""
    nm = str(name or '').strip()
    tag = atcf_tag(atcf_id)
    if not nm or nm.upper() in ('INVEST', 'NONE', 'UNNAMED', 'NAMELESS'):
        return tag or nm or str(atcf_id or '')
    if tag and tag.upper() not in nm.upper():
        return f"{nm} ({tag})"
    return nm

async def seven_day_outlook_ATL(output_path):
    try:
        out_dir = os.path.dirname(output_path)
        if out_dir and out_dir.strip() != "":
            os.makedirs(out_dir, exist_ok=True)
            logging.info(f"Output directory ensured: {out_dir}") 
    except Exception as e:
        logging.error(f"Error creating output directory: {e}")
        raise e

    # SST + ocean currents were split into their own product (atl_sst_currents.py)
    # so the outlook reads as clean satellite + genesis areas.
    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]

    async with aiohttp.ClientSession() as session:
        try:
            disturbances, zero_percent_points = await fetch_shapefile_data(session)
            # Prefer the GOES-East + Meteosat-0° IR composite (uniform quality out
            # to +5E, where GOES-East GeoColor is past its horizon); only fetch the
            # GeoColor jpg when the composite is unavailable.
            comp_ir = await asyncio.to_thread(fetch_composite_ir, extent_list)
            img = None if comp_ir is not None else await fetch_satellite_image(session)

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
            # (0°W on ATL, 80°W on EPAC).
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

            # PlateCarree map axes (was the GOES-East geostationary `proj`): the
            # basin now extends past 0° lon, which is beyond GOES-East's horizon
            # at these latitudes -- a geos-frame axes cannot represent that edge.
            # All overlays already draw with transform=PlateCarree; the GeoColor
            # fallback jpg is warped from `proj` by its imshow transform instead.
            ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=ccrs.PlateCarree())
            ax.set_facecolor('#2B2B2B')
            ax.set_extent([EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX], crs=ccrs.PlateCarree())

            text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]


            # Satellite background: composite IR (lon/lat grid, drawn natively) or
            # the GeoColor full-disk jpg (warped from its geostationary frame;
            # regrid_shape keeps the warp sharp on the now-PlateCarree axes).
            used_seviri = False       # EUMETSAT pixels actually on the canvas?
            if comp_ir is not None:
                try:
                    _clon, _clat, _cir = comp_ir[0], comp_ir[1], comp_ir[2]
                    _cmap = plt.cm.gray_r.copy()
                    _cmap.set_bad(alpha=0.0)   # NaN (outside either disk) -> base color through
                    ax.imshow(np.ma.masked_invalid(_cir), origin='lower',
                              extent=[_clon[0], _clon[-1], _clat[0], _clat[-1]],
                              transform=ccrs.PlateCarree(), cmap=_cmap, vmin=-90, vmax=35,
                              zorder=1, interpolation='bilinear', alpha=0.8)
                    used_seviri = True
                except Exception as e:
                    logging.error(f"Failed to plot composite IR background: {e}")
            elif img is not None:
                ax.imshow(img, origin='upper', extent=(x_min, x_max, y_min, y_max), transform=proj, zorder=1, interpolation='bilinear', alpha=0.8, regrid_shape=1600)

            # Cyan FrostByte coastlines / borders (same style as the WPac outlook).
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

            # --- ACTIVE STORMS (resolved UP-FRONT so a designated TC can supersede
            # its own stale GTWO formation area) ---
            # NHC's graphical outlook (gtwo_shapefiles.zip) only refreshes at the
            # scheduled outlook times, so when a disturbance is upgraded to a
            # depression off-cycle the "near 100%" formation area keeps hatching
            # right on top of the brand-new TD until the next outlook. The active-
            # storm feed already carries the designated system, so pull the numbered-
            # TC fixes first and drop any formation area sitting on one. (Mirrors the
            # WPac invest->TD fix; ATL/EPAC read GTWO shapefiles, not the ABPW text,
            # so there is no bulletin wording to guard -- the positional check is the
            # entire fix here.)
            rt = realtime_obj.Realtime()
            try:
                active_storms = rt.list_active_storms(basin='north_atlantic')
            except Exception as e:
                logging.error(f"Could not list active north_atlantic storms: {e}")
                active_storms = []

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
                polygon_shape = Polygon(dist['polygon'], facecolor=color, alpha=0.4, hatch='////', edgecolor='black', linewidth=0.5, transform=ccrs.PlateCarree(), zorder=4)
                ax.add_patch(polygon_shape)
                hatched_polygons.append(dist['polygon'])

                lons = [c[0] for c in dist['polygon']]
                lats = [c[1] for c in dist['polygon']]
                marker_lon = dist['x_marker'][0] if dist.get('x_marker') else (sum(lons) / len(lons))
                marker_lat = dist['x_marker'][1] if dist.get('x_marker') else (sum(lats) / len(lats))

                if is_within_extent(marker_lon, marker_lat):
                    draw_outlook_track(ax, dist, color)

                    if id(dist) not in matched_dist_ids:
                        ax.text(marker_lon, marker_lat, 'X', transform=ccrs.PlateCarree(), fontsize=18, fontweight='bold', ha='center', va='center', color=color, zorder=5, path_effects=text_outline)
                        ax.text(marker_lon + 1, marker_lat, f"{dist['formation_chance']}%",
                                transform=ccrs.PlateCarree(), fontsize=14, ha='left', va='center',
                                fontweight='bold', color='white', zorder=6, path_effects=text_outline)

            for point in zero_percent_points:
                if is_within_extent(point['lon'], point['lat']):
                    color = get_color_from_chance(point['chance'])
                    ax.text(point['lon'], point['lat'], 'X', transform=ccrs.PlateCarree(), fontsize=18, fontweight='bold', ha='center', va='center', color=color, zorder=5, path_effects=text_outline)
                    ax.text(point['lon'] + 1, point['lat'], f"{point['chance']}%", 
                            transform=ccrs.PlateCarree(), fontsize=14, ha='left', va='center', 
                            fontweight='bold', color='white', zorder=6, path_effects=text_outline)

            # --- CHECK FOR & PLOT ACTIVE STORMS ---
            # (active_storms / rt were resolved up-front, above the GTWO areas, so a
            # designated TC could supersede its own stale formation hatch.)
            for storm_id in active_storms:
                try:
                    storm = rt.get_storm(storm_id)
                    # Handle cases where the coordinates/winds might be lists or single values
                    lat = storm.lat[-1] if isinstance(storm.lat, (list, np.ndarray)) else storm.lat
                    lon = storm.lon[-1] if isinstance(storm.lon, (list, np.ndarray)) else storm.lon
                    vmax = storm.vmax[-1] if isinstance(storm.vmax, (list, np.ndarray)) else storm.vmax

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
                    if os.path.exists(icon_path):
                        try:
                            arr = mpimg.imread(icon_path)
                            zoom = 0.05  # Adjust this if the icons are too big/small

                            # The axes are PlateCarree, so data coords ARE lon/lat
                            # degrees -- place the icon directly (a geostationary
                            # transform here strands it millions of units off-map).
                            if is_within_extent(icon_lon, icon_lat):
                                imagebox = OffsetImage(arr, zoom=zoom)
                                ab = AnnotationBbox(imagebox, (icon_lon, icon_lat), xycoords='data', frameon=False, box_alignment=(0.5, 0.5), pad=0, zorder=10)
                                ax.add_artist(ab)
                                plotted_icon = True
                        except Exception as e:
                            logging.warning(f"Error plotting custom icon for {storm_id}: {e}")

                    # Fallback to the standard dot if the icon is missing or fails to load
                    if not plotted_icon:
                        color, marker = get_category_color(vmax)
                        ax.scatter(icon_lon, icon_lat, color=color, marker=marker, s=250, edgecolors='black', linewidths=1.5, transform=ccrs.PlateCarree(), zorder=10)

                    # Add the storm label below it ('ERIN (07L)' -- name AND ATCF tag)
                    _label = storm_map_label(getattr(storm, 'name', None),
                                             getattr(storm, 'id', storm_id) or storm_id)

                    if area is None:
                        ax.text(lon, lat - 1.5, f"{_label}\n{vmax} kt", color='white', fontweight='bold', ha='center', path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=11)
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
                ax.text(0.5, 0.5, 'Tropical cyclone formation is not expected during the next 7 days.', transform=ax.transAxes, fontsize=16, ha='center', va='center', fontweight='bold', color='white', zorder=10)

            # --- CYAN FROSTBYTE MAP FRAME (hugs the data extent exactly) ---
            mx0, mx1 = ax.get_xlim()
            my0, my1 = ax.get_ylim()
            ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0,
                                   transform=ax.transData, fill=False,
                                   edgecolor=GLASS_ACCENT, linewidth=2.5,
                                   zorder=30, clip_on=False))

            now = datetime.now()
            time_str = now.strftime("%I:%M %p EDT %a %b %d %Y")
            title_main = 'Seven-Day Graphical Tropical Weather Outlook\nNational Hurricane Center  Miami, FL'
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
            # Same emblem/loader as the WPac outlook; falls back to the drawn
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

            legend_labels = {td_handle: 'Tropical Depression', ts_handle: 'Tropical Storm', hu_handle: 'Hurricane'}
            handler_map = {td_handle: ImageHandler(), ts_handle: ImageHandler(), hu_handle: ImageHandler()}

            # --- LEGEND & LOGO ALIGNMENT ---
            legend_elements = [
                plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='yellow', markerfacecolor='black', markersize=8, label='Formation chance <40%'),
                plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='orange', markerfacecolor='black', markersize=8, label='Formation chance 40-60%'),
                plt.Line2D([0], [0], marker='x', color='none', markeredgecolor='red', markerfacecolor='black', markersize=8, label='Formation chance >60%'),
                td_handle, ts_handle, hu_handle
            ]

            # --- KEY (bottom strip, flush right against the map) ---
            leg = ax.legend(handles=legend_elements,
                      labels=[h.get_label() if h not in legend_labels else legend_labels[h] for h in legend_elements],
                      handler_map=handler_map, loc='lower right', ncol=key_ncol,
                      bbox_to_anchor=(ax_x0 + ax_w, key_floor_in / fig_height),
                      bbox_transform=fig.transFigure,
                      fontsize=key_fs, facecolor=GLASS_FILL, framealpha=0.82, edgecolor=GLASS_ACCENT,
                      fancybox=True, labelspacing=0.25, borderpad=0.6, handletextpad=0.4, handlelength=1.0)
            leg.get_frame().set_linewidth(1.6)
            
            # Use a thinner outline for the smaller text
            legend_outline = [patheffects.Stroke(linewidth=1.2, foreground='black'), patheffects.Normal()]

            for text in leg.get_texts():
                text.set_color('white')
                text.set_fontweight('bold')
                text.set_path_effects(legend_outline)

            # Background credit, bottom LEFT (the right side of this layout is
            # legend + creator credit). Names what actually drew, and carries the
            # EUMETSAT license para. 6 attribution whenever Meteosat pixels are in
            # the frame -- the GeoColor fallback must not inherit that credit.
            _bg = ('GOES-East + Meteosat-0° IR composite' if used_seviri
                   else 'NOAA/CIRA GeoColor' if img is not None else None)
            if _bg:
                _byline = f'Background: {_bg}'
                if used_seviri:
                    _byline = with_eumetsat_credit(_byline)
                fig.text(ax_x0, 0.03 / fig_height, _byline,
                         ha='left', va='bottom', fontsize=7.5, color='#9AA0A6')

            # Creator credit, bottom right: the badge-left slot the other
            # FrostByte charts use is occupied by the legend on this layout.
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
                
            timestamp = now.strftime("%Y_%m_%d_%H%MZ") 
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
    
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', force=True, stream=sys.stdout)
    
    output = (sys.argv[1] if len(sys.argv) > 1
              else os.path.join(fb_paths.output_dir(), "seven_day_outlook.png"))
    
    try:
        asyncio.run(seven_day_outlook_ATL(output))
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        sys.exit(1)