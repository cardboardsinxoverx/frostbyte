"""FrostByte — Departure-from-Normal (Anomaly) maps.

"Is this pattern actually a big deal?" as a map. Shows the CURRENT atmosphere as
a departure from the daily climatological normal: 500-hPa height anomaly (the
ridge/trough pattern), 2-m temperature anomaly (the heat/cold), and MSLP anomaly.

METHOD — the standard operational recipe, because the reanalyses that carry a
clean self-consistent climatology (NCEP R1/R2) run ~4 months behind realtime and
cannot supply "today":
  * CURRENT field  = GFS 0.50° analysis (f000) via the NOMADS grib-filter —
    gh@500 hPa, PRMSL, 2-m T. Truly current (posts ~3.5 h after cycle).
  * CLIMATOLOGY    = NCEP daily Long-Term Mean (1991-2020) on PSL THREDDS:
    hgt.day.ltm (2.5°, has 500 hPa), slp.day.ltm (2.5°), air.2m.day.ltm
    (T62 gaussian). Selected at today's day-of-year.
  * ANOMALY        = GFS(regridded-to-nothing) − LTM(interpolated up to the GFS
    grid), so GFS's synoptic detail is preserved over the smooth normal.

CAVEAT (documented on every map): GFS and the NCEP-reanalysis climatology are
different systems, so a small mean-state bias rides on the anomaly — negligible
for 500-hPa height / MSLP, a couple of K possible for 2-m T over complex terrain.
The synoptic departure dominates; this is exactly how public GFS-anomaly maps are
built. The daily LTM here is also the normals asset the plume climo-band reuses.

USAGE:  python3 anomaly_maps.py <z500|mslp|t2m> --region <name> [out.png]
        python3 anomaly_maps.py regions
"""
import os
import sys
import logging
import argparse
import tempfile
from datetime import datetime, timezone, timedelta

import numpy as np
import requests
import xarray as xr
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import cartopy.crs as ccrs
import cartopy.feature as cfeature

# Reuse the wave module's glass map chrome so the climate maps match the suite.
from gfswave_maps import (
    _ocean_figure, _glass_cbar, _finish, _TEXT_OUTLINE, _LINE_OUTLINE,
    GLASS_ACCENT,
)

log = logging.getLogger("anomaly")
# Cache + output under the user-writable dirs (fb_paths) so they work in a
# read-only installed app; a dev checkout resolves them back in-tree.
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "anomaly")
except Exception:
    OUTPUT_DIR = "output"
    CACHE_DIR = os.path.join("cache", "anomaly")
_HDRS = {'User-Agent': 'FrostByte-Anomaly/1.0'}

NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p50.pl"
LTM = {  # PSL THREDDS daily long-term-mean climatology
    'z500': "https://psl.noaa.gov/thredds/dodsC/Datasets/ncep.reanalysis.derived/pressure/hgt.day.ltm.nc",
    'mslp': "https://psl.noaa.gov/thredds/dodsC/Datasets/ncep.reanalysis.derived/surface/slp.day.ltm.nc",
    't2m':  "https://psl.noaa.gov/thredds/dodsC/Datasets/ncep.reanalysis.derived/surface_gauss/air.2m.day.ltm.nc",
}

REGIONS = {
    'global': dict(extent=[-180, 180, -70, 75],  name='Global'),
    'nhem':   dict(extent=[-180, 180, 15, 85],   name='Northern Hemisphere'),
    'shem':   dict(extent=[-180, 180, -85, -15], name='Southern Hemisphere'),
    'conus':  dict(extent=[-128, -65, 22, 52],   name='CONUS'),
    'europe': dict(extent=[-30, 45, 30, 72],     name='Europe & N. Atlantic'),
}

# Per-product plot spec: (title, unit label, symmetric level max, level step, cmap).
SPEC = {
    'z500': dict(title='500-hPa Geopotential Height Anomaly', unit='m',
                 lmax=300, step=30, cmap='RdBu_r'),
    'mslp': dict(title='Mean Sea-Level Pressure Anomaly', unit='hPa',
                 lmax=32, step=4, cmap='RdBu_r'),
    't2m':  dict(title='2-m Temperature Anomaly', unit='°C',
                 lmax=20, step=2, cmap='RdBu_r'),
}


# ===========================================================================
# CURRENT FIELD  (GFS 0.50° analysis via NOMADS grib-filter)
# ===========================================================================
def _fetch_gfs(product):
    """Latest GFS f000 field for `product` as (DataArray[lat,lon 0-360], cycle).
    Walks back cycles; caches the raw grib per cycle (shared across products)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    base = base.replace(hour=(base.hour // 6) * 6)
    var_keys = {
        'z500': ({'typeOfLevel': 'isobaricInhPa', 'level': 500}, 'gh'),
        'mslp': ({'typeOfLevel': 'meanSea'}, 'prmsl'),
        't2m':  ({'typeOfLevel': 'heightAboveGround', 'level': 2}, 't2m'),
    }[product]
    for k in range(1, 7):
        dt = base - timedelta(hours=6 * k)
        cache = os.path.join(CACHE_DIR, f"gfs_{dt:%Y%m%d%H}.grib2")
        if not (os.path.exists(cache) and os.path.getsize(cache) > 5000):
            params = {'dir': f"/gfs.{dt:%Y%m%d}/{dt:%H}/atmos",
                      'file': f"gfs.t{dt:%H}z.pgrb2full.0p50.f000",
                      'var_HGT': 'on', 'var_PRMSL': 'on', 'var_TMP': 'on',
                      'lev_500_mb': 'on', 'lev_2_m_above_ground': 'on',
                      'lev_mean_sea_level': 'on'}
            try:
                r = requests.get(NOMADS, params=params, headers=_HDRS, timeout=90)
            except Exception as e:                            # noqa: BLE001
                log.info("GFS %s fetch error (%s)", dt, type(e).__name__)
                continue
            if r.status_code != 200 or len(r.content) < 5000:
                continue
            with open(cache + '.part', 'wb') as f:
                f.write(r.content)
            os.replace(cache + '.part', cache)
            log.info("GFS cached %s", os.path.basename(cache))
        try:
            key, short = var_keys
            ds = xr.open_dataset(cache, engine='cfgrib',
                                 backend_kwargs={'filter_by_keys': key, 'indexpath': ''})
            da = ds[short].squeeze().load()
            ds.close()
            return da, dt
        except Exception as e:                                # noqa: BLE001
            log.info("GFS decode %s failed (%s)", dt, type(e).__name__)
            continue
    raise RuntimeError("No GFS analysis cycle reachable.")


# ===========================================================================
# CLIMATOLOGY  (NCEP daily LTM at today's day-of-year, interpolated to GFS grid)
# ===========================================================================
def _fetch_ltm(product, gfs_da, valid_dt):
    """Daily normal for `product` at valid_dt's day-of-year, interpolated onto
    the GFS grid (lat/lon of `gfs_da`) so the anomaly keeps GFS's resolution."""
    doy = min(valid_dt.timetuple().tm_yday, 365)              # leap 366 -> 365
    ds = xr.open_dataset(LTM[product], use_cftime=True)
    var = next(v for v in ds.data_vars if v not in ('climatology_bounds', 'time_bnds'))
    clim = ds[var].isel(time=doy - 1)
    if 'level' in clim.dims:
        clim = clim.sel(level=500)
    clim = clim.load()
    ds.close()
    # LTM lon is 0-360 like GFS; align names + interp to the GFS grid.
    clim = clim.rename({c: 'latitude' for c in clim.dims if c.lower().startswith('lat')})
    clim = clim.rename({c: 'longitude' for c in clim.dims if c.lower().startswith('lon')})
    clim = clim.sortby('latitude').sortby('longitude')
    # Close the longitude wrap: the 2.5° climo runs 0..357.5, but GFS runs to
    # 359.5 — without a wrap point interp NaNs the 358-360 strip, leaving a seam
    # just west of the prime meridian. Append lon=360 = copy of lon=0.
    wrap = clim.isel(longitude=0).assign_coords(longitude=float(clim.longitude[0]) + 360.0)
    clim = xr.concat([clim, wrap], dim='longitude')
    g = gfs_da.sortby('latitude').sortby('longitude')
    clim_i = clim.interp(latitude=g.latitude, longitude=g.longitude,
                         kwargs={'fill_value': None})
    return clim_i


def _normalize_units(product, gfs, clim):
    """Put GFS and climatology in the SAME unit before differencing."""
    if product == 'mslp':
        if float(np.nanmax(gfs)) > 2000:      # Pa -> hPa
            gfs = gfs / 100.0
        if float(np.nanmax(clim)) > 2000:
            clim = clim / 100.0
    elif product == 't2m':
        # Difference in K is unit-agnostic; but only if BOTH are same scale.
        if float(np.nanmax(gfs)) > 100:       # K -> °C
            gfs = gfs - 273.15
        if float(np.nanmax(clim)) > 100:
            clim = clim - 273.15
    return gfs, clim


# ===========================================================================
# RENDER
# ===========================================================================
def _fold(da):
    """0-360 longitudes -> -180..180, sorted."""
    da = da.assign_coords(longitude=((da.longitude + 180) % 360) - 180)
    return da.sortby('longitude').sortby('latitude')


def _draw_boundaries(ax):
    """Coastlines + borders + gridlines with NO opaque land fill, so the anomaly
    fill shows over land (unlike the wave module's ocean-only _draw_land)."""
    ax.add_feature(cfeature.COASTLINE.with_scale('50m'), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, zorder=4)
    ax.add_feature(cfeature.BORDERS.with_scale('50m'), linewidth=0.5,
                   edgecolor=GLASS_ACCENT, alpha=0.55, zorder=4)
    gl = ax.gridlines(draw_labels=True, alpha=0.4, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=5,
                      path_effects=_LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': _TEXT_OUTLINE}


def render(product, region='global', output=None):
    if product not in SPEC:
        raise ValueError(product)
    sp = SPEC[product]
    extent = REGIONS[region]['extent']

    gfs, cycle = _fetch_gfs(product)
    clim = _fetch_ltm(product, gfs, cycle)
    gfs2, clim2 = _normalize_units(product, gfs.sortby('latitude').sortby('longitude'), clim)
    anom = _fold(gfs2 - clim2)

    lo0, lo1, la0, la1 = extent
    anom = anom.sel(longitude=slice(lo0 - 2, lo1 + 2), latitude=slice(la0 - 2, la1 + 2))

    fig, ax, geom = _ocean_figure(extent)
    levels = np.arange(-sp['lmax'], sp['lmax'] + sp['step'], sp['step'])
    norm = mcolors.TwoSlopeNorm(vmin=-sp['lmax'], vcenter=0, vmax=sp['lmax'])
    fill = ax.contourf(anom.longitude, anom.latitude, anom, levels=levels,
                       cmap=sp['cmap'], norm=norm, extend='both', zorder=1)
    # Zero line + light anomaly contours for the isopleth read.
    cl = ax.contour(anom.longitude, anom.latitude, anom, levels=levels,
                    colors='black', linewidths=0.35, alpha=0.4, zorder=2.4)
    z0 = ax.contour(anom.longitude, anom.latitude, anom, levels=[0],
                    colors='white', linewidths=1.1, alpha=0.8, zorder=2.6)
    _draw_boundaries(ax)
    _glass_cbar(fig, geom, fill, 0.10, 0.80,
                f"{sp['title']} vs 1991–2020 daily normal  ({sp['unit']})",
                ticks=levels[::2], extend='both')

    r = REGIONS[region]
    main = (f"{sp['title']} — {r['name']}\n"
            f"GFS {cycle:%Y-%m-%d %HZ} analysis  −  NCEP daily normal (DOY {min(cycle.timetuple().tm_yday,365)})")
    bits = [f"GFS {cycle:%Y-%m-%d %HZ}", "climo: NCEP 1991–2020 LTM"]
    # Cross-system caveat, quietly, bottom-left of the map.
    ax.text(0.006, 0.014, "anomaly = GFS − NCEP-reanalysis climatology "
            "(small cross-system bias)", transform=ax.transAxes, fontsize=7.5,
            color='#c8d0da', ha='left', va='bottom', path_effects=_TEXT_OUTLINE,
            zorder=20)
    out = output or os.path.join(OUTPUT_DIR, f"anomaly_{product}_{region}.png")
    return _finish(fig, ax, geom, main, bits, out)


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte departure-from-normal maps.")
    p.add_argument('product', choices=list(SPEC) + ['regions'])
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--region', default='global', choices=list(REGIONS))
    args = p.parse_args(argv)
    if args.product == 'regions':
        for k, v in REGIONS.items():
            print(f"  {k:8s} {str(v['extent']):26s} {v['name']}")
        return
    render(args.product, region=args.region, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
