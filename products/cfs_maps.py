"""FrostByte — CFSv2 seasonal outlook maps + equatorial Hovmoller.

The seasonal end of the Climate tab. Where anomaly_maps.py answers "how far from
normal is the atmosphere RIGHT NOW", this answers "where is the model taking the
next season" — NCEP's Climate Forecast System v2, as monthly or 3-month mean
departures from normal, on the same canvas as the rest of the suite.

PRODUCTS:
  t2m       2-m temperature anomaly (the temperature outlook)
  prate     precipitation-rate anomaly, mm/day (the precipitation outlook)
  sst       sea-surface temperature anomaly — the ENSO/marine-heat picture,
            land masked out
  z500      500-hPa height anomaly (the mean flow pattern the season sits in)
  hovmoller anomaly by longitude and time over a latitude band — the equatorial
            Pacific SST version is the standard way to watch a Kelvin wave or an
            ENSO event evolve through the forecast

TARGET SELECTION. `--lead N` is months past the initialization month: lead 1 is
the first FULL month, which is where a seasonal outlook normally starts. Lead 0
is the initialization month itself and covers only the days remaining in it —
still fetchable, and labelled as partial so nobody reads it as a whole month.
`--span 3` averages three consecutive months into a seasonal (SON, DJF …)
outlook, which is the form CPC issues.

THE ANOMALY IS MODEL-RELATIVE. Every field except z500 is differenced against
CFSv2's own 1992-2019 hindcast climatology at the same initialization month and
lead, so the model's seasonal drift cancels instead of being plotted as signal.
z500 has no published model climatology and falls back to the NCEP 1991-2020
monthly normal; that mixes a cross-system mean offset into the field, so the
height charts print the run's own global-mean offset on the method chip rather
than leaving it for the reader to discover. See cfs_common.py for the fetch and
climatology plumbing.

ENSEMBLE. CFS runs four members per cycle, four cycles a day, but only the 00Z
member 01 runs the full nine months — so the ensemble available SHRINKS with
lead, and the count actually used is printed on every chart. `--members`
requests a size; the walk back through cycles builds a lagged ensemble until it
fills or runs out.

USAGE:
  python3 cfs_maps.py t2m out.png --region conus --lead 1
  python3 cfs_maps.py prate out.png --region global --lead 1 --span 3
  python3 cfs_maps.py sst out.png --region tropical_pacific --lead 2
  python3 cfs_maps.py hovmoller out.png --hov-field sst --cadence monthly
  python3 cfs_maps.py regions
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
from datetime import datetime, timezone

# fb_paths first (eccodes definitions in an installed app) — see cfs_common.
try:
    import fb_paths                        # noqa: F401
except Exception:                                             # noqa: BLE001
    fb_paths = None

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs

import weather_maps as wm
import cfs_common as C
# The polar-disc canvas, the geography helper and the longitude-wrap fixes are
# anomaly_maps' — the CFS charts are the seasonal sibling of those maps and have
# no business drawing a second, slightly different disc.
from anomaly_maps import _fold, _close_lon, _draw_geo, _make_disc, _disc_cbar
try:
    from fb_watermark import draw_map_watermark
except Exception:                                             # noqa: BLE001
    draw_map_watermark = None

log = logging.getLogger("cfs_maps")
try:
    OUTPUT_DIR = fb_paths.output_dir("cfs_maps")
except Exception:                                             # noqa: BLE001
    OUTPUT_DIR = "output"

# Regions. 'nhem'/'shem' draw as round polar-stereographic discs through
# anomaly_maps._make_disc, which reads its geometry from that module's own
# REGIONS under the same keys — so those two entries mirror it exactly.
REGIONS = {
    'global':    dict(extent=[-180, 180, -70, 75], name='Global'),
    'nhem':      dict(extent=[-180, 180, 0, 90], name='Northern Hemisphere',
                      polar='north', lon0=0.0),
    'shem':      dict(extent=[-180, 180, -90, 0], name='Southern Hemisphere',
                      polar='south', lon0=0.0),
    'conus':     dict(extent=[-128, -65, 22, 52], name='CONUS'),
    'namer':     dict(extent=[-170, -50, 10, 75], name='North America'),
    'europe':    dict(extent=[-30, 45, 30, 72], name='Europe & N. Atlantic'),
    'tropical_pacific': dict(extent=[120, 290, -30, 30],
                             name='Tropical Pacific'),
    'atlantic':  dict(extent=[-100, 10, -5, 60], name='Atlantic Basin'),
}

# Per-field plot spec. `ladder` rungs (lmax, step) are sized for SEASONAL means,
# which are a good deal tamer than the daily departures anomaly_maps draws — a
# monthly-mean 2-m T anomaly of 6 °C is a big one, where a daily one is routine.
SPEC = {
    't2m': dict(title='2-m Temperature Anomaly', unit='°C', cmap='RdBu_r',
                cbar='2-m Temperature Departure from Normal',
                ladder=[(1.5, 0.25), (2, 0.25), (3, 0.5), (4, 0.5),
                        (6, 1), (8, 1)]),
    'prate': dict(title='Precipitation Anomaly', unit='mm/day', cmap='BrBG',
                  cbar='Precipitation Rate Departure from Normal',
                  ladder=[(0.8, 0.1), (1.5, 0.25), (2, 0.25), (3, 0.5),
                          (4, 0.5), (6, 1), (9, 1)]),
    'sst': dict(title='Sea-Surface Temperature Anomaly', unit='°C',
                cmap='RdBu_r', cbar='SST Departure from Normal',
                # Runs to ±6: a strong El Niño puts the cold tongue past +4,
                # and a ladder that stops there draws the whole event as one
                # flat slab exactly when the amplitude is the story.
                ladder=[(0.6, 0.1), (1, 0.1), (1.5, 0.25), (2, 0.25),
                        (3, 0.5), (4, 0.5), (5, 0.5), (6, 1)]),
    'z500': dict(title='500-hPa Height Anomaly', unit='m', cmap='RdBu_r',
                 cbar='500-hPa Height Departure from Normal',
                 ladder=[(15, 2.5), (25, 5), (40, 5), (60, 10), (90, 15),
                         (120, 20)]),
}


def _auto_scale(field, values):
    """Smallest ladder rung that covers this run's field, sized off the 99th
    percentile rather than the max — one grid cell in the Sahara or a single
    convective column in the tropics should not flatten the whole ramp."""
    ladder = SPEC[field]['ladder']
    v = np.abs(np.asarray(values, dtype='float64'))
    v = v[np.isfinite(v)]
    if v.size == 0:
        return ladder[-1]
    p = float(np.percentile(v, 99.0))
    for lmax, step in ladder:
        if lmax >= p:
            return lmax, step
    return ladder[-1]


def _plot_field(ax, da, levels, cmap, proj=None):
    """Fill + light isopleths + a white zero line. With `proj` the grid is
    pre-transformed and contoured without `transform=`, which is what keeps the
    polar discs from opening a radial seam at the branch cut (anomaly_maps'
    _plot_anom, with the colormap made an argument)."""
    norm = mcolors.BoundaryNorm(levels, ncolors=256, extend='both')
    lon, lat = np.meshgrid(da.longitude.values, da.latitude.values)
    z = da.values
    if proj is None:
        x, y, kw = lon, lat, dict(transform=ccrs.PlateCarree())
    else:
        xy = proj.transform_points(ccrs.PlateCarree(), lon, lat)
        x, y, kw = xy[..., 0], xy[..., 1], {}
    fill = ax.contourf(x, y, z, levels=levels, cmap=cmap, norm=norm,
                       extend='both', zorder=1.5, **kw)
    ax.contour(x, y, z, levels=levels, colors='black', linewidths=0.35,
               alpha=0.4, zorder=2.2, **kw)
    z0 = ax.contour(x, y, z, levels=[0], colors='white', linewidths=1.4,
                    zorder=2.4, **kw)
    z0.set(path_effects=[pe.Stroke(linewidth=2.6, foreground='black'), pe.Normal()])
    return fill


def targets_for(cycle, lead, span):
    """The target months a run covers: `span` consecutive months starting
    `lead` months after the initialization month."""
    base = f"{cycle:%Y%m}"
    return [C.add_months(base, lead + k) for k in range(span)]


def _period_label(cycle, targets, lead):
    """'Sep 2026 (lead 1)' or 'SON 2026 (lead 1-3)' — plus the partial-month
    warning when lead 0 is in play, because the initialization month only holds
    the days left in it."""
    if len(targets) == 1:
        lbl = C.month_label(targets[0])
        span = f"lead {lead}"
    else:
        lbl = C.season_label(targets)
        span = f"lead {lead}–{lead + len(targets) - 1}"
    if lead == 0:
        span += ", PARTIAL month from init"
    return f"{lbl} ({span})"


def _method_chip(field, meta, cycle, targets, lead):
    """What was differenced against what. A seasonal anomaly is only
    interpretable with the ensemble size, the lead and the climatology on the
    face of it — and the two climatologies are matched DIFFERENTLY, which the
    wording has to keep straight: the model's own normal is selected by
    initialization month and lead, the reanalysis fallback only by the target's
    calendar month. The z500 caveat goes on its own line rather than extending
    a chip that already runs the width of the polar canvas."""
    inits = f"init through {cycle:%d %b %HZ}"
    ens = (f"CFSv2 {meta['n']}-member lagged ensemble ({inits})"
           if meta['n'] > 1 else f"CFSv2 single member ({inits})")
    matched = ("matched at the same init month and lead"
               if C.FIELDS[field]['nmme'] else "for the target calendar month")
    chip = (f"{ens}  −  {meta['clim_source']}, {matched}"
            f"  |  target {_period_label(cycle, targets, lead)}")
    if field == 'z500':
        chip += (f"\ncross-system difference (no CFSv2 height climatology is "
                 f"published): a global-mean offset of {meta.get('offset', 0):+.0f} m "
                 f"rides on this field — read the pattern, not the value")
    return chip


# ===========================================================================
# ANOMALY MAP
# ===========================================================================
def render_map(field, region='global', lead=1, span=1, members=16,
               cycle=None, output=None):
    if field not in SPEC:
        raise ValueError(field)
    sp = SPEC[field]
    r = REGIONS[region]
    extent, polar = r['extent'], r.get('polar')

    cycle = cycle or C.resolve_cycle()
    targets = targets_for(cycle, lead, span)
    anom, meta = C.ensemble_anomaly(field, targets, want=members, cycle=cycle)

    if field == 'z500':
        # The number the cross-system caveat is really about: an area-weighted
        # global mean that should be near zero and isn't, because CFS and the
        # NCEP reanalysis do not share a mean state. Reported, not removed —
        # part of that offset is the real post-1991 height rise.
        w = np.cos(np.radians(anom.latitude))
        meta['offset'] = float(anom.weighted(w).mean(skipna=True))

    # Dateline-crossing sectors (the tropical Pacific) keep their extent in the
    # 0-360 frame and draw on a projection centred on 180, so the domain is one
    # contiguous strip instead of two halves either side of a -180 seam. The
    # DATA stays 0-360 there too: cartopy places longitudes past 180 correctly
    # through the transform, and not folding is what keeps contourf from having
    # to close polygons across a cut that runs down the middle of the map.
    lo0, lo1, la0, la1 = extent
    crosses = lo1 > 180
    if crosses:
        map_proj = ccrs.PlateCarree(central_longitude=180.0)
        anom = C._wrap_lon(anom).sel(longitude=slice(lo0 - 2, lo1 + 2),
                                     latitude=slice(la0 - 2, la1 + 2))
        set_ext, set_crs = [lo0 - 180, lo1 - 180, la0, la1], 'proj'
    else:
        map_proj = ccrs.PlateCarree()
        anom = _fold(anom).sel(longitude=slice(lo0 - 2, lo1 + 2),
                               latitude=slice(la0 - 2, la1 + 2))
        set_ext, set_crs = extent, 'pc'
    if polar:
        anom = _close_lon(anom)

    lmax, step = _auto_scale(field, anom.values)
    levels = np.arange(-lmax, lmax + step, step)
    log.info("CFS %s/%s: %d members, target %s, scale ±%g %s", field, region,
             meta['n'], "+".join(targets), lmax, sp['unit'])

    title = f"{r['name']} CFSv2 {sp['title']} — {_period_label(cycle, targets, lead)}"
    cbar_label = f"{sp['cbar']} ({sp['unit']})"
    method = _method_chip(field, meta, cycle, targets, lead)
    chip_kw = dict(fontsize=8.5, color='white', fontweight='bold',
                   va='bottom', ha='left', zorder=10,
                   path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                                 pe.Normal()],
                   bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                             boxstyle='round,pad=0.35', alpha=0.85))
    stamp = cycle.strftime('%d %B %Y %H:%MZ')

    if polar:
        fig, ax, proj = _make_disc(region)
        fill = _plot_field(ax, anom, levels, sp['cmap'], proj=proj)
        fig.text(0.045, 0.8905, method, **chip_kw)
        # Header BEFORE watermark on the disc canvas — see anomaly_maps for why
        # the order matters (the watermark's full-figure background axes
        # otherwise eats the banner's clearance calculation).
        wm.draw_glass_map_header(fig, title, stamp, x0=0.045, width=0.91,
                                 tray=None, badge_text="FROSTBYTE", ax=None)
        if draw_map_watermark is not None:
            try:
                draw_map_watermark(ax, pad_frac=1.5)
            except Exception as e:                            # noqa: BLE001
                log.warning("watermark skipped: %s", e)
        _disc_cbar(fig, ax, fill, cbar_label, ticks=levels[::2])
    else:
        fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
        ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=map_proj)
        ax.set_extent(set_ext, crs=(map_proj if set_crs == 'proj'
                                    else ccrs.PlateCarree()))
        _draw_geo(ax, extent)
        gl = ax.gridlines(draw_labels=True, linewidth=1.0,
                          color=wm.GRIDLINE_COLOR, alpha=0.4, linestyle='--')
        gl.top_labels = gl.right_labels = False
        gl.xlabel_style = wm.LABEL_STYLE
        gl.ylabel_style = wm.LABEL_STYLE
        _tray = wm.add_map_glass_tray(fig, ax)
        fill = _plot_field(ax, anom, levels, sp['cmap'])
        if region == 'conus':
            wm.draw_major_cities(ax)
        if field == 'sst' and region == 'tropical_pacific':
            _draw_nino_box(ax)
        ax.text(0.008, 0.012, method, transform=ax.transAxes, **chip_kw)
        wm.draw_glass_map_header(fig, title, stamp, x0=0.08, width=0.86,
                                 tray=_tray, badge_text="FROSTBYTE", ax=ax)
        wm.add_clean_colorbar(fig, ax, fill, cbar_label, ticks=levels[::2])

    return _save(fig, output or os.path.join(
        OUTPUT_DIR, f"cfs_{field}_{region}_lead{lead}.png"))


def _draw_nino_box(ax):
    """Outline Niño-3.4 on the tropical-Pacific SST map — the box the ENSO
    plume indexes, so the two products read as the same story."""
    s, n, w, e = C.NINO_BOXES['3.4']
    w, e = w - 360, e - 360
    ax.plot([w, e, e, w, w], [s, s, n, n, s], color='#FFD166', linewidth=2.0,
            zorder=4, transform=ccrs.PlateCarree(),
            path_effects=[pe.Stroke(linewidth=3.4, foreground='black'), pe.Normal()])
    ax.text((w + e) / 2, n + 1.2, 'Niño-3.4', color='#FFD166', fontsize=11,
            fontweight='bold', ha='center', va='bottom', zorder=4,
            transform=ccrs.PlateCarree(), path_effects=wm.TEXT_OUTLINE)


# ===========================================================================
# HOVMOLLER  (longitude x time over a latitude band)
# ===========================================================================
HOV_BANDS = {
    'equator':  (-5.0, 5.0, 'Equatorial (5°S–5°N)'),
    'tropics':  (-10.0, 10.0, 'Tropics (10°S–10°N)'),
    'midlat_n': (35.0, 55.0, 'N. Mid-latitudes (35–55°N)'),
}


def _hov_monthly(field, band, members, cycle, n_lead):
    """Monthly-cadence Hovmoller rows: the ensemble-mean anomaly band-averaged
    at each lead. Reuses the map fetch, so a Hovmoller run after a map run is
    almost free."""
    lat_s, lat_n, _ = HOV_BANDS[band]
    rows, labels, lons, ns = [], [], None, []
    for lead in range(n_lead + 1):
        ym = C.add_months(f"{cycle:%Y%m}", lead)
        try:
            anom, meta = C.ensemble_anomaly(field, [ym], want=members,
                                            cycle=cycle)
        except RuntimeError:
            break
        sub = anom.sel(latitude=slice(lat_s, lat_n))
        w = np.cos(np.radians(sub.latitude))
        strip = sub.weighted(w).mean('latitude', skipna=True)
        # Same coverage floor the weekly path uses: a column that is almost all
        # land (the SST field is masked there) averages one or two cells and
        # draws a sliver that looks like a feature.
        cover = (sub.notnull() * w).sum('latitude') / float(w.sum())
        rows.append(strip.where(cover >= C.BAND_MIN_WATER).values)
        # Lead 0 is only the days left in the initialization month; flagged on
        # the row rather than silently plotted as a whole month.
        labels.append(C.month_label(ym) + (" (part)" if lead == 0 else ""))
        ns.append(meta['n'])
        lons = anom.longitude.values
    return np.vstack(rows), labels, lons, ns


def _hov_weekly(field, band, member, cycle, weeks, progress=None):
    """Weekly-cadence Hovmoller from one member's 6-hourly time series, minus
    the model's own monthly climatology interpolated onto the week axis.

    The climatology is monthly and the forecast weekly, so the normal is
    interpolated in fractional-lead space (a week centred a third of the way
    into the second month gets a third of the step from lead 1 to lead 2). That
    is the honest way to difference the two cadences; sampling the month's
    normal for every week inside it would put a sawtooth in the anomaly at each
    month boundary."""
    lat_s, lat_n, _ = HOV_BANDS[band]
    # The fetch may fall back to an older run than the one requested (the newest
    # can still be uploading), and everything downstream — the climatology's
    # init month, the week dates, the header stamp — has to follow it there.
    starts, lons, grid, cycle = C.fetch_timeseries_band(
        field, lat_s, lat_n, member=member, cycle=cycle, weeks=weeks,
        progress=progress)
    n_lead = min(C.MAX_LEAD + 1, 10)
    leads, clons, cgrid = C.climatology_band(field, lat_s, lat_n, cycle.month,
                                             n_lead)
    # Climatology onto the forecast's longitude grid (1° -> gaussian), wrapping
    # across 0/360 so the join is continuous.
    cg = np.vstack([np.interp(lons, np.append(clons, clons[0] + 360.0),
                              np.append(row, row[0])) for row in cgrid])
    anom = np.empty_like(grid)
    for i, start in enumerate(starts):
        mid = start + (starts[1] - starts[0]) / 2 if len(starts) > 1 else start
        days = 30.4
        frac = (C.month_diff(f"{cycle:%Y%m}", f"{mid:%Y%m}")
                + (mid.day - 15.0) / days)
        frac = float(np.clip(frac, 0, n_lead - 1))
        lo, hi = int(np.floor(frac)), min(int(np.floor(frac)) + 1, n_lead - 1)
        t = frac - lo
        anom[i] = grid[i] - ((1 - t) * cg[lo] + t * cg[hi])
    labels = [f"{s:%d %b}" for s in starts]
    return anom, labels, lons, cycle


def render_hovmoller(field='sst', band='equator', cadence='monthly',
                     members=16, member=1, weeks=26, cycle=None, output=None,
                     lon_range=(100, 300)):
    sp = SPEC[field]
    cycle = cycle or C.resolve_cycle()
    if cadence == 'weekly':
        grid, labels, lons, cycle = _hov_weekly(field, band, member, cycle,
                                                weeks)
        cad_txt = (f"weekly means, member {member:02d} 6-hourly time series"
                   f" ({len(labels)} weeks)")
    else:
        grid, labels, lons, ns = _hov_monthly(field, band, members, cycle,
                                              C.MAX_LEAD)
        # The ensemble thins with lead (only 00Z member 01 runs nine months),
        # so the count is a range on the chip instead of a tag on every row.
        cad_txt = ("monthly means, %s-member lagged ensemble"
                   % (f"{max(ns)}" if min(ns) == max(ns)
                      else f"{max(ns)}→{min(ns)}"))

    # Crop to the requested longitude window in the 0-360 frame (the Pacific
    # sector 100°E-60°W by default, which is where the ENSO story lives).
    lo0, lo1 = lon_range
    lons = np.asarray(lons) % 360.0
    order = np.argsort(lons)
    lons, grid = lons[order], grid[:, order]
    keep = (lons >= lo0) & (lons <= lo1)
    lons, grid = lons[keep], grid[:, keep]

    lmax, step = _auto_scale(field, grid)
    levels = np.arange(-lmax, lmax + step, step)
    norm = mcolors.BoundaryNorm(levels, ncolors=256, extend='both')

    fig = plt.figure(figsize=(13, 11.5), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.115, 0.085, 0.80, 0.775])
    ax.set_facecolor('#20262F')
    for spine in ax.spines.values():
        spine.set_color(wm.GLASS_ACCENT)
        spine.set_linewidth(1.6)

    y = np.arange(len(labels))
    cf = ax.contourf(lons, y, grid, levels=levels, cmap=sp['cmap'], norm=norm,
                     extend='both')
    ax.contour(lons, y, grid, levels=levels, colors='black', linewidths=0.3,
               alpha=0.35)
    z0 = ax.contour(lons, y, grid, levels=[0], colors='white', linewidths=1.3)
    z0.set(path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()])

    # Time runs DOWN the page, the way every operational Hovmoller is read.
    ax.invert_yaxis()
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9.5, color='white', fontweight='bold')
    ticks = list(range(int(lo0), int(lo1) + 1, 20))
    ax.set_xticks(ticks)
    ax.set_xticklabels(["180°" if t == 180 else
                        (f"{t}°E" if t < 180 else f"{360 - t}°W")
                        for t in ticks],
                       fontsize=9.5, color='white', fontweight='bold')
    ax.tick_params(colors='white', length=0)
    for lbl in ax.get_xticklabels() + ax.get_yticklabels():
        lbl.set_path_effects([pe.Stroke(linewidth=1.8, foreground='black'),
                              pe.Normal()])
    ax.grid(True, color='#3A4450', linewidth=0.6, alpha=0.6)

    # Niño-3.4 rails, so the ENSO index the plume plots has a home on the map.
    if field == 'sst':
        for edge in (C.NINO_BOXES['3.4'][2], C.NINO_BOXES['3.4'][3]):
            if lo0 <= edge <= lo1:
                ax.axvline(edge, color='#FFD166', linewidth=1.4, alpha=0.9,
                           linestyle='--', zorder=3)
        mid = float(np.mean(C.NINO_BOXES['3.4'][2:]))
        if lo0 <= mid <= lo1:
            # Axes-fraction y through the x-axis transform: the y axis is
            # inverted here, so a data-space "just above the top row" is a
            # moving target and clips.
            # Inside the top of the panel, not above it — the method chip owns
            # the strip over the axes, and the y axis is inverted so a
            # data-space "just above row 0" moves with the row count.
            ax.text(mid, 0.985, 'Niño-3.4', color='#FFD166', fontsize=10,
                    fontweight='bold', ha='center', va='top', zorder=4,
                    transform=ax.get_xaxis_transform(),
                    path_effects=wm.TEXT_OUTLINE)

    cax = fig.add_axes([0.115, 0.036, 0.80, 0.018])
    cb = fig.colorbar(cf, cax=cax, orientation='horizontal', extend='both')
    cb.set_label(f"{sp['cbar']} ({sp['unit']})", fontsize=12,
                 fontweight='bold', color=wm.GLASS_ACCENT, labelpad=6,
                 path_effects=wm.TEXT_OUTLINE)
    cb.set_ticks(levels[::2])
    cb.ax.tick_params(colors='white', length=0, labelsize=10)
    for tl in cb.ax.get_xticklabels():
        tl.set_path_effects(wm.TEXT_OUTLINE)
        tl.set_fontweight('bold')
    cb.outline.set_edgecolor(wm.GLASS_ACCENT)
    cb.outline.set_linewidth(1.6)

    band_txt = HOV_BANDS[band][2]
    title = (f"CFSv2 {sp['title']} Hovmöller — {band_txt}")
    wm.draw_glass_map_header(fig, title, cycle.strftime('%d %B %Y %H:%MZ'),
                             x0=0.115, width=0.80, tray=None,
                             badge_text="FROSTBYTE", ax=None)
    # HEADER FIRST, WATERMARK SECOND, exactly as on the polar discs: the
    # watermark hook paints the suite-wide anti-tamper background as a
    # full-figure axes, and a background axes already on the figure reads as
    # content up to y=1 when the banner measures its clearance. The map
    # products get this stamp through the header's own `ax` hook; this panel
    # passes ax=None (it is not a GeoAxes), so it has to call it itself — which
    # is why it was the one product coming out without the background.
    if draw_map_watermark is not None:
        try:
            draw_map_watermark(ax)
        except Exception as e:                                # noqa: BLE001
            log.warning("watermark skipped: %s", e)
    clim = ('CFSv2 own %s hindcast climatology' % C.CLIM_YEARS
            if C.FIELDS[field]['nmme'] else 'NCEP 1991–2020 normal')
    fig.text(0.115, 0.872,
             f"{cad_txt}  −  {clim}  |  init {cycle:%d %b %Y %HZ}",
             fontsize=8.5, color='white', fontweight='bold', va='bottom',
             ha='left', zorder=10,
             path_effects=[pe.Stroke(linewidth=2.4, foreground='black'),
                           pe.Normal()],
             bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                       boxstyle='round,pad=0.35', alpha=0.85))

    return _save(fig, output or os.path.join(
        OUTPUT_DIR, f"cfs_hovmoller_{field}_{band}_{cadence}.png"))


def _save(fig, out):
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    wm.save_map_buf(buf, out)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(
        description="FrostByte CFSv2 seasonal outlook maps.")
    p.add_argument('product', choices=list(SPEC) + ['hovmoller', 'regions'])
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--region', default='global', choices=list(REGIONS))
    p.add_argument('--lead', type=int, default=1,
                   help="months past the init month (0 = partial init month)")
    p.add_argument('--span', type=int, default=1, choices=(1, 3),
                   help="1 = monthly outlook, 3 = seasonal (3-month) mean")
    p.add_argument('--members', type=int, default=16,
                   help="ensemble size to try for (default 16)")
    p.add_argument('--run', default=None, help="pin the cycle, YYYYMMDDHH")
    # Hovmoller-only
    p.add_argument('--hov-field', default='sst', choices=list(SPEC),
                   help="field for the Hovmoller (default sst)")
    p.add_argument('--band', default='equator', choices=list(HOV_BANDS))
    p.add_argument('--cadence', default='monthly', choices=('monthly', 'weekly'))
    p.add_argument('--weeks', type=int, default=26,
                   help="weekly cadence: how many weeks to plot")
    p.add_argument('--member', type=int, default=1,
                   help="weekly cadence: which member's time series")
    args = p.parse_args(argv)

    if args.product == 'regions':
        for k, v in REGIONS.items():
            tag = f" [{v['polar']} polar disc]" if v.get('polar') else ""
            print(f"  {k:18s} {str(v['extent']):28s} {v['name']}{tag}")
        print("\n  Hovmoller bands:")
        for k, v in HOV_BANDS.items():
            print(f"  {k:18s} {v[2]}")
        return
    if args.lead < 0 or args.lead > C.MAX_LEAD:
        raise SystemExit(f"--lead must be 0..{C.MAX_LEAD} (CFS publishes "
                         f"{C.MAX_LEAD} months past the init month)")
    cycle = C.resolve_cycle(args.run)
    if args.product == 'hovmoller':
        out = render_hovmoller(field=args.hov_field, band=args.band,
                               cadence=args.cadence, members=args.members,
                               member=args.member, weeks=args.weeks,
                               cycle=cycle, output=args.output)
    else:
        if args.lead + args.span - 1 > C.MAX_LEAD:
            raise SystemExit(f"--lead {args.lead} with --span {args.span} runs "
                             f"past CFS's {C.MAX_LEAD}-month horizon")
        out = render_map(args.product, region=args.region, lead=args.lead,
                         span=args.span, members=args.members, cycle=cycle,
                         output=args.output)
    print(f"✅ Saved: {out}")
    return out


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
