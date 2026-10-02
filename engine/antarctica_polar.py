#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Antarctica Circumpolar Overview (South Polar Stereographic)
======================================================================
The Tier-2 companion to ``antarctica_weather_maps.py``: instead of a flat
PlateCarree sector, this renders the WHOLE continent on a true round
``ccrs.SouthPolarStereo`` map — pole at centre, undistorted, the way real
Antarctic centres (AMPS, BAS) draw it. It is a standalone renderer, NOT an
adapter of the PlateCarree engine (whose axes are hardcoded), so it carries a
CURATED core set of fields rather than the sector adapter's full 33 products:

    z500      500 hPa cyclonic vorticity + heights  (the polar-vortex hero)
    t500      500 hPa temperature + heights         (the vortex cold core)
    wind500   500 hPa wind speeds + heights
    jet300    300 hPa jet w/ STJ·PFJ·AJ classification, streaks, axes, ★ maxima
    divcon300 300 hPa divergence/convergence + heights
    rh700     700 hPa relative humidity + heights   (domes >2800 m masked)
    wind850   850 hPa winds + heights + LLJ ring    (interior >1400 m masked)
    mslp      MSLP + 1000-500 thickness + plateau surface-pressure lines
    t2m       2 m temperature (°F, GA house cmap)   (the REAL surface story)
    pwat      Precipitable water (in, house ramp)   (moisture intrusions)

All ten share the FROSTBYTE glass theme (header, watermark, cyan rim, house
colorbar/barb/label styling) and the same global GFS 0.25° data as the sectors,
at analysis or any forecast hour (--fhr range + --animate for loops).

WHY A SEPARATE RENDERER
-----------------------
The circumpolar view is the one thing the PlateCarree sectors genuinely can't
do well (the flat "ANT" strip is pole-stretched and seams at the dateline). The
sectors stay the analysis/forecast workhorse for regional detail; this is the
continent-scale situational picture. Southern-Hemisphere conventions are applied
directly here (cyclonic-positive vorticity = -ζ), so reds mark cyclones.

NOTES
-----
  * Data is plotted on the native GFS lat/lon grid with a PlateCarree transform;
    cartopy reprojects it onto the polar axis. No regridding, no dateline seam.
  * Interior MSLP is still a sub-ice-sheet reduction artifact (see the sector
    adapter) — a caveat is stamped on the mslp product.
  * Amundsen-Scott finally plots properly: it's the centre of the map.

USAGE
-----
    python antarctica_polar.py z500
    python antarctica_polar.py mslp --fhr 24
    python antarctica_polar.py jet300 --latmax -45
    python antarctica_polar.py all --fhr 48
    python antarctica_polar.py z500 --lon0 180     # rotate: Ross Sea/dateline at top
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

import os
import sys
import shutil
import logging
import argparse
from datetime import datetime, timedelta, timezone

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.path as mpath
import matplotlib.lines as mlines
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
from scipy.ndimage import gaussian_filter
from scipy.interpolate import griddata
from siphon.catalog import TDSCatalog

import weather_maps as wm
import fb_softfail            # sidecar beside each chart; follow() on a moved frame
import antarctica_weather_maps as ant   # reuse its PURE helpers + station list
from fb_legend import attach_legend   # single-draw legend attach
import fb_polar_declutter as declutter   # lettering kept off itself
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# Equatorward edge of the disc (the Southern Ocean storm belt lives ~-45..-65).
LAT_MAX_DEFAULT = -50.0
# Central meridian placed at the TOP of the disc. 0 => Greenwich at top and the
# Ross Sea/dateline at the bottom; --lon0 180 flips it. (Verified: SouthPolarStereo
# puts the central meridian's equatorward direction at the top of the axes.)
LON0_DEFAULT = 0.0

# gaussian_filter mode per axis (lat, lon): reflect the poleward/equatorward
# edges, WRAP the periodic longitude so smoothed fills have no meridian seam.
_SMODE = ('nearest', 'wrap')

GFS_CATALOG = wm.GFS_CATALOG

# Stations to LABEL on the disc (a curated subset keeps the ring uncluttered);
# every station in ant.ANTARCTIC_STATIONS still gets a dot.
LABELLED = {
    "McMurdo", "Amundsen-Scott", "Vostok", "Concordia", "Rothera", "Palmer",
    "Halley VI", "Belgrano II", "Neumayer III", "Troll", "Novolazarevskaya",
    "Syowa", "Mawson", "Davis", "Casey", "Dumont d'Urville", "Mirny",
}


# ====================================================================
# DATA (native GFS grid, reusing the sector adapter's pure helpers)
# ====================================================================
def _cap(lat_max):
    """Full circumpolar fetch/plot box: all longitudes, pole to lat_max."""
    return [-180.0, 180.0, -90.0, lat_max]


def _cyclic(lon, lat, *fields):
    """Append a wrap-around column (first column repeated at lon+360) so contourf
    closes the -180|180 seam. Without it the antimeridian gap fans into a wedge
    from the pole to the disc edge on the stereographic projection."""
    lon2 = np.concatenate([np.asarray(lon), np.asarray(lon)[:, :1] + 360.0], axis=1)
    lat2 = np.concatenate([np.asarray(lat), np.asarray(lat)[:, :1]], axis=1)
    out = [np.concatenate([np.asarray(f), np.asarray(f)[:, :1]], axis=1) for f in fields]
    return (lon2, lat2, *out)


# Per-hour fetch memo: 'all' renders three products off the 500 hPa level and
# two off the surface fetch — cache by (kind, level, time, thermo) so each is
# pulled ONCE per hour. main() clears it every forecast hour to cap memory
# (an animation would otherwise hold every hour's full-hemisphere fields).
_CACHE = {}


def _sanitize(v):
    """netCDF4 hands back masked arrays; np.asarray silently drops the mask and
    lets ~1e36 fill values detonate contour ranges. Fill masked with NaN."""
    return None if v is None else np.ma.filled(np.ma.masked_invalid(v), np.nan)


def _dedupe_seam(lon, *fields):
    """If NCSS returned BOTH ±180 endpoint columns, folding makes two identical
    lon columns; drop the first so wrap-smoothing and _cyclic stay exact."""
    lon = np.asarray(lon)
    if lon.ndim == 2 and lon.shape[1] > 1 and np.isclose(lon[0, 0], lon[0, 1]):
        return (lon[:, 1:], *[None if f is None else np.asarray(f)[:, 1:] for f in fields])
    return (lon, *fields)


# THE RUN THIS PROCESS DRAWS. main() resolves 'latest' ONCE and pins every
# fetch to that cycle's own THREDDS catalog, as forecast_maps does. The
# fetchers used to re-read latest.xml each time, so a cycle posting in the
# middle of an animation moved the later frames onto the new run while
# RUN_DT, the titles, the F-hours and the ANIM_RUN line stayed on the old one.
_RUN_CAT = None


def _gfs_catalog():
    """The catalog every fetch opens: this run's own once pinned, else latest."""
    return _RUN_CAT or GFS_CATALOG


def _resolve_run():
    """Resolve the newest GFS cycle and pin this process to it: sets
    ant.RUN_DT (which the titles, valid times and ANIM_RUN read) and
    _RUN_CAT from ONE read of latest.xml, so the run named and the run drawn
    can't be two different reads apart. If the catalog can't be read, the
    adapter's resolver retries or guesses the cycle, unpinned; the reply check
    below then refuses any field that came from a different run."""
    global _RUN_CAT
    _RUN_CAT = None
    try:
        name = getattr(TDSCatalog(GFS_CATALOG).datasets[0], 'name', '') or ''
        m = ant._DSNAME_RE.search(name)
        if m:
            ant.RUN_DT = datetime.strptime(m.group(1) + m.group(2),
                                        '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
            _RUN_CAT = GFS_CATALOG.replace('latest.xml', name + '/catalog.xml')
            logging.info(f"Latest GFS cycle: {ant.RUN_DT:%Y-%m-%d %HZ} "
                         f"(every fetch is pinned to it).")
            return
    except Exception as e:
        logging.warning(f"Could not read the GFS cycle from the catalog: {e}")
    ant._resolve_run()


def _gfs_hours(hours):
    """Snap the requested hours onto the GFS 3-hourly ladder, ONCE, up front
    (forecast_maps' _preflight_hours does the same). NCSS answers a time it
    doesn't have with the nearest one it does, so a 1-hour step drew F000's
    fields under an 'F001' title and a valid time an hour off."""
    snapped = sorted({min(int(round(h / 3.0)) * 3, 384) for h in hours})
    if snapped != list(hours):
        logging.info("GFS posts every 3 hours, so the forecast hours were "
                     "moved to the nearest ones it has: "
                     + ", ".join(f"hour {h}" for h in snapped) + ".")
    return snapped


def _refuse_other_hour(data, valid_dt):
    """Raise unless an NCSS reply is the hour -- and the run -- it was asked
    for. The server snaps a time it doesn't carry to the nearest one it does
    (a run still posting, an off-ladder hour) and says so only in the reply's
    coordinates; a chart titled with the requested hour must not show another.
    Same 90-minute tolerance as forecast_maps' fetchers."""
    if valid_dt is None:
        return
    if valid_dt.tzinfo is None:
        valid_dt = valid_dt.replace(tzinfo=timezone.utc)
    valid, ref = wm.ncss_reply_times(data)
    for t in valid:
        if abs((t - valid_dt).total_seconds()) > 5400:
            raise RuntimeError(
                f"the GFS run has no field valid {valid_dt:%d %b %HZ} (the "
                f"server offered {t:%d %b %HZ}); skipping it rather than "
                f"drawing one time under another's label")
    run = ant.RUN_DT
    for r in ref:
        if run is not None and r != run:
            raise RuntimeError(
                f"the server answered from the {r:%d %b %HZ} GFS run, not the "
                f"{run:%d %b %HZ} run this chart is titled with; skipping it")


def _fetch_isobaric(lat_max, level, valid_dt=None, want_thermo=False):
    """GFS isobaric fields on the NATIVE grid over the whole SH cap. Returns
    {lon,lat,hgt,u,v,temp,rh} (2-D), lon folded to -180..180 and sorted
    monotonic so cartopy's PlateCarree transform has a clean seam. Temperature/
    RH are only requested when want_thermo (t500) — they're the bulk of the
    payload and no other product reads them."""
    key = ('iso', level, repr(valid_dt), bool(want_thermo))
    if key in _CACHE:
        return _CACHE[key]
    n, s, w, e = ant._clamped_box(_cap(lat_max))
    # wm.latest_dataset (not a bare TDSCatalog) so the run lands on the
    # banner's source list — the chip names every dataset a chart drew from.
    ds = wm.latest_dataset(_gfs_catalog()).subset()
    q = ds.query()
    q.lonlat_box(north=n, south=s, east=e, west=w)
    q.accept('netcdf4'); q.add_lonlat(True)
    varlist = ['Geopotential_height_isobaric', 'u-component_of_wind_isobaric',
               'v-component_of_wind_isobaric']
    if want_thermo:
        varlist += ['Temperature_isobaric', 'Relative_humidity_isobaric']
    q.variables(*varlist)
    q.vertical_level([level])
    if valid_dt is not None:
        q.time(valid_dt)
    data = ant._polite_get_data(ds, q, 'GFS NCSS')
    _refuse_other_hour(data, valid_dt)

    def gv(name, alt=None):
        for nm in [name] + (alt or []):
            try:
                v = data.variables[nm][:].squeeze()
                return _sanitize(v[0] if v.ndim == 3 else v)
            except Exception:
                continue
        return None

    hgt = gv('Geopotential_height_isobaric')
    u = gv('u-component_of_wind_isobaric'); v = gv('v-component_of_wind_isobaric')
    temp = gv('Temperature_isobaric'); rh = gv('Relative_humidity_isobaric')
    lon = gv('lon', ['longitude']); lat = gv('lat', ['latitude'])
    if hgt is None or lon is None or lat is None:
        return None

    lon = ant._norm_lon180(lon)
    if np.asarray(lon).ndim == 1 and np.asarray(lon).size == np.asarray(hgt).shape[-1]:
        order = np.argsort(np.asarray(lon))
        if not np.array_equal(order, np.arange(order.size)):
            lon = np.asarray(lon)[order]
            hgt = np.asarray(hgt)[..., order]
            u = np.asarray(u)[..., order]; v = np.asarray(v)[..., order]
            if temp is not None: temp = np.asarray(temp)[..., order]
            if rh is not None:   rh = np.asarray(rh)[..., order]
    lon2d, lat2d = ant._meshgrid_coords(lon, lat, np.asarray(hgt).shape)
    lon2d, lat2d, hgt, u, v, temp, rh = _dedupe_seam(lon2d, lat2d, hgt, u, v, temp, rh)
    out = {'lon': lon2d, 'lat': lat2d, 'hgt': hgt, 'u': u, 'v': v,
           'temp': temp, 'rh': rh}
    # Blend the pole-safe ICON global (13 km) high-res tier over GFS on a finer
    # cap grid; no-op back to GFS if ICON is unavailable.
    out = wm.icon_polar_upper(out, level, [w, e, s, n])
    _CACHE[key] = out
    return out


def _fetch_surface(lat_max, valid_dt=None):
    """GFS MSLP + 10 m wind on the native grid over the SH cap."""
    key = ('sfc', repr(valid_dt))
    if key in _CACHE:
        return _CACHE[key]
    n, s, w, e = ant._clamped_box(_cap(lat_max))
    # wm.latest_dataset (not a bare TDSCatalog) so the run lands on the
    # banner's source list — the chip names every dataset a chart drew from.
    ds = wm.latest_dataset(_gfs_catalog()).subset()
    q = ds.query()
    q.lonlat_box(north=n, south=s, east=e, west=w)
    q.accept('netcdf4'); q.add_lonlat(True)
    # Surface geopotential height = orography. It's the RELIABLE plateau mask:
    # over the >2 km ice sheet the MSLP reduction is fictitious, and an out-of-
    # range-thickness proxy misses it (GFS extrapolates below-ground 1000 hPa
    # only mildly, so plateau thickness often stays "valid").
    q.variables('Pressure_reduced_to_MSL_msl', 'Geopotential_height_surface',
                'Pressure_surface',
                'Temperature_height_above_ground',
                'u-component_of_wind_height_above_ground',
                'v-component_of_wind_height_above_ground')
    if valid_dt is not None:
        q.time(valid_dt)
    data = ant._polite_get_data(ds, q, 'GFS sfc')
    _refuse_other_hour(data, valid_dt)

    def gv(name):
        try:
            v = data.variables[name][:].squeeze()
            return _sanitize(np.asarray(v[0] if v.ndim == 3 else v, dtype='float64'))
        except Exception:
            return None

    mslp = gv('Pressure_reduced_to_MSL_msl')
    elev = gv('Geopotential_height_surface')
    sp = gv('Pressure_surface')                   # station-level pressure (Pa)
    t2m = gv('Temperature_height_above_ground')   # Kelvin (2 m over the ice surface)
    u = gv('u-component_of_wind_height_above_ground')
    v = gv('v-component_of_wind_height_above_ground')
    lon = data.variables['lon'][:].squeeze() if 'lon' in data.variables \
        else data.variables['longitude'][:].squeeze()
    lat = data.variables['lat'][:].squeeze() if 'lat' in data.variables \
        else data.variables['latitude'][:].squeeze()
    if mslp is None:
        return None
    lon = ant._norm_lon180(lon)
    lon2d, lat2d = ant._meshgrid_coords(lon, lat, mslp.shape)
    lon2d, lat2d, mslp, elev, sp, t2m, u, v = _dedupe_seam(
        lon2d, lat2d, mslp, elev, sp, t2m, u, v)
    out = {'lon': lon2d, 'lat': lat2d, 'mslp': mslp / 100.0, 'elev': elev,
           'sp': (sp / 100.0 if sp is not None else None), 't2m': t2m,
           'u': (u * 1.94384 if u is not None else None),
           'v': (v * 1.94384 if v is not None else None)}
    _CACHE[key] = out
    return out


# ====================================================================
# CANVAS (round South-Polar disc in the FROSTBYTE theme)
# ====================================================================
def _make_disc(lat_max, lon0):
    """Square figure + round SouthPolarStereo axis with the frost geography."""
    proj = ccrs.SouthPolarStereo(central_longitude=lon0)
    fig = plt.figure(figsize=(13, 13.6), facecolor=wm.FIG_BG_COLOR)
    # Bottom raised (0.075 → 0.103) so the OUTSIDE-rim longitude labels clear
    # the colorbar row below the disc; top lowered (0.878 → 0.867) so the rim
    # label at 12 o'clock clears the header's rule and the source chip clears
    # the rim (both touched, 2026-09-21).
    ax = fig.add_axes([0.045, 0.103, 0.91, 0.764], projection=proj)
    ax.set_extent([-180, 180, -90, lat_max], ccrs.PlateCarree())

    # Round boundary, edged in the FrostByte glass accent via the same helper
    # that draws the cyan frame on every rectangular sector map (it recolors the
    # axes' own spines — on this axes that IS the circle).
    theta = np.linspace(0, 2 * np.pi, 240)
    circle = mpath.Path(np.vstack([np.sin(theta), np.cos(theta)]).T * 0.5 + [0.5, 0.5])
    ax.set_boundary(circle, transform=ax.transAxes)
    wm.style_axes_blue_border(ax)
    # style_axes_blue_border force-shows EVERY spine — right on rectangular
    # sector maps, but here it also drew a cyan RECTANGLE around the disc.
    # Keep only the circular 'geo' spine.
    for _name, _sp in ax.spines.items():
        if _name != 'geo':
            _sp.set_visible(False)

    # Frost geography (ocean/land fill + haloed coastline; no borders in Antarctica).
    wm.draw_geo_cyan(ax)

    # Graticule: lon spokes every 30°, lat rings — family gridline recipe. Open
    # intervals: ±180 is the same meridian (don't draw it twice) and a ring at
    # exactly lat_max would double the cyan boundary circle.
    # xlocs start at -150: listing -180 makes cartopy draw the seam meridian on
    # BOTH branch edges, and the two dash phases interleave into a fake solid
    # radial stripe at 6 o'clock. +180 alone draws it once, dashed.
    gl = ax.gridlines(draw_labels=False, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--',
                      ylocs=np.arange(-80, lat_max, 10),
                      xlocs=np.arange(-150, 181, 30))

    # Latitude ring labels march outward along the lon0+45 meridian (upper-right
    # diagonal; between two spokes so they never sit on a longitude label).
    # Family LABEL_STYLE look, a point smaller so 20 graticule labels don't shout.
    _lbl_kw = dict(fontsize=10, color='white', fontweight='bold', zorder=6,
                   ha='center', va='center', path_effects=wm.TEXT_OUTLINE)
    for ring in range(-80, int(lat_max), 10):
        ax.text(lon0 + 45, ring, f"{abs(ring)}°S",
                transform=ccrs.PlateCarree(), **_lbl_kw)

    # Longitude labels on every 30° spoke, just OUTSIDE the rim (clear of the
    # data, like a proper polar chart border). Placement is in axes coordinates
    # (project the spoke's edge point, take its direction from disc centre, fix
    # the radius past 0.5) so labels ride the rotation of --lon0; clip_on=False
    # lets them live outside the axes circle.
    ax.apply_aspect()                       # settle transforms before projecting
    to_axes = ax.transData + ax.transAxes.inverted()
    for lon in range(-180, 180, 30):
        x, y = proj.transform_point(lon, lat_max, ccrs.PlateCarree())
        fx, fy = to_axes.transform((x, y))
        dx, dy = fx - 0.5, fy - 0.5
        r = np.hypot(dx, dy) or 1.0
        lx, ly = 0.5 + dx / r * 0.542, 0.5 + dy / r * 0.542
        lbl = '180°' if abs(lon) == 180 else ('0°' if lon == 0 else
              (f"{lon}°E" if lon > 0 else f"{abs(lon)}°W"))
        ax.text(lx, ly, lbl, transform=ax.transAxes, clip_on=False, **_lbl_kw)
    return fig, ax, proj


def _pcontourf(ax, proj, lon, lat, z, **kw):
    """contourf in PROJECTED coordinates: transform the lat/lon grid into the
    disc's native CRS first, then contour with NO `transform`. This sidesteps
    cartopy's polar branch-cut — contourf-with-transform can't close polygons
    across the projection seam and leaves a radial spoke down a meridian."""
    xy = proj.transform_points(ccrs.PlateCarree(), np.asarray(lon), np.asarray(lat))
    return ax.contourf(xy[..., 0], xy[..., 1], z, **kw)


def _pcontour(ax, proj, lon, lat, z, **kw):
    """contour twin of _pcontourf (same projected-coordinate trick)."""
    xy = proj.transform_points(ccrs.PlateCarree(), np.asarray(lon), np.asarray(lat))
    return ax.contour(xy[..., 0], xy[..., 1], z, **kw)


def _elev_on(ds, lon_t, lat_t, ref_shape):
    """Surface elevation regridded onto a target isobaric grid, with a
    coordinate-VERIFIED fast path. Shape equality alone is NOT enough — the
    surface and isobaric NCSS responses can come back with different row
    orders, and a shape-only fast path once put the plateau mask on mirrored
    latitudes (thickness leaked back over Vostok)."""
    if ds is None or ds.get('elev') is None:
        return None
    e = np.asarray(ds['elev'])
    if (e.shape == tuple(ref_shape)
            and np.allclose(np.asarray(ds['lat'])[:, 0], np.asarray(lat_t)[:, 0])
            and np.allclose(np.asarray(ds['lon'])[0, :], np.asarray(lon_t)[0, :])):
        return e
    return griddata((np.asarray(ds['lon']).ravel(), np.asarray(ds['lat']).ravel()),
                    e.ravel(), (np.asarray(lon_t), np.asarray(lat_t)), method='nearest')


def _house_contours(ax, proj, lon, lat, field, levels, fmt='%i dam', sigma=3.0):
    """House cased-white contour lines (draw_isobars styling) — but contoured
    in PROJECTED coordinates. wm.draw_isobars contours in lat/lon data space,
    and near the pole a contour ring samples few longitudes, so its segments
    render as straight CHORDS across the disc (the 'heptagon around
    Amundsen-Scott'). Contouring on the projected grid gives smooth curves and
    upright labels.

    Weights track draw_isobars (1.4 core / 2.6 casing) and the numbers track
    wm.CONTOUR_LABEL_* — imported rather than restated, because this helper
    exists to be the same line as the rest of the suite drawn on a different
    projection, and it had drifted to 1.8/3.5 with 10 pt bold labels while the
    main engine moved on."""
    f = np.asarray(field, dtype='float64')
    if sigma:
        f = gaussian_filter(f, sigma=sigma, mode=_SMODE)
    cs = _pcontour(ax, proj, lon, lat, f, levels=levels, colors='white',
                   linewidths=1.4, zorder=2.0)
    cs.set_path_effects([pe.Stroke(linewidth=2.6, foreground='black'), pe.Normal()])
    labels = ax.clabel(cs, fmt=fmt, inline=True, inline_spacing=4,
                       fontsize=wm.CONTOUR_LABEL_FS, colors='white')
    for lb in labels:
        lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                           foreground='black'), pe.Normal()])
        lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
    return cs


PLATEAU_M = 1500.0   # above this model elevation, sea-level reduction is fiction


def _pressure_layers(ax, proj, ds, obs):
    """The dual-layer pressure treatment shared by mslp and t2m: white GFS
    MSLP isobars where MSLP is honest (masked above PLATEAU_M), thin blue
    STATION-LEVEL pressure contours over the plateau interior — both nudged
    toward the real SYNOP barometers (successive-correction, ~6° Gaussian,
    fading to pure model away from data):

      * MSLP nudged with coastal SLP reports (like-for-like sea-level values;
        plateau stations self-exclude — they report geopotential, not SLP).
      * plateau surface-P nudged with PLATEAU stations only (model elevation
        > PLATEAU_M at the nearest gridpoint): coastal station-P residuals are
        ELEVATION ALIASING (the 0.25° gridpoint sits on the ice slope far
        above the station — Rothera once logged +41.7 hPa of pure height
        difference), while true plateau stations agree with GFS to ~1 hPa.

    Returns {'mslp_nudged','sp_nudged','drew_sp'} for legend labels."""
    out = {'mslp_nudged': False, 'sp_nudged': False, 'drew_sp': False}
    elev = ds.get('elev')
    lo2, la2 = np.asarray(ds['lon']), np.asarray(ds['lat'])

    mslp = np.asarray(ds['mslp'], dtype='float64')
    if obs:
        try:
            import antarctic_synop as syn
            mslp, diags = syn.nudge_field(mslp, lo2, la2, obs, key='slp', cap_hpa=6.0)
            out['mslp_nudged'] = bool(diags)
            for name, ov, mv, r in diags:
                logging.info(f"  MSLP nudge {name}: obs {ov:.1f} vs GFS {mv:.1f} → {r:+.1f} hPa")
        except Exception as e:
            logging.warning(f"MSLP obs nudge skipped: {e}")
    if elev is not None:
        mslp = np.where(np.asarray(elev) > PLATEAU_M, np.nan, mslp)   # same grid — direct
    lons, lats, mslp_c = _cyclic(lo2, la2, mslp)
    # House white cased isobars in PROJECTED coords — wm.draw_isobars contours
    # in lat/lon space and its near-pole rings render as straight chords (the
    # 'heptagon around Amundsen-Scott'). 8 mb spacing: the sector family's 4 mb
    # reads fine on a 40° box but carpets a hemispheric disc into spaghetti.
    _house_contours(ax, proj, lons, lats, mslp_c, np.arange(920, 1053, 8), fmt='%d mb')

    if elev is not None and ds.get('sp') is not None:
        sp_field = np.asarray(ds['sp'], dtype='float64')
        if obs:
            try:
                import antarctic_synop as syn
                e_arr = np.asarray(elev)

                def _on_plateau(o):
                    dl = (lo2 - o['lon'] + 180.0) % 360.0 - 180.0
                    dd = np.hypot(la2 - o['lat'], dl * np.cos(np.deg2rad(o['lat'])))
                    iy, ix = np.unravel_index(np.argmin(dd), dd.shape)
                    return e_arr[iy, ix] > PLATEAU_M
                obs_nudge = {k: o for k, o in obs.items()
                             if o.get('p_station') is not None and _on_plateau(o)}
                sp_field, diags = syn.nudge_field(sp_field, lo2, la2, obs_nudge,
                                                  cap_hpa=6.0)
                out['sp_nudged'] = bool(diags)
                for name, ov, mv, r in diags:
                    logging.info(f"  sfc-P nudge {name}: obs {ov:.1f} vs GFS {mv:.1f} "
                                 f"→ {r:+.1f} hPa")
            except Exception as e:
                logging.warning(f"sfc-P obs nudge skipped: {e}")
        sp_plateau = np.where(np.asarray(elev) > PLATEAU_M, sp_field, np.nan)
        sp_plateau = gaussian_filter(sp_plateau, sigma=2.0, mode=_SMODE)
        lonp2, latp2, sp_c = _cyclic(lo2, la2, sp_plateau)
        # 552-840: Vostok/Dome A bottom out near 560-600, the LOWER West
        # Antarctic plateau runs 720-830. 12-hPa step keeps the steep
        # katabatic slopes readable.
        csp = _pcontour(ax, proj, lonp2, latp2, sp_c, levels=np.arange(552, 841, 12),
                        colors='#8fb8e8', linewidths=0.9, zorder=2.4)
        csp.set_path_effects([pe.Stroke(linewidth=1.8, foreground='black'), pe.Normal()])
        for lb in ax.clabel(csp, fmt='%d', inline=True, inline_spacing=4,
                            fontsize=wm.CONTOUR_LABEL_FS):
            lb.set_color('#8fb8e8'); lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
            lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                               foreground='black'), pe.Normal()])
        out['drew_sp'] = True
    return out


def _fetch_obs_safe():
    """SYNOP obs for the overlay/nudging, or {} (never raises, hourly cache)."""
    if not (_DRAW_OBS and _FHR <= 6):
        return {}
    try:
        import antarctic_synop as syn
        return syn.get_antarctic_obs(ant.ANTARCTIC_STATIONS)
    except Exception as e:
        logging.warning(f"SYNOP obs unavailable: {e}")
        return {}


def _isotherms(ax, proj, lon, lat, field, levels, cmap, norm, fmt='%d°'):
    """Family-style labeled isotherms in PROJECTED coords (no pole chords):
    each line takes its colour from the fill's own cmap/norm so they read as
    structure inside their band, with a thin black casing + bold haloed labels."""
    colors = [cmap(norm(lv)) for lv in levels]
    cs = _pcontour(ax, proj, lon, lat, field, levels=levels, colors=colors,
                   linewidths=0.9, zorder=2.1)
    cs.set_path_effects([pe.Stroke(linewidth=1.8, foreground='black'), pe.Normal()])
    labels = ax.clabel(cs, fmt=fmt, inline=True, inline_spacing=4,
                       fontsize=wm.CONTOUR_LABEL_FS)
    for lb in labels:
        lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
        lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                           foreground='black'), pe.Normal()])
    return cs


def _shortwave_axes(ax, d, level, max_axes=9):
    """Engine trough/ridge axes on the disc — the plane height-curvature
    spine method (κ > 0 = trough in BOTH hemispheres, so no SH flip needed).
    Called with variable='height' deliberately: the engine's PVA-shading
    branch contourfs WITHOUT a transform (a rectangular-sector assumption
    that draws garbage on a projected axes) and gates on NH-signed vorticity
    — and the polar charts carry their own fills anyway. max_axes raised
    from the sector 6: a hemispheric disc legitimately holds more waves than
    a CONUS box. Non-fatal by design — an overlay must never cost the chart.

    The v1 grid preps are gone on purpose: the plane engine sorts lat rows
    itself, detects on the polar-stereographic plane (the pole is a regular
    interior point, so no 80° row cull), samples the grid cyclically (an
    axis crosses the dateline freely — the old 'seam nit'), and detects on
    the EDDY height so the vortex's own closed-contour curvature can't
    swallow the wave axes. Pass the grid whole."""
    try:
        return wm.draw_shortwave_axes(ax, np.asarray(d['lon']),
                                      np.asarray(d['lat']),
                                      np.asarray(d['u'], dtype='float64'),
                                      np.asarray(d['v'], dtype='float64'),
                                      np.asarray(d['hgt'], dtype='float64'),
                                      level, 'height', max_axes=max_axes)
    except Exception as e:
        logging.warning(f"shortwave axes skipped: {e}")
        return (0, 0)


def _barbs(ax, lon, lat, u_kt, v_kt, n=25, color='black', length=None, zorder=2.5):
    """Wind barbs with EVEN PROJECTED spacing: regrid_shape regrids the vectors
    onto the stereographic grid, so density is uniform across the disc — a naive
    lat/lon stride would bunch barbs absurdly toward the pole. Pass the RAW
    (pre-cyclic) fetch grids; cartopy rotates the vectors into the projection.
    flip_barb: SH convention, barbs point to the low-pressure side.
    Family styling: surface charts use length 5.5 / zorder 2.5, upper-air charts
    length 6 / zorder 4 (the engine's generate_upper_air_map values)."""
    return wm.barb_style(
        ax.barbs(np.asarray(lon), np.asarray(lat),
                 np.asarray(u_kt), np.asarray(v_kt),
                 transform=ccrs.PlateCarree(), regrid_shape=n,
                 length=wm.BARB_LEN if length is None else length,
                 linewidth=wm.BARB_LW, color=color,
                 flip_barb=True, zorder=zorder), color)


# Per-station label nudges in POINTS (dx, dy from the dot). The Dronning Maud
# coastal cluster (Neumayer III / Troll / Novolazarevskaya sit within a few
# degrees) collides without these; everything else takes the default above-dot.
_LABEL_OFFSETS = {
    'Neumayer III':     (-30, 8),
    'Troll':            (6, -13),
    'Novolazarevskaya': (34, 8),
    'Palmer':           (-26, 2),
    'Rothera':          (-8, -13),
    'Amundsen-Scott':   (0, 9),
}


def _draw_stations(ax, lat_max):
    """White dot for every station on the disc; label the curated majors with
    offset-point annotations (stable in screen space, unlike +lat offsets that
    stretch/shrink with the stereographic scale)."""
    names = []
    for s in ant.ANTARCTIC_STATIONS:
        if s['lat'] > lat_max:
            continue
        ax.plot(s['lon'], s['lat'], marker='o', color='white', markeredgecolor='black',
                markersize=4.5, transform=ccrs.PlateCarree(), zorder=7)
        if s['name'] in LABELLED:
            dx, dy = _LABEL_OFFSETS.get(s['name'], (0, 7))
            names.append(ax.annotate(s['name'], xy=(s['lon'], s['lat']),
                        xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                        xytext=(dx, dy), textcoords='offset points',
                        fontsize=wm.CITY_LABEL_FS, color=wm.CITY_LABEL_COLOR,
                        fontweight=wm.CITY_LABEL_WEIGHT, ha='center', va='bottom', zorder=10,
                        path_effects=[pe.Stroke(linewidth=wm.CITY_LABEL_STROKE,
                                                foreground='black'), pe.Normal()],
                        annotation_clip=True))
    ax._fb_names = names   # yield to the jet tags (fb_polar_declutter)


# Top edge of the colorbar row (figure fraction); the jet key sits on it.
_CBAR_TOP = 0.062


def _cbar(fig, ax, cf, label, ticks=None):
    """Horizontal colorbar under the disc, styled to PIXEL-PARITY with the
    engine's add_clean_colorbar (which can't be called directly here — it
    hard-anchors its cax at y=0.095, inside this figure's disc). Same recipe:
    bold outlined white label, tickless white bold outlined tick labels ('%g'),
    cyan glass outline. extend inherits from the mappable (per-product 'max' vs
    'both'), extendfrac matches the house 0.012 arrows.

    The cax spans the DISC'S DIAMETER exactly: equal-aspect shrinks the axes
    box horizontally at draw time, so the width is read from the settled axes
    position rather than hardcoded — robust to figure/latmax layout changes."""
    ax.apply_aspect()                      # settle the equal-aspect box first
    pos = ax.get_position()
    cax = fig.add_axes([pos.x0, _CBAR_TOP - 0.020, pos.width, 0.020])
    cb = fig.colorbar(cf, cax=cax, orientation='horizontal', extendfrac=0.012)
    cb.set_label(label, fontsize=13, fontweight='bold', color=wm.GLASS_ACCENT, labelpad=8, path_effects=wm.TEXT_OUTLINE)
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
        tl.set_fontweight('bold'); tl.set_color('white')
    cb.outline.set_edgecolor(wm.GLASS_ACCENT)
    cb.outline.set_linewidth(1.6)
    return cb


def _finish(fig, ax, cf, cbar_label, title, valid_dt, product, lat_max, src_line,
            caveat=False, cbar_ticks=None):
    """Stations + colorbar + source chip + glass header, then save. `cf` is the
    filled-contour mappable for the colorbar (None skips it)."""
    _draw_stations(ax, lat_max)
    if cf is not None:
        _cbar(fig, ax, cf, cbar_label, ticks=cbar_ticks)
    if caveat:
        # Top-left under the source chip — the old y=0.028 spot sat ON the
        # colorbar label row and collided with it.
        fig.text(0.045, 0.884,
                 "Plateau >1500 m: MSLP masked (fictitious) — blue lines = real surface pressure",
                 ha='left', va='bottom', fontsize=8.5, color='#ffd27f',
                 path_effects=[pe.Stroke(linewidth=2.2, foreground='black'), pe.Normal()])
    # Source chip in the family style (rounded dark box, white bold, outlined).
    fig.text(0.045, 0.902, src_line, ha='left', va='bottom', fontsize=8.5,
             color='white', fontweight='bold',
             path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
             bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                       boxstyle='round,pad=0.35', alpha=0.85))
    # In-map ghost emblem. Stamped directly here (transAxes-anchored, so it works
    # on the round polar axis) rather than via the header's ax hook, which would
    # re-align the header bar to the equal-aspect axes and shift my layout.
    # The default bottom-left corner anchor sits OUTSIDE the inscribed disc
    # (the circle only touches the axes at edge midpoints), so nudge the box
    # in along the 225° diagonal — (0.20, 0.20) clears the rim point (0.146,
    # 0.146) and puts the ghost ON the map like every sector product.
    if draw_map_watermark is not None:
        try:
            # pad_frac scales the corner inset (pad = frac * pad_frac). 1.5 puts
            # the anchor at 0.15 along the 225° diagonal — inside the rim point
            # (0.146, 0.146), so the ghost sits ON the map like every sector
            # product. (Mutating the AnnotationBbox's .xy after creation doesn't
            # survive draw, so inset via the function's own knob.)
            draw_map_watermark(ax, pad_frac=1.5)
        except Exception as _e:
            logging.warning(f"watermark skipped: {_e}")
    # Figure-level glass header (title bar spans x0..x0+width).
    wm.draw_glass_map_header(fig, title, valid_dt.strftime('%d %B %Y %H:%MZ'),
                             x0=0.045, width=0.91, tray=None, badge_text="FROSTBYTE", ax=None)
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    tag = f"ant_polar_{product}" + (f"_f{_FHR:03d}" if _FHR > 0 else "")
    out = os.path.join(wm.OUTPUT_DIR, f"{tag}_{valid_dt.strftime('%Y%m%d_%H%MZ')}.png")
    # Last, with every piece of lettering on the page: contour labels the
    # square axes put outside the circle, or on other lettering, go.
    try:
        declutter.drop_stray_labels(ax, getattr(ax, '_fb_names', ()))
    except Exception as _e:                               # noqa: BLE001
        logging.warning(f"label declutter skipped: {_e}")
    plt.savefig(out, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    # Saved without weather_maps.save_map_buf, so its sidecar hook is called
    # here: what the layers above lost lands beside this chart.
    fb_softfail.attach(out)
    _SAVED.append(out)
    logging.info(f"✅ Saved: {out}")
    print(f"✅ Saved: {out}", flush=True)


# ====================================================================
# PRODUCTS
# ====================================================================
def _fx(base):
    # Targeted 'GFS Analysis' swap (the sector adapters' convention) — a bare
    # 'Analysis' replace would corrupt any future title containing that word.
    return base if _FHR <= 0 else base.replace('GFS Analysis', f'GFS F{_FHR:03d} Forecast')

_RUN0 = None   # resolved GFS cycle time; set in main()


def _fetch_dt(valid_dt):
    """NCSS time selection: the forecast valid time when FHR > 0, otherwise the
    resolved run time. Pinning analysis to F000 matters — an unpinned NCSS
    request defaults to 'present', which can silently serve data a few forecast
    hours into the run (the same trap wm.fetch_gfs_pwat documents and avoids)."""
    return valid_dt if _FHR > 0 else _RUN0


def render_z500(lat_max, lon0, valid_dt):
    """500 hPa cyclonic vorticity (SH: -ζ, reds = cyclones) + height contours."""
    d = _fetch_isobaric(lat_max, 50000, _fetch_dt(valid_dt))
    if not d:
        logging.error("z500 fetch failed."); return
    lon, lat, hgt, u, v = d['lon'], d['lat'], d['hgt'], d['u'], d['v']
    # Vorticity on the polar-stereographic PLANE: the pole is a regular interior
    # point there, so the lat/lon meridian-convergence singularity — the radial
    # spoke the old cyclic-pad curl + 6-deg pole taper fought — never forms, and
    # real vorticity now extends cleanly through the pole. SH: cyclonic = -zeta
    # (reds = cyclones). Falls back to the lat/lon curl if the resample fails.
    _vproj = ccrs.SouthPolarStereo(central_longitude=lon0)
    vort = -wm.polar_vorticity(lon, lat, u, v, _vproj)
    if vort is None or not np.isfinite(vort).any():
        k = 4
        lonp = np.concatenate([lon[:, -k:] - 360.0, lon, lon[:, :k] + 360.0], axis=1)
        latp = np.concatenate([lat[:, -k:], lat, lat[:, :k]], axis=1)
        up = np.concatenate([u[:, -k:], u, u[:, :k]], axis=1)
        vp = np.concatenate([v[:, -k:], v, v[:, :k]], axis=1)
        vort = (-wm.compute_vorticity(up, vp, latp, lonp))[:, k:-k]
    vort = np.nan_to_num(vort, nan=0.0, posinf=0.0, neginf=0.0)
    vs = gaussian_filter(vort, sigma=3.2, mode=_SMODE)   # unclipped — marker source
    vfill = np.clip(vs, -20.0, 20.0)                     # clipped — fill only
    lon_c, lat_c, vfill_c, hgt_c, vs_c = _cyclic(lon, lat, vfill, hgt, vs)
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = _pcontourf(ax, proj, lon_c, lat_c, vfill_c, levels=np.linspace(-20, 20, 41),
                    cmap='seismic', norm=mcolors.Normalize(-20, 20),
                    extend='both', alpha=0.85, zorder=1.5)
    try:
        cf.set_edgecolor('face')   # engine trick: kill contourf antialias hairlines
    except Exception:
        pass
    # House cased-white height contours in PROJECTED coords (no pole chords).
    # 12-dam step: 6 dam is the sector interval, but on a hemispheric disc it
    # doubles the line/label count and labels start striking station names.
    _house_contours(ax, proj, lon_c, lat_c, hgt_c / 10.0, np.arange(450, 601, 12))
    # Upper-air family barbs; vorticity charts run the denser engine spacing.
    _barbs(ax, d['lon'], d['lat'], np.asarray(u) * 1.94384, np.asarray(v) * 1.94384,
           n=28, zorder=4)
    # Vort-max markers (family styling: yellow X + value), detected on the
    # UNCLIPPED smoothed field (clipping makes tied plateaus that spray markers),
    # kept off the pole singularity zone AND off the rim (a half-clipped X with
    # no value label reads as debris). zorder above the contour clabels.
    from scipy.ndimage import maximum_filter
    vmax_f = maximum_filter(vs_c, size=25)
    local_max = (vs_c == vmax_f) & (vs_c > 12) & (lat_c > -85.0) & (lat_c < lat_max - 1.5)
    # Cap at the strongest dozen — a hemispheric disc can satisfy the local-max
    # test at dozens of minor centres, and a marker carpet buries the chart.
    idx = np.argwhere(local_max)
    if len(idx) > 12:
        idx = idx[np.argsort([-vs_c[y, x] for y, x in idx])[:12]]
    for yy, xx in idx:
        lo, la = float(lon_c[yy, xx]), float(lat_c[yy, xx])
        ax.plot(lo, la, 'X', color='yellow', markersize=14, markeredgecolor='black',
                markeredgewidth=2, zorder=9.5, transform=ccrs.PlateCarree(), clip_on=True)
        ax.text(lo + 0.4, la + 0.4, f"{vs_c[yy, xx]:.0f}", color='yellow', fontsize=10,
                fontweight='bold', path_effects=wm.TEXT_OUTLINE, zorder=9.6,
                transform=ccrs.PlateCarree(), clip_on=True)
    _shortwave_axes(ax, d, 50000)
    _finish(fig, ax, cf, 'Cyclonic Vorticity (10⁻⁵ s⁻¹, SH −ζ)',
            _fx('GFS Analysis — Antarctica: 500 hPa Cyclonic Vorticity & Heights'),
            valid_dt, 'z500', lat_max,
            'GFS 0.25° · fill: cyclonic vorticity (SH −ζ) · white: 500 hPa height (dam) · X: vort max',
            cbar_ticks=np.arange(-20, 21, 5))


def render_mslp(lat_max, lon0, valid_dt):
    """MSLP isobars + 1000-500 hPa thickness (dashed fill)."""
    ds = _fetch_surface(lat_max, _fetch_dt(valid_dt))
    if not ds:
        logging.error("mslp fetch failed."); return
    d5 = _fetch_isobaric(lat_max, 50000, _fetch_dt(valid_dt))
    d1 = _fetch_isobaric(lat_max, 100000, _fetch_dt(valid_dt))
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = None
    # Blank the fictitious interior: over the >2 km ice sheet the sea-level
    # pressure reduction is meaningless. Real orography (GFS surface geopotential
    # height) is the reliable mask — plateau above 1500 m is dropped; the near-
    # sea-level ice shelves (Ross/Filchner) and coast keep their real isobars.
    elev = ds.get('elev')
    if d5 and d1:
        # Thickness in the ENGINE's family style: RdYlBu_r fill anchored at the
        # 540 rain/snow line (TwoSlopeNorm), dashed 6-dam contours blue on the
        # cold side / red warm, with the three house accent lines (528 purple,
        # 540 bold blue, 570 orange) — Antarctica lives entirely on the blue
        # side, so 570 simply never draws.
        thick_dam = gaussian_filter(d5['hgt'] - d1['hgt'], sigma=1.5, mode=_SMODE) / 10.0
        elev_d5 = _elev_on(ds, d5['lon'], d5['lat'], np.asarray(d5['hgt']).shape)
        if elev_d5 is not None:
            thick_dam = np.where(elev_d5 > PLATEAU_M, np.nan, thick_dam)
        lon5, lat5, thc = _cyclic(d5['lon'], d5['lat'], thick_dam)   # close the seam
        cf = _pcontourf(ax, proj, lon5, lat5, thc, levels=np.arange(474, 601, 3),
                        cmap='RdYlBu_r',
                        norm=mcolors.TwoSlopeNorm(vmin=474, vcenter=540, vmax=600),
                        alpha=0.60, zorder=1.2, extend='both')
        try:
            cf.set_edgecolor('face')
        except Exception:
            pass
        _accent = {528, 540, 570}
        blue_bg = [v for v in np.arange(438, 540, 6) if v not in _accent]
        red_bg = [v for v in np.arange(546, 649, 6) if v not in _accent]
        for lv, color, lw, label in [(blue_bg, '#2E7DFF', 1.6, 'sparse'),
                                     (red_bg, '#FF4536', 1.6, 'sparse'),
                                     ([528], '#B84DFF', 3.0, 'all'),
                                     ([540], '#2E7DFF', 3.4, 'all'),
                                     ([570], '#FF8C1A', 3.0, 'all')]:
            ct = _pcontour(ax, proj, lon5, lat5, thc, levels=lv, colors=color,
                           linewidths=lw, linestyles='dashed', zorder=2.2)
            ct.set_path_effects([pe.Stroke(linewidth=lw + 1.0, foreground='black'), pe.Normal()])
            # Background dashes: label only every OTHER level (12-dam) — a full
            # 6-dam label set collides with the isobar labels at the busy rim.
            lab_levels = lv if label == 'all' else [v for v in lv if v % 12 == 0]
            if lab_levels:
                for lb in ax.clabel(ct, levels=[v for v in lab_levels if v in np.asarray(ct.levels)],
                                    fmt='%d', inline=True, inline_spacing=4,
                                    fontsize=wm.CONTOUR_LABEL_FS):
                    lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
                    lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                                       foreground='black'), pe.Normal()])
    # Dual-layer pressure lines + obs nudging (shared with t2m): white MSLP
    # where honest, blue station-level pressure over the plateau.
    obs = _fetch_obs_safe()
    play = _pressure_layers(ax, proj, ds, obs)
    nudged = play['sp_nudged']
    if ds.get('u') is not None and ds.get('v') is not None:
        _barbs(ax, ds['lon'], ds['lat'], ds['u'], ds['v'])   # 10 m barbs (kt)
    # Gold mini station models (same obs dict — no second fetch).
    n_obs = 0
    if obs:
        try:
            import antarctic_synop as syn
            n_obs = syn.draw_obs(ax, obs)
        except Exception as e:
            logging.warning(f"SYNOP obs overlay skipped: {e}")
    # Engine-style compact key (black box, outlined text) for the line work.
    _key = [mlines.Line2D([0], [0], color='white', lw=1.8,
                          label=('MSLP (mb, obs-nudged)' if play['mslp_nudged']
                                 else 'MSLP (mb)'),
                          path_effects=[pe.Stroke(linewidth=3.0, foreground='black'), pe.Normal()]),
            mlines.Line2D([0], [0], color='#8fb8e8', lw=1.2,
                          label=('surface P (plateau, obs-nudged)' if nudged
                                 else 'surface P (plateau, hPa)')),
            mlines.Line2D([0], [0], color='#B84DFF', lw=3.0, ls='--', label='528 — deep-cold core'),
            mlines.Line2D([0], [0], color='#2E7DFF', lw=3.4, ls='--', label='540 — rain/snow line')]
    if n_obs:
        import antarctic_synop as syn
        _key.append(mlines.Line2D([0], [0], color=syn.OBS_COLOR, lw=2.2,
                                  label=f'SYNOP obs ×{n_obs} (≤6 h)'))
    # Anchored in FIGURE coords to the title bar's left edge (x0=0.045), in the
    # dead corner beside the round disc — clear of the map, the rim longitude
    # labels, and the src-chip/caveat rows above it.
    leg = ax.legend(handles=_key, loc='upper left', fontsize=9, framealpha=0.35,
                    facecolor='black', edgecolor='white', labelcolor='white',
                    borderpad=0.6, handlelength=2.4,
                    bbox_to_anchor=(0.045, 0.868), bbox_transform=fig.transFigure)
    leg.set_zorder(21)
    for _lt in leg.get_texts():
        _lt.set_path_effects(wm.TEXT_OUTLINE)
    _finish(fig, ax, cf, '1000-500 hPa Thickness (dam)',
            _fx('GFS Analysis — Antarctica: MSLP & 1000-500 hPa Thickness'),
            valid_dt, 'mslp', lat_max,
            'GFS 0.25° · white: MSLP (mb) · dashed: 1000-500 thickness (dam)', caveat=True,
            cbar_ticks=np.arange(480, 601, 12))


def render_jet300(lat_max, lon0, valid_dt):
    """300 hPa jet with the ENGINE's full classification suite: STJ/PFJ/AJ
    airmass classes (500-hPa thermal + |lat| + height-floor + curvature gates),
    gradient-wind-scaled thresholds, TC firewall, per-class isotach streaks,
    crest-of-maximum-wind jet axes, and starred jet maxima — ported from
    generate_upper_air_map onto the polar disc."""
    from matplotlib.colors import BoundaryNorm, ListedColormap
    d = _fetch_isobaric(lat_max, 30000, _fetch_dt(valid_dt))
    if not d:
        logging.error("jet300 fetch failed."); return
    # 500-hPa temp for the airmass classification (cache-shared with t500).
    d5 = _fetch_isobaric(lat_max, 50000, _fetch_dt(valid_dt), want_thermo=True)
    lon, lat = np.asarray(d['lon']), np.asarray(d['lat'])
    u, v = np.asarray(d['u'], dtype='float64'), np.asarray(d['v'], dtype='float64')
    hgt = np.asarray(d['hgt'], dtype='float64')
    wind_kts = np.hypot(u, v) * 1.94384

    spd = gaussian_filter(wind_kts, sigma=1.5, mode=_SMODE)
    lon_c, lat_c, spd_c, hgt_c = _cyclic(lon, lat, spd, hgt)
    fig, ax, proj = _make_disc(lat_max, lon0)
    # Family fill: levels from 20 kt with extend='both' so sub-20 air still
    # paints the base cyan — extend='max' from 30 once left calm zones as
    # bare-geography "blank spots" (unlike the CONUS 300 chart).
    # Ceiling trimmed to the observed field (shared engine rule) so a weak
    # regime spends the whole colormap instead of its bottom quarter.
    _wlv = wm.jet_fill_levels(spd_c, 200)
    cf = _pcontourf(ax, proj, lon_c, lat_c, spd_c, levels=_wlv,
                    cmap='cool', norm=mcolors.Normalize(_wlv[0], _wlv[-1]),
                    extend='both', alpha=0.85, zorder=1.5)
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    # Projected-coords house heights; 24-dam (vs the sector 4) suits the disc.
    _house_contours(ax, proj, lon_c, lat_c, hgt_c / 10.0, np.arange(780, 991, 24))
    _barbs(ax, lon, lat, u * 1.94384, v * 1.94384, zorder=4)

    # ---- jet classification & axes (engine machinery, disc-adapted) ----
    jet_note = ''
    try:
        jp = wm.JET_CLASS_PARAMS[30000]
        d_deg = 0.25
        _sig = 0.1 / d_deg      # engine rescales curvature smoothing by grid step
        # TC firewall — detect_closed_low_zone gates on CYCLONIC-POSITIVE
        # vorticity via the module-global compute_vorticity; SH cyclones have
        # negative raw zeta, so flip ONLY around this call (a process-global
        # patch would double-flip z500's own manual negation).
        #
        # The firewall is for TROPICAL cyclones: the detector keeps a closed
        # low only if its 500-hPa core is warm and it sits equatorward of
        # wm.TC_ZONE_LAT_MAX_DEG, so the temperature is read FIRST. On this
        # disc that leaves the zone empty nearly always, which is the point --
        # it used to blank the jet beside every Southern Ocean low.
        t500_c, cls = None, None
        if d5 and d5.get('temp') is not None \
                and np.asarray(d5['temp']).shape == wind_kts.shape:
            t500_c = np.asarray(d5['temp'], dtype='float64') - 273.15
        _orig_cv = wm.compute_vorticity
        wm.compute_vorticity = lambda uu, vv, la, lo: -_orig_cv(uu, vv, la, lo)
        try:
            tc_zone, tc_centres = wm.detect_closed_low_zone(
                lon, lat, hgt, u, v, temp_500=t500_c)
        finally:
            wm.compute_vorticity = _orig_cv
        cyc = wm.compute_cyclonic_curvature(u, v, lat, lon,
                                            smooth_sigma=1.0 * _sig,
                                            kappa_sigma=3.0 * _sig)
        vortex_cell = wm.jet_vortex_cell(tc_zone, cyc, wind_kts)
        gw = wm.gradient_wind_speed_factor(hgt, lon, lat, cyc, wind_kts)
        # The classes read the dynamic tropopause wherever the GFS has it
        # (wm.STJ_THETA_DT_MIN_K; the -2 PVU surface down here), at the
        # disc's own hour; the thermal proxy decides wherever it does not.
        theta_dt, dt_month = None, None
        if t500_c is not None:
            _vdt = _fetch_dt(valid_dt)
            dt_month = (_vdt or wm.frame_valid_time()).month
            theta_dt = wm.prepare_theta_dt(
                wm.fetch_dynamic_tropopause_theta(lon, lat, valid_dt=_vdt),
                lon, lat)
            cls = wm.classify_jet_airmass(t500_c, cyc, lat, hgt, 30000,
                                          wind_kts=wind_kts, theta_dt=theta_dt,
                                          month=dt_month)
        if cls is not None:
            u_kt_sm = gaussian_filter(u * 1.94384, sigma=1.0)
            v_kt_sm = gaussian_filter(v * 1.94384, sigma=1.0)
            _us = gaussian_filter(u, sigma=1.0); _vs = gaussian_filter(v, sigma=1.0)
            easterly = _us <= -0.3 * np.hypot(_us, _vs)
            streak_base = np.where(vortex_cell | easterly, np.nan, wind_kts)
            # Per-class isotach streak ladders (projected coords, cyclic seam).
            for cid in (wm.JET_AJ, wm.JET_PFJ, wm.JET_STJ):
                fld = np.where(cls == cid, streak_base, np.nan)
                lv = (wm.jet_streak_levels(30000, cid, np.nanmax(fld))
                      if np.isfinite(fld).any() else [])
                if not lv:
                    continue
                lsc, ltc2, fldc = _cyclic(lon, lat, fld)
                cs_st = _pcontour(ax, proj, lsc, ltc2, fldc, levels=lv,
                                  colors=[wm.JET_CLASS_COLORS[cid]] * len(lv),
                                  linewidths=np.linspace(0.6, 1.2, len(lv)).tolist(),
                                  zorder=4.2)
                # No 5 px casing. A stroke wider than the line fills the gaps
                # between the rings and the ladder reads as one solid blob --
                # the same call the main engine made (see weather_maps' streak
                # block). Class colours stay; only the weights come across.
                for lb in ax.clabel(cs_st, fmt=f'{wm.JET_CLASS_NAMES[cid]} %d kt',
                                    inline=True, inline_spacing=2,
                                    fontsize=wm.CONTOUR_LABEL_FS):
                    lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                                       foreground='black'), pe.Normal()])
                    lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT); lb.set_color('white')
            # Thresholds (gradient-wind scaled) + cores.
            _sel = [cls == wm.JET_AJ, cls == wm.JET_PFJ, cls == wm.JET_STJ]
            mask_thr = np.select(_sel, [float(jp['mask'][wm.JET_AJ]),
                                        float(jp['mask'][wm.JET_PFJ]),
                                        float(jp['mask'][wm.JET_STJ])])
            core_thr = np.select(_sel, [float(jp['core'][wm.JET_AJ]),
                                        float(jp['core'][wm.JET_PFJ]),
                                        float(jp['core'][wm.JET_STJ])])
            # Detection floors never pay the supergeostrophic ridge penalty —
            # same clamp the trace floor already made, same reason.
            _gw_gate = np.minimum(gw, 1.0)
            core_eff = core_thr * _gw_gate
            mask_eff = mask_thr * _gw_gate
            jet_mask = wind_kts >= mask_eff
            # Where an axis may run: jet-grade air outside the vortex
            # firewall. A test on the LINE -- the crest walk reads the whole
            # wind and ends where the air under it stops being jet-grade.
            jet_grade = (wind_kts >= mask_eff * 0.85) & (~vortex_cell)
            color_field = np.select(_sel, [-40.0, -20.0, 0.0])
            ext = [-180.0, 180.0, -90.0, float(lat_max)]
            cores = wm.select_jet_cores(lon, lat, wind_kts, u_kt_sm, v_kt_sm, cls,
                                        core_eff, vortex_cell, tc_centres, t500_c,
                                        30000, extent=ext, gw_factor=gw,
                                        theta_dt=theta_dt, month=dt_month)
            for c in cores:
                if c.get('superposed'):
                    _dl = (lon - c['lon']) * np.cos(np.deg2rad(lat))
                    _dd = np.hypot(_dl, lat - c['lat'])
                    color_field[(_dd <= 3.0) & (wind_kts >= jp['mask'][wm.JET_PFJ])] = 20.0
            lw_dyn = np.minimum(wind_kts / 30.0, 4.5)
            cmap_jets = ListedColormap([wm.JET_CLASS_COLORS[wm.JET_AJ],
                                        wm.JET_CLASS_COLORS[wm.JET_PFJ],
                                        wm.JET_CLASS_COLORS[wm.JET_STJ],
                                        wm.JET_SUP_COLOR])
            norm_jets = BoundaryNorm([-80, -34, -16, 5, 40], cmap_jets.N)
            # The axes: the engine's crest tracer, the same body the sector
            # charts and the browser globe draw from. An axis is the line of
            # MAXIMUM WIND through its jet maxima -- it used to be a
            # streamline seeded at each max, and a streamline peels off the
            # core onto the jet's shoulder (see wm.trace_jet_ridges). The
            # walk is great-circle on the sphere over a ring of longitudes,
            # so the disc needs no projected regrid and the pole is not a
            # special case.
            try:
                for _ln in wm.trace_jet_ridges(lon, lat, wind_kts, u_kt_sm,
                                               v_kt_sm, jet_grade, cores):
                    _c = _ln["core"]
                    _segs, _vals = wm.draw_jet_axis_line(
                        ax, _ln["pts"], lon, lat, color_field, lw_dyn,
                        cmap_jets, norm_jets)
                    if _segs and _ln["arrow"]:
                        # the arrow wears the colour of the line it caps
                        _ac = wm.jet_axis_end_color(
                            _vals, cmap_jets, norm_jets,
                            wm.JET_SUP_COLOR if _c.get('superposed')
                            else wm.JET_CLASS_COLORS[_c['cls']])
                        wm.arrow_jet_axis_end(ax, _segs[-3:], lon[0, :],
                                              lat[:, 0], u_kt_sm, v_kt_sm,
                                              color=_ac, ordered=True)
            except Exception as _se:
                fb_softfail.note("300 mb jet axes", _se)
                logging.warning(f"jet axes skipped: {_se}")
            # Jet-max stars + tags (engine styling; place_map_label reads
            # wm.EXTENT, which main() points at this disc).
            if hasattr(wm, 'reset_label_anchors'):
                wm.reset_label_anchors()
            wm.register_label_anchors((c['lon'], c['lat']) for c in cores)
            _tags = []
            for c in cores:
                _col = wm.JET_SUP_COLOR if c.get('superposed') else wm.JET_CLASS_COLORS[c['cls']]
                _tag = 'SUP' if c.get('superposed') else wm.JET_CLASS_NAMES[c['cls']]
                ax.plot(c['lon'], c['lat'], marker='*', markersize=17, color=_col,
                        markeredgecolor='black', markeredgewidth=1.5, zorder=5.2,
                        transform=ccrs.PlateCarree(), clip_on=True)
                _tags.append((c['lon'], c['lat'], f"{_tag} {c['kt']:.0f} kt",
                              _col, wm.TEXT_OUTLINE))
            # Placed in PIXELS: place_map_label dodges in degrees, and a
            # degree of longitude is nothing near the pole (tags stacked).
            declutter.place_tags(ax, _tags, fontsize=10, zorder=5.3)
            # Legend (classes present at jet grade only).
            _fxo = [pe.Stroke(linewidth=4, foreground='black'), pe.Normal()]
            handles = []
            for cid, lbl in ((wm.JET_STJ, f"STJ ≥{jp['mask'][wm.JET_STJ]} kt · anticyclonic only"),
                             (wm.JET_PFJ, f"PFJ ≥{jp['mask'][wm.JET_PFJ]} kt · both curvatures"),
                             (wm.JET_AJ, f"AJ ≥{jp['mask'][wm.JET_AJ]} kt · cyclonic only")):
                if (jet_mask & (cls == cid)).any():
                    handles.append(mlines.Line2D([], [], color=wm.JET_CLASS_COLORS[cid],
                                                 lw=3, label=lbl, path_effects=_fxo))
            if any(c.get('superposed') for c in cores):
                handles.append(mlines.Line2D([], [], color=wm.JET_SUP_COLOR, lw=3,
                                             label='STJ/PFJ superposed', path_effects=_fxo))
            if cores:
                handles.append(mlines.Line2D([], [], color='white', marker='*',
                                             markersize=12, lw=0, markeredgecolor='black',
                                             label='Jet max (kt)', path_effects=_fxo))
            if handles:
                # In the figure's corner, off the disc and its rim labels.
                leg = ax.legend(handles=handles,
                                **declutter.corner_legend(fig, _CBAR_TOP),
                                facecolor=wm.LAND_COLOR, edgecolor='black',
                                labelcolor='white', fontsize=10,
                                title="Jet Stream Cores", fancybox=True)
                leg.set_zorder(21)
                leg.get_title().set_color('white')
                leg.get_title().set_fontweight('bold')
                wm.outline_legend(leg)
                attach_legend(ax, leg)
            jet_note = ' · STJ/PFJ/AJ axes + ★ jet max'
    except Exception as e:
        logging.error(f"jet classification overlay failed (chart continues): {e}")

    _finish(fig, ax, cf, 'Wind Speed (knots)',
            _fx('GFS Analysis — Antarctica: 300 hPa Jet Stream, Streaks & Axes'),
            valid_dt, 'jet300', lat_max,
            'GFS 0.25° · fill: 300 hPa wind (kt) · white: height (dam)' + jet_note,
            cbar_ticks=np.arange(_wlv[0], _wlv[-1] + 1, 20))


def render_pwat(lat_max, lon0, valid_dt):
    """Precipitable water — moisture intrusions toward the continent."""
    # Pinned to this run, and a forecast hour the run doesn't carry is refused
    # rather than drawn from a neighbor (analysis keeps fetch_gfs_pwat's own
    # chart-hour rule, which deliberately asks for the hour being drawn).
    data = wm.fetch_gfs_pwat(
        _cap(lat_max), valid_dt=(valid_dt if _FHR > 0 else None), buffer=2.0,
        catalog=_gfs_catalog(),
        reply_check=((lambda d: _refuse_other_hour(d, valid_dt)) if _FHR > 0 else None))
    if not data:
        logging.error("pwat fetch failed."); return
    lon = ant._norm_lon180(np.asarray(data['lon'])); lat = np.asarray(data['lat'])
    pw = np.asarray(data['pwat'])
    # fetch_gfs_pwat may hand back a 0-360 grid for boxes touching 180°; after
    # folding to -180..180 re-sort the lon axis so the circumpolar contourf has a
    # clean seam instead of a smear across the dateline.
    if lon.ndim == 2:
        order = np.argsort(lon[0, :])
        if not np.array_equal(order, np.arange(order.size)):
            lon, lat, pw = lon[:, order], lat[:, order], pw[:, order]
    lon, lat, pw = _cyclic(lon, lat, pw)   # close the antimeridian seam
    fig, ax, proj = _make_disc(lat_max, lon0)
    # PWAT family look (wm.render_pwat_chart): the frostbyte_pwat brown→green→
    # blue→purple ramp, UNITS INCHES, white interval lines with %.2f" labels.
    # One deliberate delta: the family 0-3" span leaves a polar desert (0.1-0.4")
    # all-brown, so the scale narrows to 0-1.2" — same ramp, same conventions,
    # colour actually spread over the Antarctic range.
    pw_in = gaussian_filter(pw / 25.4, sigma=1.0, mode=_SMODE)
    cf = _pcontourf(ax, proj, lon, lat, pw_in, levels=np.arange(0.0, 1.201, 0.02),
                    cmap=wm.get_pwat_cmap(), norm=mcolors.Normalize(0.0, 1.2),
                    extend='max', alpha=0.85, zorder=1.5)
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    cl = _pcontour(ax, proj, lon, lat, pw_in, levels=np.arange(0.1, 1.201, 0.1),
                   colors='white', linewidths=1.1, alpha=0.9, zorder=2.2)
    cl.set(path_effects=[pe.Stroke(linewidth=2.2, foreground='black'), pe.Normal()])
    for lb in ax.clabel(cl, inline=True, fontsize=wm.CONTOUR_LABEL_FS, fmt='%.2f"'):
        lb.set_color('white')
        lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
        lb.set_path_effects([pe.Stroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                       foreground='black'), pe.Normal()])
    _finish(fig, ax, cf, 'Total Precipitable Water (in)',
            _fx('GFS Analysis — Antarctica: Precipitable Water'),
            valid_dt, 'pwat', lat_max,
            'GFS 0.25° column PWAT · scale 0-1.2" (polar range; family scale is 0-3")',
            cbar_ticks=np.arange(0.0, 1.201, 0.1))


def render_t2m(lat_max, lon0, valid_dt):
    """2 m temperature — the REAL surface air temp over the ice (honest even over
    the plateau, unlike MSLP). The continental cold pool / katabatic source."""
    ds = _fetch_surface(lat_max, _fetch_dt(valid_dt))
    if not ds or ds.get('t2m') is None:
        logging.error("t2m fetch failed."); return
    # House surface-temperature convention (same as the sector Antarctic mslp):
    # the GA temperature cmap in °F, widened to -100..60 for the winter plateau.
    tf = gaussian_filter((np.asarray(ds['t2m']) - 273.15) * 9.0 / 5.0 + 32.0,
                         sigma=1.0, mode=_SMODE)
    lon, lat, tf = _cyclic(ds['lon'], ds['lat'], tf)
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = _pcontourf(ax, proj, lon, lat, tf, levels=np.arange(-100, 61, 2.0),
                    cmap=wm.get_ga_temp_cmap(),
                    norm=mcolors.Normalize(-100.0, 60.0), extend='both',
                    alpha=0.85, zorder=1.5)   # family fill alpha
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    # Labeled isotherms every 10 °F (cmap-coloured, family style). 5 °F is the
    # sector interval, but a hemispheric disc spanning 160 °F would carpet ~32
    # rings over fill+barbs+obs — 10 keeps the structure readable.
    _isotherms(ax, proj, lon, lat, tf, np.arange(-110, 61, 10),
               wm.get_ga_temp_cmap(), mcolors.Normalize(-100.0, 60.0))
    # Dual-layer pressure lines (shared with mslp): white GFS MSLP isobars up
    # to the plateau edge, blue obs-nudged station-level pressure inland —
    # same fetch, no extra requests.
    obs = _fetch_obs_safe()
    play = _pressure_layers(ax, proj, ds, obs)
    if ds.get('u') is not None and ds.get('v') is not None:
        _barbs(ax, ds['lon'], ds['lat'], ds['u'], ds['v'])   # 10 m barbs (kt)
    # SYNOP obs in °F — observed temperature ON the temperature fill is the
    # most direct model-vs-obs read in the whole suite.
    n_obs = 0
    if obs:
        try:
            import antarctic_synop as syn
            n_obs = syn.draw_obs(ax, obs, temp_unit='F')
        except Exception as e:
            logging.warning(f"SYNOP obs overlay skipped: {e}")
    _key = [mlines.Line2D([0], [0], color='white', lw=1.8,
                          label=('MSLP (mb, obs-nudged)' if play['mslp_nudged']
                                 else 'MSLP (mb)'),
                          path_effects=[pe.Stroke(linewidth=3.0, foreground='black'), pe.Normal()])]
    if play['drew_sp']:
        _key.append(mlines.Line2D([0], [0], color='#8fb8e8', lw=1.2,
                                  label=('surface P (plateau, obs-nudged)'
                                         if play['sp_nudged'] else 'surface P (plateau, hPa)')))
    if n_obs:
        import antarctic_synop as syn
        _key.append(mlines.Line2D([0], [0], color=syn.OBS_COLOR, lw=2.2,
                                  label=f'SYNOP obs ×{n_obs} (≤6 h, °F)'))
    # Anchored in FIGURE coords to the title bar's left edge (x0=0.045), in the
    # dead corner beside the round disc — clear of the map, the rim longitude
    # labels, and the src-chip/caveat rows above it.
    leg = ax.legend(handles=_key, loc='upper left', fontsize=9, framealpha=0.35,
                    facecolor='black', edgecolor='white', labelcolor='white',
                    borderpad=0.6, handlelength=2.4,
                    bbox_to_anchor=(0.045, 0.868), bbox_transform=fig.transFigure)
    leg.set_zorder(21)
    for _lt in leg.get_texts():
        _lt.set_path_effects(wm.TEXT_OUTLINE)
    _finish(fig, ax, cf, '2 m Temperature (°F)',
            _fx('GFS Analysis — Antarctica: 2 m Temperature'),
            valid_dt, 't2m', lat_max,
            'GFS 0.25° · 2 m temp (°F) · white: MSLP (mb) · blue: plateau surface P',
            cbar_ticks=np.arange(-100, 61, 10))


def render_t500(lat_max, lon0, valid_dt):
    """500 hPa temperature — mid-tropospheric thermal pattern (always above the
    terrain, so clean everywhere). The cold core marks the polar vortex."""
    d = _fetch_isobaric(lat_max, 50000, _fetch_dt(valid_dt), want_thermo=True)
    if not d or d.get('temp') is None:
        logging.error("t500 fetch failed."); return
    tc = gaussian_filter(np.asarray(d['temp']) - 273.15, sigma=1.2, mode=_SMODE)
    lon, lat, tc, hgt = _cyclic(d['lon'], d['lat'], tc, d['hgt'])
    fig, ax, proj = _make_disc(lat_max, lon0)
    # norm matches the level span exactly — a narrower Normalize(-54,-12) here
    # once collapsed the two coldest bands (the vortex core!) into one colour.
    cf = _pcontourf(ax, proj, lon, lat, tc, levels=np.arange(-60, -9, 3), cmap='RdYlBu_r',
                    norm=mcolors.Normalize(-60, -12), extend='both',
                    alpha=0.85, zorder=1.5)
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    # Projected-coords house heights at the disc-friendly 12-dam step.
    _house_contours(ax, proj, lon, lat, hgt / 10.0, np.arange(450, 601, 12))
    _barbs(ax, d['lon'], d['lat'],
           np.asarray(d['u']) * 1.94384, np.asarray(d['v']) * 1.94384,
           zorder=4)
    _shortwave_axes(ax, d, 50000)
    _finish(fig, ax, cf, '500 hPa Temperature (°C)',
            _fx('GFS Analysis — Antarctica: 500 hPa Temperature & Heights'),
            valid_dt, 't500', lat_max,
            'GFS 0.25° · fill: 500 hPa temp (°C) · white: 500 hPa height (dam)',
            cbar_ticks=np.arange(-60, -11, 6))


def render_wind500(lat_max, lon0, valid_dt):
    """500 hPa wind speed + heights (family YlOrBr)."""
    d = _fetch_isobaric(lat_max, 50000, _fetch_dt(valid_dt))
    if not d:
        logging.error("wind500 fetch failed."); return
    u, v = np.asarray(d['u']), np.asarray(d['v'])
    spd = gaussian_filter(np.hypot(u, v) * 1.94384, sigma=1.5, mode=_SMODE)
    lon, lat, spd_c, hgt_c = _cyclic(d['lon'], d['lat'], spd, d['hgt'])
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = _pcontourf(ax, proj, lon, lat, spd_c, levels=np.arange(20, 181, 10),
                    cmap='YlOrBr', norm=mcolors.Normalize(20, 180), extend='both',
                    alpha=0.85, zorder=1.5)   # 'both': calm zones paint, not blank
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    # 450-based ladder (not the engine's 480): the Antarctic vortex core dips
    # to ~456 dam and the family 480 floor would truncate it.
    _house_contours(ax, proj, lon, lat, hgt_c / 10.0, np.arange(450, 601, 12))
    _barbs(ax, d['lon'], d['lat'], u * 1.94384, v * 1.94384, zorder=4)
    _shortwave_axes(ax, d, 50000)
    _finish(fig, ax, cf, 'Wind Speed (knots)',
            _fx('GFS Analysis — Antarctica: 500-hPa Wind Speeds and Heights'),
            valid_dt, 'wind500', lat_max,
            'GFS 0.25° · fill: 500 hPa wind speed (kt) · white: height (dam)',
            cbar_ticks=np.arange(20, 181, 20))


def render_wind850(lat_max, lon0, valid_dt):
    """850 hPa wind speed + heights + LLJ contours. Over the >1400 m interior
    the 850 surface is BELOW the ice — same fiction as interior MSLP — so wind
    fill/heights/barbs are masked there (the coastal katabatic LLJ ring is the
    real story at this level anyway)."""
    d = _fetch_isobaric(lat_max, 85000, _fetch_dt(valid_dt))
    if not d:
        logging.error("wind850 fetch failed."); return
    ds = _fetch_surface(lat_max, _fetch_dt(valid_dt))   # cached; elev for the mask
    u, v = np.asarray(d['u'], dtype='float64'), np.asarray(d['v'], dtype='float64')
    hgt = np.asarray(d['hgt'], dtype='float64')
    spd = gaussian_filter(np.hypot(u, v) * 1.94384, sigma=1.2, mode=_SMODE)
    elev8 = _elev_on(ds, d['lon'], d['lat'], hgt.shape)
    BELOW_M = 1400.0
    if elev8 is not None:
        bad = np.asarray(elev8) > BELOW_M
        spd = np.where(bad, np.nan, spd)
        hgt = np.where(bad, np.nan, hgt)
        u = np.where(bad, np.nan, u); v = np.where(bad, np.nan, v)
    lon, lat, spd_c, hgt_c = _cyclic(d['lon'], d['lat'], spd, hgt)
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = _pcontourf(ax, proj, lon, lat, spd_c, levels=np.arange(20, 141, 10),
                    cmap='YlOrBr', norm=mcolors.Normalize(20, 140), extend='both',
                    alpha=0.85, zorder=1.5)   # 'both': calm zones paint, not blank
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    _house_contours(ax, proj, lon, lat, hgt_c / 10.0, np.arange(90, 231, 8))
    # Engine's LLJ overlay ([45,55,65] kt, labelled) — Antarctic katabatic
    # jets ring the coast at exactly this level.
    llj = _pcontour(ax, proj, lon, lat, spd_c, levels=[45, 55, 65],
                    colors='#FF4500', linewidths=[1.4, 1.7, 2.0], zorder=4.1)
    llj.set_path_effects([pe.Stroke(linewidth=2.8, foreground='black'), pe.Normal()])
    # Matches the engine's LLJ (weather_maps): still the heaviest wind family
    # on the chart, no longer heavier than the height contours framing it.
    for lb in ax.clabel(llj, fmt='LLJ %d kt', inline=True, inline_spacing=2,
                        fontsize=wm.CONTOUR_LABEL_FS):
        lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT); lb.set_color('white')
        lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                           foreground='black'), pe.Normal()])
    _barbs(ax, d['lon'], d['lat'], u * 1.94384, v * 1.94384, zorder=4)
    fig.text(0.045, 0.884, "Interior >1400 m masked — the 850 hPa surface is below the ice there",
             ha='left', va='bottom', fontsize=8.5, color='#ffd27f',
             path_effects=[pe.Stroke(linewidth=2.2, foreground='black'), pe.Normal()])
    _finish(fig, ax, cf, 'Wind Speed (knots)',
            _fx('GFS Analysis — Antarctica: 850-hPa Wind Speeds, Heights & LLJ'),
            valid_dt, 'wind850', lat_max,
            'GFS 0.25° · fill: 850 hPa wind (kt) · white: height (dam) · orange: LLJ',
            cbar_ticks=np.arange(20, 141, 20))


def render_rh700(lat_max, lon0, valid_dt):
    """700 hPa relative humidity + heights (family BuGn). Masked only over the
    highest domes (>2800 m) where even 700 hPa runs below the ice."""
    d = _fetch_isobaric(lat_max, 70000, _fetch_dt(valid_dt), want_thermo=True)
    if not d or d.get('rh') is None:
        logging.error("rh700 fetch failed."); return
    ds = _fetch_surface(lat_max, _fetch_dt(valid_dt))
    rh = gaussian_filter(np.asarray(d['rh'], dtype='float64'), sigma=1.2, mode=_SMODE)
    hgt = np.asarray(d['hgt'], dtype='float64')
    elev7 = _elev_on(ds, d['lon'], d['lat'], hgt.shape)
    if elev7 is not None:
        bad = np.asarray(elev7) > 2800.0
        rh = np.where(bad, np.nan, rh)
        hgt = np.where(bad, np.nan, hgt)
    lon, lat, rh_c, hgt_c = _cyclic(d['lon'], d['lat'], rh, hgt)
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = _pcontourf(ax, proj, lon, lat, rh_c, levels=np.arange(10, 101, 5),
                    cmap='BuGn', norm=mcolors.Normalize(10, 100), extend='min',
                    alpha=0.85, zorder=1.5)
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    _house_contours(ax, proj, lon, lat, hgt_c / 10.0, np.arange(210, 347, 8))
    _barbs(ax, d['lon'], d['lat'],
           np.asarray(d['u']) * 1.94384, np.asarray(d['v']) * 1.94384,
           zorder=4)
    # engine must see the SAME masked heights the contours show —
    # unmasked, it happily finds 'valleys' in underground heights
    # over the >2800 m domes and draws axes the drawn field can't
    # support (the pole-to-60E phantom trough, 2026-07-27)
    _shortwave_axes(ax, {**d, 'hgt': hgt}, 70000)
    _finish(fig, ax, cf, 'Relative Humidity (%)',
            _fx('GFS Analysis — Antarctica: 700-hPa Relative Humidity and Heights'),
            valid_dt, 'rh700', lat_max,
            'GFS 0.25° · fill: 700 hPa RH (%) · white: height (dam) · domes >2800 m masked',
            cbar_ticks=np.arange(10, 101, 10))


def render_divcon300(lat_max, lon0, valid_dt):
    """300 hPa divergence/convergence + heights (family RdBu_r). Divergence is
    computed on a cyclically padded grid (compute_divergence NaNs its edge
    columns, same trap as vorticity) and tapered at the pole singularity.
    NOTE: compute_divergence bakes the ×1e5 display scaling in — no rescale."""
    d = _fetch_isobaric(lat_max, 30000, _fetch_dt(valid_dt))
    if not d:
        logging.error("divcon300 fetch failed."); return
    lon, lat = np.asarray(d['lon']), np.asarray(d['lat'])
    u, v = np.asarray(d['u'], dtype='float64'), np.asarray(d['v'], dtype='float64')
    k = 4
    lonp = np.concatenate([lon[:, -k:] - 360.0, lon, lon[:, :k] + 360.0], axis=1)
    latp = np.concatenate([lat[:, -k:], lat, lat[:, :k]], axis=1)
    up = np.concatenate([u[:, -k:], u, u[:, :k]], axis=1)
    vp = np.concatenate([v[:, -k:], v, v[:, :k]], axis=1)
    div = wm.compute_divergence(up, vp, latp, lonp)[:, k:-k]
    div = np.nan_to_num(div, nan=0.0, posinf=0.0, neginf=0.0)
    div *= np.clip((lat + 90.0) / 6.0, 0.0, 1.0)        # pole-singularity taper
    div = np.clip(gaussian_filter(div, sigma=2.0, mode=_SMODE), -15.0, 15.0)
    lon_c, lat_c, div_c, hgt_c = _cyclic(lon, lat, div, d['hgt'])
    fig, ax, proj = _make_disc(lat_max, lon0)
    cf = _pcontourf(ax, proj, lon_c, lat_c, div_c, levels=np.linspace(-15, 15, 31),
                    cmap='RdBu_r', norm=mcolors.Normalize(-15, 15), extend='both',
                    alpha=0.85, zorder=1.5)
    try:
        cf.set_edgecolor('face')
    except Exception:
        pass
    _house_contours(ax, proj, lon_c, lat_c, np.asarray(hgt_c) / 10.0, np.arange(780, 991, 24))
    _barbs(ax, lon, lat, u * 1.94384, v * 1.94384, zorder=4)
    _finish(fig, ax, cf, 'Divergence ($10^{-5}$ s$^{-1}$)',
            _fx('GFS Analysis — Antarctica: 300-hPa Divergence and Heights'),
            valid_dt, 'divcon300', lat_max,
            'GFS 0.25° · fill: 300 hPa divergence · white: height (dam)',
            cbar_ticks=np.arange(-15, 16, 5))


PRODUCTS = {
    'z500': render_z500,
    't500': render_t500,
    'wind500': render_wind500,
    'jet300': render_jet300,
    'divcon300': render_divcon300,
    'rh700': render_rh700,
    'wind850': render_wind850,
    'mslp': render_mslp,
    't2m': render_t2m,
    'pwat': render_pwat,
}

_FHR = 0   # forecast hour currently being rendered (0 = analysis)
_SAVED = []   # every chart this process wrote; main() exits 1 when it stays empty
_DRAW_OBS = True   # SYNOP obs overlay on mslp (--no-obs disables; forecast
                   # hours > ~6 h auto-skip: obs are stale next to the fill)


def _new_frames_dir(parent, stem):
    """A frames folder no other run shares -- not even one started in the same
    second, which the timestamp alone would have handed to both. The rule lives
    in weather_maps now, because every adapter needs it: the regional engines
    were still taking the bare timestamp, and a Charts loop asked for BOTH
    looks spawns two runs with identical argv that land in the same second by
    construction (2026-09-22)."""
    return wm.new_frames_dir(parent, stem)


def _park_stage(stage, real_out):
    """Whatever else an hour left in its staging folder goes to the output
    folder, where a still's sidecars always landed; then the folder goes."""
    try:
        for fn in os.listdir(stage):
            src = os.path.join(stage, fn)
            if os.path.isfile(src):
                os.replace(src, os.path.join(real_out, fn))
        os.rmdir(stage)
    except OSError:
        pass


def main():
    p = argparse.ArgumentParser(description="FROSTBYTE Antarctica Circumpolar Overview (South Polar)")
    p.add_argument('product', choices=list(PRODUCTS) + ['all'],
                   help=" | ".join(list(PRODUCTS) + ['all']))
    p.add_argument('--fhr', default='0', metavar='SPEC',
                   help="forecast hour(s) off the latest GFS run: '24', '0,24,48', "
                        "or '0-72/6'. 0 = analysis (default).")
    p.add_argument('--latmax', type=float, default=LAT_MAX_DEFAULT, metavar='LAT',
                   help=f"equatorward edge of the disc (default {LAT_MAX_DEFAULT}; "
                        f"-45 shows more of the storm belt; clamped to -40 — "
                        f"the fetch box never pulls data north of 40°S)")
    p.add_argument('--no-obs', action='store_true',
                   help="skip the SYNOP observation overlay on the mslp chart "
                        "(OGIMET block-89 obs draw by default, cached hourly)")
    p.add_argument('--lon0', type=float, default=LON0_DEFAULT, metavar='LON',
                   help="central meridian at the TOP of the disc (default 0 = "
                        "Greenwich up, Ross Sea down; 180 flips it)")
    p.add_argument('--animate', action='store_true',
                   help="render the --fhr range as animation frames and emit the "
                        "ANIM_* manifest for the GUI flip-player (encodes an MP4 too)")
    p.add_argument('--fps', default='8', metavar='N', help="animation rate (--animate)")
    # Kept for the GUI, which invokes with no product on a bare launch check.
    if len(sys.argv) == 1:
        logging.info("No product given — defaulting to z500.")
    args = p.parse_args(['z500'] if len(sys.argv) == 1 else None)

    global _FHR, _RUN0, _DRAW_OBS
    _DRAW_OBS = not bool(getattr(args, 'no_obs', False))
    # Clamp matches ant._clamped_box's north=-40 fetch ceiling: displaying any
    # further north would draw a blank data annulus around the rim.
    lat_max = min(-40.0, float(args.latmax)); lon0 = float(args.lon0)
    # Point the ENGINE's module-global extent at this disc (IN-PLACE — other
    # engine code captured the list object): detect_closed_low_zone's interior
    # mask, select_jet_cores diagnostics and place_map_label all read it.
    wm.EXTENT[:] = [-180.0, 180.0, -90.0, lat_max]
    # Own output subfolder (matches the forecast adapter's output/antarctica/
    # convention). Every save path flows through wm.OUTPUT_DIR, so one
    # redirect covers stills and animation frame dirs alike. An animation
    # renders each hour into a private staging folder inside its own frames
    # folder (below), so a second run of the SAME product at the same time --
    # the fan rota's piece beside a person's Generate -- can't take its frames.
    # Through fb_paths, not the cwd: the GUI's lanes divert a run into the
    # scratch with FROSTBYTE_OUTPUT, and a cwd path ignored it -- the fan
    # rota filed every background polar frame into the real output tree.
    import fb_paths
    wm.OUTPUT_DIR = fb_paths.output_dir('antarctica_polar')
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    hours = _gfs_hours(ant._parse_fhr_spec(args.fhr))
    # Always resolve the cycle: forecast hours need it for valid times, and
    # analysis fetches pin to it (see _fetch_dt) so NCSS can't silently serve a
    # few forecast hours into the run. Every fetch then opens that cycle's own
    # catalog (see _resolve_run); falls back to unpinned when it can't.
    _resolve_run()
    _RUN0 = ant.RUN_DT

    animate = bool(args.animate)

    def _valid(h):
        base = ant.RUN_DT or datetime.now(timezone.utc)
        if h > 0:
            return base + timedelta(hours=h)
        # Analysis stamp: 'now' for a one-off chart (family behaviour), but in an
        # animation the F000 frame stamps the RUN time so the clock never jumps
        # backwards between frame 1 and frame 2.
        if animate and ant.RUN_DT is not None:
            return ant.RUN_DT
        return datetime.now(timezone.utc)

    try:
        fps = max(1, int(args.fps or 8))
    except (TypeError, ValueError):
        fps = 8

    if not animate:
        for h in hours:
            _FHR = h
            _CACHE.clear()          # fresh fields per hour; capped memory
            v = _valid(h)
            for name in (list(PRODUCTS) if args.product == 'all' else [args.product]):
                try:
                    PRODUCTS[name](lat_max, lon0, v)
                except Exception as e:
                    logging.error(f"'{name}' F{h:03d} failed: {e}")
        if not _SAVED:
            # The GUI's success banner reads the exit code (forecast_maps
            # exits 1 here too): a THREDDS outage must not read as success.
            logging.error("No charts were produced — every requested "
                          "product/hour failed (see the errors above).")
            sys.exit(1)
        return

    # --- animation: one product across the forecast range ---
    if args.product == 'all':
        logging.error("--animate needs a single product, not 'all'."); sys.exit(2)
    if len(hours) < 2:
        logging.error("--animate needs a RANGE of hours, e.g. --fhr 0-72/6."); sys.exit(2)
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    real_out = wm.OUTPUT_DIR
    frames_dir = _new_frames_dir(real_out, f"anim_antpolar_{args.product}")
    # THE CYCLE, said before the first ANIM_FRAME: the GUI's fan rota files
    # every hour under the run it came out of, so a piece off a newer cycle is
    # never shown beside an older one.
    if ant.RUN_DT is not None:
        print(f"ANIM_RUN {ant.RUN_DT:%Y%m%d%H}", flush=True)
    frames = []
    for i, h in enumerate(hours):
        _FHR = h
        _CACHE.clear()              # one hour's fields at a time; capped memory
        print(f"PROGRESS {0.02 + 0.90 * i / max(len(hours) - 1, 1):.3f} "
              f"Rendering F{h:03d}...", flush=True)
        # PRIVATE STAGING. The hour renders into its own folder inside this
        # run's frames folder and is collected from there alone. The old
        # collector diffed the shared day folder by name and mtime, so the fan
        # rota's piece and a person's Generate of the same product swept up
        # each other's hours: a jumbled, unlabeled loop, and a piece that
        # announced no frames at all.
        stage = os.path.join(frames_dir, f".stage-{i:03d}")
        os.makedirs(stage, exist_ok=True)
        wm.OUTPUT_DIR = stage
        try:
            PRODUCTS[args.product](lat_max, lon0, _valid(h))
        except Exception as e:
            logging.error(f"F{h:03d} failed: {e}")
        finally:
            wm.OUTPUT_DIR = real_out
        new = sorted(fn for fn in os.listdir(stage) if fn.lower().endswith('.png'))
        for fn in new:
            dst = os.path.join(frames_dir, f"frame_{len(frames):03d}.png")
            # MOVE, not copy (forecast_maps' rule): the frame lives in the
            # animation folder only. A copy left a 3 MB still in the day
            # folder beside every frame -- 600 MB of duplicates per 0-384 fan.
            shutil.move(os.path.join(stage, fn), dst)
            fb_softfail.follow(os.path.join(stage, fn), dst)
            frames.append(dst)
        _park_stage(stage, real_out)
        if len(new) == 1:
            # Light this hour's square on the model page NOW rather than when
            # the whole piece lands (forecast_maps._live_frame_move's line).
            try:
                import fb_model_web
                fb_model_web.make_proxies([frames[-1]])
            except Exception as e:                            # noqa: BLE001
                logging.debug(f"F{h:03d}: no web proxy ({e})")
            print(f"ANIM_FRAME {len(frames) - 1} {h} {frames[-1]}", flush=True)
    if len(frames) >= 2:
        print("PROGRESS 0.95 Encoding animation...", flush=True)
        ant._finish_animation(frames_dir, frames, fps)
    else:
        logging.error("Animation produced fewer than 2 frames; nothing to play.")
        sys.exit(1)


if __name__ == "__main__":
    main()
