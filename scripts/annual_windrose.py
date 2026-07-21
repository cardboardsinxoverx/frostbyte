#!/usr/bin/env python3
import requests
import re
import time
from datetime import datetime, timedelta
import numpy as np
import matplotlib.pyplot as plt


def fetch_metars_range(icao, start_iso, end_iso):
    url = 'https://aviationweather.gov/api/data/metar'
    params = {
        'ids': icao,
        'format': 'json',
        'startTime': start_iso,
        'endTime': end_iso,
    }
    try:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        if not r.text:
            return []
        j = r.json()
        # API may return top-level 'data' or list; try to extract raw observations
        if isinstance(j, dict) and 'data' in j:
            entries = j['data']
        elif isinstance(j, list):
            entries = j
        else:
            entries = []
        raw = [e.get('rawOb') for e in entries if e.get('rawOb')]
        return raw
    except Exception as e:
        print('Fetch error', e)
        return []


def gather_yearly_metars(icao):
    now = datetime.utcnow()
    metars = []
    # iterate 12 months back
    for m in range(12):
        end = now - timedelta(days=30*m)
        start = end - timedelta(days=30)
        start_iso = start.strftime('%Y-%m-%dT%H:%M:%SZ')
        end_iso = end.strftime('%Y-%m-%dT%H:%M:%SZ')
        print(f'Fetching {start_iso} -> {end_iso}')
        chunk = fetch_metars_range(icao, start_iso, end_iso)
        print('  got', len(chunk))
        metars.extend(chunk)
        time.sleep(1)
    # deduplicate
    seen = set()
    uniq = []
    for r in metars:
        if r not in seen:
            uniq.append(r)
            seen.add(r)
    return uniq


def parse_winds(raw_metars):
    wind_dirs = []
    wind_speeds = []
    for raw in raw_metars:
        m = re.search(r'(\d{3})(\d{2,3})(G\d{2,3})?KT', raw)
        if m:
            wind_dirs.append(int(m.group(1)))
            wind_speeds.append(int(m.group(2)))
    return np.array(wind_dirs), np.array(wind_speeds)


def plot_windrose(icao, wd, ws, outfile):
    fig = plt.figure(figsize=(8,8), facecolor='#0d1117')
    ax = fig.add_subplot(111, projection='polar')
    bins = np.arange(0, 360, 22.5)
    hist, _ = np.histogram(wd, bins=bins, weights=ws)
    colors = plt.cm.viridis(np.linspace(0.2, 0.9, len(hist)))
    bars = ax.bar(np.deg2rad(bins[:-1] + 11.25), hist, width=np.deg2rad(22.5), color=colors, edgecolor='white', linewidth=1.2)
    ax.set_facecolor('#1e1e1e')
    ax.set_theta_zero_location('N')
    ax.set_theta_direction(-1)
    ax.grid(True, color='gray', alpha=0.3)
    ax.set_title(f'Annual Wind Rose for {icao}', fontsize=14, color='white', pad=12)
    fig.text(0.02, 0.02, f'Samples: {len(ws)}', color='white', fontsize=10)
    plt.savefig(outfile, dpi=300, bbox_inches='tight', facecolor='#0d1117')
    plt.close(fig)
    print('Saved', outfile)


if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2:
        print('Usage: annual_windrose.py <ICAO>')
        sys.exit(1)
    icao = sys.argv[1].upper()
    metars = gather_yearly_metars(icao)
    print('Total METARs:', len(metars))
    wd, ws = parse_winds(metars)
    if len(wd) == 0:
        print('No wind data found')
        sys.exit(1)
    plot_windrose(icao, wd, ws, f'windrose_annual_{icao}.png')
