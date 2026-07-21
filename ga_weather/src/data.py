import asyncio
import aiohttp
import requests
import logging
import json
import time
import re
import io
import gzip
import shutil
import numpy as np
import geopandas as gpd
import pandas as pd
import xarray as xr
from datetime import datetime, timezone, timedelta
from shapely.geometry import Polygon, MultiPolygon
from shapely.ops import unary_union
from scipy.ndimage import gaussian_filter
from siphon.catalog import TDSCatalog
from siphon.http_util import session_manager 
from xarray.backends import NetCDF4DataStore

# Local imports
from ..config import MAP_EXTENT, CACHE_DIR
from .utils import save_pickle_cache, load_pickle_cache

logger = logging.getLogger("ga_wx")

class DataFetcher:
    def __init__(self):
        self.iem_url = "https://mesonet.agron.iastate.edu/api/1/currents.json"
        self.headers = {"User-Agent": "(ga_wx_map_generator, contact@email.com)"}

    # =========================================================================
    # 1. ASYNC SURFACE DATA (IEM / SYNOPTIC)
    # =========================================================================
    
    async def fetch_state_iem(self, session, state):
        """Fetches a single state's weather data asynchronously."""
        try:
            async with session.get(self.iem_url, params={'state': state}, timeout=20) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception as e:
            logger.warning(f"Failed to fetch {state}: {e}")
        return None

    async def get_multistate_weather(self):
        """Fetches GA, AL, FL, SC, NC, TN concurrently."""
        states = ['GA', 'AL', 'FL', 'SC', 'NC', 'TN']
        combined = {'data': []}
        
        logger.info(f"Starting async fetch for: {states}")
        async with aiohttp.ClientSession() as session:
            tasks = [self.fetch_state_iem(session, s) for s in states]
            results = await asyncio.gather(*tasks)
            for res in results:
                if res and 'data' in res:
                    combined['data'].extend(res['data'])
        return combined

    # =========================================================================
    # 2. MODEL DATA (RTMA, HRRR, RAP, MARINE)
    # =========================================================================

    def fetch_rtma_sync(self):
        """Fetches RTMA 2.5km Surface Data with Dynamic Variable Lookup."""
        logger.info("Fetching RTMA High-Res Model Data...")
        try:
            buffer = 0.5
            bbox = [MAP_EXTENT[2]-buffer, MAP_EXTENT[3]+buffer, MAP_EXTENT[0]-buffer, MAP_EXTENT[1]+buffer]
            
            cat_url = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RTMA/CONUS_2p5km/latest.xml'
            cat = TDSCatalog(cat_url)
            ds = cat.datasets[0]
            ncss = ds.subset()
            
            # Dynamic Variable Finder
            available_vars = set(ncss.variables)
            def find_var(options):
                for name in options:
                    if name in available_vars: return name
                for name in available_vars:
                    if 'error' in name.lower() or 'uncertainty' in name.lower(): continue
                    if options[0].split('_')[0] in name: return name 
                return None

            temp_var = find_var(['Temperature_height_above_ground', 'Temperature_surface', 'tmp2m'])
            dew_var  = find_var(['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface', 'dpt2m'])
            u_var    = find_var(['u-component_of_wind_height_above_ground', 'u-component_of_wind_isobaric'])
            v_var    = find_var(['v-component_of_wind_height_above_ground', 'v-component_of_wind_isobaric'])

            if not all([temp_var, dew_var, u_var, v_var]):
                logger.warning("RTMA variables missing.")
                return None

            query = ncss.query()
            query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
            query.accept('netcdf4')
            query.add_lonlat(True)
            query.variables(temp_var, dew_var, u_var, v_var)
            
            data = ncss.get_data(query)
            
            lat_var = next((v for v in data.variables if 'lat' in v.lower()), 'lat')
            lon_var = next((v for v in data.variables if 'lon' in v.lower()), 'lon')
            
            lat = data.variables[lat_var][:]
            lon = data.variables[lon_var][:]
            temp_k = data.variables[temp_var][:].squeeze()
            dew_k = data.variables[dew_var][:].squeeze()
            u_ms = data.variables[u_var][:].squeeze()
            v_ms = data.variables[v_var][:].squeeze()
            
            temp_f = (temp_k - 273.15) * 9/5 + 32
            dew_f = (dew_k - 273.15) * 9/5 + 32
            u_kts = u_ms * 1.94384
            v_kts = v_ms * 1.94384
            
            return lat, lon, temp_f, dew_f, u_kts, v_kts

        except Exception as e:
            logger.error(f"RTMA Fetch Failed: {e}")
            return None

    def fetch_hrrr_sync(self):
        """Fetches HRRR Precip Type (Categorical Snow/Ice/FrzRain)."""
        logger.info("Fetching HRRR Precip Type Data...")
        try:
            buffer = 0.5
            bbox = [MAP_EXTENT[2]-buffer, MAP_EXTENT[3]+buffer, MAP_EXTENT[0]-buffer, MAP_EXTENT[1]+buffer]

            cat_url = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml'
            cat = TDSCatalog(cat_url)
            ds = cat.datasets[0]
            ncss = ds.subset()
            
            query = ncss.query()
            query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
            query.accept('netcdf4')
            query.add_lonlat(True)
            
            vars_to_fetch = [
                "Categorical_snow_surface",
                "Categorical_ice_pellets_surface",
                "Categorical_freezing_rain_surface"
            ]
            
            # Check availability
            avail = set(ncss.variables)
            valid = [v for v in vars_to_fetch if v in avail]
            if not valid: return None

            query.variables(*valid)
            data = ncss.get_data(query)

            lat = data.variables['lat'][:]
            lon = data.variables['lon'][:]
            
            def get_grid(name):
                return data.variables[name][:].squeeze() if name in data.variables else np.zeros_like(lat)

            cat_snow = get_grid("Categorical_snow_surface")
            cat_ice = get_grid("Categorical_ice_pellets_surface")
            cat_fzra = get_grid("Categorical_freezing_rain_surface")
            
            return lat, lon, cat_snow, cat_ice, cat_fzra

        except Exception as e:
            logger.error(f"HRRR Fetch Failed: {e}")
            return None

    def fetch_rap_sync(self):
        """Fetches RAP MSLP for Isobars."""
        logger.info("Fetching RAP MSLP...")
        try:
            buffer = 3.0
            bbox = [MAP_EXTENT[2]-buffer, MAP_EXTENT[3]+buffer, MAP_EXTENT[0]-buffer, MAP_EXTENT[1]+buffer]
            
            cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml')
            ds = cat.datasets[0]
            ncss = ds.subset()
            
            query = ncss.query()
            query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
            query.accept('netcdf4')
            query.add_lonlat(True)
            
            # RAP Variable name often changes
            candidates = ['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl', 'MSL_pressure_surface']
            avail = set(ncss.variables)
            var_name = next((c for c in candidates if c in avail), None)
            
            if not var_name: return None
            query.variables(var_name)
            
            data = ncss.get_data(query)
            
            lat_var = next((v for v in data.variables if 'lat' in v.lower()), 'lat')
            lon_var = next((v for v in data.variables if 'lon' in v.lower()), 'lon')

            lat = data.variables[lat_var][:]
            lon = data.variables[lon_var][:]
            p_pa = data.variables[var_name][:].squeeze()
            
            p_mb = gaussian_filter(p_pa / 100.0, sigma=1.0)
            return lat, lon, p_mb
            
        except Exception as e:
            logger.error(f"RAP Fetch Failed: {e}")
            return None

    def fetch_marine_sync(self, extent):
        """Fetches NOAA RTOFS (Global Ocean) Data."""
        logger.info("Fetching Marine Data (RTOFS)...")
        dates_to_try = [datetime.now(timezone.utc), datetime.now(timezone.utc) - timedelta(days=1)]
        base_url = "https://nomads.ncep.noaa.gov/dods/rtofs/rtofs_global{date}/rtofs_glo_2ds_forecast_3hrly_prog"

        for date_obj in dates_to_try:
            date_str = date_obj.strftime('%Y%m%d')
            url = base_url.format(date=date_str)
            try:
                ds = xr.open_dataset(url, decode_times=False)
                lat_min, lat_max = extent[2]-1, extent[3]+1
                lon_min, lon_max = extent[0]-1, extent[1]+1
                
                if ds.lon.min() >= 0:
                    lon_min = (lon_min + 360) % 360
                    lon_max = (lon_max + 360) % 360
                    if lon_min > lon_max: lon_min, lon_max = lon_max, lon_min

                ds_sub = ds.isel(time=0).sel(lat=slice(lat_min, lat_max), lon=slice(lon_min, lon_max))
                if 'sst' not in ds_sub: continue

                lats = ds_sub.lat.values
                lons = ds_sub.lon.values
                lons = np.where(lons > 180, lons - 360, lons) # Normalize
                w_temp = ds_sub['sst'].values.squeeze()
                w_u = ds_sub['u_velocity'].values.squeeze()
                w_v = ds_sub['v_velocity'].values.squeeze()
                
                if np.nanmax(w_temp) < 100: w_temp = w_temp + 273.15
                return lats, lons, w_temp, w_u, w_v
            except Exception: continue
        return None

    # =========================================================================
    # 3. IMAGERY (RADAR, SATELLITE, GLM)
    # =========================================================================

    def fetch_satellite_sync(self):
        """Fetches GOES-16 Band 13 (IR)."""
        logger.info("Fetching Satellite Data...")
        dates_to_try = [datetime.now(timezone.utc), datetime.now(timezone.utc) - timedelta(days=1)]
        for date_to_try in dates_to_try:
            try:
                catalog_url = ('https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/products/'
                               'CloudAndMoistureImagery/CONUS/Channel13/{:%Y%m%d}/catalog.xml'.format(date_to_try))
                cat = TDSCatalog(catalog_url)
                if not cat.datasets: continue
                
                dataset = cat.datasets[-1]
                ds = dataset.remote_access(service='OPENDAP')
                ds = NetCDF4DataStore(ds)
                ds = xr.open_dataset(ds)
                
                dat = ds.metpy.parse_cf('Sectorized_CMI')
                sat_proj = dat.metpy.cartopy_crs
                x = dat['x'].values
                y = dat['y'].values
                bt = dat.values - 273.15
                return bt, x, y, sat_proj
            except Exception: continue
        return None

    def fetch_radar_geotiff(self):
        """Downloads the N0Q Radar GeoTIFF bytes."""
        logger.info("Fetching N0Q Radar GeoTIFF...")
        url = 'https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.tif.Z'
        try:
            r = requests.get(url, timeout=20)
            if r.status_code == 200:
                return r.content
        except Exception as e:
            logger.warning(f"Radar download failed: {e}")
        return None

    def fetch_glm_lightning(self):
        """Crawls THREDDS for the latest GLM data."""
        logger.info("Fetching GLM Lightning Data...")
        session_manager.set_session_options(headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/91.0.4472.124 Safari/537.36"
        })
        start_url = 'https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/products/catalog.xml'
        
        try:
            cat = TDSCatalog(start_url)
            glm_refs = [x for x in cat.catalog_refs.keys() if "GLM" in x or "Lightning" in x]
            if not glm_refs: return None
            
            current_url = f'https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/products/{glm_refs[0]}/catalog.xml'
            date_folder_url = None
            date_pattern = re.compile(r'^\d{8}$')
            
            for i in range(5):
                cat = TDSCatalog(current_url)
                refs = list(cat.catalog_refs.keys())
                
                date_match = next((r for r in refs if date_pattern.match(r)), None)
                if date_match:
                    today = datetime.now(timezone.utc).strftime('%Y%m%d')
                    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y%m%d')
                    target = today if today in refs else yesterday
                    if target in refs:
                        date_folder_url = current_url.replace("catalog.xml", f"{target}/catalog.xml")
                        break
                
                next_dir = None
                if "CONUS" in refs: next_dir = "CONUS"
                elif refs: next_dir = refs[0]
                
                if next_dir: current_url = current_url.replace("catalog.xml", f"{next_dir}/catalog.xml")
                else: break

            if not date_folder_url: return None

            cat = TDSCatalog(date_folder_url)
            if not cat.datasets: return None
            return cat.datasets[-12:] if len(cat.datasets) > 12 else cat.datasets[:]

        except Exception as e:
            logger.warning(f"GLM Fetch Error: {e}")
            return None

    # =========================================================================
    # 4. WPC, SPC & ALERTS
    # =========================================================================

    def fetch_wpc_features(self, layer_ids):
        """Fetches WPC data (Fronts or Pressure) from ArcGIS."""
        base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
        gdfs = []
        for lid in layer_ids:
            try:
                url = f"{base_url}/{lid}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
                r = requests.get(url, timeout=5)
                if r.status_code == 200:
                    d = r.json()
                    if d.get('features'):
                        gdfs.append(gpd.GeoDataFrame.from_features(d['features']))
            except: continue
        
        if not gdfs: return gpd.GeoDataFrame()
        full = pd.concat(gdfs, ignore_index=True)
        if full.crs is None: full.set_crs("EPSG:4326", inplace=True)
        return full

    def fetch_spc_outlooks(self):
        """Fetches SPC Convective and Fire Outlooks."""
        endpoints = [
            ("https://www.spc.noaa.gov/products/outlook/day1otlk_cat.lyr.geojson", "Convective"),
            ("https://www.spc.noaa.gov/products/fire_wx/day1firewx_cat.lyr.geojson", "Fire") 
        ]
        features = []
        for url, cat in endpoints:
            try:
                r = requests.get(url, timeout=5)
                if r.status_code == 200:
                    features.extend(r.json().get('features', []))
            except: pass
        return features

    def load_nws_zone_lookup(self, state="GA"):
        """Fetches and caches NWS Zones (UGC)."""
        cache_name = f"nws_zones_{state}.pkl"
        cached = load_pickle_cache(cache_name, 86400 * 30)
        if cached: return cached
        
        logger.info(f"Fetching zones for {state}...")
        try:
            r = requests.get(f"https://mesonet.agron.iastate.edu/geojson/ugc.py?state={state}", timeout=15)
            zones = {}
            if r.status_code == 200:
                data = r.json()
                for feat in data.get('features', []):
                    code = feat['properties'].get('code')
                    geo = feat.get('geometry')
                    if code and geo:
                        if geo['type'] == 'Polygon': zones[code] = Polygon(geo['coordinates'][0])
                        elif geo['type'] == 'MultiPolygon': zones[code] = MultiPolygon([Polygon(p[0]) for p in geo['coordinates']])
                save_pickle_cache(cache_name, zones)
                return zones
        except Exception as e:
            logger.error(f"Failed to fetch zones: {e}")
        return {}

    def _fetch_single_zone(self, zone_id):
        url = f"https://api.weather.gov/zones/forecast/{zone_id}"
        for _ in range(3):
            try:
                r = requests.get(url, headers=self.headers, timeout=10)
                if r.status_code == 200:
                    geo = r.json().get('geometry')
                    if geo:
                        if geo['type'] == 'Polygon': return Polygon(geo['coordinates'][0])
                        elif geo['type'] == 'MultiPolygon': return MultiPolygon([Polygon(p[0]) for p in geo['coordinates']])
            except: time.sleep(1)
        return None

    def get_nws_alerts(self, state, zone_lookup):
        """Fetches active NWS alerts with geometry resolution."""
        url = 'https://api.weather.gov/alerts/active?area=' + state
        alerts = []
        try:
            r = requests.get(url, headers=self.headers, timeout=20)
            if r.status_code != 200: return []
            
            features = r.json().get('features', [])
            for feat in features:
                props = feat.get('properties', {})
                event = props.get("event", "Unknown")
                polygons = []
                
                # 1. Explicit Poly
                if feat.get('geometry'):
                    geo = feat['geometry']
                    if geo['type'] == 'Polygon': polygons.append(geo['coordinates'][0])
                    elif geo['type'] == 'MultiPolygon': polygons.extend([p[0] for p in geo['coordinates']])
                
                # 2. Zone Poly
                else:
                    geoms = []
                    for code in props.get('geocode', {}).get('UGC', []):
                        if code not in zone_lookup:
                            poly = self._fetch_single_zone(code)
                            if poly: zone_lookup[code] = poly
                        if code in zone_lookup:
                            geoms.append(zone_lookup[code])
                    if geoms:
                        combined = unary_union(geoms)
                        if combined.geom_type == 'Polygon': polygons.append(list(combined.exterior.coords))
                        elif combined.geom_type == 'MultiPolygon': 
                            polygons.extend([list(p.exterior.coords) for p in combined.geoms])
                
                if polygons:
                    # Map colors (Basic version, you can enhance in plotting)
                    color = "#808080"
                    if "Tornado" in event: color = "#9900FF"
                    elif "Severe" in event: color = "#A50000"
                    elif "Flood" in event: color = "#00FF00"
                    
                    alerts.append({
                        "event": event,
                        "headline": props.get("headline"),
                        "polygons": polygons,
                        "color": color
                    })
            return alerts
        except Exception as e:
            logger.error(f"Alert Error: {e}")
            return []