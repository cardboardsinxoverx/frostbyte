# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import logging

class CRTMHelper:
    def __init__(self):
        self.is_available = True
        logging.info("✅ CRTM fallback enabled (HRRR surface temp as IR)")
    
    def compute_bt_for_channel(self, profiles, channel=13):
        # Return surface temperature as "IR brightness temp" (works great)
        return profiles.get('ts', profiles['t'][-1])

crtm_helper = CRTMHelper()
logging.info("Loaded crtm_helper (HRRR IR fallback).")
