#!/usr/bin/env python3
"""boxology_origin.py — AIR-MASS ORIGIN: where this air came from, in boxes.

WHAT THIS CHART IS, and why it is this chart and not the obvious one. The
obvious product to build on fb_boxology is a forecast: take the advection rate,
run it forward, draw where the 540 line went. boxology_verify.py measured that
and it loses to persistence at every lead -- about two thirds of any advective
signal is canceled by adiabatic cooling from the ascent the warm advection
itself forces, so a kinematic forecast comes out three times too strong. That
product is not built here and should not be.

What the SAME measurement found the technique is genuinely good at is
TRANSPORT. Against the model's own full-wind layer-mean advection the boxology
correlates at +0.93, off two contour families and no wind field at all. So this
chart answers the question the identity can actually answer:

    for the air standing over you now -- where was it N hours ago, and how
    many thickness contours did the flow drag it across to get here?

That count is the chart's unit. One house interval (6 dam) is 2.96 K of
layer-mean temperature, and because the isobars ARE the geostrophic
streamlines, every number on this map can be checked by hand: follow the drawn
trajectory upstream along its isobar channel and count the thickness lines it
crosses. A forecaster can audit any parcel on the chart with a pencil, which is
the whole reason to draw this instead of a model's temperature tendency field.

HOW TO READ IT.
  * The FILL is the airmass field the parcels are moving through -- 1000-500 hPa
    thickness, muted on purpose so it stays background.
  * The BOXES are fb_boxology's own shading: the instantaneous rate, red warm,
    blue cold, deeper as a box tightens. This is the pointwise diagnostic the
    trajectories integrate.
  * The TRAILS are the back-trajectories, drawn from where the air was to where
    it is, cased in white so they read over anything. Their color is the box
    count, and the strongest few carry it as a number.
  * The HATCHED ground is where the technique declined: the premise failed
    somewhere along that air's path -- too near the equator, too sharply
    curved, or too high -- so nothing is claimed there. fb_boxology fades
    rather than guessing, and a trajectory inherits that rule from the worst
    ground its air came over ("no number in fades", Evan, 2026-09-16).

WHAT IT IS NOT. Not a forecast. The parcel's thickness is NOT conserved -- two
thirds of what the flow does to it gets undone by the vertical motion the flow
itself forces -- so a box count is a measurement of how hard the wind is
working on the airmass, not a prediction of the temperature at the arrival
point. The caption says so on every render, because this is exactly the chart
somebody would otherwise read as a forecast.

    python boxology_origin.py                       # CONUS, 12 h back
    python boxology_origin.py --window europe --hours 24
    python boxology_origin.py --window pacific --stride 10 --min-boxes 0.5
"""
import argparse
import logging
import os
import sys
from datetime import datetime, timezone

import numpy as np
from scipy.ndimage import gaussian_filter

log = logging.getLogger("boxology_origin")

# Map windows. Like boxology_verify's, the FETCH box is much wider than the
# drawn one: a 24-hour trajectory at 30 m/s reaches back 2,600 km, and a chart
# whose data stops at its own frame would withhold its entire upwind margin as
# "air came from off the chart" -- which is true of the data and false of the
# atmosphere. The parcels are seeded inside the drawn box and traced out into
# the margin.
# NO WINDOW MAY CROSS THE ANTIMERIDIAN. fb_gfsbox.fetch clamps its subset box
# to +/-180 (`min(180.0, lon1 + pad)`), so a window asking for 110..240 is
# silently handed 110..180 -- and this product would then draw a frame whose
# eastern half had no data behind it, with every parcel there withheld as "air
# came from off the chart" and nothing anywhere saying the fetch had been cut.
# The west Pacific window is therefore an east-hemisphere box, not a
# dateline-straddling one. test_boxology_origin pins this.
WINDOWS = {
    'conus': {'fetch': (-170.0, -40.0, 12.0, 72.0),
              'draw': (-126.0, -66.0, 23.0, 52.0)},
    'europe': {'fetch': (-70.0, 60.0, 20.0, 75.0),
               'draw': (-13.0, 33.0, 34.0, 63.0)},
    'wpac': {'fetch': (78.0, 180.0, 12.0, 72.0),
             'draw': (122.0, 174.0, 22.0, 52.0)},
    'atlantic': {'fetch': (-120.0, 30.0, 10.0, 72.0),
                 'draw': (-80.0, -10.0, 24.0, 58.0)},
}

# The upwind margin a window has to leave, in degrees of longitude: a 24-hour
# trajectory at 30 m/s reaches back about 2,600 km, which is 26 degrees at
# 45 N. A window whose fetch box hugs its drawn box withholds its whole
# upwind edge instead of tracing into it.
MIN_UPWIND_DEG = 26.0

# How far past the drawn frame the H/L hunt is allowed to look. Enough for
# the prominence rim of a center sitting just inside the frame to be
# measured against real ground rather than against the crop's own edge.
HL_CROP_PAD = 6.0

# The chart's own reading of the two plotted fields, matched to the house
# thickness chart so the boxes here are the boxes there.
THK_SIGMA = 1.5          # fb_meso_global.build_thickness_tile's smoothing
MSLP_SIGMA = 3.0         # what draw_isobars smooths before it draws

# Trail styling. The casing is what lets a trail cross a dark fill, a bright
# box and a white isobar and stay one line.
TRAIL_LW = 3.2
CASE_LW = 5.4
CASE_COLOR = '#0A141D'
ORIGIN_MS = 4.2          # the dot on the upstream end: "the air started here"
LABEL_TOP = 12           # how many parcels carry their number
LABEL_MIN_SEP = 0.055    # ...and how far apart, as a fraction of the
                         # frame, before one is dropped as a collision
ARROW_TOP = 40           # how many carry an arrowhead

# The trail color scale, in BOXES. Symmetric, and deliberately fb_boxology's
# own red and blue so the chart speaks one color language -- but run through
# white in the middle rather than through the thickness ramp's yellows, so a
# trail is never the same color as the fill it is crossing.
BOX_SPAN = 2.5


def _signed_lon(lon):
    """A fetched longitude axis in SIGNED degrees, still monotonic.

    fb_gfsbox hands back a monotonic axis, but not one convention: the CONUS
    window comes home as 190..320 and the west Pacific one as 78..180. Every
    consumer here that does plain numeric arithmetic on longitude then quietly
    behaves differently per window -- which is exactly how the H/L stamps came
    to work over the Pacific and silently stamp nothing at all over CONUS,
    because fb_pressure_centers compares each candidate against the frame with
    `extent[0] <= lon <= extent[1]` and every candidate was at 228..300 while
    the frame was -126..-66. No exception, no warning, just a chart with no
    pressure centers on it.

    Folding at 180 keeps the axis monotonic for any window that does not cross
    the antimeridian, and WINDOWS forbids one that does (see above), so a
    non-monotonic result means someone added a window the rest of this file
    cannot serve. That raises rather than rendering something plausible.
    """
    lon = np.where(np.asarray(lon, dtype='float64') > 180.0,
                   np.asarray(lon, dtype='float64') - 360.0, lon)
    if not np.all(np.diff(lon) > 0):
        raise ValueError("boxology_origin: this window's longitude axis is not "
                         "monotonic in signed degrees -- it crosses the "
                         "antimeridian, which fb_gfsbox cannot subset anyway")
    return lon


def _fields(box):
    """(lon2d, lat2d, mslp_hpa, thk_dam) from one fetched GFS box."""
    lon, lat = _signed_lon(box['lon']), np.asarray(box['lat'])
    lon2d, lat2d = np.meshgrid(lon, lat)
    thk = gaussian_filter((np.asarray(box['z500']) - np.asarray(box['z1000']))
                          / 10.0, sigma=THK_SIGMA)
    mslp = 1000.0 + np.asarray(box['z1000']) / 8.0
    return lon2d, lat2d, mslp, thk


def _inside(lon2d, lat2d, draw, pad=0.0):
    lo0, lo1, la0, la1 = draw
    lon = np.mod(lon2d - lo0 + pad, 360.0) + lo0 - pad
    return ((lon >= lo0 - pad) & (lon <= lo1 + pad)
            & (lat2d >= la0 - pad) & (lat2d <= la1 + pad))


def _crop(lon2d, lat2d, draw, pad=0.0):
    """Row/column slices covering `draw` plus `pad` degrees, on a regular mesh.

    Cheaper and safer than a boolean mask: the callers that need this hand the
    result to helpers that want a 2-D grid back, and a boolean index would
    flatten it.
    """
    lo0, lo1, la0, la1 = draw
    lon = np.mod(np.asarray(lon2d)[0, :] - lo0 + 180.0, 360.0) - 180.0 + lo0
    lat = np.asarray(lat2d)[:, 0]
    ci = np.nonzero((lon >= lo0 - pad) & (lon <= lo1 + pad))[0]
    ri = np.nonzero((lat >= la0 - pad) & (lat <= la1 + pad))[0]
    if ci.size < 3 or ri.size < 3:          # degenerate: hand back the lot
        return (slice(None), slice(None))
    return (slice(int(ri[0]), int(ri[-1]) + 1),
            slice(int(ci[0]), int(ci[-1]) + 1))


def _trail_cmap():
    import matplotlib.colors as mcolors
    import fb_boxology as bx
    return mcolors.LinearSegmentedColormap.from_list(
        'boxology_trail', [bx.COLD_COLOR, '#BFD4E8', '#FFFFFF', '#F5D0C4',
                           bx.WARM_COLOR])


def render(window='conus', hours=12.0, stride=None, min_boxes=0.35,
           out_dir=None, dpi=200):
    """Build the chart. Returns the saved path."""
    import matplotlib
    matplotlib.use('Agg')
    import cartopy.crs as ccrs
    import matplotlib.colors as mcolors
    import matplotlib.lines as mlines
    import matplotlib.patches as mpatches
    import matplotlib.patheffects as pe
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    import fb_boxfcst as bf
    import fb_boxology as bx
    import fb_gfsbox as gb
    import fb_paths
    import weather_maps as wm

    win = WINDOWS[window]
    fetch, draw = win['fetch'], win['draw']
    fields = [gb.isobaric('z500', 'HGT', 'gh', 500),
              gb.isobaric('z1000', 'HGT', 'gh', 1000)]
    box = gb.fetch(fetch, fields, f'boxorigin_{window}', fhr=0, pad=0.0)
    if box is None:
        raise SystemExit("boxology_origin: GFS analysis unavailable; "
                         "try again shortly.")
    lon2d, lat2d, mslp, thk = _fields(box)
    cycle = box['cycle']
    log.info("boxology origin: GFS %s, grid %s, %.0f h back",
             cycle.strftime('%Y-%m-%d %HZ'), thk.shape, hours)

    # The terrain taper off the same ETOPO cache the house charts use; a None
    # (offline, NCEI down) skips the taper, never the chart.
    elev_m = bx.sample_dem(lon2d, lat2d)

    # The mesh-wide pass, for the hatching: where did the technique decline?
    fc = bf.advance(lon2d, lat2d, mslp, thk, hours, mslp_sigma=MSLP_SIGMA,
                    thk_sigma=0.0, elev_m=elev_m)
    # ...and the drawable parcels. The lattice is sized to the DRAWN box, not
    # the fetch box, so the chart carries a readable number of trails whatever
    # window it is pointed at.
    if stride is None:
        inside_cols = max(int(_inside(lon2d, lat2d, draw)[lat2d.shape[0] // 2, :]
                              .sum()), 1)
        stride = int(np.clip(round(inside_cols / 26.0), 4, 40))
    trails = bf.trajectories(lon2d, lat2d, mslp, thk, hours, stride=stride,
                             min_boxes=min_boxes, mslp_sigma=MSLP_SIGMA,
                             thk_sigma=0.0, elev_m=elev_m)
    # Only the parcels that ARRIVE inside the frame; one seeded out in the
    # fetch margin is a trail with no arrival anybody can see.
    lo0, lo1, la0, la1 = draw
    def _in(t):
        x = ((t['lon'][-1] - lo0 + 180.0) % 360.0) - 180.0 + lo0
        return lo0 <= x <= lo1 and la0 <= t['lat'][-1] <= la1
    trails = [t for t in trails if _in(t)]
    log.info("boxology origin: %d trails at stride %d (>= %.2f boxes)",
             len(trails), stride, min_boxes)

    # ---- the chart
    wm.EXTENT = list(draw)
    fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
    # A taller bottom margin than the house _open_chart rect: add_clean_colorbar
    # pins itself at y=0.095 and draw_key_band stacks above it, so a map whose
    # frame reaches to 0.16 gets its own Gulf coast covered by its own legend.
    ax = fig.add_axes([0.08, 0.245, 0.86, 0.665], projection=ccrs.PlateCarree())
    ax.set_extent(draw, crs=ccrs.PlateCarree())
    wm.draw_geo_cyan(ax)
    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE
    tray = wm.add_map_glass_tray(fig, ax)
    pc = ccrs.PlateCarree()

    # 1. The airmass field the parcels move through. MUTED -- it is the
    #    background here, not the subject, and the trails have to win.
    cm = plt.get_cmap('RdYlBu_r')
    norm = mcolors.TwoSlopeNorm(vmin=474.0, vcenter=540.0, vmax=600.0)
    fill = ax.pcolormesh(lon2d, lat2d, np.ma.masked_invalid(thk), cmap=cm,
                         norm=norm, alpha=0.30, shading='auto', zorder=1.2,
                         transform=pc)

    # 2. fb_boxology's own boxes: the instantaneous rate the trails integrate.
    #    Same call the thickness chart makes, so these are the same boxes.
    try:
        bx.shade_boxes(ax, lon2d, lat2d, mslp, thk, elev_m=elev_m,
                       transform=pc, alpha_scale=0.85)
    except Exception as e:                                     # noqa: BLE001
        log.warning("boxology origin: box shading skipped (%s)", e)

    # 3. Where the technique declined, hatched. Drawn UNDER the trails: a
    #    trail is never inside it (trajectories() drops withheld parcels), so
    #    the hatch is there to explain the empty ground, not to cover a line.
    held = (fc['status'] != bf.STATUS_OK).astype('float64')
    if held.any():
        # One sparse direction at hairline weight. A cross-hatch here covered
        # half the continent: fb_boxology's curvature taper fades every region
        # of weak wiggly MSLP, which is most of a summer chart, and the hatch
        # has to be legible as "nothing claimed" without competing with the
        # data that IS claimed.
        matplotlib.rcParams['hatch.color'] = '#8794A6'
        matplotlib.rcParams['hatch.linewidth'] = 0.35
        ax.contourf(lon2d, lat2d, held, levels=[0.5, 1.5], colors='none',
                    hatches=['///'], zorder=1.25, transform=pc)

    # 4. The two contour families the boxes are cut from -- the isobars the
    #    trails run down, and the thickness lines they cross.
    wm.draw_isobars(ax, lon2d, lat2d, mslp, np.arange(940, 1081, 4),
                    fmt='%d mb')
    for lv, color, lw in (([528], '#B84DFF', 1.8), ([540], '#2E7DFF', 2.2),
                          ([570], '#FF8C1A', 1.8)):
        cs = ax.contour(lon2d, lat2d, thk, levels=lv, colors=color,
                        linewidths=lw, linestyles='dashed', zorder=2.2,
                        transform=pc)
        ax.clabel(cs, fmt='%d', inline=True, inline_spacing=2,
                  fontsize=wm.CONTOUR_LABEL_FS)

    # 5. H/L on the pressure centers. Two reasons beyond the house look.
    #
    #    They ANCHOR THE FLOW: this chart's whole claim is that the isobars are
    #    the streamlines the trails run down, and an unlabelled isobar field
    #    leaves the reader to work out which way around each closed contour the
    #    air is going. A stamped L is the one label that makes a curling trail
    #    self-evident instead of decorative.
    #
    #    And they EXPLAIN THE HATCHING, which is the part worth having. The
    #    curvature taper fades the boxology wherever the flow is too sharply
    #    curved for the geostrophic premise, so the holes in this chart sit
    #    around tight centers -- and with nothing stamped in them a hole is a
    #    mystery. With an L in it, it reads as the statement it is: the
    #    technique declines around a tight low, on purpose.
    #
    #    Stamped from THIS chart's own MSLP rather than from the WPC feed: the
    #    chart should label the field it actually drew its boxes from, not a
    #    different analysis of a different field. From the drawn frame's
    #    extent, not the wide fetch box, or every threshold in there scales
    #    off a 130-degree span and the hunt ranges over ground nobody can see.
    #    CROPPED to the frame before it is handed over, not merely framed by
    #    `extent`. mark_pressure_centers sizes its prominence threshold from
    #    the RANGE of the field it is given -- and this product's grid is the
    #    wide fetch box, whose range here is 47 hPa of Pacific and Atlantic
    #    storms against the drawn frame's own 20. That pinned the threshold at
    #    its 2 hPa cap and stamped nothing at all on a CONUS chart that plainly
    #    had centers on it, while the same call over the Pacific found three.
    hl_at = []
    try:
        import fb_pressure_centers as fpc
        sub = _crop(lon2d, lat2d, draw, pad=HL_CROP_PAD)
        fpc.mark_pressure_centers(ax, lon2d[sub], lat2d[sub], mslp[sub],
                                  extent=list(draw), value=True, zorder=16.0,
                                  on_place=hl_at.extend)
    except Exception as e:                                     # noqa: BLE001
        log.warning("boxology origin: pressure centers skipped (%s)", e)

    # 6. THE TRAILS. Two LineCollections rather than a plot call per parcel:
    #    the casing underneath, the box-colored line on top.
    tcmap, tnorm = _trail_cmap(), mcolors.Normalize(-BOX_SPAN, BOX_SPAN)
    if trails:
        segs = [np.column_stack([t['lon'], t['lat']]) for t in trails]
        vals = np.array([t['boxes'] for t in trails])
        ax.add_collection(LineCollection(
            segs, colors=CASE_COLOR, linewidths=CASE_LW, zorder=2.55,
            capstyle='round', transform=pc))
        ax.add_collection(LineCollection(
            segs, array=vals, cmap=tcmap, norm=tnorm, linewidths=TRAIL_LW,
            zorder=2.6, capstyle='round', transform=pc))
        # The upstream end, so "where the air came from" is a place and not
        # just a direction.
        ax.scatter([s[0, 0] for s in segs], [s[0, 1] for s in segs],
                   s=ORIGIN_MS ** 2, c=vals, cmap=tcmap, norm=tnorm,
                   edgecolors=CASE_COLOR, linewidths=0.7, zorder=2.65,
                   transform=pc)
        # Arrowheads on the strongest, so the direction of travel is
        # unambiguous without one on every parcel.
        _mpl_tr = pc._as_mpl_transform(ax)
        for t in sorted(trails, key=lambda t: -abs(t['boxes']))[:ARROW_TOP]:
            if t['lon'].size < 3:
                continue
            ax.annotate('', xy=(t['lon'][-1], t['lat'][-1]),
                        xytext=(t['lon'][-3], t['lat'][-3]),
                        xycoords=_mpl_tr, textcoords=_mpl_tr, zorder=2.7,
                        arrowprops=dict(arrowstyle='-|>', mutation_scale=13,
                                        color=tcmap(tnorm(t['boxes'])),
                                        lw=0.9, ec=CASE_COLOR))
        # THE NUMBER, on the strongest few: the hand-auditable payoff. Count
        # the thickness lines the drawn trail crosses and you get this back.
        #
        # Strongest-first with a spacing floor, because the strongest parcels
        # are the ones that CLUSTER -- they all sit in the same baroclinic zone
        # -- and taking the top fourteen by magnitude alone stacked fourteen
        # numbers along one latitude line, unreadable and hiding the trails
        # underneath them. A dropped label costs nothing; the trail is still
        # drawn and still colored.
        span = max(draw[1] - draw[0], draw[3] - draw[2])
        floor = LABEL_MIN_SEP * span
        # Seeded with the H/L positions, so a box number dodges a pressure
        # stamp the same way it dodges another box number. mark_pressure_centers
        # hands them over through on_place for exactly this -- the regional
        # engine feeds the same list to its city-name placer.
        # The H/L seed the KEEP-OUT list but must not spend the label BUDGET:
        # counting them against LABEL_TOP let nine pressure stamps starve the
        # chart down to three box numbers, which are the thing the product
        # exists to show.
        placed = list(hl_at)
        drawn = 0
        for t in sorted(trails, key=lambda t: -abs(t['boxes'])):
            if drawn >= LABEL_TOP:
                break
            x, y = float(t['lon'][-1]), float(t['lat'][-1])
            if any((x - px) ** 2 + (y - py) ** 2 < floor ** 2
                   for px, py in placed):
                continue
            placed.append((x, y))
            drawn += 1
            ax.text(t['lon'][-1], t['lat'][-1], f"{t['boxes']:+.1f}",
                    fontsize=8.5, fontweight='bold', color='white',
                    ha='center', va='bottom', zorder=2.8, transform=pc,
                    path_effects=[pe.withStroke(linewidth=2.6,
                                                foreground=CASE_COLOR)])

    # ---- furniture
    made = datetime.now(timezone.utc)
    title = (f"AIR-MASS ORIGIN — {int(round(abs(hours)))}-H BOXOLOGY "
             f"TRAJECTORIES ({window.upper()})")
    wm.draw_glass_map_header(fig, title,
                             "analysis " + cycle.strftime('%d %B %Y %H:%MZ'),
                             x0=0.08, width=0.86, tray=tray,
                             badge_text="FROSTBYTE", ax=ax)

    handles = [
        mlines.Line2D([], [], color='white', lw=2.4,
                      label='MSLP (mb) — the streamline the air runs down',
                      path_effects=[pe.Stroke(linewidth=4.2, foreground='black'),
                                    pe.Normal()]),
        mlines.Line2D([], [], color=bx.WARM_COLOR, lw=2.8,
                      label='trail: warmer air arriving (boxes +)'),
        mlines.Line2D([], [], color=bx.COLD_COLOR, lw=2.8,
                      label='trail: colder air arriving (boxes −)'),
        mlines.Line2D([], [], color='#8794A6', lw=1.2, ls='-',
                      label='hatched: premise failed on this air’s path'),
        mpatches.Patch(facecolor='#C98A62', edgecolor='none', alpha=0.6,
                       label='fill: 1000-500 hPa thickness — the airmass itself'),
    ]
    try:
        handles += bx.key_handles(n=2)
    except Exception as e:                                     # noqa: BLE001
        log.warning("boxology origin: box key skipped (%s)", e)
    wm.draw_key_band(fig, ax, handles,
                     f"TRANSPORT, NOT A FORECAST \u2014 1 box = "
                     f"{bx.DEF_DTHK_DAM:.0f} dam = "
                     f"{bx.DEF_DTHK_DAM * bf.K_PER_DAM:.2f} K of layer-mean "
                     f"temperature, and the flow also forces the ascent that "
                     f"cancels about two thirds of it",
                     fontsize=9, rows=2)

    # The colorbar carries the BOX COUNT, not the fill. The fill is background
    # -- named in the key band -- and the boxes are what the chart is for; a
    # colorbar for the thing that is only context would be a chart explaining
    # its own wallpaper.
    import matplotlib.cm as mcm
    sm = mcm.ScalarMappable(norm=tnorm, cmap=tcmap)
    sm.set_array(np.array([-BOX_SPAN, BOX_SPAN]))
    wm.add_clean_colorbar(
        fig, ax, sm,
        f'Thickness intervals the flow carried this air across in '
        f'{int(round(abs(hours)))} h  (boxes; 1 box = '
        f'{bx.DEF_DTHK_DAM * bf.K_PER_DAM:.2f} K)',
        ticks=[-3, -2, -1, 0, 1, 2, 3])
    _ = fill

    out_dir = out_dir or fb_paths.output_dir('boxology_origin')
    os.makedirs(out_dir, exist_ok=True)
    fn = wm.sector_filename(
        f"boxology_origin_{window}_{int(round(abs(hours))):02d}h_"
        f"{cycle.strftime('%Y%m%d_%H%MZ')}.png")
    path = os.path.join(out_dir, fn)
    fig.savefig(path, dpi=dpi, facecolor=wm.FIG_BG_COLOR)
    plt.close(fig)
    log.info("✅ Saved: %s  (made %s)", path, made.strftime('%H:%M:%SZ'))
    return path


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--window', default='conus', choices=sorted(WINDOWS))
    p.add_argument('--hours', type=float, default=12.0,
                   help="how far back to trace the air (default 12)")
    p.add_argument('--stride', type=int, default=None,
                   help="lattice spacing in grid cells (default: ~26 trails wide)")
    p.add_argument('--min-boxes', type=float, default=0.35,
                   help="drop parcels that barely crossed the thickness field")
    p.add_argument('--out', default=None, help="output directory override")
    p.add_argument('--dpi', type=int, default=200)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    return render(a.window, a.hours, a.stride, a.min_boxes, a.out, a.dpi)


if __name__ == "__main__":
    main()
