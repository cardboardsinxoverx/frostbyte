#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte Stacked Wind Rose Generator.

Sources (--source):
  asos   : observed METAR winds from the IEM ASOS archive (default, original).
  model  : synthetic winds from a Holland parametric vortex driven by NHC/IBTrACS
           best-track data (captures eyewall intensity a dead station misses).
  era5   : ERA5 reanalysis 10 m winds sampled at the point (continuous but coarse;
           a ~31 km grid under-resolves a compact hurricane core).
  blend  : ERA5 outer field + Holland core, merged as wind *vectors* with a radial
           weight (vortex-implant). Trusts the parametric core near the centre and
           ERA5 in the far field, so direction and outer flow stay realistic while
           the peak is recovered. Modelled/blended roses are labelled SYNTHETIC.
"""

import sys
import os
import io
import argparse
import traceback
import colorsys
from datetime import datetime, timezone
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors
from matplotlib.patches import FancyBboxPatch, Patch

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import fb_paths
import fb_banner        # broadcast banner (shared house header)
import fb_softfail            # records a layer this file draws but loses
# --- end FrostByte paths ---

try:
    import airportsdata
except ImportError:
    airportsdata = None
# --- APPLYING FROSTBYTE THEME GLOBALS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
GRIDLINE_COLOR = '#3932A0'

GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'

TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]
WHITE_OUTLINE = [pe.withStroke(linewidth=3.0, foreground='white'), pe.Normal()]

plt.rcParams.update({
    'text.color': 'white',
    'axes.labelcolor': 'white',
    'xtick.color': 'white',
    'ytick.color': 'white',
    'axes.edgecolor': 'white',
    'figure.facecolor': FIG_BG_COLOR,
    'axes.facecolor': AXES_BG_COLOR
})
# --- END THEME SETTINGS ---

# Unit helpers
KT_PER_MS = 1.94384
KM_PER_NM = 1.852
NM_PER_KM = 0.539957   # also converts km/h -> kt


# --- FROSTBYTE GLASS HELPERS --------------------------------------------------
def _shade_color(hex_color, factor):
    r, g, b = mcolors.to_rgb(hex_color)
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    l = float(np.clip(l * factor, 0.0, 1.0))
    s = float(np.clip(s * (0.92 + 0.08 * factor), 0.0, 1.0))
    return colorsys.hls_to_rgb(h, l, s)

def _gel_shade_profile(nsub):
    f = (np.arange(nsub) + 0.5) / nsub
    body = 1.0 - 0.42 * (2.0 * f - 1.0) ** 2
    spec = 0.28 * np.exp(-((f - 0.34) / 0.12) ** 2)
    return np.clip(body + spec, 0.45, 1.42)

def _radial_bg(ax, rmax):
    tt = np.linspace(0, 2 * np.pi, 181)
    rr = np.linspace(0, rmax, 80)
    T, R = np.meshgrid(tt, rr)
    cmap = mcolors.LinearSegmentedColormap.from_list('fb_bg', ['#39434F', '#1B2129'])
    ax.pcolormesh(T, R, R / rmax, cmap=cmap, shading='gouraud', zorder=-5)

def _glass_panel_axes(fig, x, y, w, h, radius=0.05, rim=GLASS_ACCENT, rim_lw=2.0):
    base = np.array(mcolors.to_rgb(GLASS_FILL))
    n = 256
    grad = np.empty((n, 1, 3))
    for i in range(n):
        grad[i, 0] = np.clip(base * (0.72 + 0.55 * (1 - i / (n - 1))), 0, 1)
    pax = fig.add_axes([x, y, w, h], zorder=6)
    pax.imshow(grad, extent=[0, 1, 0, 1], aspect='auto', origin='lower')
    pax.set_xlim(0, 1); pax.set_ylim(0, 1); pax.axis('off')
    pax.add_patch(FancyBboxPatch((0.004, 0.06), 0.992, 0.88,
                  boxstyle=f"round,pad=0,rounding_size={radius}", transform=pax.transAxes,
                  facecolor='none', edgecolor=rim, lw=rim_lw, alpha=0.9, zorder=7))
    return pax

def draw_glass_windrose_header(fig, title, subtitle, badge="FROSTBYTE"):
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product. The
        # emblem rides the banner's bezel here, so draw_emblem_above_legend
        # stands down (see its own guard) rather than drawing a second one.
        fb_banner.draw_top_banner(fig, title, subtitle)
        return
    pax = _glass_panel_axes(fig, 0.085, 0.905, 0.83, 0.072, radius=0.05)
    ts = 16 if len(title) <= 46 else (14 if len(title) <= 58 else 12)
    pax.text(0.022, 0.66, title, transform=pax.transAxes, ha='left', va='center',
             color='white', fontsize=ts, fontweight='bold', path_effects=TEXT_OUTLINE)
    pax.text(0.022, 0.26, subtitle, transform=pax.transAxes, ha='left', va='center',
             color=GLASS_ACCENT, fontsize=11, fontweight='bold', path_effects=TEXT_OUTLINE)
    # The FrostByte emblem no longer rides the title bar -- it sits above the
    # wind-speed legend instead (see draw_emblem_above_legend); `badge` is
    # accepted for call-site compatibility but no longer drawn.
    # Quiet creator credit nested just UNDER the header panel's right edge
    # (same idiom as weather_maps' byline).
    fig.text(0.915, 0.899, "created by: Evan J. Lane", color='#9AA0A6',
             fontsize=8, ha='right', va='top', zorder=8)

def _frost_legend(leg):
    fr = leg.get_frame()
    fr.set_facecolor(GLASS_FILL); fr.set_edgecolor(GLASS_ACCENT)
    fr.set_alpha(0.82); fr.set_linewidth(1.6)
    try:
        fr.set_boxstyle("round,pad=0.4,rounding_size=0.03")
    except Exception:
        pass
    for t in leg.get_texts():
        t.set_color('white'); t.set_path_effects(TEXT_OUTLINE); t.set_fontweight('bold')


def draw_emblem_above_legend(fig, legend, size=0.062, gap=0.008):
    """FrostByte emblem right-aligned over the wind-speed legend box (its home
    since it moved out of the title bar). Anchored to the legend's DRAWN
    extent, so it tracks the box wherever the bin count puts it. Guarded: a
    missing emblem never kills the rose.

    Stands down under the broadcast banner, which carries the emblem in its own
    bezel — otherwise the rose wears two."""
    if fb_banner.banner_enabled():
        return
    try:
        from obs_meteogram import resolve_badge_icon
        _icon = resolve_badge_icon()
        if _icon is None:
            return
        fig.canvas.draw()          # settle polar box + legend placement
        lb = legend.get_window_extent().transformed(fig.transFigure.inverted())
        fw, fh = fig.get_size_inches()
        w = size * fh / fw
        iax = fig.add_axes([lb.x1 - w, lb.y1 + gap, w, size], zorder=8)
        iax.imshow(_icon, interpolation='antialiased')
        iax.axis('off')
        iax.patch.set_alpha(0.0)
    except Exception:
        fb_softfail.note_cosmetic_current('image layer (emblem above legend)')
# --- END GLASS HELPERS --------------------------------------------------------


# --- DYNAMIC SPEED SCALE ------------------------------------------------------
BASE_WIND_COLORS = [
    '#41A344', '#B5ECA6', '#D0F2A9', '#FDFB5E', '#FFB443',
    '#FF4D4D', '#A34A4A', '#B57474', '#9A429A',   # 1-3 ... 25-27 kt
]
EXTREME_ANCHORS = ['#9A429A', '#C724B1', '#E83FCB', '#FF6FE0', '#FFB3F0', '#FFFFFF']


def build_speed_scale(max_speed, bin_width=3, start=1):
    """Dynamic bins/labels/colours that extend to the real peak instead of 28+."""
    max_kt = int(np.ceil(max_speed)) if max_speed and max_speed > 0 else 0
    n_bins = max(len(BASE_WIND_COLORS),
                 int(np.ceil((max_kt - start + 1) / bin_width)))
    edges = np.array([start - 0.5 + bin_width * k for k in range(n_bins + 1)], dtype=float)
    labels = []
    for i in range(n_bins):
        lo = start + bin_width * i
        hi = start + bin_width * (i + 1) - 1
        labels.append(f"{lo}-{hi} kt")
    colors = list(BASE_WIND_COLORS)
    n_extra = n_bins - len(BASE_WIND_COLORS)
    if n_extra > 0:
        ramp = mcolors.LinearSegmentedColormap.from_list('fb_extreme', EXTREME_ANCHORS)
        for x in np.linspace(0, 1, n_extra + 1)[1:]:
            colors.append(mcolors.to_hex(ramp(x)))
    else:
        colors = colors[:n_bins]
    return edges, labels, colors
# --- END DYNAMIC SPEED SCALE --------------------------------------------------


# --- SHARED RENDERER ----------------------------------------------------------
def render_windrose(speeds, dirs, *, icao, full_name, clean_start, clean_end,
                    field_label, calm_pct, total_counts=None, bin_width=3,
                    source_tag=None, calm_label="Calm Winds (< 1 kt)",
                    footer_text=None,
                    file_suffix="", output_dir=None):
    """Render a FrostByte stacked rose from any (speeds, dirs) series in knots.

    This is the single drawing routine shared by the ASOS, model, ERA5 and blend
    paths so every source produces an identical-looking rose.
    """
    if output_dir is None:
        output_dir = fb_paths.output_dir()
    speeds = np.asarray(speeds, dtype=float)
    dirs = np.asarray(dirs, dtype=float)
    if total_counts is None:
        total_counts = max(len(speeds), 1)

    max_speed = speeds.max() if len(speeds) else 0.0
    speed_bins, labels, colors = build_speed_scale(max_speed, bin_width=bin_width)
    print(f"Peak {field_label} wind in window: {max_speed:.0f} kt  ->  "
          f"{len(labels)} speed bins (top bin: {labels[-1]})")

    shifted_dirs = (dirs + 11.25) % 360
    dir_edges = np.arange(0, 360 + 22.5, 22.5)
    H, _, _ = np.histogram2d(shifted_dirs, speeds, bins=[dir_edges, speed_bins])
    H_pct = (H / total_counts) * 100

    fig = plt.figure(figsize=(12, 12), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.04, 0.84, 0.82], projection='polar')
    ax.set_facecolor(AXES_BG_COLOR)
    ax.set_theta_zero_location('N')
    ax.set_theta_direction(-1)

    theta = np.deg2rad(np.arange(0, 360, 22.5))
    width = np.deg2rad(22.5)

    rmax = max(H_pct.sum(axis=1).max() * 1.08, 1.0)
    _radial_bg(ax, rmax)
    ax.set_rlim(0, rmax)

    nsub = 11
    shade = _gel_shade_profile(nsub)
    sub_w = width / nsub
    bottoms = np.zeros((16, nsub))
    for i in range(len(speed_bins) - 1):
        radii = H_pct[:, i]
        for k in range(nsub):
            th = theta - width / 2 + (k + 0.5) * sub_w
            ax.bar(th, radii, width=sub_w * 1.06, bottom=bottoms[:, k],
                   color=_shade_color(colors[i], shade[k]),
                   edgecolor='none', zorder=3)
            bottoms[:, k] += radii

    ax.grid(False)
    for line in ax.xaxis.get_gridlines() + ax.yaxis.get_gridlines():
        line.set_color(GRIDLINE_COLOR)
        line.set_linewidth(1.5)
        line.set_linestyle(':')
        line.set_alpha(1.0)
        line.set_path_effects(WHITE_OUTLINE)
        line.set_visible(True)
        line.set_zorder(0)

    ax.tick_params(colors='white')
    for label in ax.get_xticklabels() + ax.get_yticklabels():
        label.set_path_effects(TEXT_OUTLINE)
        label.set_fontweight('bold')

    footer = footer_text if footer_text is not None else f"{calm_label}: {calm_pct:.1f}%"
    ax.text(0.5, -0.11, footer,
            transform=ax.transAxes, ha='center', va='center',
            color='white', weight='bold', fontsize=14,
            bbox=dict(facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT,
                      boxstyle='round,pad=0.5', lw=1.8, alpha=0.92),
            path_effects=TEXT_OUTLINE)

    # SYNTHETIC / source banner (only for non-observed sources)
    if source_tag:
        ax.text(0.5, -0.17, source_tag, transform=ax.transAxes, ha='center', va='center',
                color='#FFD23F', weight='bold', fontsize=11,
                bbox=dict(facecolor=GLASS_FILL, edgecolor='#FFD23F',
                          boxstyle='round,pad=0.4', lw=1.6, alpha=0.92),
                path_effects=TEXT_OUTLINE)

    handles = [Patch(facecolor=colors[i], edgecolor='none', label=labels[i])
               for i in range(len(labels))]
    n = len(labels)
    ncol = 1 if n <= 12 else (2 if n <= 24 else 3)
    leg_fs = 10 if n <= 14 else (9 if n <= 22 else 8)
    legend = ax.legend(handles=handles, loc='upper right', bbox_to_anchor=(1.16, 1.05),
                       ncol=ncol, fontsize=leg_fs, columnspacing=1.0,
                       handlelength=1.2, labelspacing=0.3,
                       facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT)
    _frost_legend(legend)
    draw_emblem_above_legend(fig, legend)

    draw_glass_windrose_header(
        fig,
        f"Wind Rose for {icao} {full_name}".strip(),
        f"{clean_start} to {clean_end}   |   {field_label} peak {max_speed:.0f} kt",
        badge="FROSTBYTE"
    )

    os.makedirs(output_dir, exist_ok=True)
    gen_time = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_name = f'windrose_{icao}_{clean_start}_{clean_end}{file_suffix}_{gen_time}.png'
    out_path = os.path.join(output_dir, out_name)
    plt.savefig(out_path, dpi=150, bbox_inches='tight', pad_inches=(0 if fb_banner.banner_enabled() else 0.1), facecolor=fig.get_facecolor())
    plt.savefig(os.path.join(fb_paths.OUTPUT_DIR, "windrose", "windrose.png"), dpi=150, bbox_inches='tight', pad_inches=(0 if fb_banner.banner_enabled() else 0.1), facecolor=fig.get_facecolor())
    print(f"✅ Generated {out_path}")
    plt.close(fig)
    return out_path
# --- END SHARED RENDERER ------------------------------------------------------


# --- PARAMETRIC VORTEX + BLEND ------------------------------------------------
def _haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dphi = np.radians(np.asarray(lat2) - np.asarray(lat1))
    dlmb = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dphi / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlmb / 2) ** 2
    return 2 * R * np.arcsin(np.sqrt(np.clip(a, 0, 1)))

def _bearing_deg(lat1, lon1, lat2, lon2):
    """Initial bearing (deg clockwise from N) from point1 -> point2."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dl = np.radians(np.asarray(lon2) - np.asarray(lon1))
    x = np.sin(dl) * np.cos(p2)
    y = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(dl)
    return (np.degrees(np.arctan2(x, y))) % 360

def _epoch(times):
    t = pd.to_datetime(pd.Series(list(times)), utc=True)
    return t.values.astype('datetime64[ns]').astype('int64') / 1e9

def _storm_motion_kt(times, clat, clon):
    """Storm translation vector (east_kt, north_kt) via central differences."""
    t = _epoch(times)
    de_km = np.gradient(np.asarray(clon, float)) * 111.32 * np.cos(np.radians(clat))
    dn_km = np.gradient(np.asarray(clat, float)) * 110.57
    dt_h = np.gradient(t) / 3600.0
    dt_h = np.where(dt_h == 0, np.nan, dt_h)
    ve = np.nan_to_num((de_km / dt_h) * NM_PER_KM)
    vn = np.nan_to_num((dn_km / dt_h) * NM_PER_KM)
    return ve, vn

def _holland_speed(r_km, rmw_km, vmax_kt, B):
    r = np.maximum(np.asarray(r_km, float), 1e-3)
    x = (rmw_km / r) ** B
    return np.asarray(vmax_kt, float) * np.sqrt(np.clip(x * np.exp(1.0 - x), 0.0, None))

def holland_point_uv(times, clat, clon, vmax_kt, point_lat, point_lon,
                     rmw_nm=12.0, B=1.3, inflow_deg=20.0, alpha_trans=0.6):
    """Holland-1980 symmetric vortex sampled at a fixed point, returned as wind
    vector components (east_kt, north_kt) plus distance-to-centre for weighting.

    Cyclonic (NH, counter-clockwise) flow, ~20 deg surface inflow, and a simple
    storm-translation asymmetry scaled by the local wind fraction.
    """
    clat = np.asarray(clat, float); clon = np.asarray(clon, float)
    vmax_kt = np.asarray(vmax_kt, float)
    rmw_km = rmw_nm * KM_PER_NM

    r_km = _haversine_km(clat, clon, point_lat, point_lon)
    beta = np.radians(_bearing_deg(clat, clon, point_lat, point_lon))  # centre->point
    Vt = _holland_speed(r_km, rmw_km, vmax_kt, B)

    r_e, r_n = np.sin(beta), np.cos(beta)          # radial-outward unit (E,N)
    t_e, t_n = -r_n, r_e                           # cyclonic tangential unit (CCW)
    ci, si = np.cos(np.radians(inflow_deg)), np.sin(np.radians(inflow_deg))
    w_e = Vt * (ci * t_e - si * r_e)               # inflow tilts toward centre
    w_n = Vt * (ci * t_n - si * r_n)

    mt_e, mt_n = _storm_motion_kt(times, clat, clon)
    frac = Vt / np.maximum(vmax_kt, 1e-6)
    w_e = w_e + alpha_trans * mt_e * frac
    w_n = w_n + alpha_trans * mt_n * frac
    return w_e, w_n, r_km, rmw_km

def blend_uv(holl_e, holl_n, era_e, era_n, r_km, rmw_km,
             r_inner_mult=1.0, r_outer_mult=5.0, r_outer_min_km=150.0):
    """Radial vector blend (vortex implant): weight -> 1 (Holland) in the core,
    -> 0 (ERA5) in the far field, smoothstep in between."""
    r_in = r_inner_mult * rmw_km
    r_out = max(r_outer_mult * rmw_km, r_outer_min_km)
    t = np.clip((np.asarray(r_km, float) - r_in) / max(r_out - r_in, 1e-6), 0, 1)
    w = 1.0 - (t * t * (3 - 2 * t))                # 1 at r_in, 0 at r_out
    be = w * holl_e + (1 - w) * era_e
    bn = w * holl_n + (1 - w) * era_n
    return be, bn, w

def uv_to_speed_dir(ue, vn):
    spd = np.hypot(ue, vn)
    drct = (np.degrees(np.arctan2(-ue, -vn))) % 360.0
    return spd, drct
# --- END PARAMETRIC VORTEX + BLEND --------------------------------------------


# --- DATA FETCHERS (need network / credentials) -------------------------------
def parse_date(date_str):
    date_str = date_str.strip()
    for fmt in ('%Y-%m-%d', '%Y%m%d'):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue
    raise ValueError(f"Date '{date_str}' does not match format YYYY-MM-DD or YYYYMMDD")

def fetch_iem_data(icao, dt_start, dt_end):
    import requests
    url = (f"https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?"
           f"station={icao}&data=drct&data=sknt&data=gust&"
           f"year1={dt_start.year}&month1={dt_start.month}&day1={dt_start.day}&"
           f"year2={dt_end.year}&month2={dt_end.month}&day2={dt_end.day}&"
           f"tz=Etc%2FUTC&format=onlycomma&latlon=no&missing=M&trace=T&direct=no")
    print("Fetching data from IEM ASOS Database...")
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    df = pd.read_csv(io.StringIO(response.text), na_values=['M'])
    return df.dropna(subset=['drct', 'sknt'])

def fetch_track(storm_name, year, basin='north_atlantic'):
    """Best-track (time, lat, lon, vmax kt) for a named storm via tropycal."""
    try:
        import tropycal.tracks as tracks
    except ImportError:
        raise RuntimeError("tropycal is required for model/blend sources: pip install tropycal")
    print(f"Loading {basin} best-track data (tropycal)...")
    bd = tracks.TrackDataset(basin=basin, include_btk=True)
    storm = bd.get_storm((storm_name.lower(), int(year)))
    sd = storm.to_dataframe() if hasattr(storm, 'to_dataframe') else pd.DataFrame(storm.dict)
    sd = sd.rename(columns={c: c.lower() for c in sd.columns})
    out = pd.DataFrame({
        'time': pd.to_datetime(sd['time'] if 'time' in sd else sd['date'], utc=True),
        'lat': sd['lat'].astype(float),
        'lon': sd['lon'].astype(float),
        'vmax': sd['vmax'].astype(float),
    })
    return out.dropna(subset=['lat', 'lon', 'vmax']).reset_index(drop=True)

def fetch_era5_point(lat, lon, dt_start, dt_end):
    """ERA5 10 m u/v sampled at a point. Needs a Copernicus CDS account + API key
    (~/.cdsapirc) and cdsapi + xarray installed. Returns (times, u_kt, v_kt)."""
    try:
        import cdsapi, xarray as xr
    except ImportError:
        raise RuntimeError("cdsapi and xarray are required for era5/blend: "
                           "pip install cdsapi xarray netcdf4")
    days = pd.date_range(dt_start, dt_end, freq='D')
    area = [lat + 0.75, lon - 0.75, lat - 0.75, lon + 0.75]  # N,W,S,E
    tmp = "era5_uv_tmp.nc"
    print("Requesting ERA5 from the Copernicus CDS (this can queue for minutes)...")
    cdsapi.Client().retrieve('reanalysis-era5-single-levels', {
        'product_type': 'reanalysis',
        'variable': ['10m_u_component_of_wind', '10m_v_component_of_wind'],
        'year': sorted({d.strftime('%Y') for d in days}),
        'month': sorted({d.strftime('%m') for d in days}),
        'day': sorted({d.strftime('%d') for d in days}),
        'time': [f'{h:02d}:00' for h in range(24)],
        'area': area, 'format': 'netcdf',
    }, tmp)
    ds = xr.open_dataset(tmp)
    pt = ds.interp(latitude=lat, longitude=lon)
    times = pd.to_datetime(pt['valid_time' if 'valid_time' in pt else 'time'].values, utc=True)
    u = np.asarray(pt['u10'].values, float) * KT_PER_MS
    v = np.asarray(pt['v10'].values, float) * KT_PER_MS
    ds.close()
    return times, u, v
# --- END DATA FETCHERS --------------------------------------------------------


def _airport_meta(icao):
    try:
        ap = airportsdata.load('icao').get(icao) if airportsdata else None
    except Exception:
        ap = None
    name = f"({ap['name']})" if ap else ""
    lat = float(ap['lat']) if ap else None
    lon = float(ap['lon']) if ap else None
    return name, lat, lon


# --- PUBLIC ENTRY POINTS ------------------------------------------------------
def create_windrose(icao, start_date, end_date, bin_width=3, wind='sustained'):
    """Observed ASOS rose (original behavior)."""
    try:
        icao = icao.upper()
        dt_start = parse_date(start_date); dt_end = parse_date(end_date)
        df = fetch_iem_data(icao, dt_start, dt_end)
        if df.empty:
            print("❌ No valid wind data found for this date range."); return

        calm_mask = df['sknt'] < 0.5
        calm_pct = (calm_mask.sum() / len(df)) * 100
        df_plot = df[~calm_mask].copy()

        has_gust = 'gust' in df_plot.columns
        if wind == 'gust' and has_gust:
            g = df_plot['gust']; keep = g.notna() & (g >= 0.5)
            df_plot = df_plot[keep]; speeds = df_plot['gust'].values; field_label = 'gust'
        elif wind == 'peak' and has_gust:
            g = df_plot['gust']; speeds = g.where(g.notna(), df_plot['sknt']).values
            field_label = 'peak gust'
        else:
            if wind in ('gust', 'peak') and not has_gust:
                print("⚠  No gust column returned by IEM; falling back to sustained wind.")
            speeds = df_plot['sknt'].values; field_label = 'sustained'
        dirs = df_plot['drct'].values

        name, _, _ = _airport_meta(icao)
        render_windrose(speeds, dirs, icao=icao, full_name=name,
                        clean_start=dt_start.strftime('%Y%m%d'),
                        clean_end=dt_end.strftime('%Y%m%d'),
                        field_label=field_label, calm_pct=calm_pct,
                        total_counts=len(df), bin_width=bin_width)
    except Exception as e:
        print(f"❌ Error execution sequence failed: {e}")
        traceback.print_exc(file=sys.stdout)


def create_windrose_modeled(icao, start_date, end_date, storm_name, storm_year,
                            source='blend', basin='north_atlantic',
                            rmw_nm=12.0, holland_b=1.3, dt_min=30,
                            lat=None, lon=None, bin_width=3):
    """Modelled rose from best-track (Holland), ERA5, or a radial blend."""
    try:
        icao = icao.upper()
        dt_start = parse_date(start_date); dt_end = parse_date(end_date)
        name, alat, alon = _airport_meta(icao)
        lat = alat if lat is None else lat
        lon = alon if lon is None else lon
        if lat is None or lon is None:
            print("❌ No coordinates for this ICAO; pass --lat/--lon."); return

        trk = fetch_track(storm_name, storm_year, basin=basin)
        t0 = pd.Timestamp(dt_start, tz='UTC'); t1 = pd.Timestamp(dt_end, tz='UTC')
        # Common time grid, clipped to where the track is defined (no extrapolation)
        lo = max(t0, trk['time'].min()); hi = min(t1, trk['time'].max())
        if hi <= lo:
            print("❌ Requested window does not overlap the storm track."); return
        grid = pd.date_range(lo, hi, freq=f'{int(dt_min)}min', tz='UTC')

        te, ge = _epoch(trk['time']), _epoch(grid)
        clat = np.interp(ge, te, trk['lat'].to_numpy())
        clon = np.interp(ge, te, trk['lon'].to_numpy())
        vmax = np.interp(ge, te, trk['vmax'].to_numpy())

        he, hn, r_km, rmw_km = holland_point_uv(grid, clat, clon, vmax, lat, lon,
                                                rmw_nm=rmw_nm, B=holland_b)

        ee = en = None
        if source in ('era5', 'blend'):
            et, eu, ev = fetch_era5_point(lat, lon, dt_start, dt_end)
            ee = np.interp(ge, _epoch(et), eu)
            en = np.interp(ge, _epoch(et), ev)

        if source == 'model':
            ue, vn = he, hn
            field_label = 'modeled (Holland)'
            tag = "SYNTHETIC — Holland parametric vortex (best track), not observations"
            suffix = "_model"
        elif source == 'era5':
            ue, vn = ee, en
            field_label = 'reanalysis (ERA5)'
            tag = "SYNTHETIC — ERA5 reanalysis (~31 km), core under-resolved"
            suffix = "_era5"
        else:  # blend
            ue, vn, _ = blend_uv(he, hn, ee, en, r_km, rmw_km)
            field_label = 'blended (Holland⊕ERA5)'
            tag = "SYNTHETIC — ERA5 outer field + Holland core (radial vector blend)"
            suffix = "_blend"

        speeds, dirs = uv_to_speed_dir(ue, vn)
        calm_pct = float((speeds < 0.5).mean() * 100.0)

        # Honest footer for a modelled product: this is a sampled parametric field,
        # not observed calm frequency. Report sampling + closest approach + min wind,
        # and flag a genuine eye passage (centre tracks over the point -> near calm).
        r_min = float(np.min(r_km))
        v_min = float(np.min(speeds))
        eye = (r_min <= rmw_km) and (v_min < 5.0)
        footer = (f"Modeled · {len(speeds)} samples @ {int(dt_min)}-min · "
                  f"closest pass {r_min:.0f} km · min {v_min:.0f} kt"
                  + (" · EYE PASSAGE" if eye else ""))

        render_windrose(speeds, dirs, icao=icao, full_name=name,
                        clean_start=dt_start.strftime('%Y%m%d'),
                        clean_end=dt_end.strftime('%Y%m%d'),
                        field_label=field_label, calm_pct=calm_pct,
                        total_counts=len(speeds), bin_width=bin_width,
                        source_tag=tag, footer_text=footer,
                        file_suffix=suffix)
    except Exception as e:
        print(f"❌ Error execution sequence failed: {e}")
        traceback.print_exc(file=sys.stdout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FrostByte Wind Rose Generator")
    parser.add_argument("icao", type=str, help="ICAO Airport Code (e.g., MKJS)")
    parser.add_argument("start_date", type=str, help="Start Date (YYYY-MM-DD)")
    parser.add_argument("end_date", type=str, help="End Date (YYYY-MM-DD)")
    parser.add_argument("--source", choices=["asos", "model", "era5", "blend"],
                        default="asos",
                        help="asos=observed METAR (default); model=Holland vortex "
                             "from best track; era5=reanalysis; blend=ERA5 outer + "
                             "Holland core.")
    parser.add_argument("--bin-width", type=int, default=3,
                        help="Speed bin width in knots (default 3).")
    parser.add_argument("--wind", choices=["sustained", "gust", "peak"],
                        default="sustained",
                        help="ASOS only: which wind field to plot.")
    # Modelled-source options
    parser.add_argument("--storm", type=str, default=None, help="Storm name (e.g. melissa)")
    parser.add_argument("--storm-year", type=int, default=None, help="Storm season year")
    parser.add_argument("--basin", type=str, default="north_atlantic",
                        help="tropycal basin (default north_atlantic)")
    parser.add_argument("--rmw", type=float, default=12.0,
                        help="Radius of max wind in nautical miles (default 12).")
    parser.add_argument("--holland-b", type=float, default=1.3,
                        help="Holland B peakedness parameter (1.0-2.5, default 1.3).")
    parser.add_argument("--dt-min", type=int, default=30,
                        help="Synthetic sampling step in minutes (default 30).")
    parser.add_argument("--lat", type=float, default=None, help="Override point latitude")
    parser.add_argument("--lon", type=float, default=None, help="Override point longitude")

    args = parser.parse_args()
    if args.source == "asos":
        create_windrose(args.icao, args.start_date, args.end_date,
                        bin_width=args.bin_width, wind=args.wind)
    else:
        if not args.storm or not args.storm_year:
            parser.error("--storm and --storm-year are required for model/era5/blend sources")
        create_windrose_modeled(args.icao, args.start_date, args.end_date,
                                args.storm, args.storm_year, source=args.source,
                                basin=args.basin, rmw_nm=args.rmw,
                                holland_b=args.holland_b, dt_min=args.dt_min,
                                lat=args.lat, lon=args.lon, bin_width=args.bin_width)
