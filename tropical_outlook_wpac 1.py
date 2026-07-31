import os
import time
import tempfile
import logging
import aiohttp
import asyncio
import matplotlib
matplotlib.use('Agg')  # Headless backend
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from datetime import datetime, timedelta, timezone
import re
import requests
from io import BytesIO
import matplotlib.image as mpimg
import math
from matplotlib import patheffects
import numpy as np
from matplotlib.legend_handler import HandlerBase
import matplotlib.ticker as mticker
from PIL import Image as PILImage
import xarray as xr
import netCDF4 as nc

# Tropycal for active storm fetching
from tropycal import realtime as realtime_obj

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# Icon directory (re-uses your FrostByte icon set; typhoon.png falls back to hurricane.png)
icon_dir = '/media/evan/Main/frostbyte/frostbyte_project/icons'

# ---------------------------------------------------------------------------
# WEST PACIFIC CONFIG  (JTWC ABPW "180 TO MALAY PENINSULA" box)
# ---------------------------------------------------------------------------
# Himawari-9 geostationary perspective (sub-satellite point 140.7E, AHI sweeps
# in 'y'). Same imshow-in-geostationary registration your ATL script uses for
# GOES, just re-centered and with the AHI sweep axis.
HIMAWARI_LON = 140.7
proj = ccrs.Geostationary(central_longitude=HIMAWARI_LON,
                          satellite_height=35786023.0, sweep_axis='y')
sat_height = 35786023.0
half_angle = 0.151872                 # full-disk limb half-angle (~ same as ABI)
x_max = sat_height * math.tan(half_angle)
x_min, y_min, y_max = -x_max, -x_max, x_max

# CIRA SLIDER GeoColor (vis day / IR night "white cloud" look), tiled full disk.
SLIDER_BASE = "https://rammb-slider.cira.colostate.edu/data"
SLIDER_SAT = "himawari"               # Himawari-9 full disk

# Map extent for filtering / display.  Keep the full 100-180E width and low
# latitudes (invest 95W sits near 177.8E / 3.8N); the top is trimmed to cut the
# curvy high-latitude edge of the disk.
EXTENT_LON_MIN = 100
EXTENT_LON_MAX = 180
EXTENT_LAT_MIN = 0
EXTENT_LAT_MAX = 40

# JTWC ABPW10 text product (Significant Tropical Weather Advisory, W. Pacific)
ABPW10_URL = "https://www.metoc.navy.mil/jtwc/products/abpwweb.txt"

# --- FrostByte glass theme accents ---
GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'

# Natural Earth resolution for coastlines/borders. '10m' is the crispest (best
# island/coast detail); drop to '50m' if first-time downloads or render time hurt.
COAST_RES = '10m'

# FrostByte emblem badge (replaces the old drawn FROSTBYTE banner). Point this at
# your SVG; the loader also uses a same-named .png if present, and falls back to
# the drawn banner if neither the icon nor a capable SVG rasterizer is available.
ICON_DIR = '/media/evan/Main/frostbyte/frostbyte_project/icons/new icons'
FROSTBYTE_ICON = os.path.join(ICON_DIR, 'frostbyte_metoc_icon.svg')
BADGE_SIZE = 0.122          # square badge height (figure fraction), matches the title plate
_ICON_CACHE = {}


# ===========================================================================
# FROSTBYTE EMBLEM BADGE  (rasterized SVG/PNG; replaces the drawn banner)
# ===========================================================================
def _icon_looks_valid(arr):
    """Reject a degenerate rasterization (the 'black circle' a weak SVG renderer
    produces when it drops the clipped/filtered/gradient interior). A correct
    emblem spans navy/cyan/white/silver, so it has real color spread and a
    meaningful fraction of bright pixels; a flattened dark disc has neither."""
    if arr is None or getattr(arr, 'ndim', 0) != 3 or arr.shape[2] < 3:
        return False
    opaque = arr[..., 3] > 30 if arr.shape[2] == 4 else np.ones(arr.shape[:2], bool)
    if opaque.sum() < 0.05 * opaque.size:
        return False
    rgb = arr[..., :3].astype(np.float32)[opaque]
    spread = float(rgb.std())
    lum = 0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]
    bright_frac = float((lum > 120).mean())
    return spread > 22.0 and bright_frac > 0.03


def load_badge_icon(path=FROSTBYTE_ICON, px=512):
    """Rasterize the FrostByte emblem to an RGBA array (cached). Tries, in order:
    a same-named .png next to the SVG (no runtime deps), cairosvg, then ImageMagick
    `convert`. Each result is sanity-checked, so a weak renderer's black-disc output
    is rejected and the caller falls back to the drawn banner instead. Returns the
    array or None."""
    if path in _ICON_CACHE:
        return _ICON_CACHE[path]
    arr = None

    def _try(loader, why):
        nonlocal arr
        if arr is not None:
            return
        try:
            cand = loader()
        except Exception as e:
            logging.info(f"badge: {why} failed ({e}).")
            return
        if cand is None:
            return
        if _icon_looks_valid(cand):
            arr = cand
        else:
            logging.info(f"badge: {why} produced a degenerate (likely all-dark) image; "
                         f"rejecting. Use librsvg/cairosvg for the emblem.")

    png_path = os.path.splitext(path)[0] + '.png'

    def _from_png():
        return np.asarray(PILImage.open(png_path).convert('RGBA')) if os.path.exists(png_path) else None

    def _from_cairosvg():
        if not os.path.exists(path):
            return None
        import cairosvg
        png = cairosvg.svg2png(url=path, output_width=px, output_height=px)
        return np.asarray(PILImage.open(BytesIO(png)).convert('RGBA'))

    def _from_convert():
        if not os.path.exists(path):
            return None
        import subprocess
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
            tmp = tf.name
        subprocess.run(['convert', '-background', 'none', '-density', '300',
                        path, '-resize', f'{px}x{px}', f'png32:{tmp}'],
                       check=True, capture_output=True, timeout=30)
        out = np.asarray(PILImage.open(tmp).convert('RGBA'))
        try: os.remove(tmp)
        except Exception: pass
        return out

    _try(_from_png, "PNG next to SVG")
    _try(_from_cairosvg, "cairosvg")
    _try(_from_convert, "ImageMagick convert")

    if arr is None:
        logging.warning(f"Badge emblem unavailable/garbled for {path}; using the drawn "
                        f"FROSTBYTE banner. For the emblem, install librsvg2-bin and run "
                        f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None):
    """Place the square FrostByte emblem with its right edge at x_right and its
    bottom at y_bottom (figure fractions), kept square in inches and sized to
    `size_frac` of the figure height. Returns the badge's left x for layout, or
    None if the icon couldn't be loaded."""
    if icon is None:
        icon = load_badge_icon()
    if icon is None:
        return None
    fig_w_in, fig_h_in = fig.get_size_inches()
    w_frac = (size_frac * fig_h_in) / fig_w_in        # square in inches
    x0 = x_right - w_frac
    iax = fig.add_axes([x0, y_bottom, w_frac, size_frac], zorder=13)
    iax.imshow(icon, interpolation='antialiased')
    iax.axis('off')
    iax.patch.set_alpha(0.0)
    return x0


class ImageHandler(HandlerBase):
    """Renders a PNG icon inside a legend entry, scaled to the row height so all
    legend entries (circle markers + storm icons) read at a consistent size."""
    def __init__(self, height_scale=1.6):
        super().__init__()
        self.height_scale = height_scale

    def create_artists(self, legend, orig_handle, xdescent, ydescent, width, height, fontsize, trans):
        img_path = orig_handle.get_label()
        fallback_artist = plt.Line2D([0], [0], marker='none', linestyle='none')
        if not img_path or not os.path.exists(img_path):
            return [fallback_artist]
        try:
            img = mpimg.imread(img_path)
            # Scale the icon so its height matches the legend row (proportional).
            zoom = max(0.01, (height * self.height_scale) / img.shape[0])
            imagebox = OffsetImage(img, zoom=zoom)
            center = 0.5 * width - 0.5 * xdescent, 0.5 * height - 0.5 * ydescent
            ab = AnnotationBbox(imagebox, center, xycoords=trans,
                                box_alignment=(0.5, 0.5), frameon=False, pad=0)
            return [ab]
        except Exception as e:
            logging.warning(f"Legend icon render failed for '{img_path}': {e}")
            return [fallback_artist]


# ===========================================================================
# HIMAWARI-9 SATELLITE  (CIRA SLIDER GeoColor: vis day / IR night "white clouds")
# ---------------------------------------------------------------------------
# Mirrors your ATL script's approach: grab a full-disk GeoColor image and
# imshow() it in the satellite's geostationary projection. GOES ships a single
# JPG; Himawari GeoColor comes from CIRA SLIDER as a grid of PNG tiles that we
# stitch into one full-disk image. Fast (small PNGs) and correctly registered.
# ===========================================================================
def fetch_himawari_geocolor(zoom=2, timeout=20):
    """Latest Himawari-9 GeoColor full disk from CIRA SLIDER, stitched to one
    RGB numpy image (disk inscribed, geostationary @140.7E). Returns array or None.
        zoom 0 -> 1 tile (lowest res)   zoom 2 -> 4x4 (~ATL res)   zoom 3 -> 8x8
    """
    sess = requests.Session()
    sess.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})

    # 1) newest available timeslots (GeoColor lags the raw bands a few minutes)
    try:
        j = sess.get(f"{SLIDER_BASE}/json/{SLIDER_SAT}/full_disk/geocolor/latest_times.json",
                     timeout=timeout).json()
        times = sorted({int(t) for t in j.get("timestamps_int", []) if int(t) > 20150000000000},
                       reverse=True)
    except Exception as e:
        logging.error(f"SLIDER latest_times fetch failed: {e}")
        return None
    if not times:
        logging.warning("SLIDER returned no Himawari GeoColor timestamps.")
        return None

    n = 2 ** zoom
    total = n * n
    # 2) try the newest few timeslots until one has (nearly) all tiles uploaded
    for ts in times[:4]:
        tsS = str(ts)
        base = (f"{SLIDER_BASE}/imagery/{tsS[0:4]}/{tsS[4:6]}/{tsS[6:8]}/"
                f"{SLIDER_SAT}---full_disk/geocolor/{tsS}/{zoom:02d}")
        tiles, tile_px, ok = {}, None, 0
        for ty in range(n):
            for tx in range(n):
                url = f"{base}/{ty:03d}_{tx:03d}.png"
                try:
                    r = sess.get(url, timeout=timeout)
                    if r.status_code == 200 and r.headers.get('Content-Type', '').startswith('image'):
                        im = PILImage.open(BytesIO(r.content)).convert('RGB')
                        tiles[(ty, tx)] = im
                        tile_px = im.size[0]
                        ok += 1
                except Exception:
                    pass
        if tile_px and ok >= 0.9 * total:
            canvas = PILImage.new('RGB', (n * tile_px, n * tile_px), (0, 0, 0))
            for (ty, tx), im in tiles.items():
                canvas.paste(im, (tx * tile_px, ty * tile_px))
            logging.info(f"Himawari GeoColor {tsS} z{zoom}: stitched {ok}/{total} tiles "
                         f"({n * tile_px}px disk).")
            return np.asarray(canvas)
        logging.info(f"GeoColor timeslot {tsS}: only {ok}/{total} tiles ready; trying older.")

    logging.warning("No complete Himawari GeoColor tile set found in recent timeslots.")
    return None


# ===========================================================================
# OCEAN CURRENTS (RTOFS) — unchanged from your Atlantic template (global feed)
# ===========================================================================
def fetch_ocean_currents(extent):
    print("\n--- MARINE DATA FETCH (RTOFS Direct Download with Cache) ---")
    import time
    cache_dir = "cache"
    os.makedirs(cache_dir, exist_ok=True)
    temp_file = os.path.join(cache_dir, "rtofs_today.nc")
    download_needed = True

    if os.path.exists(temp_file):
        file_age = time.time() - os.path.getmtime(temp_file)
        file_size = os.path.getsize(temp_file)
        if file_age < 43200 and file_size > 10000000:
            print(f"• Found valid cached RTOFS data ({int(file_age/60)} mins old). Skipping download.", flush=True)
            download_needed = False
        else:
            print("• Cached file is old or corrupted. Redownloading...", flush=True)
            try: os.remove(temp_file)
            except: pass

    if download_needed:
        logging.info("Attempting to fetch RTOFS data via direct HTTPS...")
        today = datetime.now(timezone.utc)
        dates_to_try = [today, today - timedelta(days=1), today - timedelta(days=2)]
        session = requests.Session()
        session.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})
        files_to_try = ["rtofs_glo_2ds_f000_prog.nc", "rtofs_glo_2ds_f024_prog.nc",
                        "rtofs_glo_2ds.f000.nc", "rtofs_glo_2ds.f024.nc"]
        success = False
        for date_obj in dates_to_try:
            if success: break
            date_str = date_obj.strftime('%Y%m%d')
            base_url = f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtofs/prod/rtofs.{date_str}"
            for filename in files_to_try:
                url = f"{base_url}/{filename}"
                print(f"• Trying {filename} for {date_str}...", end=" ", flush=True)
                try:
                    head = session.head(url, timeout=10)
                    if head.status_code != 200:
                        print("Not found.")
                        continue
                    print("Downloading (runs ONCE)...", end=" ", flush=True)
                    r = session.get(url, stream=True, timeout=30)
                    if r.status_code == 200:
                        with open(temp_file, 'wb') as f:
                            for chunk in r.iter_content(chunk_size=8192):
                                if chunk: f.write(chunk)
                        success = True
                        print("Done.")
                        break
                    else:
                        print("Failed.")
                except Exception as e:
                    print(f"Error ({e}).")
                    if os.path.exists(temp_file):
                        try: os.remove(temp_file)
                        except: pass
                    continue
        if not success:
            print("• All direct downloads failed.")
            return None, None, None, None, None, None

    print("Extracting...", end=" ", flush=True)
    try:
        ds = nc.Dataset(temp_file, 'r')
        lat_var = next((v for v in ['lat', 'Latitude', 'latitude'] if v in ds.variables), None)
        lon_var = next((v for v in ['lon', 'Longitude', 'longitude'] if v in ds.variables), None)
        lats_raw = ds.variables[lat_var][:]
        lons_raw = ds.variables[lon_var][:]
        lons_raw = np.where(lons_raw > 180, lons_raw - 360, lons_raw)
        lat_min, lat_max = extent[2] - 2, extent[3] + 2
        lon_min, lon_max = extent[0] - 2, extent[1] + 2

        if lats_raw.ndim == 2:
            mask = (lats_raw >= lat_min) & (lats_raw <= lat_max) & (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs, x_idxs = np.where(mask)
        else:
            y_mask = (lats_raw >= lat_min) & (lats_raw <= lat_max)
            x_mask = (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs = np.where(y_mask)[0]
            x_idxs = np.where(x_mask)[0]

        if len(y_idxs) == 0 or len(x_idxs) == 0:
            print("Extent not in grid.")
            ds.close()
            return None, None, None, None, None, None

        y_min_idx, y_max_idx = y_idxs.min(), y_idxs.max()
        x_min_idx, x_max_idx = x_idxs.min(), x_idxs.max()

        if lats_raw.ndim == 2:
            lats = lats_raw[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            lons = lons_raw[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
        else:
            lats = lats_raw[y_min_idx:y_max_idx+1]
            lons = lons_raw[x_min_idx:x_max_idx+1]

        sst_var = next((v for v in ['sst', 'SST', 'temperature', 'temp', 'sea_surface_temperature'] if v in ds.variables), None)
        u_var = next((v for v in ['u_velocity', 'u', 'water_u', 'U', 'u_comp', 'velocity_u', 'surf_u'] if v in ds.variables), None)
        v_var = next((v for v in ['v_velocity', 'v', 'water_v', 'V', 'v_comp', 'velocity_v', 'surf_v'] if v in ds.variables), None)
        sal_var = next((v for v in ['sss', 'SSS', 'salinity', 'salt', 'Salinity'] if v in ds.variables), None)

        def safe_slice(vname):
            if not vname: return None
            var_obj = ds.variables[vname]
            ndim = len(var_obj.shape)
            if ndim == 2: return var_obj[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 3: return var_obj[0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 4: return var_obj[0, 0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            return None

        w_temp = safe_slice(sst_var)
        w_temp = np.asarray(w_temp, dtype=np.float32) if w_temp is not None else np.full(lats.shape, np.nan, dtype=np.float32)
        w_u = safe_slice(u_var)
        w_u = np.asarray(w_u, dtype=np.float32) if w_u is not None else np.full_like(w_temp, np.nan)
        w_v = safe_slice(v_var)
        w_v = np.asarray(w_v, dtype=np.float32) if w_v is not None else np.full_like(w_temp, np.nan)
        salinity = safe_slice(sal_var)
        salinity = np.asarray(salinity, dtype=np.float32) if salinity is not None else np.full_like(w_temp, np.nan)

        valid_temp = w_temp[np.isfinite(w_temp) & (w_temp > -50) & (w_temp < 100)]
        if len(valid_temp) > 10 and np.nanmax(valid_temp) < 100:
            w_temp = np.where(np.isfinite(w_temp), w_temp + 273.15, w_temp)

        ocean_mask = (np.isfinite(w_temp) & (w_temp > 270) & (w_temp < 310) & np.isfinite(w_u) & np.isfinite(w_v))
        w_temp = np.where(ocean_mask, w_temp, np.nan)
        w_u = np.where(ocean_mask, w_u, np.nan)
        w_v = np.where(ocean_mask, w_v, np.nan)
        salinity = np.where(ocean_mask, salinity, np.nan)

        print("Success! ✅ (ocean masked)")
        ds.close()
        return lats, lons, w_temp, w_u, w_v, salinity
    except Exception as e:
        print(f"Error ({e}).")
        if 'ds' in locals():
            try: ds.close()
            except: pass
        return None, None, None, None, None, None


# ===========================================================================
# JTWC ABPW10 PARSER  (replaces the NHC GTWO shapefile feed)
# ===========================================================================
async def fetch_abpw_disturbances(session):
    """Download + parse the ABPW10 text bulletin. Returns a list of dicts:
        {'invest_id': '95W'|None, 'lat': float, 'lon': float, 'potential': 'LOW'|'MEDIUM'|'HIGH'}
    Only the Western North Pacific section (180 -> Malay Peninsula) is used.
    """
    headers = {'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'}
    text = None
    try:
        async with session.get(ABPW10_URL, headers=headers, timeout=20) as resp:
            if resp.status == 200:
                text = await resp.text()
    except Exception as e:
        logging.warning(f"ABPW10 fetch failed: {e}")
    if not text:
        return [], None

    up = text.upper()

    # Issuance stamp e.g. "ABPW10 PGTW 300600" -> DDHHMM
    issue_stamp = None
    mstamp = re.search(r'ABPW10\s+PGTW\s+(\d{6})', up)
    if mstamp:
        issue_stamp = mstamp.group(1)

    # Isolate Western North Pacific section, then its disturbance subsection
    sec = re.search(r'1\.\s*WESTERN NORTH PACIFIC AREA(.*?)(?:\n\s*2\.\s*SOUTH PACIFIC AREA|\Z)', up, re.S)
    block = sec.group(1) if sec else up
    dsub = re.search(r'B\.\s*TROPICAL DISTURBANCE SUMMARY(.*?)(?:C\.\s*SUB[- ]?TROPICAL|\n\s*2\.\s|\Z)', block, re.S)
    dist_block = dsub.group(1) if dsub else ""

    disturbances = []
    # Split on numbered items "(1) ... (2) ..."
    for item in re.split(r'\(\d+\)\s', dist_block):
        it = item.strip()
        if not it:
            continue
        if 'NO OTHER SUSPECT' in it or 'NO SUSPECT AREAS' in it or it.startswith('NONE'):
            continue
        if 'AREA OF CONVECTION' not in it and 'INVEST' not in it:
            continue

        # Invest ID (optional — early disturbances may be un-numbered)
        mid = re.search(r'INVEST\s+(\d{2}\s*[WCE])', it)
        invest_id = mid.group(1).replace(' ', '') if mid else None

        # Use the LAST "NEAR <lat><N/S> <lon><E/W>" = the current ("NOW LOCATED") position
        poss = re.findall(r'NEAR\s+(\d+\.?\d*)\s*([NS])\s+(\d+\.?\d*)\s*([EW])', it)
        if not poss:
            continue
        latv, lath, lonv, lonh = poss[-1]
        lat = float(latv) * (1 if lath == 'N' else -1)
        lon = float(lonv) * (1 if lonh == 'E' else -1)

        # Development potential within next 24h
        if 'FORMATION ALERT' in it or 'TCFA' in it:
            potential = 'HIGH'
        else:
            mp = re.search(r'NEXT\s+24\s+HOURS.{0,80}?(LOW|MEDIUM|HIGH)', it, re.S)
            potential = mp.group(1) if mp else 'LOW'

        if EXTENT_LON_MIN <= lon <= EXTENT_LON_MAX and EXTENT_LAT_MIN - 3 <= lat <= EXTENT_LAT_MAX:
            disturbances.append({'invest_id': invest_id, 'lat': lat, 'lon': lon, 'potential': potential})

    return disturbances, issue_stamp


# ===========================================================================
# HELPERS
# ===========================================================================
POTENTIAL_COLORS = {'LOW': 'yellow', 'MEDIUM': 'orange', 'HIGH': 'red'}


def get_color_from_potential(potential):
    return POTENTIAL_COLORS.get(potential, 'yellow')


def get_category_color(vmax_kt):
    # A missing/NaN intensity must NOT fall through to the strongest tier:
    # NaN fails every "<" test, which would otherwise land on the final else.
    if vmax_kt is None or not np.isfinite(vmax_kt): return '#00BFFF', '^'
    if vmax_kt < 34: return '#00BFFF', '^'
    elif vmax_kt < 64: return '#00FA9A', 'o'
    elif vmax_kt < 83: return '#FFD700', 'o'
    elif vmax_kt < 96: return '#FFA500', 'o'
    elif vmax_kt < 113: return '#FF4500', 'o'
    elif vmax_kt < 130: return '#DA70D6', 'o'
    else: return '#FF00FF', 'o'


def category_label(vmax_kt):
    """West Pacific TC nomenclature. Non-finite winds map to the weakest tier
    (tropical_depression) rather than falling through the "<" ladder to the
    typhoon/super-typhoon else branch — NaN < X is always False in Python, so
    an unguarded ladder would brand every intensity-less invest a typhoon."""
    if vmax_kt is None or not np.isfinite(vmax_kt):
        return 'tropical_depression', 'Tropical Depression'
    if vmax_kt < 34: return 'tropical_depression', 'Tropical Depression'
    elif vmax_kt < 64: return 'tropical_storm', 'Tropical Storm'
    elif vmax_kt < 130: return 'typhoon', 'Typhoon'
    else: return 'typhoon', 'Super Typhoon'


def resolve_icon(tc_type):
    """typhoon.png if present, else fall back to hurricane.png from your icon set."""
    p = os.path.join(icon_dir, f"{tc_type}.png")
    if os.path.exists(p):
        return p
    if tc_type == 'typhoon':
        alt = os.path.join(icon_dir, "hurricane.png")
        if os.path.exists(alt):
            return alt
    return p


def is_within_extent(lon, lat):
    return (EXTENT_LON_MIN <= lon <= EXTENT_LON_MAX and EXTENT_LAT_MIN <= lat <= EXTENT_LAT_MAX)


def _last_finite(seq):
    """Return the last finite value in a Tropycal track array. Realtime feeds
    often carry a NaN placeholder at the newest synoptic slot, so a bare [-1]
    can hand back NaN even when a valid fix sits one row back. Scalars pass
    through; None / all-NaN inputs return None."""
    if seq is None:
        return None
    if not isinstance(seq, (list, tuple, np.ndarray)):
        return seq if (isinstance(seq, str) or np.isfinite(seq)) else None
    for v in reversed(list(seq)):
        if v is None:
            continue
        try:
            if np.isfinite(v):
                return v
        except TypeError:      # non-numeric (e.g. a name string) — take as-is
            return v
    return None


# ===========================================================================
# MAIN
# ===========================================================================
async def tropical_outlook_WPAC(output_path):
    try:
        out_dir = os.path.dirname(output_path)
        if out_dir and out_dir.strip():
            os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        logging.error(f"Error creating output directory: {e}")
        raise e

    # RTOFS currents (separate thread; blocking I/O)
    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]
    lats, lons, w_temp, w_u, w_v, salinity = await asyncio.to_thread(fetch_ocean_currents, extent_list)

    # Himawari GeoColor full disk (separate thread; network I/O)
    sat_img = await asyncio.to_thread(fetch_himawari_geocolor)

    async with aiohttp.ClientSession() as session:
        try:
            disturbances, issue_stamp = await fetch_abpw_disturbances(session)

            # --- FIGURE / MARGINS ---
            fig_width = 16.0
            left_margin_in, right_margin_in = 0.5, 0.5
            top_margin_in, bottom_margin_in = 1.6, 0.5
            ax_width_in = fig_width - left_margin_in - right_margin_in
            map_aspect = 1.9  # tuned to the cropped geostationary proj extent; if you
            #                   see thin bars above/below the map, nudge this value
            ax_height_in = ax_width_in / map_aspect
            fig_height = ax_height_in + top_margin_in + bottom_margin_in

            fig = plt.figure(figsize=(fig_width, fig_height), facecolor='#333333')
            ax_x0 = left_margin_in / fig_width
            ax_y0 = bottom_margin_in / fig_height
            ax_w = ax_width_in / fig_width
            ax_h = ax_height_in / fig_height

            # Geostationary map (Himawari perspective) -> the satellite image is a
            # straight blit (no warp). Labels are placed at the true frame crossings
            # further below, which keeps them aligned and avoids double labels.
            ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=proj)
            ax.set_facecolor('#2B2B2B')
            ax.set_extent([EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX], crs=ccrs.PlateCarree())

            text_outline = [patheffects.Stroke(linewidth=2.5, foreground='black'), patheffects.Normal()]
            line_outline = [patheffects.Stroke(linewidth=1.5, foreground='black'), patheffects.Normal()]

            # --- SST RAINBOW FILL (base layer, like your ATL product) ---
            # GeoColor is natural-color/desaturated, so the SST fill reads nicely
            # through it in clear areas (same look as the Atlantic outlook).
            try:
                sst_url = "https://psl.noaa.gov/thredds/dodsC/Datasets/noaa.oisst.v2.highres/sst.day.mean.2026.nc"
                with xr.open_dataset(sst_url) as sds:
                    sst = sds['sst'].isel(time=-1).sortby('lat').sortby('lon')
                    # OISST lon is 0-360. WPac box (100-180E) needs NO +360 offset.
                    sst = sst.sel(lat=slice(EXTENT_LAT_MIN - 5, EXTENT_LAT_MAX + 5),
                                  lon=slice(EXTENT_LON_MIN - 5, EXTENT_LON_MAX + 5))

                    # Brighter ocean ramp; raised alpha so the SST clearly tints the
                    # sea while the GeoColor (below, slightly lowered) still shows clouds.
                    sst_stops = [(16, "#15356E"), (21, "#1E73C0"), (24, "#16A6CF"),
                                 (26, "#0FD0C4"), (27.5, "#39DD63"), (28.5, "#B6EB3B"),
                                 (29.5, "#FFDA2B"), (30.5, "#FF9D26"), (32, "#FF4D2A")]
                    lo, hi = 16.0, 32.0
                    sst_cmap = mcolors.LinearSegmentedColormap.from_list(
                        'wpac_sst', [((v - lo) / (hi - lo), c) for v, c in sst_stops])
                    ax.contourf(sst.lon, sst.lat, sst, transform=ccrs.PlateCarree(),
                                levels=np.arange(16, 32.5, 0.5), cmap=sst_cmap,
                                norm=mcolors.Normalize(lo, hi), alpha=0.78,
                                zorder=0.5, extend='both')

                    # Bold temperature-colored isotherms, dense in the TC-relevant
                    # warm pool (28-31C), with black outline so they pop everywhere.
                    iso_levels = [22, 24, 26, 28, 29, 30, 31]
                    sst_contours = ax.contour(sst.lon, sst.lat, sst, transform=ccrs.PlateCarree(),
                                              levels=iso_levels, cmap=sst_cmap,
                                              norm=mcolors.Normalize(lo, hi),
                                              linewidths=1.5, alpha=0.95, zorder=2.6)
                    iso_outline = [patheffects.Stroke(linewidth=3.0, foreground='black'),
                                   patheffects.Normal()]
                    try:
                        sst_contours.set(path_effects=iso_outline)            # mpl >= 3.8
                    except Exception:
                        for col in getattr(sst_contours, 'collections', []):  # older mpl
                            col.set_path_effects(iso_outline)
                    for lab in ax.clabel(sst_contours, inline=True, fontsize=8.5, fmt='%d°C'):
                        lab.set_color('white')
                        lab.set_path_effects(text_outline)
                        lab.set_fontweight('bold')
            except Exception as e:
                logging.error(f"SST overlay error: {e}")

            # --- HIMAWARI GEOCOLOR (vis day / IR night), semi-transparent over SST ---
            if sat_img is not None:
                try:
                    ax.imshow(sat_img, origin='upper', extent=(x_min, x_max, y_min, y_max),
                              transform=proj, zorder=1, interpolation='bilinear', alpha=0.78)
                except Exception as e:
                    logging.error(f"Himawari GeoColor render failed: {e}")
            else:
                logging.warning("No satellite layer this run (SLIDER fetch failed).")

            # --- OCEAN CURRENTS ---
            if lats is not None and w_u is not None and w_temp is not None:
                try:
                    stride = 4
                    w_temp_c = w_temp - 273.15
                    strm = ax.streamplot(lons[::stride, ::stride], lats[::stride, ::stride],
                                         w_u[::stride, ::stride], w_v[::stride, ::stride],
                                         color=w_temp_c[::stride, ::stride], cmap='jet',
                                         density=1.0, linewidth=0.85, arrowsize=1.0,
                                         transform=ccrs.PlateCarree(), zorder=1.8)
                    strm.lines.set_alpha(0.9)
                    strm.lines.set_path_effects(line_outline)
                except Exception as e:
                    logging.error(f"Marine plotting error: {e}")

            # --- MAP FEATURES ---
            ax.add_feature(cfeature.COASTLINE.with_scale(COAST_RES), linewidth=0.8, edgecolor='white', zorder=3)
            ax.add_feature(cfeature.BORDERS.with_scale(COAST_RES), linewidth=0.5, edgecolor='white', zorder=3)

            # --- GRATICULE: cartopy draws the lines; we place labels at the true
            # frame crossings so they hug the (curved) geostationary edges and never
            # double up. Top is left clear for the title/legend. ---
            lon_ticks = list(range(100, 181, 10))
            lat_ticks = list(range(0, 41, 10))
            gl = ax.gridlines(draw_labels=False, alpha=0.45, color='#8FA6FF',
                              linestyle=(0, (4, 4)), linewidth=0.6, zorder=3.5)
            gl.xlocator = mticker.FixedLocator(lon_ticks)
            gl.ylocator = mticker.FixedLocator(lat_ticks)

            pc = ccrs.PlateCarree()
            px0, px1 = ax.get_xlim()
            py0, py1 = ax.get_ylim()
            xtol = 0.01 * (px1 - px0)
            ytol = 0.01 * (py1 - py0)
            lab_kw = dict(xycoords='data', textcoords='offset points', color='white',
                          fontsize=9.5, fontweight='bold', path_effects=text_outline,
                          zorder=7, clip_on=False, annotation_clip=False)

            def _lon_txt(lo):
                d = lo if lo <= 180 else lo - 360
                return f"{abs(d)}°" if d in (0, 180) else f"{abs(d)}°{'E' if d > 0 else 'W'}"

            def _lat_txt(la):
                return "0°" if la == 0 else f"{abs(la)}°{'N' if la > 0 else 'S'}"

            # Longitude labels along the BOTTOM edge (meridian crosses y = py0)
            lat_s = np.linspace(EXTENT_LAT_MIN - 3, EXTENT_LAT_MAX + 3, 600)
            for lo in lon_ticks:
                p = proj.transform_points(pc, np.full_like(lat_s, lo), lat_s)
                x, y = p[:, 0], p[:, 1]
                m = np.isfinite(x) & np.isfinite(y) & (x >= px0 - xtol) & (x <= px1 + xtol)
                if not m.any():
                    continue
                j = np.argmin(np.abs(y[m] - py0))
                ax.annotate(_lon_txt(lo), (x[m][j], py0), xytext=(0, -8),
                            ha='center', va='top', **lab_kw)

            # Latitude labels along the LEFT (x=px0) and RIGHT (x=px1) edges
            lon_s = np.linspace(EXTENT_LON_MIN - 3, EXTENT_LON_MAX + 3, 600)
            for la in lat_ticks:
                p = proj.transform_points(pc, lon_s, np.full_like(lon_s, la))
                x, y = p[:, 0], p[:, 1]
                m = np.isfinite(x) & np.isfinite(y) & (y >= py0 - ytol) & (y <= py1 + ytol)
                if not m.any():
                    continue
                jl = np.argmin(np.abs(x[m] - px0))
                ax.annotate(_lat_txt(la), (px0, y[m][jl]), xytext=(-7, 0),
                            ha='right', va='center', **lab_kw)
                jr = np.argmin(np.abs(x[m] - px1))
                ax.annotate(_lat_txt(la), (px1, y[m][jr]), xytext=(7, 0),
                            ha='left', va='center', **lab_kw)

            # --- INVEST CIRCLES (JTWC LOW/MEDIUM/HIGH style) ---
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

            # --- ACTIVE STORMS (Tropycal, west_pacific) ---
            active_storms = []
            try:
                rt = realtime_obj.Realtime(jtwc=True)   # <-- WITHOUT jtwc=True the
                # realtime feed only loads NHC (Atlantic/E-Pac) storms, so the
                # west_pacific list is ALWAYS empty and no WPac badge ever plots.
                active_storms = rt.list_active_storms(basin='west_pacific')
            except Exception as e:
                logging.error(f"Tropycal active-storm fetch failed: {e}")

            for storm_id in active_storms:
                try:
                    storm = rt.get_storm(storm_id)

                    # --- INVEST GUARD ---------------------------------------------------
                    # The ABPW text product already owns invests (drawn above as the
                    # LOW/MEDIUM/HIGH rings). Tropycal's realtime list ALSO returns
                    # invests, with a NaN vmax -> which previously classified as a
                    # phantom "typhoon" and double-plotted the same system at a stale
                    # position. So skip anything Tropycal flags as an invest, or whose
                    # ATCF number is in the 90-99 invest range (e.g. 96W). Numbered,
                    # warned cyclones (01W..89W, incl. TD 09W) fall through and plot.
                    atcf_id = str(getattr(storm, 'id', storm_id) or storm_id)
                    num_m = re.match(r'[A-Za-z]{2}(\d{2})\d{4}', atcf_id)
                    storm_num = int(num_m.group(1)) if num_m else None
                    is_invest = bool(getattr(storm, 'invest', False)) or (storm_num is not None and storm_num >= 90)
                    if is_invest:
                        logging.info(f"{storm_id}: invest (id={atcf_id}); handled by ABPW rings, skipping Tropycal marker.")
                        continue

                    # Use the last FINITE fix, not a bare [-1] which is frequently a
                    # NaN placeholder on the realtime feed (that NaN is what made a
                    # just-upgraded invest render as a typhoon with no label).
                    lat = _last_finite(getattr(storm, 'lat', None))
                    lon = _last_finite(getattr(storm, 'lon', None))
                    vmax = _last_finite(getattr(storm, 'vmax', None))
                    name = getattr(storm, 'name', None) or storm_id
                    # A bare TD often comes back as INVEST/UNNAMED/a spelled-out
                    # number; prefer a clean "09W"-style tag built from the ATCF id
                    # (e.g. WP092026 -> 09W) so the label reads like the JTWC product.
                    if not name or str(name).upper() in ('INVEST', 'NONE', 'UNNAMED', 'NAMELESS'):
                        m = re.match(r'([A-Za-z]{2})(\d{2})\d{4}', atcf_id)
                        if m:
                            basin_tag = {'WP': 'W', 'IO': 'W', 'SH': 'S', 'EP': 'E', 'CP': 'C', 'AL': 'L'}.get(m.group(1).upper(), 'W')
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

                    _, cat_name = category_label(vmax)
                    logging.info(f"active storm {storm_id}: name={name} lat={lat:.1f} "
                                 f"lon={lon:.1f} vmax={vmax} -> {cat_name}")

                    if not is_within_extent(lon, lat):
                        continue

                    # --- ICON (independent of the label) ---
                    tc_type, _ = category_label(vmax)
                    icon_path = resolve_icon(tc_type)
                    plotted_icon = False
                    if os.path.exists(icon_path):
                        try:
                            arr_i = mpimg.imread(icon_path)
                            xy = proj.transform_point(lon, lat, ccrs.PlateCarree())
                            if not any(np.isnan(xy)):
                                ab = AnnotationBbox(OffsetImage(arr_i, zoom=0.05), xy, xycoords='data',
                                                    frameon=False, box_alignment=(0.5, 0.5), pad=0, zorder=10)
                                ax.add_artist(ab)
                                plotted_icon = True
                        except Exception as e:
                            logging.warning(f"Icon plot failed for {storm_id}: {e}")
                    if not plotted_icon:
                        color, marker = get_category_color(vmax)
                        ax.scatter(lon, lat, color=color, marker=marker, s=250, edgecolors='black',
                                   linewidths=1.5, transform=ccrs.PlateCarree(), zorder=10)

                    # --- LABEL (independent of the icon; guarded so a missing wind
                    # never suppresses the whole marker like int(NaN) used to) ---
                    try:
                        if vmax is not None and np.isfinite(vmax):
                            label = f"{name}\n{int(round(vmax))} kt"
                        else:
                            label = f"{name}"
                        ax.text(lon, lat - 1.8, label, color='white',
                                fontweight='bold', ha='center', path_effects=text_outline,
                                transform=ccrs.PlateCarree(), zorder=11)
                    except Exception as e:
                        logging.warning(f"Label draw failed for {storm_id}: {e}")
                except Exception as e:
                    logging.error(f"Could not plot storm {storm_id}: {e}")

            # --- "NO SUSPECT AREAS" note (mirrors the JTWC graphic) ---
            if len(disturbances) == 0 and len(active_storms) == 0:
                ax.text(0.5, 0.5, 'NO SUSPECT AREAS (ABPW)', transform=ax.transAxes, fontsize=18,
                        ha='center', va='center', fontweight='bold', color='white',
                        zorder=10, path_effects=text_outline)

            # --- TOP BAND: title plate (left), legend (mid-right), FROSTBYTE
            # banner (far right) all sharing one bottom baseline ---
            now = datetime.now()
            now_utc = datetime.now(timezone.utc)
            title_main = 'Tropical Weather Outlook — Western North Pacific\nJoint Typhoon Warning Center basin (ABPW)'
            if issue_stamp:
                valid_str = (f"ABPW10 valid {issue_stamp[:2]}/{issue_stamp[2:]}Z   |   "
                             f"Plotted {now_utc.strftime('%d/%H%MZ')} ({now.strftime('%I:%M %p %a %b %d %Y')})")
            else:
                valid_str = (f"Plotted {now_utc.strftime('%d/%H%MZ')} "
                             f"({now.strftime('%I:%M %p %a %b %d %Y')})")

            map_top = ax_y0 + ax_h
            band_bottom = map_top + 0.012          # common baseline for all three boxes
            right_edge = ax_x0 + ax_w              # align badge to the map's right edge

            # FROSTBYTE emblem badge (right edge flush with the map). Falls back to
            # the drawn gradient banner if the emblem can't be rasterized.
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

            # Title plate (left), bottom-aligned
            plate_h, plate_w = 0.122, 0.46
            plate_x = ax_x0 - 0.006
            plate_cy = band_bottom + plate_h / 2
            fig.add_artist(FancyBboxPatch((plate_x, band_bottom), plate_w, plate_h,
                           boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                           facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT, linewidth=2.0,
                           zorder=8, mutation_aspect=0.5))
            fig.text(ax_x0 + 0.005, plate_cy + 0.026, title_main, fontsize=14, fontweight='bold',
                     color='white', va='center', ha='left', path_effects=text_outline, zorder=9)
            fig.text(ax_x0 + 0.005, plate_cy - 0.034, valid_str, fontsize=11.5, fontweight='bold',
                     color=GLASS_ACCENT, va='center', ha='left', path_effects=text_outline, zorder=9)

            # --- LEGEND (mid-right), bottom-aligned with the band, taller spacing ---
            td_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=resolve_icon('tropical_depression'))
            ts_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=resolve_icon('tropical_storm'))
            ty_handle = plt.Line2D([0], [0], marker='none', linestyle='none', label=resolve_icon('typhoon'))
            legend_labels = {td_handle: 'Tropical Depression', ts_handle: 'Tropical Storm', ty_handle: 'Typhoon'}
            handler_map = {td_handle: ImageHandler(), ts_handle: ImageHandler(), ty_handle: ImageHandler()}

            legend_elements = [
                plt.Line2D([0], [0], marker='o', color='none', markeredgecolor='yellow',
                           markerfacecolor='none', markeredgewidth=2, markersize=9,
                           label='LOW: formation unlikely (24h)'),
                plt.Line2D([0], [0], marker='o', color='none', markeredgecolor='orange',
                           markerfacecolor='none', markeredgewidth=2, markersize=9,
                           label='MEDIUM: likely, beyond 24h'),
                plt.Line2D([0], [0], marker='o', color='none', markeredgecolor='red',
                           markerfacecolor='none', markeredgewidth=2, markersize=9,
                           label='HIGH: likely within 24h (TCFA)'),
                td_handle, ts_handle, ty_handle,
            ]
            leg = ax.legend(handles=legend_elements,
                            labels=[h.get_label() if h not in legend_labels else legend_labels[h] for h in legend_elements],
                            handler_map=handler_map, loc='lower right',
                            bbox_to_anchor=(badge_left - 0.012, band_bottom), bbox_transform=fig.transFigure,
                            fontsize=8, facecolor=GLASS_FILL, framealpha=0.82, edgecolor=GLASS_ACCENT,
                            fancybox=True, labelspacing=0.6, borderpad=0.8, handletextpad=0.5,
                            handlelength=1.4, handleheight=1.4)
            leg.get_frame().set_linewidth(1.6)
            legend_outline = [patheffects.Stroke(linewidth=1.2, foreground='black'), patheffects.Normal()]
            for t in leg.get_texts():
                t.set_color('white'); t.set_fontweight('bold'); t.set_path_effects(legend_outline)

            # --- SAVE ---
            out_dir2, out_file = os.path.split(output_path)
            base_name, ext = os.path.splitext(out_file)
            if not ext:
                ext = ".png"
            timestamp = now_utc.strftime("%Y_%m_%d_%H%MZ")
            final_output_path = os.path.join(out_dir2, f"{base_name}_{timestamp}{ext}")
            plt.savefig(final_output_path, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
            plt.close()
            print(f"✅ Generated {final_output_path}")

        except Exception as e:
            logging.error(f"Error processing WPac outlook: {e}")
            raise e


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', force=True, stream=sys.stdout)
    output = sys.argv[1] if len(sys.argv) > 1 else "wpac_tropical_outlook.png"
    try:
        asyncio.run(tropical_outlook_WPAC(output))
    except Exception as e:
        logging.error(f"The script hit an unexpected error and stopped: {e}")
        sys.exit(1)
