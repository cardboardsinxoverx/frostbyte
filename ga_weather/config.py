import os
from pathlib import Path

# --- PATHS ---
# Assumes this file is in /ga_weather/
BASE_DIR = Path(__file__).parent.resolve()
PROJECT_ROOT = BASE_DIR.parent # /frostbyte_project/
CACHE_DIR = PROJECT_ROOT / ".wx_cache"
OUTPUT_DIR = PROJECT_ROOT / "output"
ASSETS_DIR = PROJECT_ROOT / "icons" # Pointing to your existing icons folder

# Ensure directories exist
CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# --- API KEYS ---
# Environment only. A key written here ships to everyone who installs
# FrostByte (the installers are built from `git archive`), so there is no
# default: unset means no key.
SYNOPTIC_API_KEY = os.getenv("SYNOPTIC_API_KEY")

# --- MAP CONFIGURATION ---
MAP_EXTENT = [-86.8, -80.7, 30.2, 35.8] # [lon_min, lon_max, lat_min, lat_max]

# --- COLORS (BROADCAST THEME) ---
COLORS = {
    "bg": '#333333',
    "land": '#E6E6E6',
    "ocean": '#B0C4DE',
    "state_border": 'black',
    "county_border": "#00158D",
    "road_major": '#8B0000',
    "road_minor": "#6D3A00",
    "flight_vfr": "#00FF00",
    "flight_mvfr": "#0000FF",
    "flight_ifr": "#FF0000",
    "flight_lifr": "#FF00FF",
    "flight_na": "white"
}

# --- CITIES & STATIONS ---
CITIES = {
    "Atlanta": (33.7490, -84.3880, "KATL"),
    "Savannah": (32.0809, -81.0912, "KSAV"),
    "Athens": (33.9519, -83.3576, "KAHN"),
    "Rome": (34.2570, -85.1647, "KRMG"),
    "Dalton": (34.7698, -84.9702, "KDNN"),
    "Gainesville": (34.2979, -83.8241, "KGVL"),
    "Toccoa": (34.5936, -83.2961, "KTOC"),
    "Valdosta": (30.8327, -83.2785, "KVLD"),
    "Albany": (31.5785, -84.1557, "KABY"),
    "Waycross": (31.2136, -82.3549, "KAYS"),
    "Robins AFB": (32.6400, -83.5917, "KWRB"),
    "Augusta": (33.3699, -81.9625, "KAGS"),
    "Macon": (32.6934, -83.6489, "KMCN"),
    "Columbus": (32.5161, -84.9389, "KCSG"),
    "Brunswick": (31.1518, -81.3911, "KBQK"),
    "Statesboro": (32.4735, -81.5629, "KTBR"),
    "Marietta": (33.9153, -84.5498, "KMGE"),
    "Peachtree City": (33.3575, -84.5714, "KFFC"),
    "Tifton": (31.4504, -83.5085, "KTMA"),
    "Milledgeville": (33.1536, -83.2406, "KMLJ")
}

# --- CUSTOM LAYOUTS (Label positioning) ---
CUSTOM_LAYOUTS = {
    "Rome":          {'pos': (-85.8, 33.8), 'ha': 'right'},
    "Dalton":        {'pos': (-85.4, 35.1), 'ha': 'right'},
    "Gainesville":   {'pos': (-84.1, 34.6), 'ha': 'right'},
    "Toccoa":        {'pos': (-82.9, 34.9), 'ha': 'left'},
    "Athens":        {'pos': (-83.0, 34.1), 'ha': 'left'},
    "Atlanta":       {'pos': (-84.1, 33.6), 'ha': 'left'},
    "Marietta":      {'pos': (-85.3, 34.4), 'ha': 'right'},
    "Macon":         {'pos': (-83.8, 33.0), 'ha': 'right'},
    "Robins AFB":    {'pos': (-83.1, 32.1), 'ha': 'left'},
    "Columbus":      {'pos': (-85.6, 32.6), 'ha': 'right'},
    "Augusta":       {'pos': (-81.8, 33.6), 'ha': 'left'},
    "Milledgeville": {'pos': (-83.1, 33.3), 'ha': 'center'},
    "Savannah":      {'pos': (-81.6, 31.8), 'ha': 'right'},
    "Statesboro":    {'pos': (-82.6, 32.9), 'ha': 'right'},
    "Brunswick":     {'pos': (-81.4, 31.0), 'ha': 'left'},
    "Waycross":      {'pos': (-83.1, 30.9), 'ha': 'right'},
    "Albany":        {'pos': (-85.1, 31.7), 'ha': 'right'},
    "Tifton":        {'pos': (-83.6, 31.5), 'ha': 'right'},
    "Valdosta":      {'pos': (-83.3, 30.5), 'ha': 'center'},
}

# --- INTERSTATE LOCATIONS ---
INTERSTATE_LOCS = {
    "75": [(-84.92, 34.62), (-83.75, 31.85), (-84.50, 34.10)],
    "85": [(-84.95, 33.25), (-83.45, 34.15)],
    "20": [(-85.25, 33.65), (-82.55, 33.52)],
    "16": [(-82.90, 32.55)],
    "95": [(-81.55, 31.45)],
    "285": [(-84.20, 33.95)],
    "475": [(-83.72, 32.80)],
    "520": [(-82.05, 33.45)],
    "10": [(-84.50, 30.55), (-86.00, 30.65)],
    "59": [(-85.50, 34.70)],
    "65": [(-86.72, 33.50), (-86.72, 31.50)],
    "24": [(-85.40, 35.02)],
    "75N": [(-84.60, 35.30)],
    "85SC": [(-82.50, 34.75)],
    "26": [(-82.05, 34.90), (-81.40, 34.20)],
    "385": [(-82.25, 34.65)],
    "20SC": [(-81.75, 33.70), (-81.15, 33.95)],
    "77": [(-81.05, 34.40)],
    "95SC": [(-80.85, 32.80)],
    "85NC": [(-81.30, 35.25)],
    "26NC": [(-82.45, 35.35)],
    "40": [(-82.80, 35.55)],
}

# --- AVIATION CATEGORY COLORS ---
# Plotting.py specifically looks for this dictionary name.
FLIGHT_CATEGORY_COLORS = {
    "VFR": "#00FF00",   # Green (Clear)
    "MVFR": "#0000FF",  # Blue (Marginal)
    "IFR": "#FF0000",   # Red (Instrument)
    "LIFR": "#FF00FF",  # Magenta (Low Instrument)
    "N/A": "white"
}