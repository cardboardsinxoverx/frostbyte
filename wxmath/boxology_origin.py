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

That count is the chart's unit, and it has a name: a BOLUS, the fixed amount of
airmass change one box delivers (fb_boxfcst.BOLUS_NAME -- the box is the
geometry, the bolus is the quantum inside it, and keeping them apart is the
technique's own central claim). One bolus on the house 6 dam ladder is 2.96 K
of layer-mean temperature, and because the isobars ARE the geostrophic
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
import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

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

# How far an air-mass code must stay from a stamped LOW, as a fraction of the
# frame. A low is where air masses converge, so there is no single one to name
# there; see the keep-out in render() for the whole argument. Highs are NOT
# excluded -- a high is an air mass.
LOW_KEEPOUT_FRAC = 0.10

# THE CLASSIFICATION'S OWN LOOK-BACK, hours. The m/c prefix is a statement
# about where the air FORMED, so it needs a multi-day trajectory -- 12 hours
# reaches nowhere near a source region. 48 is the compromise: long enough to
# have left the continent (or not), short enough that a 48-hour reach-back
# still lands inside the fetch box from the middle of the drawn frame. It
# leans on the frozen-pattern assumption well past the 12 hours the box
# counts are verified over, and that is acceptable HERE and nowhere else on
# this chart, because the question is the coarse binary "ocean or continent"
# and a few hundred kilometres of path error rarely flips it.
CLASS_HOURS = 48.0

# Fraction of the look-back spent over water to earn the maritime prefix.
MARITIME_FRAC = 0.5

# ...and the fraction of the look-back that has to have actually been traced
# before the prefix is claimed at all. A parcel whose trajectory left the grid
# after six hours has not told us where its air formed.
CLASS_MIN_TRACED = 0.6

# An air mass is a SYNOPTIC object, so it is classified on a synoptic-scale
# field. Without this the open ocean -- one air mass -- came apart into three
# separately labelled bodies wherever the underlying field wobbled across a
# class edge (Evan, 2026-09-18: "those can't be separate air masses").
# 8 cells on a 0.25-degree grid is about 220 km.
# IN DEGREES, NOT CELLS, because "synoptic" is a distance and this renderer
# serves two grids now. Eight cells was 2.0 degrees on the globe's 0.25-degree
# mesh and 0.79 on the regional engine's ~0.1-degree RAP/NAM blend -- a quarter
# of the intended scale, which fragments air masses exactly the way the
# unsmoothed field did. MSLP_SIGMA above stays in CELLS on purpose: it is
# matched to what draw_isobars smooths before it draws, and fb_boxology's
# contract is to shade what is drawn.
CLASS_SIGMA_DEG = 2.0

# The classification trajectory runs on a COARSENED grid, at about this
# spacing in degrees. It costs nothing and it is most of the product's
# runtime: on a global 0.25-degree mesh the 48-hour pass takes 44.5 s at full
# resolution and 5.2 s at 0.5 -- 8.5x, because the grid quarters AND the
# substep count halves with it.
#
# Free because the answer is smoothed to CLASS_SIGMA_DEG afterwards anyway, so
# every detail finer than 2 degrees is discarded regardless; 0.5 still leaves
# four cells per sigma. 1.0 degree would be faster again (0.6 s) and is NOT
# used -- two cells per sigma is too few to resolve the smoothing that the
# whole classification then depends on.
#
# The DRAWN trails keep the full grid. Their bolus counts are the numbers on
# the chart and a coarsened trajectory would coarsen them.
CLASS_GRID_DEG = 0.5

# Minimum spacing between two air-mass codes, as a fraction of the frame, and
# how far inside the frame one has to sit. Belt and braces over the smoothing:
# the same rule fb_pressure_centers keeps for its own stamps (sep_deg,
# edge_deg), and for the same reason -- two labels touching read as one
# unreadable smear.
# A 3-character code at this size spans well under a degree on a 60-degree
# frame, so the floor only has to stop two labels touching -- and it was tuned
# when there was one label per BASIN, where 0.16 was reasonable. Per PATCH it
# was suppressing genuine neighbours, including the very partner that makes a
# modification visible: the mP off California and its mT six degrees south are
# one air mass, and the wide floor deleted the mT and with it the tie.
AM_SEP_FRAC = 0.07
AM_EDGE_FRAC = 0.035

# How far apart two patches may be and still be tied as one air mass, as a
# fraction of the frame. Steepest-ascent basins are mathematically "which high
# does this air drain to", and on a broad weak pattern one dominant maximum can
# capture half a hemisphere -- a basin reaching from California to Quebec is
# correct arithmetic and not one air mass. The tie asserts identity, so it gets
# a length it cannot credibly exceed; the patches stay separately labelled
# either way.
TIE_MAX_FRAC = 0.30
# ...and in DEGREES, whichever is shorter. Both this and SAME_HIGH_MAX_DEG
# below are the CONUS frame's own values (0.30 and 0.45 of its 58.5 degrees),
# because that is the frame the fractions were tuned on with Evan looking at
# the result. A fraction is the right unit inside that frame and its sector
# zooms, and the wrong one on a basin: "close enough to be one circulation" is
# a distance, and 0.45 of the Atlantic's 84 degrees tied the Great Lakes' cP
# to a high south of the Azores. The CONUS charts read the fraction exactly as
# they did; only a frame wider than CONUS meets the cap.
TIE_MAX_DEG = 17.6
# The air-mass code rides its high's H stamp AT THE HIP: this many points to
# the right of the stamp's center, clear of the widest H glyph the house
# charts draw (26 pt on the thickness chart).
HIP_DX_PT = 17.0
# Two off-chart highs closer than this are one high seen through two basins;
# they share a single H-over-u stamp.
GHOST_MERGE_DEG = 15.0
# How much of the frame an H-over-u keeps clear of every stamped H and of
# every other H-over-u. Evan, 2026-09-19, circling an H 1025 mP and the
# H-over-u of the cP air streaming around its east side: "two that cant co
# exist next to each other like that". Two H stamps a few degrees apart read
# as two highs, and that was one high with its air modifying. The circled pair
# stood 0.09 of the Atlantic frame apart; the Pacific H-over-u on the CONUS
# chart he approved stands 0.16 from Oregon's H 1024, and keeps its place.
GHOST_CLEAR_FRAC = 0.12
# An H standing on a cell the classifier declined takes the nearest classified
# cell's code, this far out at most; beyond it the H stays bare.
HIP_REACH_DEG = 3.0
# The HIGH-PRESSURE BUBBLE two H stamps must share to be one high: from
# standard atmospheric pressure up to a ceiling no sea-level analysis reaches
# outside a Siberian winter (the record is ~1084; 1060 keeps a bad grid point
# from joining anything).
HIGH_BUBBLE_HPA = (1013.25, 1060.0)
# ...and how far apart they may stand, as a fraction of the frame's span
# (capped in degrees on a frame wider than CONUS; see TIE_MAX_DEG).
SAME_HIGH_MAX_FRAC = 0.45
SAME_HIGH_MAX_DEG = 26.4

# The chart's own reading of the two plotted fields, matched to the house
# thickness chart so the boxes here are the boxes there.
THK_SIGMA = 1.5          # fb_meso_global.build_thickness_tile's smoothing
MSLP_SIGMA = 3.0         # what draw_isobars smooths before it draws

# ISOBAR INTERVAL, mb. Tighter than the house 4 mb (Evan, 2026-09-18): this
# chart is about the channels the air runs down, and halving the interval
# halves the channel width, which is the resolution the trails are read at.
#
# IT MUST BE PASSED TO THE BOX SHADING TOO. fb_boxology cuts its boxes against
# an isobar interval -- its whole premise is "shade what is drawn" -- so a
# chart drawing 2 mb while shading a 4 mb box grid would be shading boxes that
# are not on it. The rate itself is unchanged by the swap, which is the
# reciprocity the technique rests on: the quantum halves and the box area
# halves with it, so a given airmass gets cut into more, smaller boxes at the
# same K/day.
DP_HPA = 2.0

# THICKNESS CONTOUR INTERVAL, dam. The chart drew only the canonical trio
# (528 / 540 / 570) and nothing else, so on a September frame sitting at
# 555-590 dam exactly one line appeared (Evan, 2026-09-18: "I only see the 570
# line"). It now draws the whole family at this interval with the trio
# accented, the way the house thickness chart does.
#
# CHANGING IT CHANGES THE UNIT OF THE WHOLE CHART, which is why it is one
# constant and not three literals. A box IS one isobar interval by one
# thickness interval, so halving this halves the kelvin a box is worth
# (6 dam = 2.96 K; 3 dam = 1.48 K) and doubles every box count on the map.
# Everything downstream reads it from here -- the shading, the trajectories'
# box counts, the colour scale and the key's own sentence -- so a change stays
# consistent instead of leaving the legend describing a different chart.
DTHK_DAM = 6.0

# Trail styling. The casing is what lets a trail cross a dark fill, a bright
# box and a white isobar and stay one line.
TRAIL_LW = 3.2
CASE_LW = 5.4
CASE_COLOR = '#0A141D'
ORIGIN_MS = 4.2          # the dot on the upstream end: "the air started here"
LABEL_TOP = 12           # how many parcels carry their number
LABEL_MIN_SEP = 0.055    # ...and how far apart, as a fraction of the
                         # frame, before one is dropped as a collision
# ARROWHEADS ON EVERY TRAIL, and big enough to read without leaning in
# (Evan, 2026-09-18). They were on the strongest 40 at mutation_scale 13,
# which meant half the trails had no direction on them at all and the ones
# that did were the size of the line they sat on -- so the chart's single most
# important fact, which way the air is going, took squinting. A couple of
# hundred annotations is nothing next to the LineCollections underneath them.
ARROW_TOP = 400
ARROW_SCALE = 19.0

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


def sigma_cells(lat2d, degrees):
    """A smoothing length in DEGREES, as the cell count this grid needs.

    The renderer serves two meshes now -- the globe's 0.25 degrees and the
    regional engine's ~0.1 -- so a sigma fixed in cells is a different
    physical scale on each. Read off the latitude axis, which is uniform in
    degrees on every mesh this file accepts.
    """
    la = np.asarray(lat2d, dtype='float64')[:, 0]
    step = abs(float(np.mean(np.diff(la)))) if la.size > 1 else 0.25
    return max(1.0, float(degrees) / max(step, 1e-6))


def _dtheta(box, sigma_cells):
    """Potential temperature at 2 m minus at 850 mb, K, or None.

    Positive means the surface is buoyantly warmer than the air above it: the
    layer is being heated from below, which is the whole content of the k
    suffix. Optional like every other layer -- a fetch without these fields
    drops the suffix, never the chart.
    """
    try:
        import fb_airmass as _am
        t2m = np.asarray(box['t2m'], dtype='float64')
        t850 = np.asarray(box['t850'], dtype='float64')
        sp = np.asarray(box['sp'], dtype='float64') / 100.0      # Pa -> hPa
    except (KeyError, TypeError):
        return None
    if not (np.isfinite(t2m).any() and np.isfinite(t850).any()):
        return None
    return gaussian_filter(_am.theta(t2m, sp) - _am.theta(t850, 850.0),
                           sigma=sigma_cells)


def _fetch_fields(fetch, window, cycle=None):
    """The standalone path's own data: one GFS analysis box, as chart fields.

    Split out of render() so the engine caller can hand its own grids in
    through ``fields=`` and reach the same drawing code -- see render's
    docstring on why there is one renderer and not two.
    """
    import fb_gfsbox as gb
    flds = [gb.isobaric('z500', 'HGT', 'gh', 500),
            gb.isobaric('z1000', 'HGT', 'gh', 1000),
            # the k/w suffix: the air mass's own temperature against the
            # surface it stands on, in potential temperature. 't2m' and 'sp'
            # carry GRIB short names of their own, so requesting TMP at two
            # levels cannot collide the way a bare surface 't' would with
            # the 850 one.
            gb.isobaric('t850', 'TMP', 't', 850),
            gb.Field('t2m', 'TMP', '2_m_above_ground', 't2m'),
            gb.Field('sp', 'PRES', 'surface', 'sp')]
    box = gb.fetch(fetch, flds, f'boxorigin_{window}', fhr=0, pad=0.0,
                   cycle=cycle)
    if box is None:
        raise SystemExit("boxology_origin: GFS analysis unavailable; "
                         "try again shortly.")
    lon2d, lat2d, mslp, thk = _fields(box)
    log.info("boxology origin: GFS %s, grid %s",
             box['cycle'].strftime('%Y-%m-%d %HZ'), thk.shape)
    return lon2d, lat2d, mslp, thk, box['cycle'], box


# ---------------------------------------------------------------------------
# THE UPWIND MARGIN FOR A CHART WHOSE OWN DATA STOPS AT ITS FRAME
# ---------------------------------------------------------------------------
# How far past the chart's own grid its DISAGREEMENT with the margin is
# carried before the margin is plain GFS again, degrees.
#
# The chart's fields rule inside its grid, whole. Outside, the margin is GFS
# plus what the chart and GFS disagreed by at the nearest point of the seam,
# tapered to nothing over this distance. So the two meet with no step at all,
# and what they disagree by is spent over two thousand kilometres.
#
# IT WAS A TWO-DEGREE RAMP INSIDE THE FRAME, and that drew the "erroneous
# advection lines ... at the edges of the map" Evan reported (2026-09-19, an
# ECMWF F288 CONUS frame). At day twelve ECMWF and GFS differed by 22-25 hPa
# along the Canadian border, and a ramp that short made of it a cliff, 1025 to
# 1003 hPa between 48 and 50.5 N. A cliff in MSLP is a geostrophic jet along
# the seam -- 63 m/s at the 95th percentile against 27 in the interior -- and
# every parcel arriving near that edge was swept two thousand kilometres
# along it, with a bolus count read off the matching cliff in the thickness.
# Invisible on a GFS chart, whose margin is the same run; present on every
# other model's, and worse with lead.
MARGIN_RELAX_DEG = 20.0
# Along the seam the disagreement has the chart's own fine grain in it, and
# carried straight outward that grain becomes stripes -- a wind of its own,
# across them. It is smoothed to this scale, eased in over the same distance
# so the field is still continuous AT the seam.
MARGIN_GRAIN_DEG = 2.0

# How many GFS cycles wide_fields() will walk back for the margin before it
# gives up. Each step back is the SAME valid time off an older run (cycle - 6,
# hour + 6), never the same hour of an older run, which would be a field six
# hours away from the chart it is the margin of.
MARGIN_CYCLES_BACK = 3

# The GFS ladder on the grib filter: hourly to here, three-hourly beyond, and
# nothing past GFS_LAST_HOUR.
GFS_HOURLY_TO = 120
GFS_LAST_HOUR = 384


def _nearest_posted_valid(now=None):
    """The valid time an OCONUS adapter's "analysis" is actually drawn at.

    Those charts ask THREDDS for the newest GFS run with no time at all, and
    NCSS answers with the step NEAREST THE CLOCK -- F006 of the 00Z run at
    06:40Z, not the 00Z analysis. The run's steps near the present are
    three-hourly, so that is the nearest three-hourly synoptic time to now.
    """
    now = now or datetime.now(timezone.utc)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day + timedelta(
        hours=3 * int(round((now - day).total_seconds() / 10800.0)))


def _margin_runs(valid, fhr, newest, back=MARGIN_CYCLES_BACK):
    """[(cycle, forecast hour)] to ask GFS for a field valid at ``valid``,
    best first.

    The best is the chart's OWN run (``valid - fhr``) whenever that is a GFS
    cycle the server can have: a forecast fan is one run, and a margin off a
    newer run than the frame it surrounds would be two forecasts on one chart.
    It is never newer than ``newest`` -- an analysis chart knows its valid
    time but not which run drew it -- and a chart off an hourly-cycled model
    (HRRR's 13Z) folds down to the GFS cycle under it.
    """
    start = min(valid - timedelta(hours=max(0, int(fhr or 0))), newest)
    start = start.replace(hour=(start.hour // 6) * 6, minute=0, second=0,
                          microsecond=0)
    out = []
    for k in range(max(1, int(back))):
        cyc = start - timedelta(hours=6 * k)
        hour = int(round((valid - cyc).total_seconds() / 3600.0))
        if hour < 0 or hour > GFS_LAST_HOUR:
            continue
        if hour > GFS_HOURLY_TO and hour % 3:
            continue
        out.append((cyc, hour))
    return out


def _anchor_margin(lon2d, lat2d, wide, chart_lon, chart_lat, chart_field,
                   relax=MARGIN_RELAX_DEG, grain=MARGIN_GRAIN_DEG, seam=None):
    """``wide`` with the chart's own field inside the chart's grid, and the
    margin ANCHORED to it outside: GFS plus the disagreement at the nearest
    point of the seam, tapered to nothing over ``relax`` degrees.

    Where the chart has no value (or any neighbor of the sample has none) the
    margin's stands, and the seam runs around the hole: a hole in a blend
    must not become a hole in the wind. ``seam``, a list, is handed the
    largest disagreement found along the seam, for the log.
    """
    from scipy.interpolate import RegularGridInterpolator
    from scipy.ndimage import binary_dilation, distance_transform_edt

    lon_c = np.asarray(chart_lon, dtype='float64')[0, :]
    lat_c = np.asarray(chart_lat, dtype='float64')[:, 0]
    fld = np.asarray(np.ma.filled(np.ma.asarray(chart_field, dtype='float64'),
                                  np.nan))
    if lat_c.size > 1 and lat_c[0] > lat_c[-1]:
        lat_c, fld = lat_c[::-1], fld[::-1]
    # In the CHART's numbering: a blend pads its grid half a degree, so the
    # west Pacific's runs to 180.5 while the margin's axis stops short of 180.
    lon_w = np.mod(np.asarray(lon2d, dtype='float64') - lon_c[0], 360.0) \
        + lon_c[0]
    lat_w = np.asarray(lat2d, dtype='float64')
    out = np.array(wide, dtype='float64', copy=True)
    box = ((lon_w >= lon_c[0]) & (lon_w <= lon_c[-1])
           & (lat_w >= lat_c[0]) & (lat_w <= lat_c[-1]))
    if not box.any():
        return out
    fin = np.isfinite(fld)
    pts = np.column_stack([lat_w[box], lon_w[box]])
    val = RegularGridInterpolator((lat_c, lon_c), np.where(fin, fld, 0.0),
                                  bounds_error=False, fill_value=0.0)(pts)
    ok = RegularGridInterpolator((lat_c, lon_c), fin.astype('float64'),
                                 bounds_error=False, fill_value=0.0)(pts)
    inside = np.zeros(out.shape, dtype=bool)
    inside[box] = ok > 0.999
    if not inside.any():
        return out
    chart_on = np.zeros(out.shape, dtype='float64')
    chart_on[box] = val
    differ = np.where(inside, chart_on - out, 0.0)
    if seam is not None:
        rim = inside & binary_dilation(~inside)
        seam.append(float(np.max(np.abs(differ[rim]))) if rim.any() else 0.0)

    # Every outside node takes the disagreement at the NEAREST inside one...
    cells, (jn, in_) = distance_transform_edt(~inside, return_indices=True)
    step = abs(float(lat_w[1, 0] - lat_w[0, 0])) if lat_w.shape[0] > 1 else 0.25
    away = cells * step                                   # degrees, near enough
    carried = differ[jn, in_]
    # ...with the seam's fine grain taken out of it, more with distance...
    if grain and grain > 0:
        smooth = gaussian_filter(carried, sigma=max(1.0, grain / step))
        ease = np.clip(away / float(grain), 0.0, 1.0)
        carried = (1.0 - ease) * carried + ease * smooth
    # ...and tapered off, a half cosine: no step at the seam, none at the end.
    taper = 0.5 * (1.0 + np.cos(np.pi * np.clip(away / float(relax), 0.0, 1.0)))
    return np.where(inside, chart_on, out + carried * taper)


def wide_fields(draw, chart=None, *, valid=None, fhr=0, pad=30.0,
                now=None, fetch=None):
    """(lon2d, lat2d, mslp, thk) on the WIDE box an engine chart's origin
    layers need, for a chart whose own data stops at its frame.

    WHO NEEDS THIS: every engine chart. A regional adapter and forecast_maps
    fetch a FIXED box around their own frame (their fetchers take a level,
    not an extent), so a wider blend there is a wide grid with nothing new in
    it and every parcel near the upwind edge withheld as "air came from off
    the chart"; and the CONUS analysis, which could widen its blend, was
    widening it over ocean RAP does not cover. So a chart keeps its own blend
    for everything it always drew, and the margin comes from here: the GFS
    run valid at the same hour, on its native quarter-degree mesh -- the
    chart's models inside the frame and GFS on the edges, which is how the
    Global Analysis globe is composed, and why this costs a fan seconds a
    frame where the wide 0.1-degree blend cost the CONUS analysis minutes.

    THE TRAILS STILL FOLLOW THE ISOBARS THAT ARE DRAWN. ``chart`` is the
    chart's own (grid_x, grid_y, mslp, thk); it rules inside its own grid,
    whole, and the margin is anchored to it at the seam (see _anchor_margin
    and MARGIN_RELAX_DEG), so a trail crossing the frame rides the chart's
    field and only its far end, out past the frame, rides GFS's. For a GFS
    chart the two are the same run and there is nothing to anchor; for an
    ECMWF frame at day six they are not, and a trail computed off GFS alone
    would cut across ECMWF's drawn isobars -- on the one chart whose whole
    claim is that the isobars ARE the streamlines.

    ``valid`` is the chart's valid time and ``fhr`` its forecast hour (so the
    margin comes off the chart's own run when it can; see _margin_runs).
    ``valid=None`` is an adapter's analysis, whose fields are the newest run's
    step nearest the clock (see _nearest_posted_valid). ``fetch`` swaps
    fb_gfsbox.fetch out, for tests.

    Raises RuntimeError when no run has the margin; the caller drops the
    layers and says why, and the chart goes out without them.
    """
    import fb_gfsbox as gb

    w, e, s, n = (float(v) for v in draw)
    window = (max(-180.0, w - pad), min(180.0, e + pad),
              max(-85.0, s - pad), min(85.0, n + pad))
    now = now or datetime.now(timezone.utc)
    if valid is None:
        valid = _nearest_posted_valid(now)
    elif valid.tzinfo is None:
        valid = valid.replace(tzinfo=timezone.utc)
    valid = valid.replace(minute=0, second=0, microsecond=0)

    flds = [gb.isobaric('z500', 'HGT', 'gh', 500),
            gb.isobaric('z1000', 'HGT', 'gh', 1000)]
    # The cache keys on the tag and not the extent (see fb_gfsbox.fetch), so
    # the window is IN the tag: two regions must not hand each other's ocean.
    tag = "thkmargin_" + "_".join(f"{v:.0f}" for v in window)
    fetch = fetch or gb.fetch
    box = None
    for cyc, hour in _margin_runs(valid, fhr, gb.GFS.newest_cycle(now)):
        box = fetch(window, flds, tag, fhr=hour, pad=0.0, cycle=cyc,
                    cycles_back=1, quiet=True)
        if box is not None:
            log.info("boxology origin: upwind margin from GFS %s F%03d "
                     "(valid %s), window %s",
                     cyc.strftime('%Y-%m-%d %HZ'), hour,
                     valid.strftime('%d %b %HZ'),
                     [round(v, 1) for v in window])
            break
    if box is None:
        raise RuntimeError(
            f"no GFS run has the upwind margin valid {valid:%d %b %HZ} yet")

    lon2d, lat2d, mslp, thk = _fields(box)
    if chart is not None:
        gx, gy, c_mslp, c_thk = chart
        seam = []
        mslp = _anchor_margin(lon2d, lat2d, mslp, gx, gy, c_mslp, seam=seam)
        thk = _anchor_margin(lon2d, lat2d, thk, gx, gy, c_thk)
        # Said, because it is the number that decides how much of an edge
        # parcel's path is this chart's model and how much is GFS's guess.
        log.info("boxology origin: chart and margin differ by up to %.1f hPa "
                 "at the seam, relaxed over %.0f deg",
                 seam[0] if seam else 0.0, MARGIN_RELAX_DEG)
    return lon2d, lat2d, mslp, thk


def classify_grid(lon2d, lat2d, mslp_hpa, thk_dam, water, *,
                  hours=None, mslp_sigma=None, log_to=None):
    """Bergeron codes on this mesh, m/c from a long back-trajectory.

    Shared by the flat chart and the globe tile builder, which otherwise each
    kept their own copy of the same four steps -- and a second copy of the m/c
    derivation is the last thing this product needs, given how many attempts
    it took to get right (see fb_airmass's docstring).

    Returns (codes, class_sigma_cells). ``water`` is the land/sea mask.
    """
    import fb_airmass as am
    import fb_boxfcst as bf
    from scipy.ndimage import map_coordinates

    hours = CLASS_HOURS if hours is None else hours
    mslp_sigma = MSLP_SIGMA if mslp_sigma is None else mslp_sigma
    lat2d = np.asarray(lat2d, dtype='float64')
    step = abs(float(np.mean(np.diff(lat2d[:, 0])))) if lat2d.shape[0] > 1 else 0.25
    k = max(1, int(round(CLASS_GRID_DEG / max(step, 1e-6))))
    sl = (slice(None, None, k), slice(None, None, k))
    if log_to:
        log_to("air-mass prefix: %.0f h look-back on a %.2f-deg grid "
               "(%d of %d nodes)", hours, step * k,
               int(np.asarray(thk_dam)[sl].size), int(np.asarray(thk_dam).size))

    cl = bf.advance(lon2d[sl], lat2d[sl], np.asarray(mslp_hpa)[sl],
                    np.asarray(thk_dam)[sl], hours, mslp_sigma=mslp_sigma,
                    thk_sigma=0.0, elev_m=None,
                    along=np.asarray(water, dtype='float64')[sl])
    coarse = np.where(cl['along_frac'] >= CLASS_MIN_TRACED,
                      cl['along_mean'], np.nan)
    if k > 1:
        # Back onto the full mesh. Linear is plenty against a 2-degree smooth,
        # and the NaNs (parcels that could not be traced far enough) are put
        # back by their own nearest-neighbour pass so an untraceable region
        # does not acquire a prefix by interpolation.
        rows = np.arange(lat2d.shape[0]) / k
        cols = np.arange(lat2d.shape[1]) / k
        rr, cc = np.meshgrid(rows, cols, indexing='ij')
        filled = map_coordinates(np.nan_to_num(coarse, nan=0.5),
                                 np.stack([rr, cc]), order=1, mode='nearest')
        good = map_coordinates(np.isfinite(coarse).astype('float64'),
                               np.stack([rr, cc]), order=0, mode='nearest')
        wfrac = np.where(good > 0.5, filled, np.nan)
    else:
        wfrac = coarse

    sig = sigma_cells(lat2d, CLASS_SIGMA_DEG)
    thk_s = gaussian_filter(np.asarray(thk_dam, dtype='float64'), sigma=sig)
    w_s = np.where(np.isfinite(wfrac),
                   gaussian_filter(np.nan_to_num(wfrac, nan=0.5), sigma=sig),
                   np.nan)
    codes = am.classify_history(thk_s, w_s, lat=lat2d,
                                maritime_frac=MARITIME_FRAC)
    return codes, sig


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


def _code_at(codes, lon2d, lat2d, lon, lat):
    """The air-mass code at one (lon, lat), nearest node.

    NEAREST, not interpolated: a class is a label, and the average of cP and
    mT is not an air mass.
    """
    lo = np.asarray(lon2d)[0, :]
    la = np.asarray(lat2d)[:, 0]
    x = ((float(lon) - lo[0] + 180.0) % 360.0) - 180.0 + lo[0]
    i = int(np.clip(np.argmin(np.abs(lo - x)), 0, lo.size - 1))
    j = int(np.clip(np.argmin(np.abs(la - float(lat))), 0, la.size - 1))
    return str(codes[j, i])


def _trail_cmap():
    import matplotlib.colors as mcolors
    import fb_boxology as bx
    return mcolors.LinearSegmentedColormap.from_list(
        'boxology_trail', [bx.COLD_COLOR, '#BFD4E8', '#FFFFFF', '#F5D0C4',
                           bx.WARM_COLOR])


def clear_city_labels(ax, keep, pad_px=4.0, stamps=None):
    """Get the city names out from under `keep` (the air-mass codes and the
    H-over-u stamps). Returns (flipped, hidden).

    The house city names are FIXED: each reads rightward off its dot and
    nothing about the placer knows what a later layer will print. A code that
    rides a high's hip has no choice of position either -- so the name gives
    way: it swings to the dot's other flank, and if that lands on a code too,
    or off the map, it is hidden and the dot stays. (Evan, 2026-09-18, at "cT"
    printed across "Atlanta": "make the city labels avoid the codes".)

    ``stamps`` is [(lon, lat)] of the H/L already on the chart. A name is not
    moved for sitting near one -- that is how the house charts have always
    looked -- but it may not be FLIPPED ONTO one, which would be this pass
    making a new collision of its own.

    Only artists tagged sat.CITY_LABEL_GID are touched, and a chart with none
    (every standalone boxology_origin render) is a clean no-op.
    """
    try:
        import sat
        gid = sat.CITY_LABEL_GID
    except Exception:                                          # noqa: BLE001
        gid = 'fb-city-label'
    names = [t for t in ax.texts
             if t.get_gid() == gid and hasattr(t, '_fb_city_dot')]
    keep = [k for k in keep if k is not None]
    if not names or not keep:
        return (0, 0)
    # Settle the axes box first: a PlateCarree map shrinks to its aspect at
    # draw time, and extents measured before that are of a different map.
    try:
        ax.apply_aspect()
    except Exception:                                          # noqa: BLE001
        pass
    rend = ax.figure.canvas.get_renderer()
    boxes = []
    for k in keep:
        try:
            boxes.append(k.get_window_extent(rend).padded(pad_px))
        except Exception:                                      # noqa: BLE001
            continue
    frame = ax.get_window_extent(rend)
    # An H/L and the value under it, as a box around the stamp's point: the
    # glyph is 26 pt on the thickness chart, the value a line below it.
    from matplotlib.transforms import Bbox
    px = ax.figure.dpi / 72.0
    landing = list(boxes)
    for lon, lat in (stamps or []):
        try:
            sx, sy = ax.transData.transform((float(lon), float(lat)))
        except Exception:                                      # noqa: BLE001
            continue
        landing.append(Bbox.from_extents(sx - 16 * px, sy - 30 * px,
                                         sx + 16 * px, sy + 16 * px))

    def _hit(t, against=None):
        bb = t.get_window_extent(rend)
        return any(bb.overlaps(b) for b in (against or boxes)), bb

    flipped = hidden = 0
    for t in names:
        if not _hit(t)[0]:
            continue
        x, y = t.get_position()
        was = (x, t.get_ha())
        t.set_position((2.0 * t._fb_city_dot[0] - x, y))
        t.set_ha('right' if was[1] == 'left' else 'left')
        hit, bb = _hit(t, landing)
        if hit or bb.x0 < frame.x0 or bb.x1 > frame.x1:
            t.set_position((was[0], y))
            t.set_ha(was[1])
            t.set_visible(False)
            hidden += 1
        else:
            flipped += 1
    if flipped or hidden:
        log.info("boxology origin: %d city names flipped, %d hidden, clear "
                 "of the air-mass codes", flipped, hidden)
    return (flipped, hidden)


def layer_key_handles(air_masses=True):
    """Key entries for what draw_layers() puts on a chart, in one place so the
    standalone product and the thickness chart that carries the same layers
    cannot describe them differently."""
    import matplotlib.lines as mlines

    import fb_boxology as bx
    handles = [
        mlines.Line2D([], [], color=bx.WARM_COLOR, lw=2.8,
                      label='trail: warmer air arriving'),
        mlines.Line2D([], [], color=bx.COLD_COLOR, lw=2.8,
                      label='trail: colder air arriving'),
        mlines.Line2D([], [], color='#8794A6', lw=1.2, ls='-',
                      label='hatched: premise failed upstream'),
    ]
    if air_masses:
        handles.append(mlines.Line2D(
            [], [], color='#FFE9A8', lw=0, marker='s', ms=8,
            markeredgecolor=CASE_COLOR,
            label='gold + tie: one air mass, modifying across a coast'))
    return handles


def draw_layers(ax, lon2d, lat2d, mslp, thk, draw, *, hours=12.0, stride=None,
                min_boxes=0.35, air_masses=True, box=None, elev_m=None,
                hl_at=None, centers=None, iso_hpa=None):
    """AIR-MASS ORIGIN's own layers, onto somebody's axes: the hatching where
    the technique declined, one Bergeron code per air mass, the
    back-trajectories with their bolus counts, and the census.

    Split out of render() so the THICKNESS CHART can carry them (Evan,
    2026-09-18: "merge the thickness and air mass origin products" -- the
    same merge the globe had that morning, for the same reason: two nearly
    identical charts of one field, with and without an overlay). render()
    draws these through here too, so there is still one copy of the drawing.

    The grids are the WIDE ones (see WINDOWS); ``draw`` is the frame.
    ``hl_at`` is [(lon, lat)] of pressure stamps already on the chart, which
    the numbers dodge; ``centers`` is [{'kind', 'lon', 'lat'}], whose lows the
    air-mass codes keep clear of. ``box`` is the fetched fb_gfsbox box when
    there is one (it carries the k/w suffix's fields), else None.
    ``iso_hpa`` is the interval of the isobars the CALLER drew; accepted and
    unused since the same-high test moved from a drawn isobar to the
    high-pressure bubble (HIGH_BUBBLE_HPA).

    Returns {'trails', 'tally', 'cmap', 'norm'}.
    """
    import cartopy.crs as ccrs
    import matplotlib
    import matplotlib.colors as mcolors
    import matplotlib.patheffects as pe
    from matplotlib.collections import LineCollection

    import fb_airmass as am
    import fb_boxfcst as bf

    pc = ccrs.PlateCarree()
    draw = list(draw)
    hl_at = list(hl_at or [])
    centers = list(centers or [])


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
                             thk_sigma=0.0, elev_m=elev_m, dthk_dam=DTHK_DAM)
    # Only the parcels that ARRIVE inside the frame; one seeded out in the
    # fetch margin is a trail with no arrival anybody can see.
    lo0, lo1, la0, la1 = draw
    def _in(t):
        x = ((t['lon'][-1] - lo0 + 180.0) % 360.0) - 180.0 + lo0
        return lo0 <= x <= lo1 and la0 <= t['lat'][-1] <= la1
    trails = [t for t in trails if _in(t)]

    # THE AIR-MASS LABEL. Thermal off thickness (which IS the layer-mean
    # temperature) and moisture off lower-layer RH -- never off PWAT, which
    # would re-derive the thermal axis and call it moisture; fb_airmass's
    # docstring has the argument.
    #
    # ONE CODE PER AIR MASS, in the middle of it, the way a surface analysis
    # writes it (Evan, 2026-09-18). Labelling every trajectory scattered a
    # dozen copies of the same fact across one airstream.
    #
    # Classified from the air's OWN properties rather than from the geography
    # its trail starts in, because 12 hours does not reach a source region --
    # air masses take days to form.
    water = None if elev_m is None else (np.asarray(elev_m) <= 0.0)
    in_frame = _inside(lon2d, lat2d, draw)
    codes = tally = None
    if not air_masses:
        pass
    elif water is None:
        log.warning("boxology origin: no DEM, so no land/sea mask; "
                    "air-mass labels off")
    else:
        # THE m/c PREFIX, from a LONG back-trajectory's residence over water.
        #
        # This is the correction that mattered. The prefix was first read off
        # local relative humidity, which produced "mP" over the Dakotas and
        # "cT" over the Gulf -- geographically absurd, because m/c says where
        # the air FORMED and no local field can answer that (Evan,
        # 2026-09-18). Humidity at a point is what the air is like now; the
        # prefix is what it is, and only its history knows.
        #
        # The thermal letter stays on thickness, which needs no history: the
        # 1000-500 thickness IS the layer-mean temperature, so A/P/T is a
        # measurement rather than a proxy for one.
        codes, class_sigma = classify_grid(lon2d, lat2d, mslp, thk, water,
                                           log_to=log.info)
        dtheta = _dtheta(box, class_sigma)
        tally = am.tally(np.where(in_frame, codes, ''),
                         bf.cos_weights(lat2d) * in_frame)
        log.info("boxology origin: air masses in frame %s  "
                 "(m/c from a %.0f h look-back)",
                 ", ".join(f"{k} {100.0 * v:.0f}%" for k, v in
                           sorted(tally.items(), key=lambda kv: -kv[1])),
                 CLASS_HOURS)
    log.info("boxology origin: %d trails at stride %d (>= %.2f boxes)",
             len(trails), stride, min_boxes)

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

    # 6. ONE AIR-MASS CODE PER AIR MASS, in the middle of it.
    #
    #    NEVER BESIDE A LOW (Evan, 2026-09-18). A low is where air masses
    #    CONVERGE -- the occlusion is the one place on the map where cP, mP and
    #    mT all meet -- so there is no single air mass there to name, and a
    #    hand analyst writes the code out in the body of the air instead. A
    #    HIGH is the opposite and is not excluded: a high IS an air mass, the
    #    Bermuda high being mT made visible, so a code beside one is exactly
    #    right.
    #
    #    The keep-out has two parts, and the first is free. The label point has
    #    to stand on ground where the chart is still SPEAKING -- outside the
    #    hatching -- which already excludes tight lows, because fb_boxology's
    #    curvature taper fades them out for its own reasons. A confident label
    #    inside its own hatching would contradict the chart. The second part
    #    catches what the taper does not: a broad weak low never trips a
    #    Rossby-number threshold but is still no air mass, so every stamped L
    #    gets a radius of its own.
    if codes is not None:
        fspan = max(draw[1] - draw[0], draw[3] - draw[2])
        keep = LOW_KEEPOUT_FRAC * fspan
        # Inset from the frame, or a code lands half off the edge -- the same
        # reason fb_pressure_centers keeps its own edge_deg keep-out.
        ok = (_inside(lon2d, lat2d, draw, pad=-AM_EDGE_FRAC * fspan)
              & (fc['status'] == bf.STATUS_OK))
        for c in centers:
            if str(c.get('kind')) != 'L':
                continue
            dx = (np.mod(lon2d - float(c['lon']) + 180.0, 360.0) - 180.0) \
                * np.cos(np.radians(lat2d))
            ok &= (dx ** 2 + (lat2d - float(c['lat'])) ** 2) > keep ** 2
        masses = []
        # SEGMENTED BY CIRCULATION, not by code. One high is one air mass, and
        # its code is free to vary inside it -- which is what modification IS
        # (Evan, 2026-09-18: the cT over Texas and the mT over the Atlantic
        # "its the same high pressure"). Segmenting by code split the
        # subtropical ridge in two and labelled the halves as strangers.
        for reg in am.basin_airmasses(codes, mslp, water=water, within=ok,
                                      sigma=class_sigma):
            # WHICH WAY the air is crossing the coast, from the trails that
            # land in this region. A straddling region alone does not say
            # whether the air is arriving over water or leaving it, and the
            # arrow is meaningless without that -- so it comes from the
            # trajectories, and a region with no trails in it gets no arrow.
            # No orientation to compute: each flank is labelled with the code
            # that dominates its OWN ground, so a maritime code cannot land
            # over land. The two flanks of one basin are tied together below.
            reg['label'] = reg['code']
            # One suffix per body, from the mean over the part of it the
            # reader can see: the suffix is local, but the LABEL is the air
            # mass's, so a single cell's stability must not name the whole
            # air mass.
            reg['kw'] = ''
            if dtheta is not None:
                sel = reg['mask'] & in_frame & np.isfinite(dtheta)
                if sel.any():
                    reg['kw'] = str(am.stability_suffix(
                        np.array([float(np.mean(dtheta[sel]))]),
                        np.array([0.0]))[0])
            masses.append(reg)
        log.info("boxology origin: %d air-mass flanks, %d modifying across "
                 "a coast", len(masses),
                 sum(1 for r in masses if r.get('modifying')))
        # Belt and braces over the synoptic smoothing: two codes closer than
        # this read as one smear, and the bigger body wins because `masses` is
        # already sorted largest-first.
        # A modifying basin's two flanks joined by a thin line: they are ONE
        # air mass, part of it still over the continent and part already out
        # over the water, and the line is what says so. Deliberately without
        # an arrowhead -- a basin has no single direction of modification (see
        # fb_airmass.basin_airmasses), and a line that merely CONNECTS cannot
        # be read backwards the way an ordered pair of codes could.
        _by_basin = {}
        for reg in masses:
            _by_basin.setdefault(reg['basin'], []).append(reg)
        # WHERE A CODE GOES: ON ITS HIGH'S HIP (Evan, 2026-09-18). A high IS
        # an air mass, so the code is written against the H that owns it
        # rather than floating somewhere in the body of the air, where the
        # reader has to work out which high it answers to.
        #
        # The highs are the ones the chart ALREADY stamped. No stamp is added
        # for a maximum the finder declined ("there may be too many H stamps
        # ... go off of isobars"): membership is read off the pressure field
        # instead -- a patch belongs to the high its air walks uphill across
        # the isobars to, which is exactly what `basin` is.
        #
        # The invariant from basin_airmasses survives: the code beside an H is
        # the code of the patch the H itself stands in, so what is written at
        # a point is still the code AT that point.
        #
        # AND WHEN THE HIGH IS OFF THE CHART, its pressure is not ours to
        # print. That air mass gets a bare H with an italic u (unknown) under
        # it, once per high however many patches it owns, at the body of the
        # air where the label would have gone anyway.
        def _cell(lon, lat):
            jj = int(np.argmin(np.abs(lat2d[:, 0] - lat)))
            dl = np.mod(lon2d[0, :] - lon + 180.0, 360.0) - 180.0
            return jj, int(np.argmin(np.abs(dl)))

        def _framed(lon, lat):
            xx = ((lon - draw[0] + 180.0) % 360.0) - 180.0 + draw[0]
            return draw[0] <= xx <= draw[1] and draw[2] <= lat <= draw[3]

        # EVERY STAMPED HIGH CARRIES A CODE (Evan, 2026-09-18, at a chart
        # whose second and third H stood bare: "not all highs are marked with
        # an airmass"). One code per PATCH left every further H inside a big
        # patch unlabelled -- the cT over the South held a 1023 over Memphis
        # and a 1019 down by Tampico, and only one of them could have it.
        #
        # So the code is read where the H stands, straight off the classified
        # grid: that is the invariant in its plainest form, and it also
        # reaches an H in a patch too small for basin_airmasses to list. Where
        # the classifier declined at the H's own cell, the nearest classified
        # cell within HIP_REACH_DEG answers. Strongest first, so a patch's
        # tie line (below) runs from its dominant anticyclone.
        codes_a = np.asarray(codes)
        has = codes_a != ''
        dlat = abs(float(lat2d[1, 0] - lat2d[0, 0])) or 1.0
        reach = max(1, int(round(HIP_REACH_DEG / dlat)))

        def _code_near(hj, hi):
            if has[hj, hi]:
                return str(codes_a[hj, hi])
            j0, j1 = max(0, hj - reach), min(has.shape[0], hj + reach + 1)
            i0, i1 = max(0, hi - reach), min(has.shape[1], hi + reach + 1)
            jj, ii = np.nonzero(has[j0:j1, i0:i1])
            if not jj.size:
                return ''
            k = int(np.argmin((jj + j0 - hj) ** 2 + (ii + i0 - hi) ** 2))
            return str(codes_a[j0 + jj[k], i0 + ii[k]])

        hip = {}                       # id(region) -> its dominant H
        highs = []
        for c in centers:
            if str(c.get('kind')) != 'H':
                continue
            hx, hy = float(c['lon']), float(c['lat'])
            if not _framed(hx, hy):
                continue
            hj, hi = _cell(hx, hy)
            highs.append((-float(mslp[hj, hi]), hx, hy, hj, hi))
        hip_labels = []
        for _p, hx, hy, hj, hi in sorted(highs):
            code = _code_near(hj, hi)
            if not code:
                continue
            reg = next((r for r in masses if r['mask'][hj, hi]), None)
            if reg is not None:
                hip.setdefault(id(reg), (hx, hy))
            hip_labels.append({
                'x': hx, 'y': hy, 'j': hj, 'i': hi, 'code': code,
                'text': code + (reg.get('kw', '') if reg else ''),
                'gold': bool(reg is not None and reg.get('modifying'))})

        # TWO STAMPS, ONE HIGH. Evan, 2026-09-18, at an H 1023 cT over
        # Mississippi and an H 1021 mT out over the Atlantic: "the same high
        # and its cT modifying mT". Steepest ascent cannot say so -- a ridge
        # with two maxima is two basins -- so the test is the HIGH-PRESSURE
        # BUBBLE: the connected ground standing between standard atmospheric
        # pressure and HIGH_BUBBLE_HPA's ceiling ("a range of pressure values
        # starting from standard atmospheric pressure ... that way it captures
        # the entire high pressure bubble"). A single drawn isobar was tried
        # first and was the wrong unit: which stamps it joined depended on
        # where the peaks happened to fall against the 4 mb ladder.
        #
        # A summer bubble is most of a continent, so sharing one is necessary
        # and not sufficient. The pair must also be MODIFYING in the sense the
        # key promises -- same thermal letter, other prefix: cT and mT are one
        # air mass across a coast, cP and cT are two air masses -- and close
        # enough (SAME_HIGH_MAX_FRAC of the frame) to be one circulation.
        #
        # AND A STAMP IS THE SAME HIGH AS AT MOST ONE OTHER. The three guards
        # were tuned on CONUS, where a chart holds two or three coded highs.
        # A basin chart holds eight, half of them bumps in the flat tropical
        # pressure field, and every cT within reach of every mT is a complete
        # graph: the first Atlantic render tied five highs with six lines, the
        # same web the guards exist to prevent, arrived at by having more
        # highs rather than looser tests. So a pair is tied only when each is
        # the OTHER's nearest qualifying partner. His Mississippi/Atlantic
        # pair is that by construction; a third stamp that qualifies against
        # one of them stays coded and untied.
        same_high = []
        if len(hip_labels) > 1:
            from scipy.ndimage import gaussian_filter as _gf, label as _lab
            fin = np.isfinite(mslp)
            p_s = _gf(np.where(fin, mslp, np.nanmean(mslp)), sigma=MSLP_SIGMA)
            lo_p, hi_p = HIGH_BUBBLE_HPA
            comp, _n = _lab(fin & (p_s >= lo_p) & (p_s <= hi_p))
            reach2 = min(SAME_HIGH_MAX_FRAC * fspan, SAME_HIGH_MAX_DEG) ** 2
            nearest = {}               # stamp -> (distance^2, its partner)
            for a in range(len(hip_labels)):
                for b in range(a + 1, len(hip_labels)):
                    ha, hb = hip_labels[a], hip_labels[b]
                    ka, kb = ha['code'], hb['code']
                    if (len(ka) != 2 or len(kb) != 2 or ka[1] != kb[1]
                            or ka[0] == kb[0]):
                        continue
                    dx = ((ha['x'] - hb['x'] + 180.0) % 360.0 - 180.0) \
                        * np.cos(np.radians(0.5 * (ha['y'] + hb['y'])))
                    d2 = dx ** 2 + (ha['y'] - hb['y']) ** 2
                    if d2 > reach2:
                        continue
                    ca = comp[ha['j'], ha['i']]
                    if not (ca and ca == comp[hb['j'], hb['i']]):
                        continue
                    for me, other in ((a, b), (b, a)):
                        if d2 < nearest.get(me, (np.inf, None))[0]:
                            nearest[me] = (d2, other)
            for a, (_d2, b) in sorted(nearest.items()):
                if a < b and nearest.get(b, (0.0, None))[1] == a:
                    ha, hb = hip_labels[a], hip_labels[b]
                    ha['gold'] = hb['gold'] = True
                    same_high.append((ha, hb))
        # annotation_clip=False on every annotate below, and it is load-
        # bearing: a clipped Annotation answers get_window_extent with a unit
        # box until the figure has been drawn once, so clear_city_labels
        # measured nothing and "cT" went out printed across "Atlanta". Every
        # point annotated here is inside the frame by construction.
        _mpl_pc = pc._as_mpl_transform(ax)
        _stroke = [pe.withStroke(linewidth=3.4, foreground=CASE_COLOR)]
        ghosts = []                    # (x, y, peak x, peak y) per H-over-u drawn
        mine = []                      # what a city name must not sit under
        am_at, am_xy = [], []
        # Hip labels first: their place is given, and the body labels that
        # follow dodge them the way they dodge each other.
        for h in hip_labels:
            x, y = h['x'], h['y']
            am_at.append((x, y))
            # The OTHER hip against the east edge, or the code runs off the
            # map: an H 1021 at 67.5 W went out as "H m".
            east = ((x - draw[0]) % 360.0) > (draw[1] - draw[0]) - 0.06 * fspan
            mine.append(ax.annotate(
                h['text'], xy=(x, y), xycoords=_mpl_pc,
                xytext=(-HIP_DX_PT if east else HIP_DX_PT, 0),
                textcoords='offset points',
                fontsize=15.5, fontweight='bold',
                color='#FFE9A8' if h['gold'] else 'white',
                ha='right' if east else 'left', va='center', zorder=17.0,
                annotation_clip=False, path_effects=_stroke))
        # WHO GETS A LABEL AWAY FROM A STAMPED HIGH. Two rules, both Evan's,
        # 2026-09-19, marked up on the first forecast frames.
        #
        # A CODE NEVER STANDS WITHOUT A HIGH ("a cT stamp with no high
        # stamp", crossed out off Mauritania, and again over Texas where a
        # gold tie ran from it to Colorado's H: a tie is not a high). It rides
        # a stamped H's hip, or the H-over-u of a high that is off the chart,
        # and there is no third way. A patch whose high is ON the chart with
        # no isobar closed around it has no center to hang a code on and goes
        # unlabeled; the census in the corner still counts it.
        #
        # AN H-OVER-u NEVER STANDS BESIDE ANOTHER H (GHOST_CLEAR_FRAC). Where
        # one would, the patch is a flank of the high already stamped there
        # and is left out like any other flank. That also replaces the old
        # one-ghost-per-high rule where it was wrong: two patches of one
        # off-chart high NEXT to each other are still one stamp, but the
        # Azores high owns the Sargasso Sea's mT and the Saharan cT off
        # Mauritania fifty degrees away, and the second of those was going
        # out as a bare code.
        tie_reach2 = min(TIE_MAX_FRAC * fspan, TIE_MAX_DEG) ** 2
        clear2 = (GHOST_CLEAR_FRAC * fspan) ** 2
        sep2 = (AM_SEP_FRAC * fspan) ** 2
        stamped_h = [(hx, hy) for _p, hx, hy, _hj, _hi in highs]
        am_xy.extend((id(r), hip[id(r)]) for r in masses if id(r) in hip)

        # WHERE AN H-OVER-u STANDS: "in what appears to be the center isobar
        # circle anyways" (Evan, 2026-09-19, of highs the image cuts off).
        # It used to stand at the geometric middle of its air mass, which on
        # a chart whose east edge cuts a Russian high put the H over Moscow
        # while the isobars wrapped around a point ten degrees east of it.
        # The center is off the chart, but which way is not in doubt: pressure
        # only rises toward it, so the highest pressure this air mass reaches
        # ON the chart is inside the innermost arc the reader can see.
        #
        # "This air mass" has to mean the part of the patch that DRAINS to
        # that high. A patch is a connected run of one code and takes the
        # basin most of it sits in, so Europe's cP ran from Brittany to the
        # Urals under a Russian high off the east edge -- and the highest
        # pressure anywhere in it was beside the Atlantic high's H over
        # Cornwall, where the stamp was then refused for crowding. Within
        # `ok` as well: inset from the frame, so the glyph lands whole, and
        # clear of the hatching, so it stands on ground that is claimed.
        _pfin = np.isfinite(mslp)
        _psm = gaussian_filter(np.where(_pfin, mslp, np.nanmean(mslp)),
                               sigma=MSLP_SIGMA)
        _basins = am.anticyclone_basins(mslp, sigma=class_sigma)

        def _spot(reg):
            m = (np.asarray(reg['mask'], dtype=bool) & _pfin & ok
                 & (_basins == reg['basin']))
            if not m.any():
                return (float(lon2d[reg['lat_i'], reg['lon_i']]),
                        float(lat2d[reg['lat_i'], reg['lon_i']]))
            j, i = np.unravel_index(int(np.argmax(np.where(m, _psm, -np.inf))),
                                    m.shape)
            return float(lon2d[j, i]), float(lat2d[j, i])

        def _near(x, y, pts, d2):
            return any((x - px) ** 2 + (y - py) ** 2 < d2 for px, py in pts)

        for reg in masses:
            if id(reg) in hip:
                continue
            x, y = _spot(reg)
            pj, pi = np.unravel_index(int(reg['basin']), lon2d.shape)
            px_, py_ = float(lon2d[pj, pi]), float(lat2d[pj, pi])
            twin = any((px_ - qx) ** 2 + (py_ - qy) ** 2 < GHOST_MERGE_DEG ** 2
                       and (x - gx) ** 2 + (y - gy) ** 2 <= tie_reach2
                       for gx, gy, qx, qy in ghosts)
            why = ("its high is on the chart with no isobar closed around it"
                   if _framed(px_, py_) else
                   "a second patch of a high already stamped" if twin else
                   "too close to another code" if _near(x, y, am_at, sep2) else
                   "it would stand beside a stamped H"
                   if _near(x, y, stamped_h, clear2) else
                   "it would stand beside another H-over-u"
                   if _near(x, y, [g[:2] for g in ghosts], clear2) else "")
            if why:
                # Said, because a code that is NOT on the chart is the one
                # somebody will ask about.
                log.info("boxology origin: %s at %.1f, %.1f left unlabeled: %s",
                         reg['label'], x, y, why)
                continue
            ghosts.append((x, y, px_, py_))
            am_at.append((x, y))
            am_xy.append((id(reg), (x, y)))
            txt = reg['label'] + reg.get('kw', '')
            color = '#FFE9A8' if reg.get('modifying') else 'white'
            mine.append(ax.text(
                x, y, 'H', fontsize=20, fontweight='bold', color='#2E7DFF',
                ha='center', va='center', zorder=17.0, transform=pc,
                path_effects=_stroke))
            mine.append(ax.annotate('u', xy=(x, y), xycoords=_mpl_pc, xytext=(0, -17),
                        textcoords='offset points', fontsize=11,
                        fontstyle='italic', fontweight='bold', color='white',
                        ha='center', va='center', zorder=17.0,
                        annotation_clip=False,
                        path_effects=[pe.withStroke(linewidth=2.6,
                                                    foreground=CASE_COLOR)]))
            # Against the east edge more often than a stamped H ever is, now
            # that it stands where the isobars wrap: the same LEFT hip there.
            east = ((x - draw[0]) % 360.0) > (draw[1] - draw[0]) - 0.06 * fspan
            mine.append(ax.annotate(
                txt, xy=(x, y), xycoords=_mpl_pc,
                xytext=(-HIP_DX_PT if east else HIP_DX_PT, 0),
                textcoords='offset points',
                fontsize=15.5, fontweight='bold', color=color,
                ha='right' if east else 'left', va='center', zorder=17.0,
                annotation_clip=False, path_effects=_stroke))
        clear_city_labels(ax, mine, stamps=hl_at)
        # One high, two stamps: the tie. UNDER the stamps (the house H is
        # z 6) so it reads as joining them rather than striking them out.
        for ha, hb in same_high:
            ax.plot([ha['x'], hb['x']], [ha['y'], hb['y']], color='#FFE9A8',
                    lw=1.8, ls=(0, (5, 3)), alpha=0.95, zorder=5.5,
                    transform=pc,
                    path_effects=[pe.Stroke(linewidth=2.9,
                                            foreground=CASE_COLOR),
                                  pe.Normal()])
        # Ties between EVERY NEAR PAIR sharing a basin, not a star from the
        # biggest patch. The star hubbed on the basin's largest member, and a
        # steepest-ascent basin can run from California to Quebec -- so the
        # Pacific high's own mP and mT, six degrees apart and plainly one air
        # mass, were both measured against Quebec, both failed the length cap,
        # and neither got tied to the other.
        drawn_at = dict(am_xy)
        for group in _by_basin.values():
            got = [r for r in group if drawn_at.get(id(r))]
            if len(got) < 2:
                continue
            for a in range(len(got)):
                for b in range(a + 1, len(got)):
                    if got[a]['code'] == got[b]['code']:
                        continue          # nothing is modifying between these
                    x0, y0 = drawn_at[id(got[a])]
                    x1, y1 = drawn_at[id(got[b])]
                    if ((x1 - x0) ** 2 + (y1 - y0) ** 2
                            > min(TIE_MAX_FRAC * fspan, TIE_MAX_DEG) ** 2):
                        continue
                    ax.plot([x0, x1], [y0, y1], color='#FFE9A8', lw=1.3,
                            ls=(0, (5, 3)), alpha=0.85, zorder=16.5,
                            transform=pc,
                            path_effects=[pe.Stroke(linewidth=2.9,
                                                    foreground=CASE_COLOR),
                                          pe.Normal()])
        # The box numbers dodge the air-mass codes too, not just each other.
        hl_at.extend(am_at)

    # 7. THE TRAILS. Two LineCollections rather than a plot call per parcel:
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
                        arrowprops=dict(arrowstyle='-|>',
                                        mutation_scale=ARROW_SCALE,
                                        color=tcmap(tnorm(t['boxes'])),
                                        lw=1.1, ec=CASE_COLOR))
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
                    linespacing=1.05,
                    path_effects=[pe.withStroke(linewidth=2.6,
                                                foreground=CASE_COLOR)])

    if tally:
        # The census, in the frame's emptiest corner with its own backing, so
        # it neither lengthens the key's title nor sits on the weather.
        ax.text(0.012, 0.022,
                "air masses: " + "   ".join(
                    f"{k} {100.0 * v:.0f}%" for k, v in
                    sorted(tally.items(), key=lambda kv: -kv[1])[:5]),
                transform=ax.transAxes, ha='left', va='bottom',
                fontsize=8.5, fontweight='bold', color='white', zorder=17.5,
                bbox=dict(facecolor=CASE_COLOR, edgecolor='#2AA6D6',
                          linewidth=0.8, boxstyle='round,pad=0.35',
                          alpha=0.82))

    return {'trails': trails, 'tally': tally, 'cmap': tcmap, 'norm': tnorm}



def render(window='conus', hours=12.0, stride=None, min_boxes=0.35,
           out_dir=None, dpi=200, fields=None, draw=None, valid=None,
           title=None, file_tag=None, label=None, air_masses=True,
           cycle=None, track=None, whole_boxes=True):
    """Build the chart. Returns the saved path.

    ONE RENDERER, TWO DATA PATHS. Called bare it fetches its own GFS analysis
    through fb_gfsbox on one of the WINDOWS above -- the standalone product.
    Called with ``fields`` it draws grids somebody else gathered, which is how
    weather_maps' regional subcommand rides this instead of growing a second
    copy of 400 lines of drawing that would drift from it by the week after
    next.

    ``fields`` is (lon2d, lat2d, mslp_hpa, thk_dam) on a REGULAR lon/lat mesh
    wider than the frame -- see the WINDOWS comment for why the data box has
    to exceed the drawn one, and note that the engine caller widens its own
    blend extent for exactly that reason. ``draw`` is the frame to draw,
    ``valid`` the time to stamp, and ``title`` / ``file_tag`` / ``label``
    override the naming a standalone run derives from its window.

    ``air_masses=False`` leaves the Bergeron codes, their ties and the census
    off: the transport chart alone, which is what the boxology write-up shows
    (the classification is a product of its own). ``cycle`` pins the GFS run
    of a standalone chart instead of taking the newest. ``track`` is an
    agency storm track, [(time, lon, lat)], drawn up to the chart's hour: a
    ring on each 00Z fix with its day, a cross on the last fix the agency
    issued.
    """
    import matplotlib
    matplotlib.use('Agg')
    import cartopy.crs as ccrs
    import matplotlib.colors as mcolors
    import matplotlib.lines as mlines
    import matplotlib.patches as mpatches
    import matplotlib.patheffects as pe
    import matplotlib.pyplot as plt

    import fb_boxfcst as bf
    import fb_boxology as bx
    import fb_paths
    import weather_maps as wm

    if fields is None:
        win = WINDOWS[window]
        fetch, draw = win['fetch'], win['draw']
        lon2d, lat2d, mslp, thk, cycle, box = _fetch_fields(fetch, window,
                                                           cycle)
    else:
        if draw is None:
            raise ValueError("boxology_origin: fields= needs draw= too")
        lon2d, lat2d, mslp, thk = fields
        lon2d = np.asarray(lon2d, dtype='float64')
        lat2d = np.asarray(lat2d, dtype='float64')
        cycle = valid or datetime.now(timezone.utc)
        # No fetched box, so no t2m/surface pressure: the k/w suffix drops.
        # _dtheta(None) returns None by its own contract, and the label code
        # already treats a missing suffix as simply absent.
        box = None
    draw = list(draw)
    log.info("boxology origin: grid %s, %.0f h back", thk.shape, hours)
    # The terrain taper off the same ETOPO cache the house charts use; a None
    # (offline, NCEI down) skips the taper, never the chart.
    elev_m = bx.sample_dem(lon2d, lat2d)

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
                       dp_hpa=DP_HPA, dthk_dam=DTHK_DAM,
                       whole_boxes=whole_boxes,
                       transform=pc, alpha_scale=0.85)
    except Exception as e:                                     # noqa: BLE001
        log.warning("boxology origin: box shading skipped (%s)", e)

    # 4. The two contour families the boxes are cut from -- the isobars the
    #    trails run down, and the thickness lines they cross.
    wm.draw_isobars(ax, lon2d, lat2d, mslp,
                    np.arange(940, 1081, int(DP_HPA)), fmt='%d mb')
    _accent = {528, 540, 570, 600}
    _step = int(DTHK_DAM)
    for lv, color, lw in (
            # A shade heavier than the house chart's 0.9: there the thickness
            # fill is full strength and these sit on it, while here the fill is
            # muted to 0.30 so the trails can win -- and at 0.9 the family
            # muted with it and read as almost nothing.
            ([v for v in range(438, 540, _step) if v not in _accent],
             '#2E7DFF', 1.2),
            ([v for v in range(546, 649, _step) if v not in _accent],
             '#FF4536', 1.2),
            ([528], '#B84DFF', 1.8), ([540], '#2E7DFF', 2.2),
            ([570], '#FF8C1A', 1.8), ([600], '#D62728', 1.8)):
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
    hl_at, centers = [], []
    try:
        import fb_pressure_centers as fpc
        sub = _crop(lon2d, lat2d, draw, pad=HL_CROP_PAD)
        fpc.mark_pressure_centers(ax, lon2d[sub], lat2d[sub], mslp[sub],
                                  extent=list(draw), value=True, zorder=16.0,
                                  on_place=hl_at.extend,
                                  on_centers=centers.extend)
    except Exception as e:                                     # noqa: BLE001
        log.warning("boxology origin: pressure centers skipped (%s)", e)

    # 3, 6, 7. The product's own layers -- hatching, air-mass codes, trails,
    #    census. In draw_layers() because the thickness chart draws them too.
    lay = draw_layers(ax, lon2d, lat2d, mslp, thk, draw, hours=hours,
                      stride=stride, min_boxes=min_boxes,
                      air_masses=air_masses, box=box, elev_m=elev_m,
                      hl_at=hl_at, centers=centers)
    tnorm, tcmap = lay['norm'], lay['cmap']

    if track:
        tk = [t for t in track if t[0] <= cycle] or list(track[:1])
        ax.plot([t[1] for t in tk], [t[2] for t in tk], '-', color='#FFE066',
                lw=2.2, zorder=16, transform=pc,
                path_effects=[pe.Stroke(linewidth=4.4, foreground=CASE_COLOR),
                              pe.Normal()])
        said = []
        for t, lon, lat in tk:
            if t.hour or not (draw[0] < lon < draw[1] and draw[2] < lat < draw[3]):
                continue
            ax.plot(lon, lat, 'o', mfc='#FFE066', mec=CASE_COLOR, ms=6.5,
                    mew=1.2, zorder=16.2, transform=pc)
            if any(np.hypot(lon - a, lat - b) < 2.2 for a, b in said):
                continue
            said.append((lon, lat))
            ax.annotate(f'{t.day:02d}', (lon, lat), xytext=(-15, -13),
                        textcoords='offset points', fontsize=9,
                        fontweight='bold', color='#FFE066', zorder=16.3,
                        path_effects=[pe.withStroke(linewidth=2.6,
                                                    foreground=CASE_COLOR)])
        ax.plot(tk[-1][1], tk[-1][2], 'X', mfc='#FFE066', mec=CASE_COLOR,
                ms=13, mew=1.4, zorder=16.4, transform=pc)

    # ---- furniture
    made = datetime.now(timezone.utc)
    title = title or (f"{'AIR-MASS ORIGIN — ' if air_masses else ''}"
                      f"{int(round(abs(hours)))}-H "
                      f"BOXOLOGY TRAJECTORIES "
                      f"({(label or window).upper()})")
    wm.draw_glass_map_header(fig, title,
                             "analysis " + cycle.strftime('%d %B %Y %H:%MZ'),
                             x0=0.08, width=0.86, tray=tray,
                             badge_text="FROSTBYTE", ax=ax)

    handles = [
        mlines.Line2D([], [], color='white', lw=2.4,
                      label=f'MSLP, every {int(DP_HPA)} mb — the streamline',
                      path_effects=[pe.Stroke(linewidth=4.2, foreground='black'),
                                    pe.Normal()]),
    ]
    # The layers' own entries come from the one place that describes them;
    # the fill's chip is spliced in where it always sat, before the gold tie.
    _lh = layer_key_handles(air_masses)
    handles += _lh[:3] + [
        mpatches.Patch(facecolor='#C98A62', edgecolor='none', alpha=0.6,
                       label='fill: 1000-500 thickness')] + _lh[3:]
    # Two chips of our own rather than bx.key_handles: its labels carry the
    # box SIZE in km, computed at fb_boxology's default 4 mb interval, and
    # this chart draws 2 -- so every one of those numbers would be wrong by a
    # factor of root two. They were also the longest labels in the band, and
    # long enough to push the last column's text into the key's own cyan rim.
    handles += [
        mpatches.Patch(facecolor=bx.WARM_COLOR, alpha=0.62, edgecolor='none',
                       label='box: warm advection (deeper = tighter)'),
        mpatches.Patch(facecolor=bx.COLD_COLOR, alpha=0.62, edgecolor='none',
                       label='box: cold advection (deeper = tighter)'),
    ]
    # THE KEY'S TITLE, kept SHORT. At ~200 characters the old one ran into the
    # band's own cyan rim at both ends -- the caveat and the census were
    # sharing one line that had room for neither. The caveat stays here,
    # because it is the one thing on this chart that must not be missable; the
    # census moves into the map's own dead corner below.
    wm.draw_key_band(fig, ax, handles,
                     f"TRANSPORT, NOT A FORECAST \u2014 the ascent this flow "
                     f"forces cancels about two thirds of it \u00b7 "
                     f"1 bolus = {DTHK_DAM:.0f} dam = "
                     f"{DTHK_DAM * bf.K_PER_DAM:.2f} K",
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
        f'Boluses of airmass change the flow delivered in '
        f'{int(round(abs(hours)))} h  (1 bolus = one box = {DTHK_DAM:.0f} dam '
        f'= {DTHK_DAM * bf.K_PER_DAM:.2f} K of layer-mean temperature)',
        ticks=[-3, -2, -1, 0, 1, 2, 3])
    _ = fill

    out_dir = out_dir or fb_paths.output_dir('boxology_origin')
    os.makedirs(out_dir, exist_ok=True)
    fn = wm.sector_filename(
        (file_tag or f"boxology_origin_{window}")
        + f"_{int(round(abs(hours))):02d}h_"
        + f"{cycle.strftime('%Y%m%d_%H%MZ')}.png")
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
    p.add_argument('--no-air-masses', action='store_true',
                   help="transport only: no Bergeron codes, ties or census")
    p.add_argument('--cycle', default=None, help="pin the GFS run, YYYYMMDDHH")
    p.add_argument('--no-whole-boxes', action='store_true',
                   help="the first implementation: rate every labelled region "
                        "at quantum over area, whole box or not")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    cyc = (datetime.strptime(a.cycle, '%Y%m%d%H').replace(tzinfo=timezone.utc)
           if a.cycle else None)
    return render(a.window, a.hours, a.stride, a.min_boxes, a.out, a.dpi,
                  air_masses=not a.no_air_masses, cycle=cyc,
                  whole_boxes=not a.no_whole_boxes)


if __name__ == "__main__":
    main()
