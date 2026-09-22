"""Shared helpers for the tropical basin scripts (Atlantic / E-Pac / W-Pac).

`marine_key_messages_ATL/EPAC/WPAC` in tropical_atl.py, tropical_epac.py and
tropical_wpac.py are near-identical twins; these three helpers used to be copied
verbatim into all three. They are hoisted here so a tweak is one edit, not three.
`graticule_lon_locator` rides along for the same reason: the storm charts and
the marine charts in all three files draw the same graticule.

Design notes:
  * The three basin scripts are standalone (each defines its own `get_category_color`,
    `pe_stroke`, category thresholds), so the drawing helpers take those as parameters
    rather than importing them -- each basin keeps using its own.
  * The track drawers return an (legend_handle, legend_label) tuple (or None) instead of
    mutating a handles/labels list, so the caller stays in control of legend order.
  * `category_legend_entries` returns handles/labels the caller appends, for the same reason
    -- the category block belongs at the BOTTOM of the map key, after the hazard layers.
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

import math

import numpy as np
import cartopy.crs as ccrs
import matplotlib.ticker as mticker
from matplotlib.lines import Line2D


# Saffir-Simpson bands (the W-Pac reads them as the JTWC-equivalent classes), in exactly the
# colors `get_category_color` fills the forecast fix dots with. The wind ranges are spelled
# out so the key carries the classification itself, not just a color -- same block the track
# maps already carry in their legends (`cat_legend_items` in the basin scripts).
CATEGORY_HEADER = 'Tropical Cyclone Category (fix dots)'
CATEGORY_BANDS = [
    ('TD (<34 kt)', '#00BFFF', '^'),
    ('TS (34–63 kt)', '#00FA9A', 'o'),
    ('Cat 1 (64–82 kt)', '#FFD700', 'o'),
    ('Cat 2 (83–95 kt)', '#FFA500', 'o'),
    ('Cat 3 (96–112 kt)', '#FF4500', 'o'),
    ('Cat 4 (113–136 kt)', '#DA70D6', 'o'),
    ('Cat 5 (≥137 kt)', '#000000', 'o'),
]


def category_legend_entries():
    """Category section for the marine map key: a header row followed by one swatch per
    Saffir-Simpson band, so the forecast track's colored fix dots can be read as intensity.
    Returns (handles, labels) for the caller to extend its own lists with -- the section is
    unconditional (unlike the hazard layers, the color scale applies whatever drew)."""
    handles = [Line2D([0], [0], linestyle='None', marker='None', color='none')]
    labels = [CATEGORY_HEADER]
    for label, color, marker in CATEGORY_BANDS:
        # The black-filled Cat-5 swatch needs a light edge to read on the dark legend panel.
        edge = 'white' if str(color).lower() in ('#000000', '#000', 'black', 'k') else 'black'
        handles.append(Line2D([0], [0], marker=marker, color='w', markerfacecolor=color,
                              markeredgecolor=edge, markersize=8, linestyle='None'))
        labels.append(label)
    return handles, labels


def style_category_header(legend, accent):
    """Tint the category section's header row in the panel accent so it reads as a heading
    rather than as another map layer. Call AFTER the caller's blanket white-text pass."""
    if legend is None:
        return
    for txt in legend.get_texts():
        if txt.get_text() == CATEGORY_HEADER:
            txt.set_color(accent)
            txt.set_fontweight('bold')


def graticule_lon_locator(lon0, lon1, target=11):
    """Meridian locator for a chart window spanning `lon0..lon1` -- the RAW
    window, which on an antimeridian-crossing frame runs past +/-180 (the
    W-Pac's 96..183.5, a C-Pac cone's -198..-160).

    Cartopy's default LongitudeLocator reads a dateline-recentred window as
    nearly the whole globe and hands back a meridian every 20-30 deg:
    Lowell's (CP, Sep 2026) cone drew ONE labelled line, at 180, across a
    39-deg frame. Fixed ticks in true longitude survive the recentring (the
    Gridliner transforms each into the map's own frame and labels it E/W
    itself), so: the smallest ladder step that stays within `target`
    meridians, wrapped into the -180..180 tick space. Latitude is left on
    the default locator -- its 5-deg rhythm on the storm frames is the
    density these meridians are being matched to, and since the frames run
    about twice as wide as they are tall, matching that rhythm takes about
    twice the parallel count: `target` 11 holds the 5-deg step out to a
    55-deg window (Lowell's advisory-41 refit came out 45.1 deg wide, and a
    budget of 9 dropped it to the 10-deg rung -- four meridians against
    five parallels)."""
    lo, hi = float(lon0), float(lon1)
    if hi < lo:
        lo, hi = hi, lo
    span = hi - lo
    step = next((s for s in (1, 2, 5, 10, 20) if span / s <= target), 30)
    ticks = []
    v = math.ceil(lo / step) * step
    while v <= hi + 1e-9:
        ticks.append(((v + 180.0) % 360.0) - 180.0)
        v += step
    # +180 and -180 wrap to the same meridian; nothing else can repeat
    # inside a sub-360 window.
    return mticker.FixedLocator(sorted(set(ticks)))


def light_up_land_under(ax, geom, color, transform, zorder, reach=0.35,
                        max_area=0.005):
    """The land a breakpoint-LINE watch/warning actually warns, drawn so the
    segment stops reading as a bar over open water.

    NHC's wwlin ships a Hurricane Watch over the Northwestern Hawaiian
    Islands as a straight segment between two breakpoints -- no coastline
    out there to drape on, so it renders as a featureless block. The detail
    that exists is UNDER it: buffer the segment by `reach` degrees and
    fill every ISLET inside the capsule in the product color. Only specks
    light up (`max_area` in square degrees, ~60 km^2): anything bigger has a
    real coast and, for US products, a zone fill already carrying the color.
    Returns the number of islets drawn; 0 on any failure -- the caller keeps
    the plain segment either way."""
    try:
        import cartopy.io.shapereader as shpreader
        cap = geom.buffer(float(reach))
        env = cap.envelope
        lit = []
        for name in ("minor_islands", "land"):
            try:
                shp = shpreader.natural_earth(resolution="10m",
                                              category="physical", name=name)
                for g in shpreader.Reader(shp).geometries():
                    try:
                        if (g.area <= max_area and g.envelope.intersects(env)
                                and g.intersects(cap)):
                            lit.append(g)
                    except Exception:
                        continue
            except Exception:
                continue
        if lit:
            ax.add_geometries(lit, transform, facecolor=color,
                              edgecolor="black", linewidth=0.6, alpha=0.9,
                              zorder=zorder + 0.01)
        return len(lit)
    except Exception:
        return 0


def frame_marine_window(obs_lons, obs_lats, fc_lons, fc_lats,
                        base_ext, lon_clamp, lat_clamp, obs_tail=5):
    """Frame the marine map on WHERE THE STORM IS AND WHERE IT IS GOING -- the current fix and
    the official forecast track -- rather than on its whole life history. Only the last
    `obs_tail` observed fixes (~24 h at 6-hourly b-deck spacing) are bound, so recent motion
    still frames but a storm that crossed 40 deg of ocean since genesis no longer forces the
    full-AOR box and shrinks the part a mariner is planning around to a corner of the chart.
    The older observed track still DRAWS; it simply runs off the edge instead of setting it.

    Pads for the wind-radii / seas hazards, holds a minimum size so a slow/stationary storm
    keeps geographic context, locks to `base_ext`'s aspect ratio (so the figure + right-hand
    panel geometry is unchanged), and slides -- never squashes -- the box back inside
    `lon_clamp`/`lat_clamp` (the wave field is a plain lon/lat slice that cannot wrap).
    Returns `base_ext` unchanged on empty input or any failure."""
    base = list(base_ext)
    try:
        aspect = (base[1] - base[0]) / (base[3] - base[2])          # width / height
        # Tail slice, not the full history. `obs_tail=None` restores whole-track framing.
        n = None if obs_tail is None else max(1, int(obs_tail))
        ox = list(obs_lons)[-n:] if n else list(obs_lons)
        oy = list(obs_lats)[-n:] if n else list(obs_lats)
        xs = [float(v) for v in ox + list(fc_lons) if np.isfinite(float(v))]
        ys = [float(v) for v in oy + list(fc_lats) if np.isfinite(float(v))]
        if not xs or not ys:
            return base
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        # Pad for the wind-radii / seas hazards and general breathing room (fraction + floor).
        px = max(4.0, 0.30 * (x1 - x0))
        py = max(3.0, 0.30 * (y1 - y0))
        x0 -= px; x1 += px; y0 -= py; y1 += py
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        # Floor: never zoom tighter than this so a near-stationary storm still gets context.
        w = max(x1 - x0, 22.0)
        h = max(y1 - y0, 14.0)
        # Lock to the AOR box aspect so panel geometry stays put, then never exceed the AOR
        # box itself (a long multi-day track just draws the full AOR). Capping both dims to
        # the base box -- which already has the target aspect -- preserves that aspect.
        if w / h > aspect: h = w / aspect
        else:              w = h * aspect
        w = min(w, base[1] - base[0])
        h = min(h, base[3] - base[2])
        x0, x1 = cx - w / 2.0, cx + w / 2.0
        y0, y1 = cy - h / 2.0, cy + h / 2.0
        # Slide (don't squash) back inside the basin's data footprint.
        lo_x, hi_x = lon_clamp
        lo_y, hi_y = lat_clamp
        if x0 < lo_x: x1 += lo_x - x0; x0 = lo_x
        if x1 > hi_x: x0 -= x1 - hi_x; x1 = hi_x
        if y0 < lo_y: y1 += lo_y - y0; y0 = lo_y
        if y1 > hi_y: y0 -= y1 - hi_y; y1 = hi_y
        ext = [max(x0, lo_x), min(x1, hi_x), max(y0, lo_y), min(y1, hi_y)]
        print(f"[DEBUG] Marine window framed on storm path: "
              f"lon {ext[0]:.1f}..{ext[1]:.1f}, lat {ext[2]:.1f}..{ext[3]:.1f}")
        return ext
    except Exception as _fe:
        print(f"[DEBUG] Marine auto-frame failed ({type(_fe).__name__}); using full AOR box.")
        return list(base_ext)


def draw_observed_track(ax, obs_lons, obs_lats, pe_stroke):
    """Past track in the shear close-up's faint grey-dotted style, so it reads clearly apart
    from the white forecast centerline. Returns (handle, label) or None when there is no
    multi-point observed track to draw."""
    if obs_lons is None or obs_lats is None or len(obs_lats) <= 1:
        return None
    ax.plot(obs_lons, obs_lats, color='#D0D0D0', linewidth=1.6, linestyle=(0, (1, 1.5)),
            alpha=0.85, path_effects=pe_stroke, transform=ccrs.PlateCarree(), zorder=5)
    return (Line2D([0], [0], color='#D0D0D0', linewidth=1.6, linestyle=(0, (1, 1.5)),
                   path_effects=pe_stroke),
            'Observed Track')


def draw_forecast_track(ax, fc_lons, fc_lats, official_forecast, current_winds_kt,
                        get_category_color, pe_stroke, agency_tag):
    """Forecast track in the house "shear close-up" style: a white centerline with
    category-colored fix dots at each tau, so the forecast intensity trend reads straight off
    the marker colours. vmax is pulled from `official_forecast['vmax']` with a length-guarded
    fallback to the current wind. Returns (handle, label). The colour helper and stroke are
    passed in so each basin uses its own. Call only when a forecast exists."""
    fx = np.asarray(fc_lons, dtype=float)
    fy = np.asarray(fc_lats, dtype=float)
    try:
        fcv = np.asarray((official_forecast or {}).get('vmax', []), dtype=float)
    except Exception:
        fcv = np.array([], dtype=float)
    if fcv.shape[0] != fx.shape[0]:
        fcv = np.full(fx.shape[0], float(current_winds_kt))
    good = np.isfinite(fx) & np.isfinite(fy)
    if good.sum() >= 2:
        ax.plot(fx[good], fy[good], color='white', linewidth=2.4, alpha=0.95,
                path_effects=pe_stroke, transform=ccrs.PlateCarree(), zorder=5.3)
    for xi, yi, vi in zip(fx, fy, fcv):
        if not (np.isfinite(xi) and np.isfinite(yi)):
            continue
        col, _ = get_category_color(vi if np.isfinite(vi) else float(current_winds_kt))
        ax.scatter(xi, yi, s=48, color=col, edgecolors='black', linewidths=0.9,
                   transform=ccrs.PlateCarree(), zorder=5.6)
    leg_col, _ = get_category_color(float(current_winds_kt))
    handle = Line2D([0], [0], color='white', linewidth=2.4, marker='o',
                    markerfacecolor=leg_col, markeredgecolor='black', markersize=8,
                    path_effects=pe_stroke)
    return (handle, f'Forecast Track ({agency_tag} official)')
