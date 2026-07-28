import matplotlib
# Force Agg backend
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from matplotlib.path import Path
from matplotlib.collections import LineCollection
import matplotlib.patches as patches
from matplotlib.ticker import MaxNLocator
import numpy as np
import requests
import io
import os
import textwrap
import math
import re
import random
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import qrcode
from astral import LocationInfo
from astral.sun import sun
from scipy.interpolate import make_interp_spline

# ==========================================
# CONFIGURATION & CONSTANTS
# ==========================================

FIG_BG_COLOR = '#121212'
PANEL_BG_COLOR = '#1e1e1e' 
TODAY_BG_COLOR = '#222222'
ACCENT_CYAN = '#00E5FF'
ACCENT_GREEN = '#7FFF00'
ACCENT_RED = '#FF4500'
ACCENT_BLUE = '#00BFFF'

# --- FrostByte portable paths (auto-added) ---
import sys as _sys
_fb_root = os.environ.get('FROSTBYTE_HOME') or os.path.dirname(os.path.abspath(__file__))
while not os.path.isfile(os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != os.path.dirname(_fb_root):
    _fb_root = os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
# --- end FrostByte paths ---

# FrostByte anti-tamper background. Guarded so a missing module never takes
# a poster render down. (No in-panel ghost emblem here — the header carries
# the opaque FrostByte icon instead.)
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

# astro.py's photoreal moon renderer (ephem-driven, textured disc + bloom) —
# replaces the flat wedge icon. Guarded: missing astro/ephem falls back to
# the legacy create_moon_icon wedges.
try:
    import astro as _astro
    import ephem as _ephem
except Exception:
    _astro = _ephem = None

ICON_DIR = os.path.join(fb_paths.ICONS_DIR, "new icons")
LOGO_PATH = os.path.join(ICON_DIR, "frostbyte_metoc_icon.png")

# City 7-day poster presets. The whole renderer reads the module globals set by
# _apply_city(), so 7dayjax.py can run this engine with a different preset.
# The city catalog lives in fb_cities so that adding a city is ONE dict entry
# instead of edits here, a new launcher file, and two more in the GUI. The
# literal below is a fallback only — it keeps this engine runnable if it is ever
# copied somewhere without the rest of the project, and is deliberately not the
# place to add cities (fb_cities.validate() cannot check what it cannot see).
try:
    import fb_cities as _fb_cities
    CITIES = {k: _fb_cities.preset(k) for k in _fb_cities.CITIES}
except Exception:                                     # noqa: BLE001
    CITIES = {
        "rome": {"title": "ROME, GA", "station": "KRMG",
                 "lat": "34.2570", "lon": "-85.1647",
                 "loc": "Rome", "region": "Georgia", "tz": "US/Eastern"},
        "jax":  {"title": "JACKSONVILLE, FL", "station": "KJAX",
                 "lat": "30.4941", "lon": "-81.6879",
                 "loc": "Jacksonville", "region": "Florida", "tz": "US/Eastern"},
        "biloxi": {"title": "BILOXI, MS", "station": "KBIX",
                   "lat": "30.3960", "lon": "-88.8853",
                   "loc": "Biloxi", "region": "Mississippi", "tz": "US/Central"},
        "atlanta": {"title": "ATLANTA, GA", "station": "KATL",
                    "lat": "33.7490", "lon": "-84.3880",
                    "loc": "Atlanta", "region": "Georgia", "tz": "US/Eastern"},
        "savannah": {"title": "SAVANNAH, GA", "station": "KSAV",
                     "lat": "32.0809", "lon": "-81.0912",
                     "loc": "Savannah", "region": "Georgia", "tz": "US/Eastern"},
    }


def _apply_city(key):
    global CITY_KEY, CITY_TITLE, STATION_ID, LAT, LON, LOC_NAME, REGION_NAME, TZ_NAME
    cfg = CITIES[key]
    CITY_KEY = key
    CITY_TITLE = cfg["title"]
    STATION_ID = cfg["station"]
    LAT = cfg["lat"]
    LON = cfg["lon"]
    LOC_NAME = cfg["loc"]
    REGION_NAME = cfg["region"]
    TZ_NAME = cfg["tz"]


_apply_city("rome")

# --discussion flags, read in __main__. Defined at module level so importing
# this engine (city_discussion reuses its fetchers) can never NameError inside
# draw_full_graphic.
want_discussion = False
discussion_card = "both"

WIND_DIRS = {
    "N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5,
    "E": 90, "ESE": 112.5, "SE": 135, "SSE": 157.5,
    "S": 180, "SSW": 202.5, "SW": 225, "WSW": 247.5,
    "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5
}

# ==========================================
# PART 1: GRAPHICS ENGINES
# ==========================================

def get_font(size):
    options = ["DejaVuSans-Bold.ttf", "arialbd.ttf", "FreeSansBold.ttf", "LiberationSans-Bold.ttf"]
    for font_name in options:
        try:
            return ImageFont.truetype(font_name, size)
        except OSError:
            continue
    return ImageFont.load_default()

def create_ice_gloss_header():
    # FrostByte ice-glass gloss: deep navy edges, frosted cyan highlight band
    # (kept below full white so the QR + white text stay readable on it).
    height, width = 256, 1
    stops = [(0.0, (0.04,0.07,0.13)), (0.3, (0.10,0.19,0.32)), (0.5, (0.42,0.66,0.86)), (0.7, (0.10,0.19,0.32)), (1.0, (0.04,0.07,0.13))]
    gradient = np.zeros((height, width, 3))
    y_points = np.linspace(0, 1, height)
    for i in range(len(stops) - 1):
        pos1, c1 = stops[i]
        pos2, c2 = stops[i+1]
        mask = (y_points >= pos1) & (y_points <= pos2)
        local_t = (y_points[mask] - pos1) / (pos2 - pos1)
        for ch in range(3):
            gradient[mask, 0, ch] = c1[ch] * (1 - local_t) + c2[ch] * local_t
    return np.transpose(gradient, (1, 0, 2))

def create_glass_panel():
    h, w = 150, 400
    arr = np.zeros((h, w, 4))
    arr[:, :, 0:3] = 1.0 
    arr[:, :, 3] = 0.12  
    noise = np.random.normal(0, 0.05, (h, w))
    arr[:, :, 3] = np.clip(arr[:, :, 3] + noise, 0.05, 0.25)
    return arr

def create_frosted_overlay():
    h, w = 150, 400
    arr = np.zeros((h, w, 4))
    arr[:, :, 0:3] = 0.9 
    arr[:, :, 3] = 0.3    
    noise = np.random.normal(0, 0.1, (h, w))
    arr[:, :, 3] = np.clip(arr[:, :, 3] + noise, 0.1, 0.5)
    return arr

def create_gradient_text_image(text, size, gradient_type='hot'):
    font_size = int(size * 3) 
    font = get_font(font_size)
    stroke_w = 8 
    
    dummy = Image.new("RGBA", (1,1))
    draw_dummy = ImageDraw.Draw(dummy)
    
    bbox = draw_dummy.textbbox((0,0), text, font=font, stroke_width=stroke_w, align='center')
    w = int((bbox[2]-bbox[0]) + 60)
    h = int((bbox[3]-bbox[1]) + 60)
    
    if w <= 0 or h <= 0: return None
    
    txt_x = (w - (bbox[2]-bbox[0])) / 2 - bbox[0]
    txt_y = (h - (bbox[3]-bbox[1])) / 2 - bbox[1]

    shadow = Image.new("RGBA", (w, h), (0,0,0,0))
    draw_shadow = ImageDraw.Draw(shadow)
    draw_shadow.text((txt_x + 10, txt_y + 10), text, fill="black", font=font, stroke_width=stroke_w, stroke_fill="black", align='center')
    shadow = shadow.filter(ImageFilter.GaussianBlur(5))

    outline = Image.new("RGBA", (w, h), (0,0,0,0))
    draw_outline = ImageDraw.Draw(outline)
    draw_outline.text((txt_x, txt_y), text, fill="black", font=font, stroke_width=stroke_w, stroke_fill="black", align='center')

    grad = Image.new("RGBA", (w, h))
    draw_grad = ImageDraw.Draw(grad)
    
    if gradient_type == 'hot': c_top, c_bot = (255, 69, 0), (255, 215, 0)
    elif gradient_type == 'cold': c_top, c_bot = (0, 0, 139), (0, 255, 255)
    elif gradient_type == 'green': c_top, c_bot = (127, 255, 0), (0, 100, 0)
    elif gradient_type == 'ice': c_top, c_bot = (224, 255, 255), (0, 145, 255)
    elif gradient_type == 'white': c_top, c_bot = (255, 255, 255), (180, 180, 180)
    else: c_top, c_bot = (80, 80, 80), (255, 255, 255)

    for y in range(h):
        t = y / h
        r = int(c_top[0] * (1-t) + c_bot[0] * t)
        g = int(c_top[1] * (1-t) + c_bot[1] * t)
        b = int(c_top[2] * (1-t) + c_bot[2] * t)
        draw_grad.line([(0, y), (w, y)], fill=(r,g,b), width=1)

    mask = Image.new("L", (w, h), 0)
    draw_mask = ImageDraw.Draw(mask)
    draw_mask.text((txt_x, txt_y), text, fill=255, font=font, align='center')
    
    grad_text = Image.new("RGBA", (w, h), (0,0,0,0))
    grad_text.paste(grad, (0,0), mask=mask)
    
    combined = Image.alpha_composite(shadow, outline)
    final = Image.alpha_composite(combined, grad_text)
    
    return np.array(final) / 255.0

# ==========================================
# PART 2: ICONS & GRAPHICS
# ==========================================

def create_base_fig(size=(1,1)):
    fig, ax = plt.subplots(figsize=size, dpi=100)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.set_axis_off()
    return fig, ax

def render_fig_to_numpy(fig):
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    plt.close(fig)
    buf.seek(0)
    return plt.imread(buf)

def create_pop_badge(pop_val, holographic=False):
    fig, ax = create_base_fig()
    path_data = [
        (Path.MOVETO, [0.50, 0.98]),
        (Path.CURVE4, [0.42, 0.75, 0.12, 0.55, 0.12, 0.35]),
        (Path.CURVE4, [0.12, 0.05, 0.88, 0.05, 0.88, 0.35]),
        (Path.CURVE4, [0.88, 0.55, 0.58, 0.75, 0.50, 0.98]),
    ]
    verts = []; codes = []
    for cmd, coords in path_data:
        points = list(zip(coords[0::2], coords[1::2]))
        verts.extend(points); codes.extend([cmd] * len(points))
    path = Path(verts, codes)
    
    patch = patches.PathPatch(path, facecolor='#00BFFF', edgecolor='black', lw=4, zorder=1)
    ax.add_patch(patch)

    if holographic and pop_val > 60:
        for i in range(5):
            s = 0.8 - (i*0.1)
            shim = mpatches.Circle((0.5, 0.35), s/2, color=['#ff00ff', '#00ffff', '#ffff00'][i%3], alpha=0.15, zorder=1+i*0.1)
            patch.set_clip_path(path, transform=patch.get_transform()) 
            ax.add_patch(shim)
        ax.add_patch(mpatches.Rectangle((0.48, 0.4), 0.04, 0.3, color='white', alpha=0.6, angle=20, zorder=2))

    ax.text(0.5, 0.28, f"{int(pop_val)}%", color='white', fontsize=20, fontweight='bold', 
            ha='center', va='center', zorder=3, 
            path_effects=[pe.withStroke(linewidth=4, foreground='black')])
            
    return render_fig_to_numpy(fig)

def create_uv_badge(uv_index):
    if uv_index < 0.5: return None
    uv_idx = int(round(uv_index))
    colors = {2: "#00ff00", 5: "#ffff00", 7: "#ff8000", 10: "#ff0000", 100: "#990099"}
    col = "#990099"
    for lim, c in sorted(colors.items()):
        if uv_idx <= lim: col = c; break
    fig, ax = create_base_fig(size=(0.8,0.8))
    ax.add_patch(mpatches.Circle((0.5,0.5), 0.4, color=col, ec='white', lw=2))
    ax.text(0.5,0.5, str(uv_idx), color='black', fontsize=40, fontweight='bold', ha='center', va='center')
    ax.text(0.5,0.8, "UV", color='black', fontsize=12, fontweight='bold', ha='center', va='center')
    return render_fig_to_numpy(fig)

def create_3d_wind_arrow(direction_deg):
    fig, ax = plt.subplots(figsize=(1,1), dpi=120)
    ax.set_xlim(0,1); ax.set_ylim(0,1); ax.axis('off')
    ax.add_patch(mpatches.Rectangle((0.45, 0.1), 0.1, 0.6, color='white', ec='#333', lw=1))
    ax.add_patch(mpatches.Polygon([[0.5,0.9],[0.25,0.6],[0.75,0.6]], color='white', ec='#333', lw=1))
    ax.add_patch(mpatches.Rectangle((0.47, 0.12), 0.04, 0.55, color='#ffffff88'))
    img = render_fig_to_numpy(fig)
    pil = Image.fromarray((img*255).astype('uint8'))
    rotated = pil.rotate(-direction_deg, resample=Image.BICUBIC, expand=False)
    return np.array(rotated)/255.0

def create_moon_icon(phase):
    fig, ax = create_base_fig()
    ax.add_patch(mpatches.Circle((0.5, 0.5), 0.45, color='#333333'))
    if phase == "full": ax.add_patch(mpatches.Circle((0.5, 0.5), 0.45, color='#FFFFDD'))
    elif phase == "first_quarter": ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 270, 90, color='#FFFFDD'))
    elif phase == "third_quarter": ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 90, 270, color='#FFFFDD'))
    elif phase == "waxing_crescent": 
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 270, 90, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#333333'))
    elif phase == "waning_crescent":
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 90, 270, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#333333'))
    elif phase == "waxing_gibbous":
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 270, 90, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#FFFFDD'))
    elif phase == "waning_gibbous":
        ax.add_patch(mpatches.Wedge((0.5, 0.5), 0.45, 90, 270, color='#FFFFDD'))
        ax.add_patch(mpatches.Ellipse((0.5, 0.5), 0.60, 0.90, color='#FFFFDD'))
    return render_fig_to_numpy(fig)

def remove_background(img):
    try:
        img = img.convert("RGBA")
        datas = img.getdata()
        bg_color = datas[0]
        new_data = []
        tolerance = 40 
        for item in datas:
            diff = sum([abs(item[i] - bg_color[i]) for i in range(3)])
            if diff < tolerance: new_data.append((255, 255, 255, 0)) 
            else: new_data.append(item)
        img.putdata(new_data)
        return img
    except: return img

def load_icon_file(filename):
    candidates = [filename]
    if not filename.endswith(".png") and not filename.endswith(".jpg"):
        candidates.append(filename + ".png"); candidates.append(filename + ".jpg")
    base = os.path.splitext(filename)[0]
    candidates.append(base + ".jpg"); candidates.append(base + ".png")

    for f in candidates:
        path = os.path.join(ICON_DIR, f)
        if os.path.exists(path):
            try:
                pil_img = Image.open(path)
                if f.endswith(".jpg") or "prain" in f or "mrain" in f:
                    pil_img = remove_background(pil_img)
                return np.array(pil_img.convert("RGBA")) / 255.0
            except: pass
    return None

def create_split_icon(img_left, img_right):
    if img_left is None or img_right is None: return img_left if img_left is not None else img_right
    rows, cols, ch = img_left.shape
    def place_icon(img, corner):
        pil_img = Image.fromarray((img * 255).astype(np.uint8))
        new_size = (int(cols * 0.55), int(rows * 0.55))
        pil_img = pil_img.resize(new_size, Image.LANCZOS)
        layer = Image.new("RGBA", (cols, rows), (0,0,0,0))
        if corner == 'top_left': layer.paste(pil_img, (2, 2))
        else: layer.paste(pil_img, (cols - new_size[0] - 2, rows - new_size[1] - 2))
        return np.array(layer) / 255.0
    left_layer = place_icon(img_left, 'top_left')
    right_layer = place_icon(img_right, 'bottom_right')
    combined = left_layer + right_layer
    y, x = np.ogrid[:rows, :cols]
    center_diag = (cols + rows) / 2.0
    dist_from_diag = np.abs((x + y) - center_diag)
    is_outline = dist_from_diag < 5.0; is_line = dist_from_diag < 3.0
    combined[is_outline, 0:3] = 0.0; combined[is_outline, 3] = 1.0
    combined[is_line, 0:3] = 1.0; combined[is_line, 3] = 1.0
    return combined

def _get_single_icon_name(text, is_day=True, pop=0):
    t = text.lower()
    if not t or "unknown" in t or t == "up" or " n/a" in t: return "na@2x.png"
    if "rain" in t and "snow" in t and "sleet" not in t and "freezing" not in t: return "rainandsnow@2x.png" if is_day else "rainandsnown@2x.png"
    if "sleet" in t and "snow" in t: return "sleetsnow@2x.png" if is_day else "sleetsnown@2x.png"
    if "freezing" in t and "drizzle" in t: return "fdrizzle@2x.png" if is_day else "fdrizzlen@2x.png"
    if "wintry" in t or "mix" in t or ("rain" in t and "sleet" in t): return "wintrymix@2x.png" if is_day else "wintrymixn@2x.png"
    if "snow" in t and "shower" in t:
        if pop < 25: return "pcloudys@2x.png" if is_day else "pcloudysn@2x.png"
        elif pop < 55: return "mcloudys@2x.png" if is_day else "mcloudysn@2x.png"
        else: return "snowshowers@2x.png" if is_day else "snowshowersn@2x.png"
    if "flurries" in t:
        if pop < 25: return "pcloudysf@2x.png" if is_day else "pcloudysfn@2x.png"
        elif pop < 55: return "mcloudysf@2x.png" if is_day else "mcloudysfn@2x.png"
        else: return "flurries@2x.png" if is_day else "flurriesn@2x.png"
    if "snow" in t:
        if pop < 25: return "pcloudys@2x.png" if is_day else "pcloudysn@2x.png"
        elif pop < 55: return "mcloudys@2x.png" if is_day else "mcloudysn@2x.png"
        else: return "snow@2x.png" if is_day else "snown@2x.png"
    if "sleet" in t or "ice" in t: return "sleet@2x.png"
    if "freezing rain" in t: return "freezingrain@2x.png"
    if "thunder" in t or "storm" in t:
        if pop < 25: return "pcloudyt@2x.png" if is_day else "pcloudytn@2x.png" 
        elif pop < 55: return "mcloudyt@2x.png" if is_day else "mcloudytn@2x.png" 
        else: return "tstorm@2x.png" if is_day else "tstormn@2x.png" 
    if "shower" in t:
        if pop < 25: return "pcloudyr@2x.png" if is_day else "pcloudyrn@2x.png"
        elif pop < 55: return "mcloudyr@2x.png" if is_day else "mcloudyrn@2x.png"
        else: return "showers@2x.png" if is_day else "showersn@2x.png"
    if "rain" in t or "drizzle" in t:
        if pop < 25: return "prain@2x.png" if is_day else "prainn@2x.png"
        elif pop < 75: return "mrain@2x.png" if is_day else "mrainn@2x.png"
        else: return "rain@2x.png" if is_day else "rainn@2x.png"
    if "overcast" in t or "cloudy" in t:
        if "partly" in t: return "pcloudy@2x.png" if is_day else "pcloudyn@2x.png"
        if "mostly" in t: return "mcloudy@2x.png" if is_day else "mcloudyn@2x.png"
        return "cloudy@2x.png"
    if "fog" in t or "mist" in t: return "fog@2x.png"
    if "sunny" in t or "clear" in t or "fair" in t:
        if "partly" in t: return "pcloudy@2x.png" if is_day else "pcloudyn@2x.png"
        if "mostly" in t: return "fair@2x.png" if is_day else "clearn@2x.png"
        return "sunny@2x.png" if is_day else "clearn@2x.png"
    return "na@2x.png"

def get_label_for_precip(t, pop):
    t = t.lower()
    if "rain" in t and "snow" in t: return "RAIN & SNOW"
    if "sleet" in t and "snow" in t: return "SLEET & SNOW"
    if "freezing" in t and "drizzle" in t: return "FRZ. DRIZZLE"
    if "snow" in t and "shower" in t:
        if pop < 25: return "ISO. SNOW SHWRS"
        elif pop < 55: return "SCT. SNOW SHWRS"
        elif pop < 75: return "NUM. SNOW SHWRS"
        else: return "SNOW SHOWERS"
    if "flurries" in t:
        if pop < 25: return "ISO. FLURRIES"
        elif pop < 55: return "SCT. FLURRIES"
        else: return "FLURRIES"
    if "snow" in t:
        if pop < 25: return "SLGT CHC SNOW"
        elif pop < 55: return "CHC SNOW"
        elif pop < 75: return "LIKELY SNOW"
        else: return "SNOW"
    if "thunder" in t or "storm" in t:
        if pop < 25: return "ISO. STORMS"
        elif pop < 55: return "SCT. STORMS"
        elif pop < 75: return "NUM. STORMS"
        else: return "STORMS"
    if "shower" in t:
        if pop < 25: return "ISO. SHOWERS"
        elif pop < 55: return "SCT. SHOWERS"
        elif pop < 75: return "NUM. SHOWERS"
        else: return "SHOWERS"
    if "rain" in t or "drizzle" in t:
        if pop < 25: return "SLGT CHC RAIN"
        elif pop < 55: return "CHC RAIN"
        elif pop < 75: return "LIKELY RAIN"
        else: return "RAIN"
    return None

def get_icon_by_text(text, is_day=True, pop=0):
    t_clean = text.lower().replace("chance ", "").replace("slight ", "")
    split_keywords = [" then ", " becoming ", " until ", " likely ", " and "]
    found_split = None
    if "rain" in t_clean and "snow" in t_clean: found_split = None 
    else:
        for kw in split_keywords:
            if kw in t_clean: found_split = kw; break
    if found_split:
        parts = t_clean.split(found_split)
        if len(parts) >= 2:
            name_1 = _get_single_icon_name(parts[0], is_day, pop)
            name_2 = _get_single_icon_name(parts[1], is_day, pop)
            if name_1 and name_2 and name_1 != name_2 and "na@2x" not in name_1 and "na@2x" not in name_2:
                img_1 = load_icon_file(name_1)
                img_2 = load_icon_file(name_2)
                if img_1 is not None and img_2 is not None:
                    def clean_lbl(s, p):
                        precip_lbl = get_label_for_precip(s, p)
                        if precip_lbl: return precip_lbl
                        if "partly" in s: return "P. SUNNY" if is_day else "P. CLOUDY"
                        if "mostly" in s and "cloud" in s: return "M. CLOUDY"
                        if "mostly" in s and "sun" in s: return "M. SUNNY"
                        if "fog" in s: return "FOG"
                        if "cloud" in s or "overcast" in s: return "CLOUDY"
                        if "clear" in s or "sunny" in s: return "SUNNY" if is_day else "CLEAR"
                        return s.upper().split()[0]
                    lbl = f"{clean_lbl(parts[0], pop)} -> {clean_lbl(parts[1], pop)}"
                    return create_split_icon(img_1, img_2), lbl
    fname = _get_single_icon_name(t_clean, is_day, pop)
    custom_label = get_label_for_precip(t_clean, pop)
    if fname and "na@2x" in fname:
        if "unknown" in t_clean or "up" in t_clean: custom_label = "UNKNOWN PRECIP"
        else: custom_label = "N/A"
    img = load_icon_file(fname)
    if img is None: img = load_icon_file("na@2x.png") 
    if img is None: img = np.zeros((100, 100, 4))
    return img, custom_label

def process_logo(path):
    if not os.path.exists(path): return None
    try:
        img = Image.open(path).convert("RGBA")
        stroke_size = 6; shadow_blur = 12; shadow_offset = (8, 8); padding = 40; shadow_color = (0, 191, 255, 255)
        w, h = img.size; new_w, new_h = w + padding*2, h + padding*2
        original_layer = Image.new("RGBA", (new_w, new_h), (0,0,0,0)); original_layer.paste(img, (padding, padding))
        alpha = original_layer.split()[-1]; grown_shape = alpha.filter(ImageFilter.MaxFilter(stroke_size * 2 + 1))
        outline_layer = Image.new("RGBA", (new_w, new_h), (0,0,0,255)); outline_layer.putalpha(grown_shape)
        shadow_base = Image.new("RGBA", (new_w, new_h), shadow_color); shadow_base.putalpha(grown_shape)
        shadow_layer = shadow_base.filter(ImageFilter.GaussianBlur(shadow_blur))
        final = Image.new("RGBA", (new_w, new_h), (0,0,0,0))
        final.paste(shadow_layer, shadow_offset, shadow_layer); final.paste(outline_layer, (0,0), outline_layer); final.paste(original_layer, (0,0), original_layer)
        return np.array(final) / 255.0
    except: return plt.imread(path)

# ==========================================
# PART 3: ASTRONOMY & DATA
# ==========================================

def get_accurate_moon_phase(date_obj):
    new_moon_ref = datetime(2025, 1, 29); days = (date_obj.replace(hour=0,minute=0,second=0,microsecond=0) - new_moon_ref.replace(hour=0,minute=0,second=0,microsecond=0)).total_seconds() / 86400; phase = days % 29.53059
    if phase < 1.5: return "New Moon"
    elif phase < 5.5: return "Waxing Crescent"
    elif phase < 9.5: return "First Quarter"
    elif phase < 13.5: return "Waxing Gibbous"
    elif phase < 16.5: return "Full Moon"
    elif phase < 20.5: return "Waning Gibbous"
    elif phase < 24.5: return "Last Quarter"
    else: return "Waning Crescent"

def _lunar_eclipse_tonight(date_obj):
    """Scan this calendar day's night (local noon +24h, 20-min steps) for an
    umbral lunar eclipse visible from the city. Returns a make_moon_image
    eclipse dict at max coverage, or None. Geometry mirrors astro.py's
    detect_eclipses (umbra from lunar+solar parallax minus solar radius);
    the ~1 deg moon-parallax refinement is skipped — good enough to flag the
    night and set partial-vs-total for a badge-sized glyph."""
    if _ephem is None:
        return None
    try:
        obs = _ephem.Observer()
        obs.lat, obs.lon = LAT, LON      # strings -> ephem parses as degrees
        obs.elevation = 0
        start = _ephem.Date(date_obj.strftime('%Y/%m/%d 12:00'))
        best = None
        for k in range(73):
            obs.date = _ephem.Date(start + k / 72.0)
            s = _ephem.Sun(obs); mo = _ephem.Moon(obs)
            if mo.alt <= 0:
                continue
            r_sun = (float(s.size) / 3600.0) / 2.0
            r_moon = (float(mo.size) / 3600.0) / 2.0
            dist_km = float(mo.earth_distance) * 149597870.7
            pi_moon = np.degrees(np.arcsin(min(1.0, 6378.137 / dist_km)))
            umbra = 1.02 * (pi_moon + 0.00244 - r_sun)
            anti = ((float(s.az) + np.pi) % (2 * np.pi), -float(s.alt))
            sep = np.degrees(float(_ephem.separation((mo.az, mo.alt), anti)))
            if sep < umbra + r_moon:                     # umbral contact
                depth = umbra + r_moon - sep
                if best is None or depth > best[0]:
                    best = (depth, dict(ox=sep / r_moon, oy=0.0, ur=umbra / r_moon,
                                        total=bool(sep <= umbra - r_moon)))
        return best[1] if best else None
    except Exception:
        return None


def get_moon_disc(date_obj):
    """Moon-phase icon for a calendar day via astro.py's photoreal renderer
    (textured disc, correct terminator, bloom; blood-tinted when that night
    carries an umbral lunar eclipse). Returns (rgba_array, is_eclipse), or
    (None, False) when astro/ephem are unavailable (caller falls back)."""
    if _astro is None or _ephem is None:
        return None, False
    try:
        d = _ephem.Date(date_obj.strftime('%Y/%m/%d 12:00'))
        m = _ephem.Moon(); m.compute(d)
        illum = float(m.phase) / 100.0
        waning = _ephem.next_new_moon(d) < _ephem.next_full_moon(d)
        ecl = _lunar_eclipse_tonight(date_obj)
        img = _astro.make_moon_image(illum, waning, px=360, with_glow=True, eclipse=ecl)
        # The bloom's gaussian tail runs to the square canvas edge, which shows
        # as a faint box on the dark poster panels — fade it out radially.
        n = img.shape[0]
        lin = np.linspace(-_astro.GLYPH_SPAN, _astro.GLYPH_SPAN, n)
        gx, gy = np.meshgrid(lin, lin)
        rr = np.sqrt(gx * gx + gy * gy)
        img[..., 3] *= np.clip((_astro.GLYPH_SPAN - rr) / (_astro.GLYPH_SPAN - 1.55), 0.0, 1.0)
        return img, ecl is not None
    except Exception:
        return None, False


def get_sun_times(lat_str, lon_str, date_obj):
    try:
        loc = LocationInfo(LOC_NAME, REGION_NAME, TZ_NAME, float(LAT), float(LON)); s = sun(loc.observer, date=date_obj.date(), tzinfo=loc.timezone)
        return f"{s['sunrise'].strftime('%I:%M %p').lstrip('0')} ↑ {s['sunset'].strftime('%I:%M %p').lstrip('0')} ↓"
    except: return "Sun Data N/A"

def get_current_metar():
    try:
        r = requests.get(f"https://api.weather.gov/stations/{STATION_ID}/observations/latest", headers={"User-Agent": f"({CITY_KEY}_fcst)"}, timeout=12)
        if r.status_code != 200: return {"temp": None, "condition": "N/A"} 
        d = r.json()["properties"]
        t_c, d_c, w_ms, w_gust_ms = d["temperature"]["value"], d["dewpoint"]["value"], d["windSpeed"]["value"], d.get("windGust", {}).get("value")
        p_pa, v_m, chill_c = d.get("barometricPressure", {}).get("value"), d.get("visibility", {}).get("value"), d.get("windChill", {}).get("value")
        raw_cond = d["textDescription"]
        if raw_cond is None: final_cond = "N/A"
        elif raw_cond == "Unknown Precipitation": final_cond = "Unknown Precip"
        else: final_cond = raw_cond
        return {"temp": round(t_c*1.8+32) if t_c is not None else None, "dew": round(d_c*1.8+32) if d_c is not None else None, "wind_dir": d["windDirection"]["value"], "wind_spd": round(w_ms*1.94384) if w_ms else 0, "wind_gust": round(w_gust_ms*1.94384) if w_gust_ms else None, "condition": final_cond, "humidity": d.get("relativeHumidity", {}).get("value"), "barometer": round(p_pa/3386.39, 2) if p_pa else None, "visibility": round(v_m/1609.34, 1) if v_m else None, "wind_chill": round(chill_c*1.8+32) if chill_c is not None else None}
    except: return {"temp": None, "condition": "Data Unavailable"}

def get_extra_open_meteo_data():
    try:
        url = f"https://air-quality-api.open-meteo.com/v1/air-quality?latitude={LAT}&longitude={LON}&current=us_aqi,uv_index,alder_pollen,birch_pollen,grass_pollen,mugwort_pollen,olive_pollen,ragweed_pollen&timezone=auto"
        r = requests.get(url, timeout=10)
        if r.status_code != 200: return {}
        d = r.json().get('current', {})
        
        # Extract pollen data
        pollens = {k: v for k,v in d.items() if 'pollen' in k and v is not None}
        
        # Default starting point
        pollen_text = "Low Pollen"
        
        if pollens:
            max_p = max(pollens, key=pollens.get)
            val = pollens[max_p]
            
            # FIXED THRESHOLDS: Models often under-report 
            # We treat 1.5+ as "High" to better match Georgia reality
            if val > 1.5: 
                pollen_text = f"High: {max_p.replace('_pollen','').capitalize()}"
            elif val > 0.3: 
                pollen_text = f"Mod: {max_p.replace('_pollen','').capitalize()}"
        
        # GEORGIA SEASONAL OVERRIDE: 
        # If it's March or April, we know the yellow pine dust is active 
        # regardless of what the global model says.
        current_month = datetime.now().month
        if current_month in [3, 4] and "High" not in pollen_text:
            pollen_text = "EXTREME: Pine/Oak"
            
        return {
            "aqi": d.get("us_aqi"), 
            "uv": d.get("uv_index"), 
            "pollen": pollen_text
        }
    except: 
        return {}

def get_active_alerts():
    """Active NWS alerts for the city point (keyless API), as
    [{event, onset, ends}] with tz-naive local datetimes (None when the feed
    omits them). Duplicate events (e.g. day-by-day advisories for one heat
    event) are merged into a single widest onset..ends window."""
    try:
        r = requests.get(f"https://api.weather.gov/alerts/active?point={LAT},{LON}",
                         headers={"User-Agent": f"({CITY_KEY}_fcst)"}, timeout=10)
        if r.status_code != 200: return []
        merged = {}
        for f in r.json().get('features', []):
            p = f.get('properties') or {}
            ev = p.get('event')
            if not ev: continue
            def _dt(*keys):
                for k in keys:
                    v = p.get(k)
                    if v:
                        try:
                            return datetime.fromisoformat(v).astimezone().replace(tzinfo=None)
                        except Exception: pass
                return None
            onset = _dt('onset', 'effective')
            ends = _dt('ends', 'expires')
            cur = merged.get(ev)
            if cur:
                if onset and cur['onset']: cur['onset'] = min(cur['onset'], onset)
                if ends and cur['ends']: cur['ends'] = max(cur['ends'], ends)
            else:
                merged[ev] = {'event': ev, 'onset': onset, 'ends': ends}
        return list(merged.values())
    except: return []


def get_hourly_forecast():
    try:
        headers = {"User-Agent": f"({CITY_KEY}_fcst)"}
        r = requests.get(f"https://api.weather.gov/points/{LAT},{LON}", headers=headers, timeout=10)
        if r.status_code != 200: return {}
        hourly_url = r.json()["properties"]["forecastHourly"]
        r = requests.get(hourly_url, headers=headers, timeout=15)
        if r.status_code != 200: return {}
        hourly_map = {}
        for p in r.json()['properties']['periods']:
            dt = datetime.fromisoformat(p['startTime'].replace("Z", "+00:00")); date_key = dt.date()
            if date_key not in hourly_map: 
                hourly_map[date_key] = {"hours": [], "temps": [], "precip": [], "dew": [], "app_temp": []} 
            hourly_map[date_key]["hours"].append(dt.hour); hourly_map[date_key]["temps"].append(p['temperature'])
            precip_val = p.get('probabilityOfPrecipitation', {}).get('value', 0) or 0
            hourly_map[date_key]["precip"].append(precip_val)
            dew = p.get('dewpoint', {}).get('value', 0)
            if dew: hourly_map[date_key]["dew"].append(round(dew*1.8+32))
            else: hourly_map[date_key]["dew"].append(None)
            t = p['temperature']
            hourly_map[date_key]["app_temp"].append(t)
        return hourly_map
    except: return {}

def get_weather_data():
    try:
        headers = {"User-Agent": f"({CITY_KEY}_fcst)"}
        r = requests.get(f"https://api.weather.gov/points/{LAT},{LON}", headers=headers, timeout=10)
        r.raise_for_status()
        forecast_url = r.json()["properties"]["forecast"]
        r = requests.get(forecast_url, headers=headers, timeout=10)
        periods = r.json()["properties"]["periods"]
        
        daily = {}
        # Get today's date for relative indexing
        now_date = datetime.now().date()
        
        for p in periods:
            # Parse the actual date from the API instead of relying on the 'name' string
            start_time = datetime.fromisoformat(p["startTime"].replace("Z", "+00:00"))
            p_date = start_time.date()
            is_day = p["isDaytime"]
            
            # Use the date object as the dictionary key
            if p_date not in daily:
                daily[p_date] = {"day": None, "night": None}
            
            pop_val = p["probabilityOfPrecipitation"]["value"] or 0
            icon, custom_lbl = get_icon_by_text(p["shortForecast"], is_day=is_day, pop=pop_val)
            final_text = custom_lbl if custom_lbl else p["shortForecast"]
            
            data_packet = {
                "temp": p["temperature"], 
                "text": final_text, 
                "icon_img": icon, 
                "wind_spd": p["windSpeed"], 
                "wind_dir": p["windDirection"], 
                "pop": pop_val
            }
            
            if is_day:
                daily[p_date]["day"] = data_packet
            else:
                daily[p_date]["night"] = data_packet

        ordered_days = []
        na_icon = load_icon_file("na@2x.png")
        
        # Build the 7-day list based on dates
        for i in range(7):
            target_date = now_date + timedelta(days=i)
            day_record = daily.get(target_date, {"day": None, "night": None})
            
            # Handle missing data cases
            if day_record["day"] is None:
                day_record["day"] = {"temp": "--", "text": "FCST PENDING", "icon_img": na_icon, "wind_spd": "", "wind_dir": "", "pop": 0}
            if day_record["night"] is None:
                day_record["night"] = {"temp": "--", "text": "FCST PENDING", "icon_img": na_icon, "wind_spd": "", "wind_dir": "", "pop": 0}
            
            # Labeling logic
            if i == 0:
                day_label = "TODAY"
            else:
                day_label = target_date.strftime("%A").upper()[:3]
                
            try:
                astro_text = get_sun_times(LAT, LON, datetime.now() + timedelta(days=i))
            except:
                astro_text = "Sun Data N/A"
                
            ordered_days.append({
                "day_label": day_label, 
                "astro_text": astro_text, 
                "day_data": day_record["day"], 
                "night_data": day_record["night"]
            })
            
        return {}, ordered_days
    except Exception as e: 
        print(f"Error: {e}")
        return None, []

def draw_hourly_curve(ax, hours, temps, dews=None, night=None, x0=0.05, xw=0.9):
    if len(temps) < 3: return
    # Paired dew-point series (may carry None gaps from the NWS feed).
    dew_pts = [(h, d) for h, d in zip(hours, dews or []) if d is not None]
    # Position: SHIFTED HIGHER (0.20 start) with taller height (0.15).
    # x0/xw: the first panel sits flush on the figure edge, so its y-tick
    # labels need extra left inset or they clip at the canvas border.
    chart_ax = ax.inset_axes([x0, 0.20, xw, 0.15], transform=ax.transAxes); chart_ax.set_facecolor('#00000000')
    chart_ax.grid(True, color='#444444', linestyle='--', linewidth=0.5, alpha=0.5)
    # Suite convention: tick labels cyan #00BFFF with a black outline.
    line_effects = [pe.withStroke(linewidth=3, foreground='white')]; text_effects = [pe.withStroke(linewidth=2.5, foreground='black')]
    for spine_name, spine in chart_ax.spines.items():
        if spine_name in ['top', 'right']: spine.set_visible(False)
        else: spine.set_visible(True); spine.set_linewidth(1.0); spine.set_edgecolor('black'); spine.set_path_effects(line_effects)
    chart_ax.tick_params(axis='both', colors='black', labelcolor='#00BFFF', labelsize=6, width=1.0, length=2, pad=1)
    for label in chart_ax.get_xticklabels(): label.set_fontweight('bold'); label.set_path_effects(text_effects)
    for label in chart_ax.get_yticklabels(): label.set_fontweight('bold'); label.set_path_effects(text_effects)
    for tick in chart_ax.xaxis.get_major_ticks() + chart_ax.yaxis.get_major_ticks(): tick.tick1line.set_path_effects(line_effects); tick.tick2line.set_path_effects(line_effects)
    y_lo = min([min(temps)] + [d for _, d in dew_pts]) - 2
    y_hi = max([max(temps)] + [d for _, d in dew_pts]) + 2
    chart_ax.set_ylim(y_lo, y_hi); chart_ax.set_xlim(min(hours), max(hours))
    chart_ax.yaxis.set_major_locator(MaxNLocator(nbins=3, integer=True)); chart_ax.xaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))

    # Overnight shading: dim the hours before sunrise / after sunset so the
    # diurnal dip reads at a glance. `night` = (sunrise_hr, sunset_hr) floats.
    if night and night[0] is not None:
        sr, ss = night
        xa, xb = chart_ax.get_xlim()
        for a, b in ((xa, min(sr, xb)), (max(ss, xa), xb)):
            if b > a:
                chart_ax.axvspan(a, b, color='#08182E', alpha=0.55, zorder=0.45, lw=0)

    def _smooth(xs, ys):
        try:
            xn = np.linspace(min(xs), max(xs), 100)
            return xn, make_interp_spline(xs, ys, k=3)(xn)
        except: return xs, ys

    # Dew point (green, under) then temperature (red, on top), each with a
    # soft glow pass. Colors match the "Feels/Dew" caption key above the chart.
    if len(dew_pts) >= 3:
        dx, dy = _smooth([p[0] for p in dew_pts], [p[1] for p in dew_pts])
        chart_ax.plot(dx, dy, color='#00FF00', linewidth=1.6, alpha=0.95)
        chart_ax.plot(dx, dy, color='#00FF00', linewidth=5, alpha=0.22)
    x_new, y_new = _smooth(hours, temps)
    chart_ax.plot(x_new, y_new, color=ACCENT_RED, linewidth=2, alpha=1.0); chart_ax.plot(x_new, y_new, color=ACCENT_RED, linewidth=6, alpha=0.3)
    h_idx, l_idx = np.argmax(temps), np.argmin(temps)
    chart_ax.plot(hours[h_idx], temps[h_idx], 'o', color=ACCENT_RED, markersize=4, zorder=10, markeredgecolor='white', markeredgewidth=0.5)
    chart_ax.plot(hours[l_idx], temps[l_idx], 'o', color=ACCENT_BLUE, markersize=4, zorder=10, markeredgecolor='white', markeredgewidth=0.5)

def add_reflection(ax, icon_img, x, y):
    if icon_img is None: return
    try:
        refl = np.flipud(icon_img); rows = refl.shape[0]; alpha_mask = np.linspace(0.3, 0.0, rows).reshape(-1, 1)
        if refl.shape[2] == 4: refl = refl.copy(); refl[:, :, 3] = refl[:, :, 3] * alpha_mask[:, 0]; ax.add_artist(AnnotationBbox(OffsetImage(refl, zoom=0.28), (x, y - 0.08), frameon=False, zorder=5))
    except: pass

def draw_precip_bars(ax, precip_data, hours, ptype_text='', x0=0.05, xw=0.9):
    # Position: TALLER (Height 0.15), ALIGNED X-AXIS, STYLED
    bar_ax = ax.inset_axes([x0, 0.02, xw, 0.15], transform=ax.transAxes)
    # Precip-type tint from the day's forecast wording: rain blue, snow pink,
    # ice/mix purple (broadcast p-type convention). Summer = always blue.
    t = (ptype_text or '').lower()
    if any(k in t for k in ('freezing', 'sleet', 'ice')): bar_col = '#C77DFF'
    elif 'snow' in t or 'flurr' in t:                     bar_col = '#FF9EDB'
    else:                                                 bar_col = '#00BFFF'
    bar_ax.set_facecolor('#00000000')
    
    if not precip_data: precip_data = [0] * len(hours)
    
    if len(hours) != len(precip_data):
        x = range(len(precip_data)); bar_ax.set_xlim(0, len(precip_data))
    else:
        x = hours; bar_ax.set_xlim(min(hours), max(hours))
        
    vals = [min(p, 100) for p in precip_data]
    
    # Bold Axis Lines (White with stroke); labels cyan + black outline (suite convention)
    line_effects = [pe.withStroke(linewidth=3, foreground='white')]
    text_effects = [pe.withStroke(linewidth=2.5, foreground='black')]

    for spine_name, spine in bar_ax.spines.items():
        if spine_name in ['top', 'right']:
            spine.set_visible(False)
        else:
            spine.set_visible(True); spine.set_linewidth(1.5); spine.set_edgecolor('white')
            spine.set_path_effects([pe.withStroke(linewidth=2, foreground='black')])

    # Tick styling - Visible Y ticks and X ticks (RESTORED & STYLED)
    bar_ax.tick_params(axis='x', colors='black', labelcolor='#00BFFF', width=1.5, length=3, labelsize=5, labelbottom=True, pad=1)
    bar_ax.tick_params(axis='y', colors='black', labelcolor='#00BFFF', width=1.5, length=3, labelsize=5, labelleft=True, pad=1)
    
    for label in bar_ax.get_xticklabels() + bar_ax.get_yticklabels():
        label.set_fontweight('bold')
        label.set_path_effects(text_effects)

    bar_ax.set_yticks([25, 50, 75])
    bar_ax.xaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))
    bar_ax.grid(axis='y', linestyle=':', alpha=0.3, color='white')

    bar_ax.bar(x, vals, color=bar_col, alpha=0.7, width=0.8)
    bar_ax.set_ylim(0, 100)

# ==========================================
# STATIC PARTICLE LOGIC
# ==========================================

def _draw_rain(ax, count, col='#9FD4FF', zorder=1):
    """Layered rain: many faint thin background streaks + fewer brighter
    foreground ones, slightly slanted with round caps — reads as depth
    instead of the old uniform hard cyan strokes."""
    for _ in range(int(count * 1.5)):          # far layer: fine drizzle veil
        x = np.random.uniform(0.02, 0.98); y_top = np.random.uniform(0.22, 0.88)
        ln = np.random.uniform(0.025, 0.06)
        ax.plot([x, x - ln * 0.18], [y_top, y_top - ln], color=col,
                lw=np.random.uniform(0.6, 1.0), alpha=np.random.uniform(0.06, 0.16),
                zorder=zorder, solid_capstyle='round')
    for _ in range(int(count * 0.6)):          # near layer: heavier drops
        x = np.random.uniform(0.02, 0.98); y_top = np.random.uniform(0.22, 0.88)
        ln = np.random.uniform(0.05, 0.10)
        ax.plot([x, x - ln * 0.18], [y_top, y_top - ln], color=col,
                lw=np.random.uniform(1.0, 1.5), alpha=np.random.uniform(0.18, 0.35),
                zorder=zorder, solid_capstyle='round')


def _bolt_pts(x0, y0, x1, y1, disp, rounds=4):
    """Fractal midpoint-displacement path between two points. Horizontal
    displacement dominates (and halves each round) so the channel is ragged
    at every scale — the signature look of a real return stroke."""
    pts = [(x0, y0), (x1, y1)]
    d = disp
    for _ in range(rounds):
        out = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            out.append(((a[0] + b[0]) / 2 + np.random.uniform(-d, d),
                        (a[1] + b[1]) / 2 + np.random.uniform(-d, d) * 0.3))
            out.append(b)
        pts = out
        d *= 0.55
    return pts


def _draw_channel(ax, pts, lw_core, alpha_scale=1.0, zorder=2):
    """Layered tapered strokes: violet-blue corona -> pale sheath -> white-hot
    core, each thinning toward the tip like a real channel."""
    segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    taper = np.linspace(1.0, 0.30, len(segs))
    for mult, col, a in ((5.5, '#8FA8FF', 0.10), (2.5, '#DCEBFF', 0.40), (1.0, '#FFFFFF', 0.95)):
        ax.add_collection(LineCollection(
            segs, linewidths=lw_core * mult * taper, colors=col,
            alpha=min(1.0, a * alpha_scale), capstyle='round', zorder=zorder))


def _draw_bolt(ax, x0, y0, length, zorder=2):
    """Fractal lightning: a midpoint-displaced main channel and recursive
    dimmer side branches — the branches fork again, like the real thing.
    (No cloud-base flash: with random bolt origins it read as a stray
    translucent disc whenever it missed the cloud icons — Evan vetoed.)"""
    main = _bolt_pts(x0, y0, x0 + np.random.uniform(-0.10, 0.10), y0 - length, disp=0.09)
    _draw_channel(ax, main, lw_core=0.95, zorder=zorder)

    def _branch(pts, lw, alpha_scale, depth):
        n = len(pts)
        if n < 6 or depth <= 0:
            return
        for _ in range(np.random.randint(2, 4) if depth == 2 else 1):
            bi = np.random.randint(int(n * 0.15), int(n * 0.75))
            bx, by = pts[bi]
            blen = length * np.random.uniform(0.25, 0.55) * (1.0 if depth == 2 else 0.6)
            ex = bx + np.random.choice([-1.0, 1.0]) * blen * np.random.uniform(0.3, 0.8)
            bpts = _bolt_pts(bx, by, ex, by - blen, disp=0.05, rounds=3)
            _draw_channel(ax, bpts, lw_core=lw, alpha_scale=alpha_scale, zorder=zorder)
            _branch(bpts, lw * 0.6, alpha_scale * 0.7, depth - 1)

    _branch(main, 0.6, 0.75, depth=2)


def add_particles(ax, text, count=30):
    t = text.lower()
    # Z-ORDER: 1-2, behind all text/icons (zorder 10)
    if "blowing snow" in t:
        for _ in range(count):
            x = np.random.uniform(0, 1); y = np.random.uniform(0.2, 0.8)
            ax.plot([x, x + np.random.uniform(0.05, 0.12)], [y, y - 0.01],
                    color='white', lw=np.random.uniform(0.6, 1.2),
                    alpha=np.random.uniform(0.15, 0.45), zorder=1, solid_capstyle='round')
    elif "snow" in t or "flurries" in t or "sleet" in t:
        c = 'white' if "snow" in t else '#aaffff'
        half = count // 2
        ax.scatter(np.random.rand(half), np.random.rand(half) * 0.7 + 0.2,
                   s=np.random.uniform(2, 7, half), c=c, edgecolors='none', zorder=1, alpha=0.25)
        ax.scatter(np.random.rand(count - half), np.random.rand(count - half) * 0.7 + 0.2,
                   s=np.random.uniform(6, 16, count - half), c=c, edgecolors='none', zorder=1, alpha=0.55)
    elif "thunder" in t or "storm" in t:
        _draw_rain(ax, count)
        for _ in range(np.random.randint(2, 4)):
            _draw_bolt(ax, np.random.uniform(0.15, 0.85), np.random.uniform(0.55, 0.85),
                       np.random.uniform(0.18, 0.30))
    elif "rain" in t or "shower" in t or "drizzle" in t:
        _draw_rain(ax, count, col='#E0FFFF' if "freezing" in t else '#9FD4FF')

# ==========================================
# MAIN RENDERER
# ==========================================

def draw_full_graphic():
    print("Fetching forecast & Extra Data...")
    curr, data = get_weather_data(); hourly_data = get_hourly_forecast(); extras = get_extra_open_meteo_data()
    if not data: return
    live_now = get_current_metar(); moon_phases = [get_accurate_moon_phase(datetime.now() + timedelta(days=i)) for i in range(7)]
    moon_discs = [get_moon_disc(datetime.now() + timedelta(days=i)) for i in range(7)]
    
    print("Generating Static Image...")
    fig = plt.figure(figsize=(16, 9), facecolor=FIG_BG_COLOR, dpi=130)
    
    # --- HEADER ---
    ax_header = fig.add_axes([0.0, 0.85, 1.0, 0.15]); ax_header.axis('off'); ax_header.imshow(create_ice_gloss_header(), aspect='auto', extent=[0, 1, 0, 1])
    if os.path.exists(LOGO_PATH):
        # SHRINK LOGO
        ax_logo = fig.add_axes([0.015, 0.86, 0.08, 0.12], zorder=10); ax_logo.axis('off')
        logo_data = process_logo(LOGO_PATH); 
        if logo_data is not None: ax_logo.imshow(logo_data)
        
    center_x = 0.28; title_img = create_gradient_text_image(CITY_TITLE, 26, 'ice'); ax_header.add_artist(AnnotationBbox(OffsetImage(title_img, zoom=0.5), (center_x, 0.65), frameon=False))
    sub_img = create_gradient_text_image("7-DAY FORECAST", 18, 'ice'); ax_header.add_artist(AnnotationBbox(OffsetImage(sub_img, zoom=0.45), (center_x, 0.30), frameon=False))
    qr = qrcode.QRCode(box_size=4, border=1); qr.add_data(f"https://forecast.weather.gov/MapClick.php?lat={LAT}&lon={LON}"); qr.make(fit=True)
    # back_color must be the literal string "transparent" — qrcode's PIL
    # backend special-cases it into RGBA; "#00000000" comes out opaque black.
    ax_qr = fig.add_axes([0.56, 0.86, 0.08, 0.13], zorder=10); ax_qr.axis('off'); ax_qr.imshow(np.array(qr.make_image(fill_color="white", back_color="transparent").convert("RGBA")) / 255.0)
    
    # --- ACTIVE ALERT TIMELINE BAND ---
    # Each alert draws ONLY over the horizontal span of the 7-day timeline its
    # onset..ends window covers (sub-day precision: a Saturday-afternoon
    # advisory shades just mid-Saturday). Time-overlapping alerts stack into
    # up to two rows, most severe on top; anything unplaceable counts into a
    # "+N" chip at the band's right edge.
    _SEV_COLS = {0: '#B3001B', 1: '#D97700', 2: '#946800'}
    _sev = lambda e: 0 if 'Warning' in e else (1 if 'Watch' in e else 2)
    alerts = get_active_alerts()
    if alerts:
        alerts.sort(key=lambda a: _sev(a['event']))
        t0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        span_hours = 24.0 * 7

        def _x(dt, default):
            if dt is None: return default
            return min(max((dt - t0).total_seconds() / 3600.0 / span_hours, 0.0), 1.0)

        rows = [[], []]; overflow = 0
        for a in alerts:
            x0 = _x(a['onset'], 0.0); x1 = _x(a['ends'], 1.0)
            if x1 - x0 < 0.004: x1 = min(1.0, x0 + 0.004)   # hairline floor
            for r in range(2):
                if all(x1 <= p0 or x0 >= p1 for p0, p1, _ in rows[r]):
                    rows[r].append((x0, x1, a['event'])); break
            else:
                overflow += 1

        nrows = 2 if rows[1] else 1
        ax_band = fig.add_axes([0.0, 0.829, 1.0, 0.021], zorder=9); ax_band.axis('off')
        ax_band.set_xlim(0, 1); ax_band.set_ylim(0, 1)
        for r in range(nrows):
            ry0 = 1.0 - (r + 1) / nrows
            for x0, x1, ev in rows[r]:
                rect = mpatches.Rectangle((x0, ry0), x1 - x0, 1.0 / nrows,
                                          color=_SEV_COLS[_sev(ev)], alpha=0.92, lw=0)
                ax_band.add_patch(rect)
                if x1 - x0 > 0.035:            # too narrow -> color-only sliver
                    txt = ax_band.text((x0 + x1) / 2, ry0 + 0.5 / nrows, ev.upper(),
                                       ha='center', va='center',
                                       fontsize=8 if nrows == 1 else 6, fontweight='bold',
                                       color='white',
                                       path_effects=[pe.withStroke(linewidth=1.8, foreground='black')])
                    txt.set_clip_path(rect)
        if overflow:
            ax_band.text(0.998, 0.5, f"+{overflow}", ha='right', va='center',
                         fontsize=7, fontweight='bold', color='white',
                         path_effects=[pe.withStroke(linewidth=1.8, foreground='black')])

    # --- GLASS PANEL ---
    ax_glass = fig.add_axes([0.66, 0.86, 0.33, 0.13], zorder=10); ax_glass.axis('off'); ax_glass.imshow(create_glass_panel(), aspect='auto', extent=[0, 1, 0, 1])
    
    # Frosted Overlay
    if live_now['temp'] and live_now['temp'] <= 32: ax_glass.imshow(create_frosted_overlay(), aspect='auto', extent=[0, 1, 0, 1], zorder=11)
    
    # Particles (Rain/Snow in Header)
    if live_now['condition']: add_particles(ax_glass, live_now['condition'], count=25)

    # --- HEAD WEATHER ICON (UPDATED FOR SPLIT LOGIC) ---
    now = datetime.now()
    try:
        loc = LocationInfo(LOC_NAME, REGION_NAME, TZ_NAME, float(LAT), float(LON))
        s = sun(loc.observer, date=now.date(), tzinfo=loc.timezone)
        # Compare tz-aware so cities outside the machine's zone (Biloxi is
        # US/Central) pick the right day/night header icon.
        now_loc = datetime.now(s['sunrise'].tzinfo)
        is_day_now = s['sunrise'] < now_loc < s['sunset']
    except:
        is_day_now = 6 <= now.hour < 20
        
    # Use the smart split-logic function instead of the single icon function
    head_icon, _ = get_icon_by_text(live_now['condition'], is_day=is_day_now)
    
    if head_icon is not None:
        # Dynamic zoom to keep it looking sharp in the glass panel
        target_height = 85 # Slightly larger for the header
        zoom_val = target_height / head_icon.shape[0]
        ax_glass.add_artist(AnnotationBbox(OffsetImage(head_icon, zoom=zoom_val), (0.48, 0.5), frameon=False, zorder=12))

    # TEMP & SKY (LEFT ALIGNED)
    t_str = f"{live_now['temp']}°F" if live_now['temp'] else "--°F"; t_img = create_gradient_text_image(t_str, 18, 'ice'); ax_glass.add_artist(AnnotationBbox(OffsetImage(t_img, zoom=0.45), (0.15, 0.65), frameon=False, zorder=12))
    c_img = create_gradient_text_image(live_now['condition'][:20], 14, 'white'); ax_glass.add_artist(AnnotationBbox(OffsetImage(c_img, zoom=0.35), (0.15, 0.30), frameon=False, zorder=12))
    
    # TWO-COLUMN STATS LAYOUT (FAR RIGHT)
    # Left Col X = 0.65, Right Col X = 0.82
    
    col1 = []
    # Removing Sky from here since it's under the temp
    if live_now.get('wind_spd') is not None:
        d = round(live_now['wind_dir'] or 0); wdir = list(WIND_DIRS.keys())[int((d + 11.25) % 360 // 22.5)]
        col1.append(f"Wind: {wdir} {live_now['wind_spd']}")
    if live_now.get('wind_chill'): col1.append(f"Chill: {live_now['wind_chill']}°F")
    if live_now.get('barometer'): col1.append(f"Baro: {live_now['barometer']}")

    col2 = []
    if live_now.get('humidity'): col2.append(f"Hum: {int(round(live_now['humidity']))}%")
    if extras.get('aqi'): col2.append(f"AQI: {extras['aqi']}")
    if extras.get('pollen'): col2.append(f"Pol: {extras['pollen'].split(':')[-1].strip()}") # Shorten
    col2.append(f"Upd: {datetime.now().strftime('%I:%M %p')}")

    stat_effects = [pe.withStroke(linewidth=2, foreground='black'), pe.SimpleLineShadow(offset=(1.0, -1.0), shadow_color='black', alpha=0.5), pe.Normal()]
    
    y = 0.80
    for txt in col1:
        ax_glass.text(0.65, y, txt, color=ACCENT_CYAN, fontsize=7, fontweight='bold', path_effects=stat_effects, zorder=12, ha='left')
        y -= 0.18

    y = 0.80
    for txt in col2:
        c = ACCENT_CYAN
        if "AQI" in txt:
            val = extras.get('aqi', 0)
            if val > 50: c = '#FFFF00'
            if val > 100: c = '#FF7E00'
        if "Pol" in txt: c = '#FF7E00'
        
        ax_glass.text(0.82, y, txt, color=c, fontsize=7, fontweight='bold', path_effects=stat_effects, zorder=12, ha='left')
        y -= 0.18

    # --- PANELS ---
    w = 1.0 / 7
    phase_map = {
        "New Moon": "new", "Waxing Crescent": "waxing_crescent", 
        "First Quarter": "first_quarter", "Waxing Gibbous": "waxing_gibbous", 
        "Full Moon": "full", "Waning Gibbous": "waning_gibbous", 
        "Last Quarter": "third_quarter", "Waning Crescent": "waning_crescent"
    }
    
    def get_dynamic_zoom(img_arr, target_height_px):
        if img_arr is None: return 0.1
        current_h = img_arr.shape[0]
        return target_height_px / current_h

    for i, day in enumerate(data):
        # Create the panel and IMMEDIATELY turn off the axis/ticks to remove the 0.0-1.0 marks
        ax = fig.add_axes([i*w, 0.05, w, 0.78])
        ax.axis('off')

        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)

        # Draw background color — slightly translucent so the FrostByte
        # anti-tamper gradient/grain texture bleeds through the panels.
        bg = TODAY_BG_COLOR if i == 0 else PANEL_BG_COLOR
        ax.add_patch(mpatches.Rectangle((0,0), 1, 1, color=bg, alpha=0.82, zorder=0))

        # Day Label & Sun Times
        lbl = datetime.now().strftime("%a").upper() if i == 0 else day['day_label']
        day_img = create_gradient_text_image(lbl, 16, 'ice')
        ax.add_artist(AnnotationBbox(OffsetImage(day_img, zoom=0.5), (0.5, 0.97), frameon=False, zorder=10))
        
        astro_img = create_gradient_text_image(day['astro_text'], 9, 'white')
        ax.add_artist(AnnotationBbox(OffsetImage(astro_img, zoom=0.35), (0.5, 0.92), frameon=False, zorder=10))
        
        # Day Data (High Temp, Icon, POP, Description)
        d_dat = day['day_data']
        y_day_center = 0.75 
        full_text = (d_dat['text'] if d_dat else "") + (day['night_data']['text'] if day['night_data'] else "")
        add_particles(ax, full_text)

        if d_dat:
            h_img = create_gradient_text_image(f"H:{d_dat['temp']}°F", 20, 'hot')
            ax.add_artist(AnnotationBbox(OffsetImage(h_img, zoom=0.5), (0.5, 0.86), frameon=False, zorder=10))
            
            if d_dat['icon_img'] is not None: 
                zoom_val = get_dynamic_zoom(d_dat['icon_img'], 70)
                ax.add_artist(AnnotationBbox(OffsetImage(d_dat['icon_img'], zoom=zoom_val), (0.5, y_day_center), frameon=False, zorder=10))
                add_reflection(ax, d_dat['icon_img'], 0.5, y_day_center)

            if d_dat['pop'] >= 10: 
                pop = create_pop_badge(d_dat['pop'], holographic=True)
                ax.add_artist(AnnotationBbox(OffsetImage(pop, zoom=0.50), (0.78, y_day_center - 0.03), frameon=False, zorder=10))
            
            desc_str = "\n".join(textwrap.wrap((d_dat['text']).upper(), 16)[:2])
            desc_img = create_gradient_text_image(desc_str, 11, 'white')
            ax.add_artist(AnnotationBbox(OffsetImage(desc_img, zoom=0.35), (0.5, 0.65), frameon=False, zorder=10))
            
            # Wind Arrow & Speed
            wspd = str(d_dat['wind_spd']).replace(" mph", "")
            if wspd and wspd != "0":
                 wind_val = 0
                 try: wind_val = WIND_DIRS[d_dat['wind_dir']]
                 except: pass
                 wind_arrow = create_3d_wind_arrow(wind_val)
                 ax.add_artist(AnnotationBbox(OffsetImage(wind_arrow, zoom=0.25), (0.35, 0.58), frameon=False, zorder=10))
                 wind_img = create_gradient_text_image(f"{wspd}", 10, 'white')
                 ax.add_artist(AnnotationBbox(OffsetImage(wind_img, zoom=0.35), (0.60, 0.58), frameon=False, zorder=10))

        # Night Data (Low Temp, Icon, Moon, Description)
        n_dat = day['night_data']
        if n_dat:
            l_img = create_gradient_text_image(f"L:{n_dat['temp']}°F", 16, 'cold')
            ax.add_artist(AnnotationBbox(OffsetImage(l_img, zoom=0.5), (0.5, 0.58), frameon=False, zorder=10))
            
            if n_dat['icon_img'] is not None:
                zoom_val_n = get_dynamic_zoom(n_dat['icon_img'], 70)
                ax.add_artist(AnnotationBbox(OffsetImage(n_dat['icon_img'], zoom=zoom_val_n), (0.5, 0.50), frameon=False, zorder=10))
                add_reflection(ax, n_dat['icon_img'], 0.5, 0.50)

            m_disc, m_ecl = moon_discs[i]
            if m_disc is not None:
                # astro.py glyph: the disc spans ~45% of the 360px canvas, so
                # zoom 0.13 lands ~2x the old wedge icon's on-poster size.
                ax.add_artist(AnnotationBbox(OffsetImage(m_disc, zoom=0.13), (0.85, 0.58), frameon=False, zorder=10))
                if m_ecl:
                    ax.text(0.85, 0.545, "ECLIPSE", fontsize=5.5, color='#FF6A4D',
                            fontweight='bold', ha='center', va='top', zorder=10,
                            transform=ax.transAxes,
                            path_effects=[pe.withStroke(linewidth=1.5, foreground='black')])
            else:
                m_icon = create_moon_icon(phase_map.get(moon_phases[i], "new"))
                ax.add_artist(AnnotationBbox(OffsetImage(m_icon, zoom=0.24), (0.85, 0.58), frameon=False, zorder=10))
            
            desc_img_n = create_gradient_text_image("\n".join(textwrap.wrap((n_dat['text']).upper(), 16)[:2]), 11, 'white')
            ax.add_artist(AnnotationBbox(OffsetImage(desc_img_n, zoom=0.35), (0.5, 0.42), frameon=False, zorder=10))

        # Hourly and Precip Charts
        check_date = (datetime.now() + timedelta(days=i)).date()
        if check_date in hourly_data:
            cx0, cxw = (0.145, 0.815) if i == 0 else (0.05, 0.9)
            try:
                _loc = LocationInfo(LOC_NAME, REGION_NAME, TZ_NAME, float(LAT), float(LON))
                _s = sun(_loc.observer, date=check_date, tzinfo=_loc.timezone)
                night_span = (_s['sunrise'].hour + _s['sunrise'].minute / 60.0,
                              _s['sunset'].hour + _s['sunset'].minute / 60.0)
            except:
                night_span = None
            draw_hourly_curve(ax, hourly_data[check_date]["hours"], hourly_data[check_date]["temps"],
                              dews=hourly_data[check_date]["dew"], night=night_span, x0=cx0, xw=cxw)
            draw_precip_bars(ax, hourly_data[check_date]["precip"], hourly_data[check_date]["hours"],
                             ptype_text=full_text, x0=cx0, xw=cxw)
            
            app_temps = hourly_data[check_date]["app_temp"]
            dews = [d for d in hourly_data[check_date]["dew"] if d is not None]
            if app_temps and dews:
                ax.text(0.35, 0.37, f"Feels: {max(app_temps)}°F", color='#2E64FE', fontsize=7, ha='center', fontweight='bold', path_effects=[pe.withStroke(linewidth=1, foreground='black')], zorder=10)
                ax.text(0.65, 0.37, f"Dew: {int(sum(dews)/len(dews))}°F", color='#00FF00', fontsize=7, ha='center', fontweight='bold', path_effects=[pe.withStroke(linewidth=1, foreground='black')], zorder=10)

        # UV Badge (Today Only)
        if i == 0 and extras.get('uv') and extras.get('uv') > 2:
            uv_badge = create_uv_badge(extras['uv'])
            if uv_badge is not None: 
                ax.add_artist(AnnotationBbox(OffsetImage(uv_badge, zoom=0.25), (0.15, 0.88), frameon=False, zorder=10))
        
        # DRAW SEPARATOR LINE: Draws a thin line between every panel except the first
        if i > 0: 
            ax.plot([0, 0], [0.05, 0.95], color='#444444', lw=1, zorder=2, transform=ax.transAxes)

    # --- FrostByte chrome: quiet credit + anti-tamper bg ---
    try:
        fig.text(0.99, 0.006, "created by: Evan J. Lane",
                 ha='right', va='bottom', fontsize=8, color='#9AA0A6', zorder=50)
    except Exception:
        pass
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)

    out_dir = fb_paths.output_dir("city7day")
    path = os.path.join(out_dir, f"{CITY_KEY}_7day.png")
    # No bbox_inches='tight': the tight pass expands the saved image past the
    # figure canvas (edge tick labels poke out) and paints that ring with the
    # flat facecolor, so the anti-tamper texture visibly stopped short of the
    # borders. The layout is full-bleed by design — save the exact canvas.
    plt.savefig(path, dpi=130, facecolor=fig.get_facecolor())
    print(f"✅ Saved: {path}")
    plt.close()

    # --- Optional AI forecast discussion (--discussion) ---------------------
    # Handed the data THIS run just rendered, not a fresh fetch: NWS reissues
    # every few hours, so a re-fetching discussion can contradict the poster
    # sitting beside it on the timeline. Never fatal — the poster is the
    # product, the discussion is a bonus.
    if want_discussion:
        try:
            import city_discussion
            payload = city_discussion.build_payload(
                CITIES[CITY_KEY], data, hourly=hourly_data, alerts=alerts,
                metar=live_now, extras=extras)
            city_discussion.run(payload, card=discussion_card)
        except Exception as e:
            print(f"Forecast discussion skipped ({type(e).__name__}: {e})")

if __name__ == "__main__":
    if "--city" in _sys.argv:
        want = _sys.argv[_sys.argv.index("--city") + 1].lower()
        if want not in CITIES:
            raise SystemExit(f"Unknown city '{want}' — choices: {', '.join(CITIES)}")
        _apply_city(want)
    want_discussion = "--discussion" in _sys.argv
    discussion_card = "both"
    if "--card" in _sys.argv:
        discussion_card = _sys.argv[_sys.argv.index("--card") + 1].lower()
    print(f"FrostByte City 7-Day: {CITY_TITLE}")
    draw_full_graphic()