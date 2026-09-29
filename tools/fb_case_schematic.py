"""fb_case_schematic — a moisture-transport schematic, found in the data.

The layers a forecaster draws by hand over a tropical cyclone's predecessor
rain event -- the enhanced water vapor, the jet, the upper trough and its
cut-off low, the surface front, the ridge that shoves the moisture north, the
low-level inflow and the PRE itself -- each LOCATED in the same GFS analysis
the thickness chart under them is drawn from, and drawn on that chart
(weather_maps.PRE_SAVE_HOOK) rather than on a picture of it:

  enhanced water vapor   PWAT contours, inches
  jet stream             the house crest tracer (jet_core_analysis +
                         trace_jet_axes) at 250 mb
  cut-off low            a closed 500 mb low the TC firewall spared
                         (detect_closed_low_zone: cold core)
  trough                 the house 500 mb trough axes (draw_shortwave_axes),
                         the one poleward of the cut-off
  surface front          WPC's coded surface bulletin for the hour, from
                         IEM's text archive, in the house front symbology
  high pressure          the 500 mb height maximum east of the plume, with
                         the sea-level pressure beneath it
  low-level winds        850 mb streamlines seeded upstream of the PRE
  PRE                    the heaviest rain 700-2000 km poleward of the TC
                         center, outlined by its own second moments

A feature the data does not show is not drawn, and the log says which.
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
import logging
import math
import re

import numpy as np
from scipy.ndimage import gaussian_filter, label as nd_label

log = logging.getLogger("fb_case_schematic")

PAD_DEG = 10.0            # the fetch reaches past the frame: tracers need room

PWAT_IN = (2.0, 2.25, 2.5)
PRE_MIN_KM, PRE_MAX_KM = 700.0, 2000.0     # Galarneau et al. (2010): ~1000 km
PRE_REACH_KM = 450.0
PRE_FLOOR_MM_H = 1.0

# The schematic palette: purple aloft, pink jet, salmon ridge, navy rain.
PURPLE = '#6E2C9E'
PINK = '#E07BC0'
SALMON = '#E0666B'
NAVY = '#16307A'
PWAT_BLUE = '#3565B0'
INK = 'black'


def _halo(w=3.2, c='white'):
    import matplotlib.patheffects as pe
    return [pe.withStroke(linewidth=w, foreground=c), pe.Normal()]


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def fields(cycle, extent):
    """The analysis fields every layer reads, on the archive's 0.25 deg mesh
    over the frame plus PAD_DEG. lat ascending, lon ascending."""
    import fb_gfsarchive as ga
    import fb_gfsbox as gb
    F = gb.Field
    want = [gb.isobaric('z500', 'HGT', 'gh', 500),
            gb.isobaric('t500', 'TMP', 't', 500),
            gb.isobaric('u500', 'UGRD', 'u', 500),
            gb.isobaric('v500', 'VGRD', 'v', 500),
            gb.isobaric('z250', 'HGT', 'gh', 250),
            gb.isobaric('u250', 'UGRD', 'u', 250),
            gb.isobaric('v250', 'VGRD', 'v', 250),
            gb.isobaric('u850', 'UGRD', 'u', 850),
            gb.isobaric('v850', 'VGRD', 'v', 850),
            gb.column('pwat', 'PWAT', 'pwat'),
            F('mslp', 'PRMSL', 'mean_sea_level', 'prmsl')]
    w, e, s, n = extent
    box = ga.fetch((w - PAD_DEG, e + PAD_DEG, max(-85.0, s - PAD_DEG),
                    min(85.0, n + PAD_DEG)), want, cycle=cycle)
    if box is None:
        raise RuntimeError(f"no archive GFS for {cycle:%Y%m%d%H}")
    lon = np.where(box['lon'] > 180.0, box['lon'] - 360.0, box['lon'])
    gx, gy = np.meshgrid(lon, box['lat'])
    out = {k: np.asarray(box[k], dtype='float64') for k in
           ('z500', 't500', 'u500', 'v500', 'z250', 'u250', 'v250',
            'u850', 'v850', 'pwat', 'mslp')}
    out['mslp'] = out['mslp'] / 100.0                     # Pa -> hPa
    out.update(gx=gx, gy=gy)
    return out


def codsus(valid, timeout=40):
    """WPC's coded surface bulletin valid at `valid`, parsed; the
    high-resolution ASUS02 when IEM holds it, else ASUS01. None if neither."""
    import requests
    import fb_sfc_analysis as sfa
    url = ("https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
           f"?pil=CODSUS&sdate={valid:%Y-%m-%dT00:00Z}"
           f"&edate={valid:%Y-%m-%dT23:59Z}&fmt=text&limit=40")
    text = requests.get(url, timeout=timeout,
                        headers={'User-Agent': 'FrostByte/1.0'}).text
    stamp = f"VALID {valid:%m%d%H}Z"
    best = None
    for chunk in re.split(r'(?m)^(?=ASUS0[12] KWBC)', text):
        if stamp not in chunk:
            continue
        if best is None or chunk.startswith('ASUS02'):
            best = chunk
    if best is None:
        log.warning("schematic: IEM has no coded bulletin %s", stamp)
        return None
    got = sfa.parse_codsus(best)
    log.info("schematic: WPC %s %s -- %d fronts", best[:6], stamp,
             len(got['fronts']))
    return got


# ---------------------------------------------------------------------------
# Finding the features
# ---------------------------------------------------------------------------
def _km(lon0, lat0, lon, lat):
    p0, p1 = np.radians(lat0), np.radians(lat)
    dl = np.radians(np.asarray(lon) - lon0)
    a = (np.sin((p1 - p0) / 2) ** 2
         + np.cos(p0) * np.cos(p1) * np.sin(dl / 2) ** 2)
    return 6371.0 * 2 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def tc_center(f, box):
    """(lon, lat, hPa) of the deepest MSLP inside `box` (W, E, S, N)."""
    gx, gy, p = f['gx'], f['gy'], f['mslp']
    m = (gx >= box[0]) & (gx <= box[1]) & (gy >= box[2]) & (gy <= box[3])
    if not m.any():
        return None
    k = np.nanargmin(np.where(m, p, np.inf))
    j, i = np.unravel_index(k, p.shape)
    return float(gx[j, i]), float(gy[j, i]), float(p[j, i])


def pre_region(plon, plat, rate, tc):
    """The predecessor rain event: the heaviest rain PRE_MIN_KM..PRE_MAX_KM
    poleward of the storm, and the ellipse its own second moments draw round
    it. Returns dict(lon, lat, a, b, angle, peak) in degrees, or None."""
    plon, plat = np.asarray(plon, float), np.asarray(plat, float)
    if plon.ndim == 1:
        plon, plat = np.meshgrid(plon, plat)
    r = gaussian_filter(np.nan_to_num(np.asarray(rate, float)), 1.0)
    d = _km(tc[0], tc[1], plon, plat)
    cand = (d >= PRE_MIN_KM) & (d <= PRE_MAX_KM) & (plat > tc[1] + 2.0)
    if not cand.any():
        return None
    k = np.nanargmax(np.where(cand, r, -1.0))
    j, i = np.unravel_index(k, r.shape)
    peak = float(r[j, i])
    if peak < PRE_FLOOR_MM_H:
        log.info("schematic: no PRE -- the heaviest rain ahead of the storm "
                 "is %.1f mm/h", peak)
        return None
    near = (_km(plon[j, i], plat[j, i], plon, plat) <= PRE_REACH_KM) & cand
    lab, _ = nd_label(near & (r >= max(PRE_FLOOR_MM_H, 0.2 * peak)))
    reg = lab == lab[j, i]
    w = np.sqrt(r[reg])
    cx, cy = float(np.average(plon[reg], weights=w)), \
        float(np.average(plat[reg], weights=w))
    kx = math.cos(math.radians(cy))
    X = (plon[reg] - cx) * kx
    Y = plat[reg] - cy
    cov = np.cov(np.vstack([X, Y]), aweights=w)
    vals, vecs = np.linalg.eigh(cov)
    a, b = (2.0 * math.sqrt(max(v, 0.04)) for v in vals[::-1])
    vx, vy = vecs[:, 1]
    ang = math.degrees(math.atan2(vy, vx))
    log.info("schematic: PRE at %.1fN %.1fW, peak %.1f mm/h, %.0f km from "
             "the storm", cy, -cx, peak, float(_km(tc[0], tc[1], cx, cy)))
    return dict(lon=cx, lat=cy, a=max(a, 1.8), b=max(b, 1.1), angle=ang,
                kx=kx, peak=peak)


def jet_axes(wm, f, extent, valid):
    """The house jet axes at 250 mb as polylines [(n, 2) lon/lat], strongest
    first, each with its peak wind in knots."""
    import matplotlib
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    matplotlib.use('Agg')
    gx, gy = f['gx'], f['gy']
    # the classes read the 2 PVU tropopause the 250/300 mb charts read
    # (fb_case answers that hook off the archive)
    th = wm.fetch_dynamic_tropopause_theta(gx, gy, valid_dt=valid)
    jca = wm.jet_core_analysis(gx, gy, f['z250'], f['u250'], f['v250'],
                               f['t500'], 25000, theta_dt=th,
                               valid_dt=valid)
    fig = plt.figure()
    try:
        tax = fig.add_subplot(projection=ccrs.PlateCarree())
        lines = wm.trace_jet_axes(tax, gx, gy, jca, list(extent))
    finally:
        plt.close(fig)
    spd = jca['wind_kts']
    out = []
    for ln in lines:
        pts = []
        for run in ln['runs']:
            for p in run['pts']:
                if not pts or pts[-1] != p:
                    pts.append(p)
        P = np.asarray(pts, float)
        if len(P) < 4:
            continue
        ii = np.clip(np.searchsorted(gx[0], P[:, 0]), 0, gx.shape[1] - 1)
        jj = np.clip(np.searchsorted(gy[:, 0], P[:, 1]), 0, gy.shape[0] - 1)
        out.append((P, float(np.nanmax(spd[jj, ii]))))
    out.sort(key=lambda t: -t[1])
    log.info("schematic: %d jet axes at 250 mb", len(out))
    return out


def closed_lows_500(wm, f, extent):
    """Closed 500 mb lows on the frame that are NOT tropical (the firewall
    spares cold-core lows), deepest first: [(lon, lat, dam)]."""
    census = []
    wm.detect_closed_low_zone(f['gx'], f['gy'], f['z500'], f['u500'],
                              f['v500'], temp_500=f['t500'], census=census)
    w, e, s, n = extent
    out = []
    for c in census:
        if c['firewalled'] or not (w < c['lon'] < e and s < c['lat'] < n):
            continue
        j = int(np.argmin(np.abs(f['gy'][:, 0] - c['lat'])))
        i = int(np.argmin(np.abs(f['gx'][0] - c['lon'])))
        out.append((c['lon'], c['lat'], f['z500'][j, i] / 10.0))
    out.sort(key=lambda t: t[2])
    return out


def trough_axes_500(wm, f, extent):
    """The house 500 mb trough axes, as polylines. draw_shortwave_axes only
    draws, so it draws on a throwaway axes and the trough strokes (solid
    black, 2.5 pt) are read back off it."""
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    fig = plt.figure()
    try:
        tax = fig.add_subplot(projection=ccrs.PlateCarree())
        tax.set_extent(list(extent), crs=ccrs.PlateCarree())
        wm.draw_shortwave_axes(tax, f['gx'], f['gy'], f['u500'], f['v500'],
                               f['z500'], 50000, 'vorticity', key_into=[])
        out = []
        to_lonlat = tax.transData.inverted()
        for ln in tax.lines:
            if abs(ln.get_linewidth() - 2.5) < 1e-6 and \
                    ln.get_color() in ('black', 'k', '#000000'):
                xy = np.column_stack([ln.get_xdata(), ln.get_ydata()])
                if len(xy) < 3:
                    continue
                # drawn in the tracer's own plane (km), not in lon/lat: back
                # through display space to this PlateCarree axes' degrees
                ll = to_lonlat.transform(ln.get_transform().transform(xy))
                out.append(np.asarray(ll, dtype=float))
    finally:
        plt.close(fig)
    log.info("schematic: %d trough axes at 500 mb", len(out))
    return out


def ridge_high(f, extent, plume_lon):
    """The anticyclone that holds the plume against the coast: the 500 mb
    height maximum east of the plume on the frame. Returns dict(lon, lat,
    dam, mslp) -- `mslp` the sea-level pressure under it, which is what the
    label reports rather than a claim about which surface high it is."""
    from scipy.ndimage import maximum_filter
    gx, gy = f['gx'], f['gy']
    z = gaussian_filter(f['z500'], 3.0)
    m = (gx > plume_lon + 4.0) & _in_frame(gx, gy, extent)
    peak = (z == maximum_filter(z, size=41)) & m
    if not peak.any():
        return None
    k = np.nanargmax(np.where(peak, z, -np.inf))
    j, i = np.unravel_index(k, z.shape)
    out = dict(lon=float(gx[j, i]), lat=float(gy[j, i]), dam=z[j, i] / 10.0,
               mslp=float(gaussian_filter(f['mslp'], 3.0)[j, i]))
    return out


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def _pc():
    import cartopy.crs as ccrs
    return ccrs.PlateCarree()


def _label(ax, lon, lat, head, sub=None, color=INK, size=17, ha='center',
           dx=0, dy=0, z=30):
    """A schematic label: a bold head and a smaller line under it, in the
    feature's own color on a white halo."""
    from matplotlib.transforms import offset_copy
    tr = offset_copy(_pc()._as_mpl_transform(ax), fig=ax.figure, x=dx, y=dy,
                     units='points')
    ax.text(lon, lat, head, transform=tr, color=color, fontsize=size,
            fontweight='bold', ha=ha, va='bottom', zorder=z,
            path_effects=_halo(4.0), clip_on=True)
    if sub:
        ax.text(lon, lat, sub, transform=tr, color=color,
                fontsize=size * 0.72, ha=ha, va='top', zorder=z,
                path_effects=_halo(3.4), clip_on=True)


def _arrowhead(ax, p0, p1, color, scale=26, lw=0.0, z=26, alpha=1.0):
    tr = _pc()._as_mpl_transform(ax)
    ax.annotate('', xy=p1, xytext=p0, xycoords=tr, textcoords=tr,
                arrowprops=dict(arrowstyle='-|>', color=color, lw=lw,
                                mutation_scale=scale, shrinkA=0, shrinkB=0,
                                alpha=alpha),
                zorder=z, annotation_clip=False)


def _ring(ax, lon, lat, r_deg, color, cyclonic, lw=3.0, z=24):
    """A circulation drawn the schematic way: four arcs, each ending in an
    arrowhead, counterclockwise for a low (NH) and clockwise for a high."""
    kx = max(math.cos(math.radians(lat)), 0.2)
    sgn = 1.0 if cyclonic else -1.0
    for q in range(4):
        a0 = math.radians(q * 90.0 + 12.0)
        t = a0 + sgn * np.radians(np.linspace(0.0, 62.0, 30))
        xs = lon + r_deg * np.cos(t) / kx
        ys = lat + r_deg * np.sin(t)
        ax.plot(xs, ys, color=color, lw=lw, transform=_pc(), zorder=z,
                solid_capstyle='round', path_effects=_halo(lw + 3.0))
        _arrowhead(ax, (xs[-3], ys[-3]), (xs[-1], ys[-1]), color, scale=22,
                   z=z + 0.5)


def _smooth_line(P, n=5):
    if len(P) <= n:
        return P
    k = np.ones(n) / n
    x = np.convolve(np.pad(P[:, 0], n // 2, mode='edge'), k, mode='valid')
    y = np.convolve(np.pad(P[:, 1], n // 2, mode='edge'), k, mode='valid')
    return np.column_stack([x, y])


def _in_frame(gx, gy, extent, margin=1.0):
    w, e, s, n = extent
    return ((gx > w + margin) & (gx < e - margin)
            & (gy > s + margin) & (gy < n - margin))


def _inside(P, extent, margin=0.5):
    w, e, s, n = extent
    return ((P[:, 0] > w + margin) & (P[:, 0] < e - margin)
            & (P[:, 1] > s + margin) & (P[:, 1] < n - margin))


def draw_pwat(ax, f, extent):
    pw_in = gaussian_filter(f['pwat'], 1.5) / 25.4
    cs = ax.contour(f['gx'], f['gy'], pw_in, levels=list(PWAT_IN),
                    colors=PWAT_BLUE, linewidths=[1.8, 2.2, 2.6],
                    transform=_pc(), zorder=5.2)
    cs.set_path_effects(_halo(4.2))
    lbl = ax.clabel(cs, fmt=lambda v: f'{v:.2f}"'.replace('0"', '"'),
                    inline=True, fontsize=10, inline_spacing=4)
    for t in lbl:
        t.set_fontweight('bold')
        t.set_path_effects(_halo(3.0))
    # the 2.25" core, lightly stippled so the plume reads as a band
    ax.contourf(f['gx'], f['gy'], pw_in, levels=[PWAT_IN[1], 9.0], colors='none',
                hatches=['..'], transform=_pc(), zorder=5.1)
    return pw_in


def draw_jets(ax, jets, extent):
    drawn = []
    for P, kt in jets:
        P = _smooth_line(P)
        keep = _inside(P, extent, margin=1.0)
        if keep.sum() < 6:
            continue
        # the longest run on the frame, so a line that leaves and comes back
        # does not draw a chord across the map
        idx = np.flatnonzero(keep)
        runs = np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)
        P = P[max(runs, key=len)]
        if len(P) < 6:
            continue
        # the head needs a DIRECTION: the smoothed tail's last few vertices
        # sit nearly on top of each other, so aim it off a longer run
        tail = P[-1] - P[-min(len(P) - 1, 10)]
        tip = P[-1] + 0.6 * tail / max(np.hypot(*tail), 1e-6)
        ax.plot(P[:, 0], P[:, 1], color=PINK, lw=17, alpha=0.72,
                solid_capstyle='butt', solid_joinstyle='round',
                transform=_pc(), zorder=6.5)
        _arrowhead(ax, tuple(P[-1]), tuple(tip), PINK, scale=70, z=6.6,
                   alpha=0.85)
        drawn.append((P, kt))
    return drawn


def _pre_outline(pre, scale=1.0, n=90):
    """The PRE ellipse as lon/lat vertices, built where its moments were
    taken (east distance scaled by cos lat) so a tilted one stays true."""
    t = np.linspace(0.0, 2.0 * math.pi, n)
    ca, sa = math.cos(math.radians(pre['angle'])), \
        math.sin(math.radians(pre['angle']))
    X = scale * pre['a'] * np.cos(t)
    Y = scale * pre['b'] * np.sin(t)
    xr, yr = X * ca - Y * sa, X * sa + Y * ca
    return np.column_stack([pre['lon'] + xr / pre['kx'], pre['lat'] + yr])


def draw_pre(ax, pre):
    from matplotlib.patches import Polygon
    for scale, alpha in ((1.0, 0.38), (0.64, 0.5), (0.34, 0.72)):
        ax.add_patch(Polygon(_pre_outline(pre, scale), closed=True,
                             facecolor=NAVY, edgecolor='none', alpha=alpha,
                             transform=_pc(), zorder=6.8))
    ax.add_patch(Polygon(_pre_outline(pre), closed=True, facecolor='none',
                         edgecolor=NAVY, lw=3.4, ls=(0, (6, 3)),
                         transform=_pc(), zorder=6.9))


def _trajectory(gx1, gy1, u, v, lon, lat, hours, step_s=900.0):
    """A parcel carried forward by the 850 mb wind of the analysis (steady
    flow), as lon/lat vertices."""
    from scipy.interpolate import RegularGridInterpolator
    iu = RegularGridInterpolator((gy1, gx1), u, bounds_error=False,
                                 fill_value=np.nan)
    iv = RegularGridInterpolator((gy1, gx1), v, bounds_error=False,
                                 fill_value=np.nan)
    pts = [(lon, lat)]
    for _ in range(int(hours * 3600.0 / step_s)):
        uu, vv = float(iu((lat, lon))), float(iv((lat, lon)))
        if not (np.isfinite(uu) and np.isfinite(vv)):
            break
        lat += vv * step_s / 111_000.0
        lon += uu * step_s / (111_000.0 * max(math.cos(math.radians(lat)), 0.2))
        pts.append((lon, lat))
    return np.asarray(pts)


INFLOW_HOURS = 14.0
INFLOW_SEEDS = 11


def draw_inflow(ax, f, pre, tc, extent):
    """The low-level inflow the schematic draws as arrows converging on the
    PRE: 850 mb parcels released on an arc upstream of it -- between the
    storm and the Atlantic ridge -- and carried INFLOW_HOURS by the
    analysis wind. Each ends in an arrowhead; parcels that never come near
    the PRE are not drawn (they are not inflow to it)."""
    gx1, gy1 = f['gx'][0], f['gy'][:, 0]
    u, v = gaussian_filter(f['u850'], 2.0), gaussian_filter(f['v850'], 2.0)
    drawn = []
    # the arc: southwest round to east-southeast of the PRE, 4.5-7 deg out
    for k, brg in enumerate(np.linspace(105.0, 225.0, INFLOW_SEEDS)):
        r = 4.5 + (k % 3) * 1.2
        slat = pre['lat'] + r * math.cos(math.radians(brg))
        slon = pre['lon'] + r * math.sin(math.radians(brg)) / pre['kx']
        if not _inside(np.array([[slon, slat]]), extent, 1.0).all():
            continue
        if float(_km(tc[0], tc[1], slon, slat)) < 350.0:
            continue                  # inside the storm's own circulation
        P = _trajectory(gx1, gy1, u, v, slon, slat, INFLOW_HOURS)
        d = _km(pre['lon'], pre['lat'], P[:, 0], P[:, 1])
        k_end = int(np.argmin(d))
        if d[k_end] > 450.0 or k_end < 6:
            continue
        P = P[:k_end + 1]
        ax.plot(P[:, 0], P[:, 1], color=INK, lw=2.6, transform=_pc(),
                zorder=7.2, solid_capstyle='round',
                path_effects=_halo(5.4))
        _arrowhead(ax, tuple(P[-4]), tuple(P[-1]), INK, scale=26, z=7.3)
        drawn.append(P)
    log.info("schematic: %d inflow parcels reach the PRE", len(drawn))
    return drawn


def draw_fronts(ax, coded, extent):
    """WPC's fronts for the hour in the house symbology (forecast_maps
    _draw_synth_fronts). Troughs stay off: they are not what the reader
    came for, and there are a dozen of them."""
    import forecast_maps as fm
    kinds = {'cold': 'cold', 'warm': 'warm', 'stnry': 'stationary',
             'ocfnt': 'occluded'}
    w, e, s, n = extent
    fronts = []
    for fr in coded.get('fronts', []):
        k = kinds.get(fr['kind'])
        if not k:
            continue
        P = np.asarray(fr['pts'], float)
        if not _inside(P, extent, margin=-3.0).any():
            continue
        fronts.append((k, P[:, 0], P[:, 1]))
    if fronts:
        fm._draw_synth_fronts(ax, fronts)
    return fronts


# ---------------------------------------------------------------------------
# The whole schematic
# ---------------------------------------------------------------------------
def schematic(ax, wm, cycle, extent, preset, precip=None, note=None):
    """Find every layer and draw it on `ax`. `precip` is the chart's own rain
    layer (lon, lat, mm/h), so the PRE outlined is the rain on the map."""
    f = fields(cycle, extent)
    notes = []
    tc = tc_center(f, preset['tc_box'])
    if tc is None:
        log.warning("schematic: no storm in %s", preset['tc_box'])
        return

    pw = draw_pwat(ax, f, extent)
    notes.append('PWAT ' + '/'.join(f'{v:g}' for v in PWAT_IN) + ' in')

    coded = None
    try:
        coded = codsus(cycle)
    except Exception as e:                                   # noqa: BLE001
        log.warning("schematic: WPC fronts unavailable (%s)", e)
    fronts = draw_fronts(ax, coded, extent) if coded else []
    if fronts:
        notes.append(f'WPC {cycle:%HZ} coded fronts')

    jets = draw_jets(ax, jet_axes(wm, f, extent, cycle), extent)
    if jets:
        notes.append('250 mb jet axis')

    pre = None
    if precip is not None:
        pre = pre_region(precip[0], precip[1], precip[2], tc)
    inflow = []
    if pre is not None:
        draw_pre(ax, pre)
        inflow = draw_inflow(ax, f, pre, tc, extent)
        if inflow:
            notes.append(f'850 mb parcels, {INFLOW_HOURS:g} h')

    lows = closed_lows_500(wm, f, extent)
    troughs = trough_axes_500(wm, f, extent)
    hi = ridge_high(f, extent, plume_lon=(pre or {}).get('lon', tc[0]))

    def nearest(P, lon, lat):
        return P[int(np.argmin(_km(lon, lat, P[:, 0], P[:, 1])))]

    # ---- the storm ----------------------------------------------------------
    _label(ax, tc[0], tc[1], 'Helene', None, color='#B0202A', ha='right',
           dx=-30, dy=-40, size=20)
    try:
        import os
        import matplotlib.image as mpimg
        from matplotlib.offsetbox import AnnotationBbox, OffsetImage
        import fb_sources
        icon = mpimg.imread(os.path.join(fb_sources.ROOT, 'icons',
                                         'hurricane.png'))
        ax.add_artist(AnnotationBbox(
            OffsetImage(icon, zoom=0.085), (tc[0], tc[1]),
            xycoords=_pc()._as_mpl_transform(ax), xybox=(-34, 4),
            boxcoords='offset points', frameon=False, zorder=31))
    except Exception as e:                                   # noqa: BLE001
        log.info("schematic: no hurricane glyph (%s)", e)

    # ---- the rain ahead of it, and the air feeding that rain ---------------
    if pre is not None:
        east = _pre_outline(pre)[:, 0].max()
        _label(ax, east + 0.4, pre['lat'] + 0.6,
               'predecessor rain event (PRE)',
               f"up to {pre['peak']:.0f} mm/h, "
               f"{float(_km(tc[0], tc[1], pre['lon'], pre['lat'])):.0f} km "
               "ahead of the storm", color=NAVY, ha='left', size=17)
    if inflow:
        # under the parcels' southern starts, clear of the ridge's ring
        starts = np.array([P[0] for P in inflow])
        _label(ax, float(starts[:, 0].max()) + 0.3,
               float(starts[:, 1].min()) - 3.0,
               'converging', 'low-level winds (850 mb)', color=INK,
               ha='left', size=16)

    # ---- aloft: the cut-off low, and the trough poleward of it ------------
    cut = min(lows, key=lambda t: t[1]) if lows else None
    if cut is not None:
        lon, lat, dam = cut
        _ring(ax, lon, lat, 3.2, PURPLE, cyclonic=True)
        _label(ax, lon, lat + 0.3, 'cut-off low',
               f'500 mb \u00b7 {dam:.0f} dam', color=PURPLE, dy=-12)
        notes.append('500 mb closed low')
    else:
        log.info("schematic: no cold-core closed 500 mb low on the frame")

    north = [T for T in troughs
             if np.nanmean(T[:, 1]) > (cut[1] + 5.0 if cut else 40.0)]
    for T in north[:1]:
        T = T[_inside(T, extent, 1.0)]
        if len(T) < 3:
            continue
        ax.plot(T[:, 0], T[:, 1], color=PURPLE, lw=4.5, transform=_pc(),
                zorder=6.2, solid_capstyle='round', path_effects=_halo(7.5))
        mid = T[len(T) // 2]
        _label(ax, mid[0], mid[1], 'trough', 'low pressure aloft (500 mb)',
               color=PURPLE, ha='right', dx=-16)
        notes.append('500 mb trough axis')

    if jets:
        P, kt = jets[0]
        at = nearest(P, (pre or {}).get('lon', tc[0]) - 3.0,
                     (pre or {}).get('lat', tc[1] + 8.0) + 3.0)
        _label(ax, at[0], at[1], 'jet stream', f'250 mb \u00b7 max {kt:.0f} kt',
               color='#A8286F', ha='right', dx=-26)

    if fronts:
        P = np.vstack([np.column_stack([xs, ys]) for _k, xs, ys in fronts])
        P = P[_inside(P, extent, 1.0)]
        if len(P):
            at = nearest(P, tc[0] - 3.0, tc[1] + 5.5)
            _label(ax, at[0], at[1], 'surface front', f'WPC analysis {cycle:%HZ}',
                   color=INK, ha='right', dx=-18, size=15)

    if hi is not None:
        _ring(ax, hi['lon'], hi['lat'], 4.0, SALMON, cyclonic=False)
        sub = (f"500 mb ridge \u00b7 {hi['dam']:.0f} dam\n"
               f"{hi['mslp']:.0f} mb at the surface beneath it")
        _label(ax, hi['lon'], hi['lat'] + 0.2, 'high pressure', sub,
               color='#B8323A', dy=-2, size=17)

    # the water-vapor label on the plume's own moist core south of the storm
    gx, gy = f['gx'], f['gy']
    core = (pw >= PWAT_IN[1]) & (gy < tc[1] - 2.5) & _in_frame(gx, gy, extent)
    if core.any():
        wlon = float(np.average(gx[core], weights=pw[core]))
        wlat = float(np.average(gy[core], weights=pw[core]))
    else:
        wlon, wlat = tc[0] + 1.0, tc[1] - 5.5
    _label(ax, wlon, wlat, 'enhanced water vapor',
           'precipitable water, in', color=PWAT_BLUE, size=16)

    if note:
        notes.append(note)
    half = (len(notes) + 1) // 2
    ax.text(0.008, 0.992, 'Schematic layers, all from this analysis: '
            + ' \u00b7 '.join(notes[:half]) + '\n'
            + ' \u00b7 '.join(notes[half:]), transform=ax.transAxes,
            ha='left', va='top', fontsize=9.5, color='white', zorder=40,
            linespacing=1.35, path_effects=_halo(2.5, 'black'),
            bbox=dict(boxstyle='round,pad=0.4', fc='black', ec='none',
                      alpha=0.5))
    log.info("schematic: drew %s", ', '.join(notes))


PRESETS = {
    'helene': dict(tc_box=(-92.0, -78.0, 18.0, 32.0)),
}


def hook(case, cycle, state):
    """The PRE_SAVE_HOOK for this case's thickness chart. `state` carries the
    engine module ('wm') and the chart's own rain layer ('precip', with its
    'precip_note'), both filled in after this is made."""
    preset = PRESETS[case['schematic']]
    extent = list(case['sector'][2])

    def draw(fig, ax):
        schematic(ax, state['wm'], cycle, extent, preset,
                  precip=state.get('precip'), note=state.get('precip_note'))
    return draw
