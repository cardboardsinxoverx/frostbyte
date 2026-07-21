from datetime import datetime, timedelta
import meteostat
from meteostat import stations as ms_stations, hourly as ms_hourly
import airportsdata
import numpy as np
import matplotlib.pyplot as plt
import re

# Find KDCA coords via airportsdata
ap = airportsdata.load('icao')
station = ap.get('KDCA') if ap else None
if not station:
    raise SystemExit('Could not find KDCA in airportsdata')
lat = station['lat']
lon = station['lon']
print('KDCA coords:', lat, lon)

# Find nearest meteostat station
point = meteostat.Point(lat, lon)
near = ms_stations.nearby(point)
if hasattr(near, 'fetch'):
    near = near.fetch(1)
print('Nearest station:', near)

end = datetime.utcnow()
start = end - timedelta(days=365)
# Use meteostat hourly
st_id = near.index[0]
print('Using station id:', st_id)
df = meteostat.hourly(st_id, start, end).fetch()
print('Fetched rows:', len(df))

# parse wind direction and speed
if df.empty:
    raise SystemExit('No data')
wd = df['wdir'].dropna().to_numpy()
ws = df['wspd'].dropna().to_numpy()

# plot
fig = plt.figure(figsize=(8,8), facecolor='#0d1117')
ax = fig.add_subplot(111, projection='polar')

bins = np.arange(0, 360, 22.5)
hist, _ = np.histogram(wd, bins=bins, weights=ws)
colors = plt.cm.viridis(np.linspace(0.2, 0.9, len(hist)))
ax.bar(np.deg2rad(bins[:-1] + 11.25), hist, width=np.deg2rad(22.5), color=colors, edgecolor='white')
ax.set_facecolor('#1e1e1e')
ax.set_theta_zero_location('N')
ax.set_theta_direction(-1)
ax.set_title('Annual wind rose (meteostat) KDCA')
plt.savefig('windrose_annual_kdca_meteostat.png', dpi=300, bbox_inches='tight')
print('Saved windrose_annual_kdca_meteostat.png')
