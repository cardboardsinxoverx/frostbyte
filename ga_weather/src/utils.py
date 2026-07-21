import logging
import json
import pickle
import time
import re
import numpy as np
from pathlib import Path
from datetime import datetime, timezone
from astral import LocationInfo
from astral.sun import sun
from ..config import CACHE_DIR

# ==========================================
# 1. LOGGING SETUP
# ==========================================
def setup_logging():
    """Configures the standard logging format."""
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%H:%M:%S'
    )
    return logging.getLogger("ga_wx")

logger = logging.getLogger("ga_wx")

# ==========================================
# 2. CACHING UTILITIES
# ==========================================
def is_cache_valid(filepath: Path, max_age_seconds: int) -> bool:
    """Checks if a cached file exists and is not stale."""
    if not filepath.exists():
        return False
    try:
        file_mod_time = filepath.stat().st_mtime
        age_seconds = time.time() - file_mod_time
        return age_seconds < max_age_seconds
    except Exception:
        return False

def load_json_cache(filename: str, max_age_seconds: int):
    """Loads JSON data if cache is valid."""
    path = CACHE_DIR / filename
    if is_cache_valid(path, max_age_seconds):
        try:
            with open(path, 'r') as f:
                return json.load(f)
        except Exception:
            pass
    return None

def save_json_cache(filename: str, data):
    """Saves data to a JSON cache file."""
    try:
        with open(CACHE_DIR / filename, 'w') as f:
            json.dump(data, f)
    except Exception as e:
        logger.warning(f"Failed to save JSON cache: {e}")

def load_pickle_cache(filename: str, max_age_seconds: int):
    """Loads pickled data if cache is valid."""
    path = CACHE_DIR / filename
    if is_cache_valid(path, max_age_seconds):
        try:
            with open(path, 'rb') as f:
                return pickle.load(f)
        except Exception:
            pass
    return None

def save_pickle_cache(filename: str, data):
    """Saves data to a pickle cache file."""
    try:
        with open(CACHE_DIR / filename, 'wb') as f:
            pickle.dump(data, f)
    except Exception as e:
        logger.warning(f"Failed to save pickle cache: {e}")

# ==========================================
# 3. METEOROLOGICAL MATH
# ==========================================
def calculate_feels_like(temp_f, dew_f, wind_speed_kts):
    """Calculates Heat Index or Wind Chill based on NWS formulas."""
    if temp_f is None:
        return None, None
    
    wind_mph = wind_speed_kts * 1.15 if wind_speed_kts else 0
    
    # 1. Wind Chill (Temp < 50F, Wind > 3mph)
    if temp_f < 50 and wind_mph > 3:
        wc = 35.74 + (0.6215 * temp_f) - (35.75 * (wind_mph ** 0.16)) + (0.4275 * temp_f * (wind_mph ** 0.16))
        return "WC", int(wc)
        
    # 2. Heat Index (Temp >= 80F)
    if temp_f >= 80 and dew_f is not None:
        # Convert to Celsius for RH Calc
        t_c = (temp_f - 32) * 5/9
        d_c = (dew_f - 32) * 5/9
        
        # Calculate Relative Humidity
        es = 6.112 * np.exp(17.67 * t_c / (t_c + 243.5))
        e = 6.112 * np.exp(17.67 * d_c / (d_c + 243.5))
        rh = (e / es) * 100
        
        if rh > 40:
            hi_val = -42.379 + 2.04901523*temp_f + 10.14333127*rh \
                     - 0.22475541*temp_f*rh - 0.00683783*temp_f*temp_f \
                     - 0.05481717*rh*rh + 0.00122874*temp_f*temp_f*rh \
                     + 0.00085282*temp_f*rh*rh - 0.00000199*temp_f*temp_f*rh*rh
            
            if hi_val > temp_f:
                return "HI", int(hi_val)

    return None, None

def calc_marine_physics(water_temp_k, water_u, water_v, air_temp_f, wind_speed_kts):
    """
    Calculates Ocean Vorticity and converts Water Temp to Celsius.
    """
    # 1. Vorticity = dv/dx - du/dy
    # np.gradient returns [gradient_y, gradient_x]
    grad_v = np.gradient(water_v)
    dv_dx = grad_v[1] 
    
    grad_u = np.gradient(water_u)
    du_dy = grad_u[0]
    
    vorticity = dv_dx - du_dy
    
    # 2. Convert Water to Celsius
    water_c = water_temp_k - 273.15
    
    return vorticity, water_c

# ==========================================
# 4. METAR PARSING LOGIC
# ==========================================
def get_flight_category(metar_str):
    """Determines VFR/IFR status based on visibility and ceiling."""
    if not metar_str:
        return "N/A"
    
    # Parse Visibility
    vis_val = 10.0
    vis_match = re.search(r'\b(\d+(?:/\d+)?|M1/4)SM', metar_str)
    if vis_match:
        val_str = vis_match.group(1)
        if '/' in val_str:
            n, d = val_str.split('/')
            vis_val = float(n) / float(d)
        elif val_str == 'M1/4':
            vis_val = 0.25
        else:
            try:
                vis_val = float(val_str)
            except:
                pass

    # Parse Ceiling
    ceil_val = 12000
    clouds = re.findall(r'(BKN|OVC|VV)(\d{3})', metar_str)
    if clouds:
        heights = [int(c[1]) * 100 for c in clouds]
        ceil_val = min(heights)
    elif 'CLR' in metar_str or 'SKC' in metar_str:
        ceil_val = 12000
    
    # Determine Category
    if vis_val < 1 or ceil_val < 500:
        return "LIFR"
    elif vis_val < 3 or ceil_val < 1000:
        return "IFR"
    elif vis_val <= 5 or ceil_val <= 3000:
        return "MVFR"
    else:
        return "VFR"

def get_pressure_trend(metar_text):
    """Parses 3-hour pressure trend symbol (e.g., 50012)."""
    if not metar_text:
        return ""
    
    remarks = metar_text.split('RMK')[1] if 'RMK' in metar_text else ""
    match = re.search(r'\b5([0-8])(\d{3})\b', remarks)
    
    if match:
        char = int(match.group(1))
        if 0 <= char <= 3:
            return "↗" # Rising
        elif char == 4:
            return "→" # Steady
        elif 5 <= char <= 8:
            return "↘" # Falling
            
    return ""

def extract_cloud_info(metar):
    """Returns cloud layers as a dictionary."""
    levels = {"low": [], "mid": [], "high": [], "vertical_visibility": None}
    if not metar:
        return levels
    
    main_body = metar.split('RMK')[0]
    matches = re.findall(r'(FEW|SCT|BKN|OVC)(\d{3})|VV(\d{3})', main_body)
    
    for m in matches:
        # Cloud Layers (FEW/SCT/BKN/OVC)
        if m[0] and m[1]:
            alt = int(m[1]) * 100
            if alt <= 6500:
                levels["low"].append((m[0], alt))
            elif alt <= 20000:
                levels["mid"].append((m[0], alt))
            else:
                levels["high"].append((m[0], alt))
        
        # Vertical Visibility (VV)
        if m[2]:
            levels["vertical_visibility"] = int(m[2]) * 100
            
    return levels

def extract_weather_phenomena(metar):
    """Returns raw weather codes (TSRA, BR, etc)."""
    if not metar:
        return []
    
    main_body = metar.split('RMK')[0]
    pattern = re.compile(r'^(-|\+|VC)?(TS|SH|FZ|DR|BL|MI|BC|PR)?(DZ|RA|SN|SG|IC|PL|GR|GS|UP)?(BR|FG|FU|VA|DU|SA|HZ|PY)?(PO|SQ|FC|SS|DS)?$')
    
    codes = []
    parts = main_body.split()
    
    for part in parts:
        clean = part.rstrip('$')
        
        # Skip known non-weather tokens
        if re.match(r'^K[A-Z0-9]{3}$', clean): continue
        if re.match(r'^(FEW|SCT|BKN|OVC|VV)\d{3}$', clean): continue
        if re.match(r'^\d{5}KT$', clean): continue
        
        # Check against regex
        if pattern.match(clean):
            # Filter empty matches like '+', '-', 'VC', 'AUTO'
            if clean not in ['-', '+', 'VC', 'AUTO']:
                codes.append(clean)
                
    return codes

def map_metar_weather_to_condition(weather_codes, cloud_layers, is_day):
    """Maps codes to readable condition string."""
    raw = " ".join(weather_codes)
    
    # Priority 1: Severe / Winter
    if 'FC' in raw or '+FC' in raw: return 'Tornado'
    if 'GR' in raw or 'GS' in raw: return 'Hail'
    if 'PL' in raw or 'IC' in raw: return 'Ice Pellets'
    if 'FZRA' in raw or 'ZR' in raw: return 'Freezing Rain'
    
    # Priority 2: Mix / Snow
    if 'SN' in raw and 'RA' in raw: return 'Wintry Mix'
    if 'SN' in raw or 'SG' in raw: return 'Snow'
    
    # Priority 3: Thunderstorms
    if 'TS' in raw:
        if '+TS' in raw: return 'Severe Storms'
        return 'Storms'
        
    # Priority 4: Rain
    if 'RA' in raw or 'SHRA' in raw:
        if '+RA' in raw: return 'Heavy Rain'
        return 'Rain'
        
    # Priority 5: Obscuration
    if any(x in raw for x in ['FG', 'BR', 'HZ', 'FU']): return 'Fog'
    
    # Priority 6: Clouds
    if any(c == 'OVC' for c, _ in cloud_layers): return 'Overcast'
    if any(c == 'BKN' for c, _ in cloud_layers): return 'Cloudy'
    
    valid_layers = [c for c, _ in cloud_layers if c in ['FEW', 'SCT']]
    
    # Two layers of SCT/FEW usually means Partly Cloudy
    if len(valid_layers) >= 2:
        return 'Partly Cloudy (Sun)' if is_day else 'Partly Cloudy (Moon)'
    
    # Single layer of SCT usually means Partly Cloudy
    if len(valid_layers) == 1 and valid_layers[0] == 'SCT':
        return 'Partly Cloudy (Sun)' if is_day else 'Partly Cloudy (Moon)'
    
    # Default
    return 'Sunny' if is_day else 'Moonlight'

def is_daytime(lat, lon):
    """
    Determines if it is currently daytime at the given lat/lon.
    Uses 'astral' library with strict UTC comparisons to fix 1AM bugs.
    """
    try:
        # Create a location object
        loc = LocationInfo(latitude=lat, longitude=lon)
        
        # Get sun times for TODAY (UTC)
        now_utc = datetime.now(timezone.utc)
        s = sun(loc.observer, date=now_utc.date())
        
        # Check if NOW is between Sunrise and Sunset
        return s['sunrise'] < now_utc < s['sunset']
        
    except Exception:
        # Fallback: Day is roughly 11z to 23z in Georgia
        h = datetime.now(timezone.utc).hour
        return 11 <= h <= 23