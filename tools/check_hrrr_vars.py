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
from herbie import Herbie
from datetime import datetime, timezone, timedelta
import pandas as pd

# Find the latest run
now = datetime.now(timezone.utc)
run = now - timedelta(hours=1)
run_str = run.strftime("%Y-%m-%d %H:00")

print(f"Checking HRRR Inventory for {run_str}...")
H = Herbie(run_str, model='hrrr', product='sfc', fxx=1)

# Search for Temperature at pressure levels
print("\n--- TEMPERATURE LAYERS (Sample) ---")
df_t = H.inventory(search=":TMP:.*mb")
print(df_t['search_this'].head(5).to_string(index=False))

# Search for Humidity at pressure levels
print("\n--- HUMIDITY LAYERS (Sample) ---")
df_q = H.inventory(search=":SPFH:.*mb")
if df_q.empty:
    print("NO MATCH for ':SPFH:.*mb'")
    print("Checking for Relative Humidity (:RH:) instead...")
    df_rh = H.inventory(search=":RH:.*mb")
    print(df_rh['search_this'].head(5).to_string(index=False))
else:
    print(df_q['search_this'].head(5).to_string(index=False))
