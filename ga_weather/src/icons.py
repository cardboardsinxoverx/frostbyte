from matplotlib import colors
import matplotlib.pyplot as plt
import matplotlib.patches as patches
import matplotlib.patches as mpatches
import numpy as np
import io
import pickle
from PIL import Image, ImageFilter
from ..config import CACHE_DIR, INTERSTATE_LOCS
import logging

logger = logging.getLogger("ga_wx")

class IconGenerator:
    """Handles creation of Weather Icons and Interstate Shields."""
    
    def __init__(self):
        self.weather_cache_file = CACHE_DIR / "weather_icons.pkl"

    def _create_fig_base(self):
        fig, ax = plt.subplots(figsize=(1, 1), dpi=100)
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)
        ax.set_axis_off()
        return fig, ax

    def _fig_to_img(self, fig):
        buf = io.BytesIO()
        plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
        buf.seek(0)
        img = plt.imread(buf)
        plt.close(fig)
        buf.close()
        return img

    def create_shield_icon(self):
        """Generates the Red/Blue Interstate Shield."""
        # This optimization saves re-drawing it 50 times
        fig = plt.figure(figsize=(1, 1), dpi=150)
        fig.patch.set_alpha(0)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.axis('off')
        
        # Geometry (Blue Body)
        blue_verts = [(0.1, 0.65), (0.9, 0.65), (0.9, 0.55), (0.5, 0.05), (0.1, 0.55)]
        ax.add_patch(mpatches.Polygon(blue_verts, closed=True, color='#003399'))

        # Geometry (Red Crown)
        red_verts = [(0.1, 0.65), (0.1, 0.85), (0.2, 0.95), (0.8, 0.95), (0.9, 0.85), (0.9, 0.65)]
        ax.add_patch(mpatches.Polygon(red_verts, closed=True, color='#CE2029'))

        # White Border
        full_perimeter = blue_verts + red_verts[::-1]
        ax.add_patch(mpatches.Polygon(full_perimeter, closed=True, fill=False, edgecolor='white', linewidth=4))
        
        # Gloss
        ax.add_patch(mpatches.Ellipse((0.5, 0.85), 0.8, 0.3, color='white', alpha=0.2))
        
        return self._fig_to_img(fig)

    def create_weather_icon(self, icon_type):
        fig, ax = self._create_fig_base()
        
        if icon_type == 'Sunny':
            ax.add_patch(patches.Circle((0.5, 0.5), 0.4, color='yellow'))
            for angle in range(0, 360, 45):
                rad = np.radians(angle)
                ax.plot([0.5, 0.5 + 0.45*np.cos(rad)], [0.5, 0.5 + 0.45*np.sin(rad)], color='yellow')

        elif icon_type == 'Rain':
            ax.add_patch(patches.Ellipse((0.5, 0.8), 0.8, 0.4, color='gray'))
            for i in range(3):
                ax.plot([0.3+i*0.2, 0.25+i*0.2], [0.6, 0.4], color='blue', lw=2)

        elif icon_type == 'Storms':
            ax.add_patch(patches.Ellipse((0.5, 0.7), 0.8, 0.5, color='gray'))
            bolt = [[0.4, 0.4], [0.5, 0.6], [0.6, 0.4], [0.5, 0.5]]
            ax.add_patch(patches.Polygon(bolt, color='orange', closed=True))

        elif icon_type == 'Cloudy':
             ax.add_patch(patches.Ellipse((0.5, 0.5), 0.8, 0.5, color='gray'))
             ax.add_patch(patches.Circle((0.4, 0.6), 0.3, color='gray'))

        # ... (You can migrate the rest of the drawing logic here later)
        
        return self._fig_to_img(fig)

    def load_or_generate_icons(self):
        # 1. Check Cache
        if self.weather_cache_file.exists():
            try:
                with open(self.weather_cache_file, 'rb') as f:
                    return pickle.load(f)
            except Exception: pass
            
        # 2. Generate
        logger.info("Generating weather icon cache...")
        icons = {
            'Sunny': self.create_weather_icon('Sunny'),
            'Rain': self.create_weather_icon('Rain'),
            'Storms': self.create_weather_icon('Storms'),
            'Cloudy': self.create_weather_icon('Cloudy'),
            # Add placeholders for others to prevent crashes if missing
            'Partly Cloudy (Sun)': self.create_weather_icon('Sunny'), 
            'Fog': self.create_weather_icon('Cloudy'),
        }
        
        # 3. Save
        with open(self.weather_cache_file, 'wb') as f:
            pickle.dump(icons, f)
            
        return icons

    def apply_glow_effect(self, icon_array, glow_color=(255, 255, 255, 150), blur_radius=10):
        """Adds that nice backlit glow to the icon."""
        if isinstance(icon_array, np.ndarray):
            pil_img = Image.fromarray((icon_array * 255).astype(np.uint8)).convert('RGBA')
        else:
            pil_img = icon_array.convert('RGBA')

        padding = int(blur_radius * 2.5)
        new_size = (pil_img.width + 2*padding, pil_img.height + 2*padding)
        
        expanded_img = Image.new("RGBA", new_size, (0, 0, 0, 0))
        expanded_img.paste(pil_img, (padding, padding), pil_img)

        alpha = expanded_img.split()[-1]
        glow_layer = Image.new("RGBA", new_size, glow_color)
        glow_layer.putalpha(alpha)
        
        glow_layer = glow_layer.filter(ImageFilter.MaxFilter(5)) 
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=blur_radius))

        final_img = Image.new("RGBA", new_size, (0,0,0,0))
        final_img.paste(glow_layer, (0, 0), glow_layer)
        final_img.paste(expanded_img, (0, 0), expanded_img)
        
        return np.array(final_img) / 255.0
    
    def create_glossy_square(self, hex_color, size=30):
        """Generates a shiny 30x30 square icon for mesonet stations."""
        # 1. Base Color
        r, g, b = colors.to_rgb(hex_color)
        icon = np.zeros((size, size, 4))
        icon[:, :, 0] = r
        icon[:, :, 1] = g
        icon[:, :, 2] = b
        icon[:, :, 3] = 1.0 # Alpha

        # 2. Glassy Gradient (Top Half)
        horizon = int(size * 0.45)
        top_highlight = np.linspace(0.6, 0.1, horizon).reshape(-1, 1)
        for i in range(3):
            icon[:horizon, :, i] = icon[:horizon, :, i] * (1 - top_highlight) + 1.0 * top_highlight

        # 3. Horizon Line (Darken Middle)
        mid_end = int(size * 0.55)
        icon[horizon:mid_end, :, :3] *= 0.85 

        # 4. Border
        icon[0, :] = [0,0,0,1]; icon[-1, :] = [0,0,0,1]
        icon[:, 0] = [0,0,0,1]; icon[:, -1] = [0,0,0,1]
        
        return icon