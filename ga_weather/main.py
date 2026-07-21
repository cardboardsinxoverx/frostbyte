import asyncio
import logging
import sys
import matplotlib
import matplotlib.pyplot as plt
from datetime import datetime
from pathlib import Path

# Set non-interactive backend (prevents errors if running on a server or headless)
matplotlib.use('Agg')

# --- IMPORTS ---
from ga_weather.config import OUTPUT_DIR, COLORS, CITIES, CACHE_DIR, MAP_EXTENT
from ga_weather.src.utils import (
    setup_logging, is_daytime, extract_cloud_info, 
    extract_weather_phenomena, map_metar_weather_to_condition, 
    get_flight_category, get_pressure_trend
)
from ga_weather.src.data import DataFetcher
from ga_weather.src.icons import IconGenerator
from ga_weather.src.plotting import MapPlotter

# Setup Logging
logger = setup_logging()

def process_raw_station_data(raw_data):
    """
    Splits API data into two groups:
    1. Main Cities: For detailed labels (Text + Icon + Data Box).
       - Coordinates are FORCED to match config.CITIES to prevent "flying lines".
       - Extracts Dewpoint, Pressure, Winds, and Trends.
    2. Secondary Stations: For the small colored mesonet squares.
    """
    main_stations = {}
    secondary_list = []
    
    if not raw_data or 'data' not in raw_data:
        return main_stations, secondary_list

    # Create a lookup for our configured cities
    # Key = ICAO (e.g. 'KATL'), Value = Config Data
    city_lookup = {}
    for name, info in CITIES.items():
        city_lookup[info[2]] = {'name': name, 'lat': info[0], 'lon': info[1]}

    for station in raw_data['data']:
        icao = station.get('station', '')
        
        # Handle "K"-prefix issues (IEM sometimes sends 'ATL' instead of 'KATL')
        if len(icao) == 3 and ("K"+icao) in city_lookup: 
            icao = "K"+icao

        temp = station.get('tmpf')
        if temp is None: continue
        
        lat, lon = station.get('lat'), station.get('lon')
        if not lat or not lon: continue

        # --- BRANCH A: Main City (Detailed Label) ---
        if icao in city_lookup:
            raw_metar = station.get('raw', '')
            cond = " "
            if raw_metar:
                clouds = extract_cloud_info(raw_metar)
                
                # FIX: Flatten dictionary to list for mapping function
                combined_clouds = clouds['low'] + clouds['mid'] + clouds['high']
                if clouds['vertical_visibility']:
                    combined_clouds.append(('OVC', clouds['vertical_visibility']))

                wx = extract_weather_phenomena(raw_metar)
                # Use Config Coords for sun calc to be consistent
                daytime = is_daytime(city_lookup[icao]['lat'], city_lookup[icao]['lon'])
                cond = map_metar_weather_to_condition(wx, combined_clouds, daytime)
            
            # Extract Detailed Data including Winds
            main_stations[icao] = {
                'name': city_lookup[icao]['name'],
                'lat': city_lookup[icao]['lat'], # FORCE Config Lat
                'lon': city_lookup[icao]['lon'], # FORCE Config Lon
                'temp_f': float(temp),
                'dew_point_f': float(station.get('dwpf', 0) or 0),
                'alt_inHg': float(station.get('alti', 0) or 0),
                'wind_spd': float(station.get('sknt', 0) or 0),
                'wind_dir': float(station.get('drct', 0) or 0),
                'pressure_trend': get_pressure_trend(raw_metar),
                'condition': cond,
                'flight_cat': get_flight_category(raw_metar)
            }
        
        # --- BRANCH B: Secondary Station (Mesonet Dot) ---
        else:
            # Bounds check: Only keep stations inside or near our map extent
            # We buffer by 1 degree so we don't have dots cutting off right at the edge
            if (MAP_EXTENT[2]-1 < lat < MAP_EXTENT[3]+1) and (MAP_EXTENT[0]-1 < lon < MAP_EXTENT[1]+1):
                secondary_list.append({
                    'lat': lat,
                    'lon': lon,
                    'temp_f': float(temp)
                })

    return main_stations, secondary_list

async def main():
    logger.info("==========================================")
    logger.info("   GEORGIA WEATHER MAP GENERATOR v3.2   ")
    logger.info("==========================================")

    # 1. Initialize Tools
    fetcher = DataFetcher()
    icon_gen = IconGenerator()
    
    # 2. Load Assets (Icons)
    logger.info("Loading assets...")
    icons_cache = icon_gen.load_or_generate_icons()

    # 3. Fetch Surface Data (Async)
    logger.info("Step 1: Fetching Surface Data...")
    raw_iem_data = await fetcher.get_multistate_weather()
    
    # Unpack the two lists (Labels vs Dots)
    station_data, mesonet_data = process_raw_station_data(raw_iem_data)
    logger.info(f" > Cities Matched: {len(station_data)} | Mesonet Dots: {len(mesonet_data)}")

    # 4. Fetch Model Data (Sync)
    logger.info("Step 2: Fetching Model Data...")
    rtma_data = fetcher.fetch_rtma_sync()
    marine_data = fetcher.fetch_marine_sync(MAP_EXTENT)
    
    # Fetch Overlay Layers
    logger.info("Step 2b: Fetching Overlays (Radar, WPC, GLM)...")
    radar_bytes = fetcher.fetch_radar_geotiff()
    lightning_datasets = fetcher.fetch_glm_lightning()
    
    # WPC: Layers 1-6 are fronts/troughs, 0-1 usually contain pressure centers
    wpc_fronts = fetcher.fetch_wpc_features([1, 2, 3, 4, 5, 6])
    wpc_pressure = fetcher.fetch_wpc_features([0, 1])
    
    spc_data = fetcher.fetch_spc_outlooks()

    # 5. Plotting
    logger.info("Step 3: Generating Map...")
    
    # Create Figure with correct background color
    fig = plt.figure(figsize=(16, 16), facecolor=COLORS['bg'])
    
    plotter = MapPlotter(fig)
    plotter.setup_map()

    # --- Draw Layers (Bottom to Top) ---
    
    # A. Marine Layer (Ocean Physics)
    if marine_data and marine_data[0] is not None:
        plotter.plot_marine_layer(marine_data)

    # B. Temperature Contours (Land)
    if rtma_data and rtma_data[0] is not None:
        logger.info(" > Plotting RTMA contours...")
        plotter.plot_contours(rtma_data)
    else:
        logger.warning(" > RTMA data missing, skipping contours.")

    # C. Radar Overlay (N0Q)
    if radar_bytes:
        plotter.plot_radar_layer(radar_bytes, rtma_data)

    # D. SPC Outlooks (Risk Areas)
    if spc_data:
        plotter.plot_spc_outlooks(spc_data)

    # E. WPC Fronts & Pressure Centers
    plotter.plot_wpc_features(wpc_fronts, wpc_pressure)

    # F. GLM Lightning
    if lightning_datasets:
        plotter.plot_lightning_layer(lightning_datasets)

    # G. Interstates
    plotter.draw_interstates(icon_gen)

    # H. Mesonet Dots (The small squares)
    plotter.plot_mesonet_points(mesonet_data, icon_gen)

    # I. Main City Labels (The complex boxes)
    plotter.plot_station_labels(station_data, icons_cache)
    
    # J. Legends & Colorbars
    plotter.draw_legends()
    plotter.add_colorbars()

    # K. Header
    current_time = datetime.now().strftime('%Y-%m-%d %I:%M %p')
    plotter.draw_header("GEORGIA WEATHER", f"UPDATED: {current_time}", bg_color='white', text_color='black')

    # 6. Save
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f"ga_weather_{timestamp}.png"
    filepath = OUTPUT_DIR / filename
    
    # CRITICAL FIX: Removed bbox_inches='tight' to fix stretching
    plt.savefig(filepath, format='png', facecolor=fig.get_facecolor(), dpi=150)
    plt.close(fig)
    
    logger.info(f"SUCCESS! Map saved to: {filepath}")

if __name__ == "__main__":
    # Windows-specific fix for asyncio loops
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Process cancelled by user.")
    except Exception as e:
        logger.exception("Critical Error in Main Loop")