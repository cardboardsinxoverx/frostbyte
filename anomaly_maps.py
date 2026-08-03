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
  * ANOMALY        = GFS − LTM, with the two matched before differencing (see
    the two rules below, which are what make the numbers mean anything).

MATCHING RULE 1 — SAME TIME OF DAY. The LTM is a DAILY MEAN. A single 00Z/12Z
GFS analysis is not: 12Z is 05-08 local across CONUS, i.e. near the diurnal
minimum, so differencing it against a daily-mean normal buys a spurious ~4-6 K
cold anomaly over the whole map, every run, forever. So for the fields with a
real diurnal/semidiurnal signal (2-m T, MSLP) the current field is the mean of
the last FOUR analyses (00/06/12/18Z) — a true 24-h mean against a 24-h normal.
500-hPa height has no meaningful diurnal cycle, so it stays the single latest
analysis (the synoptic snapshot you actually want out of a height anomaly).

MATCHING RULE 2 — SAME SPATIAL SCALE. You cannot resolve a 0.5° anomaly against
a 2° normal. Interpolating the coarse LTM up to the GFS grid does not give the
climatology GFS's terrain: over the Rockies, the Sierra, and the Sierra Madre
the smoothed reanalysis orography sits thousands of feet BELOW the 0.5° GFS
terrain, so the "anomaly" there is mostly an elevation difference — it reads
-12 to -18 K in the mountains no matter what the weather is doing. So the GFS
field is low-passed to the climatology's own scale before differencing, and the
anomaly is honest at the resolution the normal actually supports.

CAVEAT (documented on every map): GFS and the NCEP-reanalysis climatology are
different systems, so a small mean-state bias rides on the anomaly — negligible
for 500-hPa height / MSLP, a few tenths of a K for 2-m T. The synoptic departure
dominates. The daily LTM here is also the normals asset the plume climo-band
reuses.

The map chrome is weather_maps' — cyan geography, glass header, house colorbar —
so these read as part of the suite rather than as the wave module's ocean charts.

USAGE:  python3 anomaly_maps.py <z500|mslp|t2m> [out.png] --region <name>
        python3 anomaly_maps.py regions
        (out.png BEFORE --region: argparse won't take the optional between the
        two positionals — this is the order the GUI shells out with.)
"""
import io
import os
import sys
import logging
import argparse
from datetime import datetime, timezone, timedelta

import numpy as np
import requests
import xarray as xr
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs

# House map chrome + the shared field helpers, straight from the main module, so
# these charts carry the same geography, header, colorbar and save path as every
# other FrostByte product.
import weather_maps as wm
from weather_maps import _nan_gaussian

log = logging.getLogger("anomaly")
# Cache + output under the user-writable dirs (fb_paths) so they work in a
# read-only installed app; a dev checkout resolves them back in-tree.
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.output_dir("anomaly_maps")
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

# Per-product plot spec.
#   ncyc  how many consecutive analyses average into the "current" field —
#         4 (a 24-h mean) for the fields whose diurnal cycle would otherwise
#         fight the daily-mean normal, 1 for 500-hPa height. See MATCHING RULE 1.
#   ladder  (lmax, step) rungs for the color scale, smallest first. The scale is
#         picked per run off the field's own 99.5th percentile, because a fixed
#         +/-300 m ramp turns every summer height anomaly into one flat pale
#         band while a fixed +/-20 C ramp does the same to 2-m T.
SPEC = {
    'z500': dict(title='500-hPa Geopotential Height Anomaly', unit='m',
                 cbar='500-hPa Height Departure from Normal', ncyc=1,
                 ladder=[(60, 10), (90, 15), (120, 20), (150, 25),
                         (200, 25), (250, 50), (300, 50)]),
    'mslp': dict(title='Mean Sea-Level Pressure Anomaly', unit='hPa',
                 cbar='MSLP Departure from Normal', ncyc=4,
                 ladder=[(4, 0.5), (6, 1), (8, 1), (10, 2), (12, 2),
                         (16, 2), (24, 4), (32, 4)]),
    't2m':  dict(title='2-m Temperature Anomaly', unit='°C',
                 cbar='2-m Temp Departure from Normal', ncyc=4,
                 ladder=[(4, 0.5), (6, 1), (8, 1), (10, 1),
                         (12, 2), (16, 2), (20, 2)]),
}
CMAP = 'RdBu_r'


# ===========================================================================
# CURRENT FIELD  (GFS 0.50° analysis via NOMADS grib-filter)
# ===========================================================================
def _cycle_field(product, dt):
    """One GFS f000 analysis for `product` as a DataArray[lat, lon 0-360], or
    None if that cycle isn't fetchable/decodable. The grib cache is per CYCLE
    and holds all three variables, so the products share downloads."""
    var_keys = {
        'z500': ({'typeOfLevel': 'isobaricInhPa', 'level': 500}, 'gh'),
        'mslp': ({'typeOfLevel': 'meanSea'}, 'prmsl'),
        't2m':  ({'typeOfLevel': 'heightAboveGround', 'level': 2}, 't2m'),
    }[product]
    cache = os.path.join(CACHE_DIR, f"gfs_{dt:%Y%m%d%H}.grib2")
    if not (os.path.exists(cache) and os.path.getsize(cache) > 5000):
        params = {'dir': f"/gfs.{dt:%Y%m%d}/{dt:%H}/atmos",
                  'file': f"gfs.t{dt:%H}z.pgrb2full.0p50.f000",
                  'var_HGT': 'on', 'var_PRMSL': 'on', 'var_TMP': 'on',
                  'lev_500_mb': 'on', 'lev_2_m_above_ground': 'on',
                  'lev_mean_sea_level': 'on'}
        try:
            r = requests.get(NOMADS, params=params, headers=_HDRS, timeout=90)
        except Exception as e:                                # noqa: BLE001
            log.info("GFS %s fetch error (%s)", dt, type(e).__name__)
            return None
        if r.status_code != 200 or len(r.content) < 5000:
            return None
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
        return da.sortby('latitude').sortby('longitude')
    except Exception as e:                                    # noqa: BLE001
        log.info("GFS decode %s failed (%s)", dt, type(e).__name__)
        return None


def _fetch_gfs(product, n_cycles=1):
    """Current field for `product` as (DataArray, newest cycle, n_used).

    With n_cycles > 1 this is the MEAN of that many consecutive 6-hourly
    analyses ending at the newest one — a 24-h mean at n=4 — which is what puts
    2-m T and MSLP on the same footing as the daily-mean normal (MATCHING RULE 1
    in the module docstring). Cycles that won't fetch are skipped and the walk
    continues further back, so one missing run degrades the average instead of
    failing the map."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    base = base.replace(hour=(base.hour // 6) * 6)
    fields, newest = [], None
    # Walk back far enough to still collect n_cycles when the newest run or two
    # haven't posted yet (f000 lands ~3.5 h after the cycle).
    for k in range(1, n_cycles + 6):
        if len(fields) >= n_cycles:
            break
        dt = base - timedelta(hours=6 * k)
        da = _cycle_field(product, dt)
        if da is None:
            continue
        fields.append(da)
        if newest is None:
            newest = dt
    if not fields:
        raise RuntimeError("No GFS analysis cycle reachable.")
    if len(fields) == 1:
        return fields[0], newest, 1
    stack = xr.concat(fields, dim='_cyc')
    return stack.mean('_cyc', skipna=True), newest, len(fields)


# ===========================================================================
# CLIMATOLOGY  (NCEP daily LTM at today's day-of-year, interpolated to GFS grid)
# ===========================================================================
def _fetch_ltm(product, gfs_da, valid_dt):
    """Daily normal for `product` at valid_dt's day-of-year, interpolated onto
    the GFS grid (lat/lon of `gfs_da`). Returns (climatology, native_dlat) —
    the native latitude spacing is what sets how hard the GFS side has to be
    low-passed before the two can be differenced (MATCHING RULE 2)."""
    doy = min(valid_dt.timetuple().tm_yday, 365)              # leap 366 -> 365
    ds = xr.open_dataset(LTM[product], decode_times=xr.coders.CFDatetimeCoder(use_cftime=True))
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
    native_dlat = float(np.median(np.abs(np.diff(clim.latitude.values))))
    # Close the longitude wrap: the 2.5° climo runs 0..357.5, but GFS runs to
    # 359.5 — without a wrap point interp NaNs the 358-360 strip, leaving a seam
    # just west of the prime meridian. Append lon=360 = copy of lon=0.
    wrap = clim.isel(longitude=0).assign_coords(longitude=float(clim.longitude[0]) + 360.0)
    clim = xr.concat([clim, wrap], dim='longitude')
    g = gfs_da.sortby('latitude').sortby('longitude')
    clim_i = clim.interp(latitude=g.latitude, longitude=g.longitude,
                         kwargs={'fill_value': None})
    return clim_i, native_dlat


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


def _smooth_ll(da, sigma_cells):
    """NaN-aware Gaussian low-pass over a lat/lon DataArray, wrapping across the
    0/360 longitude seam (a plain filter reflects there and smears a stripe down
    the prime meridian, which lands mid-map on the Europe domain)."""
    if sigma_cells <= 0:
        return da
    arr = np.asarray(da.values, dtype='float64')
    ax = list(da.dims).index('longitude')
    lon = da.longitude.values
    span = float(lon[-1] - lon[0]) + float(np.median(np.diff(lon)))
    pad = int(np.ceil(4 * sigma_cells))
    if abs(span - 360.0) < 1.0 and pad < arr.shape[ax]:
        arr_p = np.concatenate([np.take(arr, range(-pad, 0), axis=ax), arr,
                                np.take(arr, range(0, pad), axis=ax)], axis=ax)
        sm = _nan_gaussian(arr_p, sigma_cells)
        sl = [slice(None)] * arr.ndim
        sl[ax] = slice(pad, pad + arr.shape[ax])
        sm = sm[tuple(sl)]
    else:
        sm = _nan_gaussian(arr, sigma_cells)
    return da.copy(data=sm)


def _scale_match(gfs, native_dlat):
    """Low-pass the GFS field to the climatology's own resolution.

    MATCHING RULE 2. A Gaussian of sigma = half the climo grid spacing has about
    the footprint of a box average over one climo cell, so what's left in the
    GFS field is only what the normal can also represent. Without this the 2-m T
    anomaly is dominated by the orography difference between 0.5° GFS terrain
    and the smoothed reanalysis terrain, not by the weather."""
    dlat = float(np.median(np.abs(np.diff(gfs.latitude.values))))
    sigma = 0.5 * native_dlat / max(dlat, 1e-6)
    return _smooth_ll(gfs, sigma), sigma


def _auto_scale(product, field):
    """Pick the (lmax, step) rung that fits this run's field, off its 99th
    percentile. Not the max: MSLP reduced to sea level over the Rockies and the
    Coast Range is a fiction that disagrees with the reanalysis's own fiction, so
    the extreme tail of that field is terrain, not weather. Sizing to p99 lets
    the real pattern use the whole ramp and leaves the tail to the extend
    triangles, where it belongs."""
    ladder = SPEC[product]['ladder']
    vals = np.abs(np.asarray(field, dtype='float64'))
    vals = vals[np.isfinite(vals)]
    if vals.size == 0:
        return ladder[-1]
    p = float(np.percentile(vals, 99.0))
    for lmax, step in ladder:
        if lmax >= p:
            return lmax, step
    return ladder[-1]


# ===========================================================================
# RENDER
# ===========================================================================
def _fold(da):
    """0-360 longitudes -> -180..180, sorted."""
    da = da.assign_coords(longitude=((da.longitude + 180) % 360) - 180)
    return da.sortby('longitude').sortby('latitude')


def _draw_geo(ax, extent):
    """weather_maps' cyan geography at a resolution the domain can afford.
    10m shapefiles on a global extent cost minutes and draw as mush; the ETOPO
    hillshade is likewise pointless once a degree is a couple of pixels."""
    width = extent[1] - extent[0]
    res = '10m' if width <= 50 else ('50m' if width <= 150 else '110m')
    prev = wm.DRAW_TERRAIN
    if width > 90:
        wm.DRAW_TERRAIN = False
    try:
        wm.draw_geo_cyan(ax, res=res)
    finally:
        wm.DRAW_TERRAIN = prev


def render(product, region='global', output=None):
    if product not in SPEC:
        raise ValueError(product)
    sp = SPEC[product]
    extent = REGIONS[region]['extent']

    gfs, cycle, n_used = _fetch_gfs(product, n_cycles=sp['ncyc'])
    clim, native_dlat = _fetch_ltm(product, gfs, cycle)
    gfs, clim = _normalize_units(product, gfs, clim)
    gfs, sigma = _scale_match(gfs, native_dlat)
    anom = _fold(gfs - clim)

    lo0, lo1, la0, la1 = extent
    anom = anom.sel(longitude=slice(lo0 - 2, lo1 + 2), latitude=slice(la0 - 2, la1 + 2))
    lmax, step = _auto_scale(product, anom.values)
    log.info("%s/%s: %d cycle(s), smooth sigma %.2f cells, scale +/-%g %s",
             product, region, n_used, sigma, lmax, sp['unit'])

    fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(extent, crs=ccrs.PlateCarree())

    _draw_geo(ax, extent)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax)

    levels = np.arange(-lmax, lmax + step, step)
    norm = mcolors.BoundaryNorm(levels, ncolors=256, extend='both')
    fill = ax.contourf(anom.longitude, anom.latitude, anom, levels=levels,
                       cmap=CMAP, norm=norm, extend='both',
                       transform=ccrs.PlateCarree(), zorder=1.5)
    # Zero line + light anomaly contours for the isopleth read.
    ax.contour(anom.longitude, anom.latitude, anom, levels=levels,
               colors='black', linewidths=0.35, alpha=0.4,
               transform=ccrs.PlateCarree(), zorder=2.2)
    z0 = ax.contour(anom.longitude, anom.latitude, anom, levels=[0],
                    colors='white', linewidths=1.4,
                    transform=ccrs.PlateCarree(), zorder=2.4)
    z0.set(path_effects=[pe.Stroke(linewidth=2.6, foreground='black'), pe.Normal()])

    if region == 'conus':
        wm.draw_major_cities(ax)

    # Method line, quietly, bottom-left of the map: what was differenced against
    # what, so nobody has to guess whether this is a snapshot or a daily mean.
    cur = (f"GFS {n_used * 6}-h mean analysis ending {cycle:%d %b %HZ}"
           if n_used > 1 else f"GFS {cycle:%d %b %HZ} analysis")
    ax.text(0.008, 0.012,
            f"{cur}  −  NCEP 1991–2020 daily normal (DOY "
            f"{min(cycle.timetuple().tm_yday, 365)}), matched to the "
            f"{native_dlat:.1f}° climatology scale  |  small cross-system bias",
            transform=ax.transAxes, fontsize=8.5, color='white',
            fontweight='bold', va='bottom', ha='left', zorder=10,
            path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
            bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                      boxstyle='round,pad=0.35', alpha=0.85))

    r = REGIONS[region]
    wm.draw_glass_map_header(fig, f"{r['name']} {sp['title']}",
                             cycle.strftime('%d %B %Y %H:%MZ'),
                             x0=0.08, width=0.86, tray=_tray,
                             badge_text="FROSTBYTE", ax=ax)
    wm.add_clean_colorbar(fig, ax, fill,
                          f"{sp['cbar']} — 1991–2020 daily mean ({sp['unit']})",
                          ticks=levels[::2])

    out = output or os.path.join(OUTPUT_DIR, f"anomaly_{product}_{region}.png")
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    wm.save_map_buf(buf, out)
    return out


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
