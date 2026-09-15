import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.lines as mlines
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
from matplotlib.offsetbox import AnnotationBbox, TextArea, HPacker, VPacker, OffsetImage
import numpy as np
import logging
import rasterio
import gzip
import io
import unlzw3
import colorsys
import warnings
from shapely.geometry import Polygon
from scipy.ndimage import gaussian_filter
from scipy.interpolate import griddata
from metpy.plots import USCOUNTIES, ctables, ColdFront, WarmFront, StationaryFront, OccludedFront
from metpy.calc import wind_components
from metpy.units import units
from matplotlib.colors import Normalize, LinearSegmentedColormap, to_hex, LightSource, to_rgb
import xarray as xr
from xarray.backends import NetCDF4DataStore

# Config
from ..config import MAP_EXTENT, COLORS, CUSTOM_LAYOUTS, FLIGHT_CATEGORY_COLORS, CACHE_DIR, INTERSTATE_LOCS, PROJECT_ROOT
from .utils import calc_marine_physics, calculate_feels_like
import fb_softfail            # records a layer this file draws but loses

logger = logging.getLogger("ga_wx")

class MapPlotter:
    def __init__(self, fig):
        self.fig = fig
        self.ax = None
        self.text_outline = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]
        
        # Temp Colormap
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
        self.temp_cmap = LinearSegmentedColormap.from_list('custom_cmap', normalized_stops)
        self.temp_norm = Normalize(vmin=min_val, vmax=max_val)

    def setup_map(self):
        """Initializes Layers: Topo, Counties, Rivers, Roads."""
        self.ax = self.fig.add_axes([0.09, 0.12, 0.83, 0.73], projection=ccrs.PlateCarree())
        self.ax.set_extent(MAP_EXTENT, crs=ccrs.PlateCarree())

        # 1. Topography
        self._add_topography()

        # 2. Base Features
        self.ax.add_feature(cfeature.OCEAN, zorder=0, facecolor=COLORS['ocean'])
        self.ax.add_feature(cfeature.LAND, zorder=0.4, facecolor='none', alpha=0.0) 

        # 3. COUNTIES
        try:
            self.ax.add_feature(USCOUNTIES.with_scale('20m'), edgecolor=COLORS['county_border'], 
                                facecolor="none", linewidth=1.2, linestyle='-.', zorder=2, alpha=0.8)
        except Exception: fb_softfail.note_current('county boundaries')

        # 4. RIVERS
        self.ax.add_feature(cfeature.RIVERS, edgecolor='#4682B4', linewidth=0.8, zorder=1.7)

        # 5. ROADS (Interstates)
        try:
            roads = cfeature.NaturalEarthFeature(category='cultural', name='roads', scale='10m', facecolor='none')
            self.ax.add_feature(roads, edgecolor=COLORS['road_major'], linewidth=1.5, zorder=3)
        except: fb_softfail.note_current('roads')

        # 6. States & Coastlines
        self.ax.add_feature(cfeature.COASTLINE, edgecolor='navy', linewidth=0.8, zorder=3)
        self.ax.add_feature(cfeature.STATES, zorder=4, edgecolor='black', linewidth=1.5)

        # 7. Gridlines
        gl = self.ax.gridlines(draw_labels=True, linewidth=1.0, color="#3932A0", alpha=0.8, linestyle='--')
        gl.top_labels = False; gl.right_labels = False
        gl.xlabel_style = {'size': 10, 'path_effects': self.text_outline, 'fontweight': 'bold', 'color': 'white'}
        gl.ylabel_style = {'size': 10, 'path_effects': self.text_outline, 'fontweight': 'bold', 'color': 'white'}

    def _add_topography(self):
        tif_path = CACHE_DIR / "NE1_HR_LC_SR_W_DR.tif"
        if not tif_path.exists(): return 
        try:
            with rasterio.open(tif_path) as src:
                west, east, south, north = MAP_EXTENT
                window = src.window(west, south, east, north)
                data = src.read((1, 2, 3), window=window)
                win_transform = src.window_transform(window)
                if data.size == 0: return
                grayscale = (0.299 * data[0] + 0.587 * data[1] + 0.114 * data[2])
                grayscale = np.clip(grayscale, 50, 200)
                grayscale_norm = (grayscale - 50) / 150.0
                ls = LightSource(azdeg=315, altdeg=45)
                shaded_rgb = ls.shade(grayscale_norm, cmap=plt.cm.gray, vert_exag=1.5, blend_mode='soft')
                extent_img = (win_transform[2], win_transform[2] + win_transform[0] * grayscale.shape[1],
                              win_transform[5] + win_transform[4] * grayscale.shape[0], win_transform[5])
                self.ax.imshow(shaded_rgb, origin='upper', extent=extent_img, transform=ccrs.PlateCarree(), zorder=0.5, alpha=1.0)
        except Exception: fb_softfail.note_current('image layer (add topography)')

    # --- GLOSS GENERATOR ---
    def create_aggressive_gloss(self, base_color, n_points=256):
        if base_color == 'white' or base_color == '#FFFFFF':
            c_top, c_mid_upper, c_mid_lower, c_bot = (1.0, 1.0, 1.0), (0.9, 0.9, 0.9), (0.6, 0.6, 0.6), (0.85, 0.85, 0.85)
        elif base_color == 'black' or base_color == '#000000':
            c_top, c_mid_upper, c_mid_lower, c_bot = (0.4, 0.4, 0.4), (0.1, 0.1, 0.1), (0.0, 0.0, 0.0), (0.15, 0.15, 0.15)
        else:
            rgb = to_rgb(base_color)
            h, s, v = colorsys.rgb_to_hsv(*rgb)
            c_top = colorsys.hsv_to_rgb(h, max(0, s-0.3), min(1.0, v*1.5))
            c_mid_upper = rgb
            c_mid_lower = colorsys.hsv_to_rgb(h, min(1.0, s+0.1), v*0.7)
            c_bot = colorsys.hsv_to_rgb(h, s, min(1.0, v*1.1))

        half_n = n_points // 2
        R = np.concatenate([np.linspace(c_top[0], c_mid_upper[0], half_n), np.linspace(c_mid_lower[0], c_bot[0], half_n)])
        G = np.concatenate([np.linspace(c_top[1], c_mid_upper[1], half_n), np.linspace(c_mid_lower[1], c_bot[1], half_n)])
        B = np.concatenate([np.linspace(c_top[2], c_mid_upper[2], half_n), np.linspace(c_mid_lower[2], c_bot[2], half_n)])
        return np.transpose(np.dstack((R, G, B)), (1, 0, 2))

    def draw_header(self, title, sub_title, bg_color='white', text_color='black'):
        header_x, header_w = 0.13, 0.87
        ax_title = self.fig.add_axes([header_x, 0.94, header_w, 0.06], zorder=9)
        ax_title.set_axis_off()
        gloss_grad = self.create_aggressive_gloss(bg_color)
        ax_title.imshow(gloss_grad, aspect='auto', extent=[0, 1, 0, 1])
        ax_title.plot([0, 1], [0.98, 0.98], color='white', alpha=0.6, linewidth=1, transform=ax_title.transAxes)

        outline = 'white' if text_color == 'black' else 'black'
        self.fig.text(header_x + 0.02, 0.97, title.upper(), color=text_color, fontsize=26, fontweight='bold', 
                      ha='left', va='center', zorder=12,
                      path_effects=[pe.withStroke(linewidth=2, foreground=outline)])

        ax_sub = self.fig.add_axes([header_x, 0.88, header_w, 0.06], zorder=9)
        ax_sub.set_axis_off()
        black_gloss = self.create_aggressive_gloss('black')
        ax_sub.imshow(black_gloss, aspect='auto', extent=[0, 1, 0, 1])
        ax_sub.plot([0, 1], [0.95, 0.95], color='white', alpha=0.3, linewidth=0.5, transform=ax_sub.transAxes)
        self.fig.text(header_x + 0.02, 0.91, sub_title.upper(), color='white', fontsize=14, fontweight='bold', ha='left', va='center', zorder=12)
        
        ax_logo = self.fig.add_axes([0.005, 0.875, 0.12, 0.12], zorder=15)
        ax_logo.set_axis_off()
        ax_logo.add_patch(mpatches.FancyBboxPatch((0,0), 1, 1, boxstyle="round,pad=0.01", 
                                                  facecolor='black', edgecolor=bg_color, linewidth=3, transform=ax_logo.transAxes))
        logo_path = PROJECT_ROOT / "boxlogo2.png"
        if logo_path.exists():
            try: ax_logo.imshow(plt.imread(str(logo_path)))
            except: self.fig.text(0.065, 0.935, "GA\nWX", color='white', fontsize=22, fontweight='bold', ha='center', va='center', zorder=16)
        else: self.fig.text(0.065, 0.935, "GA\nWX", color='white', fontsize=22, fontweight='bold', ha='center', va='center', zorder=16)
        
        ax_live = self.fig.add_axes([0.92, 0.89, 0.07, 0.04], zorder=13)
        ax_live.set_axis_off()
        cyan_gloss = self.create_aggressive_gloss('#00AEEF')
        ax_live.imshow(cyan_gloss, aspect='auto', extent=[0, 1, 0, 1])
        self.fig.text(0.955, 0.91, "LIVE", color='white', fontsize=12, fontweight='bold', ha='center', va='center', zorder=14)

    # --- RADAR (Fast Mode & Safe) ---
    def plot_radar_layer(self, raw_bytes, rtma_data=None):
        if not raw_bytes: return
        logger.info("Processing Radar Layer (Fast Mode)...")
        warnings.filterwarnings("ignore", category=rasterio.errors.NotGeoreferencedWarning)
        
        try:
            if raw_bytes[:2] == b'\x1f\x8b': data = gzip.decompress(raw_bytes)
            else: data = unlzw3.unlzw(raw_bytes)
            
            with io.BytesIO(data) as memfile:
                with rasterio.open(memfile) as src:
                    # Identity Check
                    if src.transform.is_identity or src.bounds.left == 0.0:
                        raw_grid = src.read(1)
                        height, width = raw_grid.shape
                        west, south, east, north = -126.0, 23.0, -66.0, 50.0
                    else:
                        west, east, south, north = MAP_EXTENT
                        window = src.window(west-1, south-1, east+1, north+1)
                        raw_grid = src.read(1, window=window)
                        height, width = raw_grid.shape

                    lons = np.linspace(west, east, width)
                    lats = np.linspace(north, south, height)
                    r_lons, r_lats = np.meshgrid(lons, lats)
                    extent = [west, east, south, north]

            # Calculation
            dbz = (raw_grid.astype(np.float32) * 0.5) - 32.5
            # Fix: Handle NaNs or infinite values to prevent gray box
            dbz = np.nan_to_num(dbz, nan=-999.0)
            
            dbz = gaussian_filter(dbz, sigma=1.5)
            mask_clear = dbz < 5
            
            is_snow = np.zeros_like(dbz, dtype=bool)
            if rtma_data:
                t_lat, t_lon, temp_f, _, _, _ = rtma_data
                points = np.column_stack((t_lon.flatten(), t_lat.flatten()))
                try:
                    radar_temp = griddata(points, temp_f.flatten(), (r_lons, r_lats), method='nearest')
                    is_snow = radar_temp < 34.0
                except: pass

            dbz_snow = np.ma.masked_where(mask_clear | ~is_snow, dbz)
            dbz_rain = np.ma.masked_where(mask_clear | is_snow, dbz)

            rain_cmap = ctables.registry.get_colortable('NWSReflectivity')
            self.ax.imshow(dbz_rain, origin='upper', extent=extent, transform=ccrs.PlateCarree(),
                           cmap=rain_cmap, vmin=5, vmax=80, zorder=4.0, alpha=0.75)
            
            snow_cmap = LinearSegmentedColormap.from_list("snow", ['#F0FFFF', '#0000FF'])
            self.ax.imshow(dbz_snow, origin='upper', extent=extent, transform=ccrs.PlateCarree(),
                           cmap=snow_cmap, vmin=5, vmax=50, zorder=4.3, alpha=0.75)
        except Exception as e:
            logger.error(f"Radar Plot Error: {e}")

    # --- LIGHTNING ---
    def plot_lightning_layer(self, datasets):
        if not datasets: return
        logger.info(f"Plotting GLM Lightning ({len(datasets)} files)...")
        acc_x, acc_y = [], []
        for ds_ref in datasets:
            try:
                ncss = ds_ref.subset()
                query = ncss.query()
                query.lonlat_box(north=37, south=28, east=-78, west=-88)
                query.accept('netcdf4')
                query.variables('flash_extent_density')
                data = ncss.get_data(query)
                ds = xr.open_dataset(NetCDF4DataStore(data))
                if 'flash_extent_density' in ds:
                    dat = ds['flash_extent_density']
                    mask = dat.values > 0
                    if np.any(mask):
                        lats = ds.coords['latitude'].values
                        lons = ds.coords['longitude'].values
                        acc_x.extend(lons[mask])
                        acc_y.extend(lats[mask])
            except: continue
        if acc_x:
            self.ax.scatter(acc_x, acc_y, marker='P', s=45, c='#FFD700', edgecolors='black', 
                            linewidth=0.8, transform=ccrs.PlateCarree(), zorder=105, label='Lightning')

    # --- WPC ---
    def plot_wpc_features(self, fronts_gdf, pressure_gdf):
        if not fronts_gdf.empty:
            logger.info("Plotting Fronts...")
            for _, row in fronts_gdf.iterrows():
                ftype = str(row.get('type', '')).upper() 
                style = {'color': 'gray', 'lw': 1} 
                if 'COLD' in ftype: style = {'color': 'blue', 'lw': 2, 'path_effects': [ColdFront(size=6, spacing=1.0)]}
                elif 'WARM' in ftype: style = {'color': 'red', 'lw': 2, 'path_effects': [WarmFront(size=6, spacing=1.0)]}
                elif 'STAT' in ftype: style = {'color': 'red', 'lw': 2, 'path_effects': [StationaryFront(size=6, spacing=1.0)]}
                elif 'OCCL' in ftype: style = {'color': 'purple', 'lw': 2, 'path_effects': [OccludedFront(size=6, spacing=1.0)]}
                if row.geometry.geom_type == 'LineString':
                    x, y = row.geometry.xy
                    self.ax.plot(x, y, transform=ccrs.PlateCarree(), zorder=15, **style)

        if not pressure_gdf.empty:
            logger.info("Plotting Pressure Centers...")
            for _, row in pressure_gdf.iterrows():
                ptype = str(row.get('type', '')).upper()
                geom = row.geometry.centroid
                icon_name = "high.png" if "H" in ptype else "low.png"
                icon_path = PROJECT_ROOT / "icons" / icon_name
                if icon_path.exists():
                    img = plt.imread(str(icon_path))
                    imbox = OffsetImage(img, zoom=0.15)
                    ab = AnnotationBbox(imbox, (geom.x, geom.y), frameon=False, zorder=16)
                    self.ax.add_artist(ab)
                else:
                    color = 'blue' if "H" in ptype else 'red'
                    self.ax.text(geom.x, geom.y, ptype, color=color, fontsize=20, fontweight='bold', 
                                 ha='center', va='center', transform=ccrs.PlateCarree(), zorder=16)

    # --- SPC ---
    def plot_spc_outlooks(self, features):
        if not features: return
        logger.info("Plotting SPC Outlooks...")
        spc_colors = {"TSTM": "#C1E9C1", "MRGL": "#006400", "SLGT": "#FFD700", "ENH": "#FFA500", "MDT": "#FF0000", "HIGH": "#FF00FF"}
        for feat in features:
            props = feat.get('properties', {})
            label = props.get('LABEL')
            if label not in spc_colors: continue
            try:
                coords = feat['geometry']['coordinates']
                poly = mpatches.Polygon(coords[0], closed=True, transform=ccrs.PlateCarree(),
                                        facecolor='none', edgecolor=spc_colors[label], hatch='///', linewidth=1.5, zorder=4.5)
                self.ax.add_patch(poly)
            except: pass

    # --- LAYERS ---
    def plot_marine_layer(self, marine_data):
        if not marine_data or marine_data[0] is None: return
        logger.info("Plotting Marine Layer...")
        lats, lons, w_temp, w_u, w_v = marine_data
        vort, w_c = calc_marine_physics(w_temp, w_u, w_v, 70, 10)
        levels = [-0.0001, -0.00005, 0.00005, 0.0001]
        self.ax.contour(lons, lats, vort, levels=levels, colors=['blue', 'cyan', 'orange', 'red'], 
                        linewidths=0.8, alpha=0.6, transform=ccrs.PlateCarree(), zorder=1.56)
        self.ax.streamplot(lons, lats, w_u, w_v, color='white', density=1.5, linewidth=0.5, 
                           arrowsize=0.6, transform=ccrs.PlateCarree(), zorder=1.58)

    def plot_contours(self, rtma_data):
        if not rtma_data or rtma_data[0] is None: return
        lat, lon, temp, _, _, _ = rtma_data
        grid_z = gaussian_filter(temp, sigma=0.5)
        boundaries = np.arange(-100, 131, 2)
        self.ax.contourf(lon, lat, grid_z, levels=boundaries, cmap=self.temp_cmap, norm=self.temp_norm, 
                         transform=ccrs.PlateCarree(), zorder=1.5, alpha=0.50, extend='both')

    def plot_mesonet_points(self, station_list, icon_gen):
        square_cache = {} 
        for st in station_list:
            lat, lon, temp = st['lat'], st['lon'], st['temp_f']
            if not (MAP_EXTENT[2] < lat < MAP_EXTENT[3] and MAP_EXTENT[0] < lon < MAP_EXTENT[1]): continue
            color_rgba = self.temp_cmap(self.temp_norm(temp))
            color_hex = to_hex(color_rgba)
            temp_int = int(round(temp))
            if temp_int not in square_cache:
                icon_arr = icon_gen.create_glossy_square(color_hex, size=15)
                square_cache[temp_int] = OffsetImage(icon_arr, zoom=0.6)
            ab = AnnotationBbox(square_cache[temp_int], (lon, lat), frameon=False, pad=0, zorder=19)
            self.ax.add_artist(ab)

    def plot_station_labels(self, station_data, icons_cache):
        def get_props(color_hex, fsize=12, is_bold=True):
            return dict(color='black', fontsize=fsize, fontweight='bold' if is_bold else 'normal',
                        path_effects=[pe.withStroke(linewidth=2.5, foreground=color_hex), pe.Normal()],
                        bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.2", facecolor='white', edgecolor=color_hex, linewidth=2.5, alpha=0.95))
        
        props_temp = get_props('#FF0000', 15)
        props_dew  = get_props('#32CD32', 12)
        props_alt  = get_props('#4682B4', 12)
        props_cond = get_props('#555555', 12, False)
        props_footer = dict(color='white', fontsize=11, fontweight='bold', path_effects=[pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()],
                            bbox=dict(boxstyle="round,pad=0.2,rounding_size=0.8", facecolor='#555555', edgecolor='none', alpha=0.9))

        for icao, data in station_data.items():
            city_name = data.get('name')
            if not city_name or city_name not in CUSTOM_LAYOUTS: continue
            layout = CUSTOM_LAYOUTS[city_name]
            base_lat, base_lon = data['lat'], data['lon']
            
            self.ax.plot([base_lon, layout['pos'][0]], [base_lat, layout['pos'][1]], color='black', ls=':', lw=2.5, zorder=25,
                         path_effects=[pe.withStroke(linewidth=4, foreground='white', alpha=0.7)])

            cat = data.get('flight_cat', 'N/A')
            c_color = FLIGHT_CATEGORY_COLORS.get(cat, 'white')
            self.ax.scatter(base_lon, base_lat, c=c_color, s=175, edgecolors='black', zorder=30, transform=ccrs.PlateCarree())

            w_spd = data.get('wind_spd', 0); w_dir = data.get('wind_dir', 0)
            if w_spd and w_dir:
                try:
                    u, v = wind_components(w_spd * units.knots, w_dir * units.degrees)
                    self.ax.barbs(base_lon, base_lat, u.m, v.m, length=7, pivot='tip', color='#3500C7', linewidth=2.0, transform=ccrs.PlateCarree(), zorder=21)
                except: fb_softfail.note_current('wind barbs (station labels)')

            name_props = dict(color='white', fontsize=13, fontweight='bold', path_effects=[pe.withStroke(linewidth=3, foreground='black'), pe.Normal()],
                              bbox=dict(boxstyle="round,pad=0.3", facecolor='black', edgecolor='#FF0044', linewidth=2.5, alpha=1.0))
            name_txt = TextArea(city_name.upper(), textprops=name_props)

            temp_txt = TextArea(f" {data.get('temp_f', 0):.0f}° ", textprops=props_temp)
            cond_str = data.get('condition', '').replace("Mostly", "Msly").replace("Partly", "Ptly")
            cond_txt = TextArea(f" {cond_str[:9]} ", textprops=props_cond)
            col_left = VPacker(children=[temp_txt, cond_txt], align="right", pad=0, sep=4)

            dew_txt = TextArea(f" DP {data.get('dew_point_f', 0):.0f}° ", textprops=props_dew)
            alt_val = data.get('alt_inHg', 0.0); arr = data.get('pressure_trend', '')
            alt_str = f" {alt_val:.2f}\"{arr} " if alt_val else " --- "
            alt_txt = TextArea(alt_str, textprops=props_alt)
            col_right = VPacker(children=[dew_txt, alt_txt], align="left", pad=0, sep=4)

            icon_key = data.get('condition', 'Sunny')
            if icon_key not in icons_cache: icon_key = 'Sunny'
            icon_box = OffsetImage(icons_cache[icon_key], zoom=0.38)

            grid_row = HPacker(children=[col_left, icon_box, col_right], align="center", pad=0, sep=5)

            extras = []
            fl_label, fl_val = calculate_feels_like(data.get('temp_f'), data.get('dew_point_f'), w_spd)
            if fl_label: extras.append(f"{fl_label} {fl_val}°")
            if w_spd >= 5: extras.append(f"W {w_spd:.0f}kt")
            
            if extras:
                footer_txt = TextArea(f" {' | '.join(extras)} ", textprops=props_footer)
                grid_with_footer = VPacker(children=[grid_row, footer_txt], align="center", pad=0, sep=5)
                final_assembly = VPacker(children=[name_txt, grid_with_footer], align="center", pad=0, sep=2)
            else:
                final_assembly = VPacker(children=[name_txt, grid_row], align="center", pad=0, sep=2)
            
            ab = AnnotationBbox(final_assembly, layout['pos'], frameon=False, pad=0, zorder=35)
            self.ax.add_artist(ab)

    def draw_interstates(self, icon_gen):
        shield_img = icon_gen.create_shield_icon()
        for route, coords in INTERSTATE_LOCS.items():
            route_num = ''.join(filter(str.isdigit, route))
            for (lon, lat) in coords:
                imagebox = OffsetImage(shield_img, zoom=0.15)
                ab = AnnotationBbox(imagebox, (lon, lat), frameon=False, pad=0, zorder=3.5)
                self.ax.add_artist(ab)
                self.ax.text(lon, lat - 0.02, route_num, color='white', fontsize=7, fontweight='bold',
                             ha='center', va='center', transform=ccrs.PlateCarree(), zorder=3.6)

    def draw_legends(self):
        handles = [
            mlines.Line2D([], [], color='black', marker='*', ls='None', ms=9, mec='darkblue', label='City Dot'),
            mlines.Line2D([], [], color='white', marker='s', mfc='white', mec='red', mew=1.5, ms=8, ls='None', label='Temp'),
            mlines.Line2D([], [], color='white', marker='s', mfc='white', mec='green', mew=1.5, ms=8, ls='None', label='Dew Pt'),
            mpatches.Patch(color=COLORS['road_major'], label='Highway', alpha=0.7),
        ]
        leg = self.ax.legend(handles=handles, loc='upper left', fontsize=8, 
                             bbox_to_anchor=(0.0, 1.0), facecolor='white', framealpha=0.9, edgecolor='gray', fancybox=True, ncol=2)
        leg.set_zorder(100)
        self.ax.add_artist(leg)

        flight_handles = [
            mpatches.Patch(color=FLIGHT_CATEGORY_COLORS["VFR"], label='VFR'),
            mpatches.Patch(color=FLIGHT_CATEGORY_COLORS["MVFR"], label='MVFR'),
            mpatches.Patch(color=FLIGHT_CATEGORY_COLORS["IFR"], label='IFR'),
            mpatches.Patch(color=FLIGHT_CATEGORY_COLORS["LIFR"], label='LIFR'),
        ]
        leg_f = self.ax.legend(handles=flight_handles, loc='lower left', fontsize=8, title="Flight Rules",
                               bbox_to_anchor=(0.02, 0.02), facecolor='white', framealpha=0.9, edgecolor='black')
        leg_f.set_zorder(100)
        self.ax.add_artist(leg_f)

    def add_colorbars(self):
        pos = self.ax.get_position()
        cax_temp = self.fig.add_axes([pos.x1 + 0.01, pos.y0, 0.02, pos.height])
        cbar = self.fig.colorbar(plt.cm.ScalarMappable(cmap=self.temp_cmap, norm=self.temp_norm), cax=cax_temp)
        cbar.set_label('Temperature (°F)', color='#00BFFF',
                       path_effects=[pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()])
        cbar.ax.yaxis.set_tick_params(color='white', labelcolor='white')