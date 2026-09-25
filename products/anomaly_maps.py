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

PROJECTION: the two hemispheric regions draw as round polar-stereographic discs
(the arctic_polar / antarctica_polar canvas), pole at center out to the equator.
A hemisphere on PlateCarree is the wrong shape for the job — the pattern that
matters at 70°N is a ring around the pole, and the cylindrical map cuts that
ring in half at the top edge while inflating it sideways. The disc shows the
circumpolar vortex as one closed pattern and puts every longitude at an honest
distance from the pole. The sector regions (CONUS, Europe, global) stay
rectangular, where PlateCarree is the right answer.

USAGE:  python3 anomaly_maps.py <z500|mslp|t2m> [out.png] --region <name>
        python3 anomaly_maps.py regions
        (out.png BEFORE --region: argparse won't take the optional between the
        two positionals — this is the order the GUI shells out with.)
"""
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
import matplotlib.path as mpath
import cartopy.crs as ccrs

# House map chrome + the shared field helpers, straight from the main module, so
# these charts carry the same geography, header, colorbar and save path as every
# other FrostByte product.
import weather_maps as wm
from weather_maps import _nan_gaussian
try:
    from fb_watermark import draw_map_watermark
except Exception:                                             # noqa: BLE001
    draw_map_watermark = None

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

# `polar` turns a region into a round stereographic disc instead of a
# PlateCarree rectangle; its extent's equatorward latitude is the rim (0 = the
# whole hemisphere, pole to equator), and `lon0` is the meridian that runs
# vertically. The rest are ordinary rectangular sectors.
REGIONS = {
    'global': dict(extent=[-180, 180, -70, 75],  name='Global'),
    'nhem':   dict(extent=[-180, 180, 0, 90],    name='Northern Hemisphere',
                   polar='north', lon0=0.0),
    'shem':   dict(extent=[-180, 180, -90, 0],   name='Southern Hemisphere',
                   polar='south', lon0=0.0),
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


def _draw_geo(ax, extent, res=None):
    """weather_maps' cyan geography at a resolution the domain can afford.
    10m shapefiles on a global extent cost minutes and draw as mush; the ETOPO
    hillshade is likewise pointless once a degree is a couple of pixels."""
    width = extent[1] - extent[0]
    if res is None:
        res = '10m' if width <= 50 else ('50m' if width <= 150 else '110m')
    prev = wm.DRAW_TERRAIN
    if width > 90:
        wm.DRAW_TERRAIN = False
    try:
        wm.draw_geo_cyan(ax, res=res)
    finally:
        wm.DRAW_TERRAIN = prev


# --- polar disc canvas ------------------------------------------------------
def _make_disc(region):
    """Square figure + round polar-stereographic axis, the arctic_polar /
    antarctica_polar canvas verbatim so the anomaly discs sit in the same
    family as the other circumpolar products. Returns (fig, ax, proj)."""
    r = REGIONS[region]
    north = r['polar'] == 'north'
    lon0 = r.get('lon0', 0.0)
    # The equatorward edge of the disc — the rim circle.
    rim = r['extent'][2] if north else r['extent'][3]
    proj = (ccrs.NorthPolarStereo if north else ccrs.SouthPolarStereo)(central_longitude=lon0)

    # Figure height is budgeted to the stack, top to bottom: banner (1.10 in +
    # 0.14 clear air) / method chip / rim label / disc / rim label / colorbar
    # row. The rim longitude labels ride 0.042 axes-heights outside the circle,
    # so the 12 and 6 o'clock ones land at y0 + 1.042h and y0 - 0.042h — they,
    # not the disc, are what the chip and the colorbar have to clear.
    fig = plt.figure(figsize=(13, 14.6), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.045, 0.101, 0.91, 0.7466], projection=proj)
    ax.set_extent([-180, 180, rim, 90] if north else [-180, 180, -90, rim],
                  ccrs.PlateCarree())

    # Round boundary, edged in the FrostByte glass accent by the same helper that
    # frames every rectangular sector map (it recolors the axes' own spines — on
    # this axes that IS the circle), minus the rectangular spines it force-shows.
    theta = np.linspace(0, 2 * np.pi, 240)
    circle = mpath.Path(np.vstack([np.sin(theta), np.cos(theta)]).T * 0.5 + [0.5, 0.5])
    ax.set_boundary(circle, transform=ax.transAxes)
    wm.style_axes_blue_border(ax)
    for _name, _sp in ax.spines.items():
        if _name != 'geo':
            _sp.set_visible(False)

    # 50m geography, not the 110m a 360°-wide rectangle would get: on a pole-to-
    # equator disc the mid-latitude coastlines carry most of the map's area, and
    # 110m draws Japan and the Med as a smear at this size.
    _draw_geo(ax, [-180, 180, rim, 90], res='50m')

    # Graticule: lon spokes every 30°, lat rings every 10°. Open intervals — a
    # ring at the rim itself would double the cyan boundary circle, and listing
    # -180 in xlocs draws the seam meridian on both branch edges (the two dash
    # phases interleave into a fake solid radial stripe).
    ax.gridlines(draw_labels=False, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                 alpha=0.4, linestyle='--',
                 ylocs=(np.arange(80, rim, -10) if north else np.arange(-80, rim, 10)),
                 xlocs=np.arange(-150, 181, 30))

    # Latitude ring labels march outward along the lon0+45 meridian (between two
    # spokes, so they never sit on a longitude label).
    _lbl_kw = dict(fontsize=10, color='white', fontweight='bold', zorder=6,
                   ha='center', va='center', path_effects=wm.TEXT_OUTLINE)
    rings = range(80, int(rim), -10) if north else range(-80, int(rim), 10)
    for ring in rings:
        ax.text(lon0 + 45, ring, f"{abs(ring)}°{'N' if north else 'S'}",
                transform=ccrs.PlateCarree(), **_lbl_kw)

    # Longitude labels on every 30° spoke, just OUTSIDE the rim. Placement is in
    # axes coordinates (project the spoke's rim point, take its direction from
    # the disc center, fix the radius past 0.5) so the labels ride any lon0;
    # clip_on=False lets them live outside the axes circle.
    ax.apply_aspect()                       # settle transforms before projecting
    to_axes = ax.transData + ax.transAxes.inverted()
    for lon in range(-180, 180, 30):
        x, y = proj.transform_point(lon, rim, ccrs.PlateCarree())
        fx, fy = to_axes.transform((x, y))
        dx, dy = fx - 0.5, fy - 0.5
        rad = np.hypot(dx, dy) or 1.0
        lx, ly = 0.5 + dx / rad * 0.542, 0.5 + dy / rad * 0.542
        lbl = '180°' if abs(lon) == 180 else ('0°' if lon == 0 else
              (f"{lon}°E" if lon > 0 else f"{abs(lon)}°W"))
        ax.text(lx, ly, lbl, transform=ax.transAxes, clip_on=False, **_lbl_kw)
    return fig, ax, proj


def _disc_cbar(fig, ax, cf, label, ticks=None):
    """Horizontal colorbar under the disc, at pixel parity with the engine's
    add_clean_colorbar — which can't be called here because it hard-anchors its
    cax at y=0.095, which on this layout is INSIDE the disc. The cax spans the
    disc's diameter exactly: equal-aspect shrinks the axes box at draw time, so
    the width is read from the settled position rather than hardcoded."""
    ax.apply_aspect()
    pos = ax.get_position()
    cax = fig.add_axes([pos.x0, 0.0342, pos.width, 0.020])
    cb = fig.colorbar(cf, cax=cax, orientation='horizontal', extend='both',
                      extendfrac=0.012)
    cb.set_label(label, fontsize=13, fontweight='bold', color=wm.GLASS_ACCENT,
                 labelpad=8, path_effects=wm.TEXT_OUTLINE)
    cb.ax.xaxis.label.set_path_effects(wm.TEXT_OUTLINE)
    if ticks is not None:
        vmin, vmax = cf.get_clim()
        valid = [t for t in np.asarray(ticks) if vmin <= t <= vmax]
        cb.set_ticks(valid)
        cb.ax.set_xticklabels([f'{t:g}' for t in valid],
                              fontsize=11, fontweight='bold', color='white')
    cb.ax.tick_params(axis='x', length=0, colors='white', labelsize=11)
    for tl in cb.ax.get_xticklabels():
        tl.set_path_effects(wm.TEXT_OUTLINE)
        tl.set_fontweight('bold')
        tl.set_color('white')
    cb.outline.set_edgecolor(wm.GLASS_ACCENT)
    cb.outline.set_linewidth(1.6)
    return cb


def _close_lon(da):
    """Repeat the first longitude column at +360 so a full-globe field closes on
    itself. Folded coords run -180..179.5; without the wrap point the contours
    on a disc stop short of the dateline and leave a thin empty wedge there."""
    lon = da.longitude.values
    if abs((float(lon[-1]) - float(lon[0])) + float(np.median(np.diff(lon))) - 360.0) > 1.0:
        return da
    wrap = da.isel(longitude=0).assign_coords(longitude=float(lon[0]) + 360.0)
    return xr.concat([da, wrap], dim='longitude')


def _plot_anom(ax, anom, levels, proj=None):
    """The fill + isopleths + zero line, shared by both canvases.

    With `proj` set, the lat/lon grid is transformed into the projection's own
    coordinates first and contoured with NO `transform=`. That sidesteps
    cartopy's polar branch cut — contourf-with-transform can't close polygons
    across the projection seam and leaves a radial spoke down one meridian
    (the same trick as arctic_polar._pcontourf)."""
    norm = mcolors.BoundaryNorm(levels, ncolors=256, extend='both')
    lon, lat = np.meshgrid(anom.longitude.values, anom.latitude.values)
    z = anom.values
    if proj is None:
        x, y, kw = lon, lat, dict(transform=ccrs.PlateCarree())
    else:
        xy = proj.transform_points(ccrs.PlateCarree(), lon, lat)
        x, y, kw = xy[..., 0], xy[..., 1], {}
    fill = ax.contourf(x, y, z, levels=levels, cmap=CMAP, norm=norm,
                       extend='both', zorder=1.5, **kw)
    # Zero line + light anomaly contours for the isopleth read.
    ax.contour(x, y, z, levels=levels, colors='black', linewidths=0.35,
               alpha=0.4, zorder=2.2, **kw)
    z0 = ax.contour(x, y, z, levels=[0], colors='white', linewidths=1.4,
                    zorder=2.4, **kw)
    z0.set(path_effects=[pe.Stroke(linewidth=2.6, foreground='black'), pe.Normal()])
    return fill


def render(product, region='global', output=None):
    if product not in SPEC:
        raise ValueError(product)
    sp = SPEC[product]
    r = REGIONS[region]
    extent = r['extent']
    polar = r.get('polar')

    gfs, cycle, n_used = _fetch_gfs(product, n_cycles=sp['ncyc'])
    clim, native_dlat = _fetch_ltm(product, gfs, cycle)
    gfs, clim = _normalize_units(product, gfs, clim)
    gfs, sigma = _scale_match(gfs, native_dlat)
    anom = _fold(gfs - clim)

    lo0, lo1, la0, la1 = extent
    anom = anom.sel(longitude=slice(lo0 - 2, lo1 + 2), latitude=slice(la0 - 2, la1 + 2))
    if polar:
        anom = _close_lon(anom)
    lmax, step = _auto_scale(product, anom.values)
    levels = np.arange(-lmax, lmax + step, step)
    log.info("%s/%s: %d cycle(s), smooth sigma %.2f cells, scale +/-%g %s",
             product, region, n_used, sigma, lmax, sp['unit'])

    # Method line: what was differenced against what, so nobody has to guess
    # whether this is a snapshot or a daily mean.
    cur = (f"GFS {n_used * 6}-h mean analysis ending {cycle:%d %b %HZ}"
           if n_used > 1 else f"GFS {cycle:%d %b %HZ} analysis")
    method = (f"{cur}  −  NCEP 1991–2020 daily normal (DOY "
              f"{min(cycle.timetuple().tm_yday, 365)}), matched to the "
              f"{native_dlat:.1f}° climatology scale  |  small cross-system bias")
    chip_kw = dict(fontsize=8.5, color='white', fontweight='bold',
                   va='bottom', ha='left', zorder=10,
                   path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                   bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                             boxstyle='round,pad=0.35', alpha=0.85))
    cbar_label = f"{sp['cbar']} — 1991–2020 daily mean ({sp['unit']})"
    title = f"{r['name']} {sp['title']}"

    if polar:
        fig, ax, proj = _make_disc(region)
        fill = _plot_anom(ax, anom, levels, proj=proj)
        # Chip above the disc, not inside it: the rectangular map's bottom-left
        # corner is outside the rim circle here.
        fig.text(0.045, 0.8905, method, **chip_kw)
        # HEADER FIRST, WATERMARK SECOND — the order matters here and only here.
        # draw_map_watermark also paints the anti-tamper background, which is a
        # full-figure [0,0,1,1] axes. The banner measures its clearance as the
        # highest axes on the figure when it isn't handed one (`ax=None`, which
        # is what keeps it from re-anchoring to the equal-aspect disc box), so
        # a background axes already on the figure reads as content up to y=1:
        # zero room, and the banner grows the FIGURE by its own height rather
        # than sitting in the 1.5 inches that were budgeted for it. That growth
        # was the empty band under the header.
        wm.draw_glass_map_header(fig, title, cycle.strftime('%d %B %Y %H:%MZ'),
                                 x0=0.045, width=0.91, tray=None,
                                 badge_text="FROSTBYTE", ax=None)
        # The in-map ghost emblem is normally stamped by the header's `ax` hook.
        # pad_frac=1.5 pulls the corner anchor in along the 225° diagonal so it
        # lands INSIDE the rim instead of in the empty corner outside it.
        if draw_map_watermark is not None:
            try:
                draw_map_watermark(ax, pad_frac=1.5)
            except Exception as _e:                           # noqa: BLE001
                log.warning("watermark skipped: %s", _e)
        _disc_cbar(fig, ax, fill, cbar_label, ticks=levels[::2])
    else:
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
        fill = _plot_anom(ax, anom, levels)

        if region == 'conus':
            wm.draw_major_cities(ax)

        ax.text(0.008, 0.012, method, transform=ax.transAxes, **chip_kw)
        wm.draw_glass_map_header(fig, title, cycle.strftime('%d %B %Y %H:%MZ'),
                                 x0=0.08, width=0.86, tray=_tray,
                                 badge_text="FROSTBYTE", ax=ax)
        wm.add_clean_colorbar(fig, ax, fill, cbar_label, ticks=levels[::2])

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
            tag = f" [{v['polar']} polar disc]" if v.get('polar') else ""
            print(f"  {k:8s} {str(v['extent']):26s} {v['name']}{tag}")
        return
    render(args.product, region=args.region, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
