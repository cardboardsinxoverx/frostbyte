"""Gridded temperature stamps -- the value of the fill, printed on a lattice.

WHY THIS EXISTS AS ITS OWN MODULE.

Same reason fb_pressure_centers does, and it is a deliberate sibling of it: two
trees that share no code (the regional engine in weather_maps, the standalone
state maps) both draw temperature fills, and both want the numbers stamped the
same way. The knobs also have the same problem -- a CONUS chart is 70 degrees
across and a Georgia one is 4, and a lattice step that reads as "every few
hundred miles" on the first puts one lonely number on the second -- so every
threshold below is derived from the DOMAIN SPAN unless the caller pins it.

WHY A LATTICE RATHER THAN THE CITIES. A city-anchored stamp answers "what is it
in Denver"; the chart already answers that with a labelled dot and a fill. The
lattice answers the question the fill is bad at -- "how many degrees is that
colour" -- with even coverage and no bias toward where people live, which is
exactly the half of the map (open water, the Basin, the Plains at night) where
reading a value off the ramp is hardest.

Three things this is shaped around:

  * THE LATTICE SNAPS TO ROUND DEGREES rather than starting at the frame edge.
    An unsnapped lattice drifts against the gridlines by a different fraction
    on every sector, and a column of numbers a quarter-degree off a meridian
    reads as a mistake. Snapped, the stamps line up under the graticule.
  * A STAMP YIELDS TO WHAT IS ALREADY THERE, and is DROPPED rather than
    nudged when it cannot: there are dozens of these numbers and one of each of
    the things they collide with, and the field is legible with a hole in it
    and illegible with a city name printed through it. Two tests, because
    there are two kinds of obstacle -- rendered text is MEASURED (a label's
    width is its name, so no radius is right for both "DC" and "Oklahoma
    City"), while the markers the caller hands over as bare points get a
    keep-out sized to the type. See the constants.
  * EDGE cells are excluded, like the pressure centres: the frame carries the
    graticule labels, and a stamp in the last half-degree collides with them.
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

import cartopy.crs as ccrs
import matplotlib.patheffects as pe
import numpy as np

import fb_pane


# Roughly how many numbers across the frame. 12 puts a CONUS chart on a
# 7.5-degree lattice, which is where the columns stop reading as a grid of
# numbers laid OVER the map and start reading as an annotation OF it. Came
# down from 14 (a 5-degree step) once the observed layer arrived: between them
# the two layers were putting close to two hundred numbers on a zoomed chart,
# and the lattice is the half that can afford to give ground -- it is the
# fill-in, and every one of its numbers is a value the fill already shows.
TARGET_COLS = 12

# Steps a hand analyst would pick. The lattice always lands on a multiple of
# one of these, so its columns sit under the graticule rather than beside it.
STEP_LADDER = (0.25, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 7.5, 10.0, 15.0)

_CONUS_SPAN = 70.0                                    # as fb_pressure_centers
EDGE_FRAC, EDGE_MIN, EDGE_MAX = 3.0 / _CONUS_SPAN, 0.25, 3.0     # frame keep-out

# TWO DIFFERENT COLLISION TESTS, because there are two different things to miss.
#
# TEXT is measured, not estimated. A city label is a horizontal box whose width
# is its NAME -- "DC" and "Oklahoma City" anchor identically and cover six times
# the map -- so any radial keep-out is either too small for the long ones or
# absurd for the short ones. The first cut used a radius and produced exactly
# that: "Portla73", "Sal8Lake", "Oklah89a City". Asking matplotlib for the
# rendered box instead costs one renderer call and is right for every label,
# and it picks up the H/L stamps and the contour labels for free -- they are
# Text too, and a number printed through "1004 hPa" is no better.
#
# MARKERS are the radial case: a city dot, a jet star, a vort cross. They are
# small, round, and the caller hands them over as bare points, so a keep-out
# sized to the type is right. Every plate here is ~18 inches wide, so a degree
# is about span/18 inches and a point of type is span/1296 degrees; 1/720 is
# that widened for a three-character stamp beside the marker rather than a
# single glyph. Floored so a state-scale chart still clears its dots, capped at
# half the lattice step so the keep-out cannot swallow what it protects.
CLEAR_DEG_PER_PT_PER_SPAN = 1.0 / 720.0
CLEAR_DEG_MIN = 0.15
CLEAR_FRAC_OF_STEP_MAX = 0.45

# OBSERVED stamps (stamp_point_temperatures) do not get a lattice -- a station
# is where it is -- so their density is set by PACKING instead: each number
# reserves a box in DISPLAY space and a candidate that overlaps a reserved one
# is skipped, exactly the way draw_metar_obs packs the full station models.
# Points, not degrees, so one rule holds at every zoom, projection and dpi.
#
# 14 across at CONUS width, against the lattice's 12: an ob is a reading someone
# took, and the eye tolerates more of them than it does of interpolated values
# -- but only just, now that every stamp carries its unit and "100°F" is five
# glyphs rather than three. Rows pack tighter than columns because the stamp is
# about three times as wide as it is tall, so equal spacing in both axes wastes
# the vertical -- but not as much tighter as it first said (0.42), which stacked
# the rows nearly touching on a zoomed chart. Vertical crowding is what reads as
# clutter here; horizontal gaps just read as spacing.
#
# AND THE TARGET RISES AS THE DOMAIN SHRINKS, which is the whole point of
# zooming into a sector. A fixed target put the same sixteen numbers across
# CONUS and across Oklahoma -- correct by the letter of "density follows the
# zoom" (each covers less ground) and wrong by its spirit, because the network
# under a sector is far denser than sixteen stations and none of that showed.
# Square-root of the span ratio: a domain a quarter as wide gets twice the
# target, not four times, because what limits a chart is numbers per unit PAPER
# and only partly stations per unit ground.
#
# The cap is not a taste judgement -- it is the type. Whatever the target says,
# the reserve is never allowed below the stamp's own footprint (see
# _obs_footprint), so asking for more columns than the numbers physically fit
# quietly gives you as many as fit and no more. That is what makes this safe to
# scale hard: legibility is enforced downstream of the target, not by it.
#
# THAT FLOOR IS THE ONLY THING SETTING DENSITY ONCE YOU ARE ZOOMED IN, which is
# why it carries a gap and not just the glyphs. Bare glyph boxes plus the 3 pt
# of pad left numbers all but touching on a zoomed chart -- and cutting the
# TARGET did nothing there, because the target had stopped binding several
# zoom steps earlier. 1.35 of the box across, and a full 2.4 em down for the
# number and the dot under it.
OBS_TARGET_COLS = 14
OBS_COLS_MAX = 32
OBS_ROW_FRAC = 0.52
OBS_GAP_W = 1.35          # of the glyph box, as the floor on the reserve
OBS_GAP_EM_H = 2.4        # number + dot + gap, in ems

# Breathing room around a measured text box, in points, ON TOP OF half the
# stamp's own footprint -- the test is "does the number overlap this label",
# and testing the stamp's centre point alone lets a three-digit number hang
# half of itself over a city name and call it clear. A stamp is up to five
# glyphs ("100\u00b0F") of ~0.6 em each wide and one em tall.
TEXT_PAD_PT = 1.5
STAMP_EM_W = 5 * 0.6

STAMP_COLOR = 'white'
STAMP_STROKE = 'black'

# THE NUMBER IS COLOURED BY ITS OWN VALUE, off the same colormap and norm the
# fill was drawn with, exactly as draw_labeled_isotherms colours its inline
# labels -- so a stamp matches its own place on the colorbar and the chart has
# one visual grammar for "this is a temperature" instead of two.
#
# Which creates the obvious problem: a 91 coloured as 91 sits on fill that is
# also 91, so the glyphs have almost no contrast against what is behind them by
# construction, and the CASING has to carry all of it.
#
# This briefly chose the casing per stamp -- black behind light numbers, white
# behind dark ones -- which is the better answer to contrast alone and the
# worse answer to everything else: a map with both looks like it carries two
# different label families, and the eye reads that split as meaning something
# it does not. One black casing on every stamp, which is also what the
# dew-point contours use, against the isotherm family's white. The cost is real
# and worth naming: at the ramp's dark ends (deep blue below -20, maroon above
# 105) a dark number inside a dark casing is the weakest this gets. Widened to
# 2.6 to buy back what it can.
STAMP_STROKE_LW = 2.6

# TYPE SIZE KEYS OFF THE PLATE, NOT THE MAP. The first cut scaled it with the
# domain span, copying fb_pressure_centers -- which is right for an H/L, where
# a synoptic centre on a hemispheric chart genuinely is a bigger feature, and
# wrong here. A sector plate is the same eighteen inches of paper as a CONUS
# one; only the ground under it shrank. Span-scaling put ~6.5 pt numbers on the
# Southern Plains chart: 201 of them, and every one an illegible speck.
#
# So: 10 pt on the suite's 18-inch plate, in proportion on anything else (a
# preview figure, a state map's smaller canvas), clamped either side. What
# changes with the zoom is HOW MANY fit, which is the packing's job -- see
# _obs_cols.
#
# "The plate" is the PRODUCT's plate. The Charts pane draws the same 18-inch
# product on 0.7 of the inches with every point size held (fb_pane), and this
# was reading the shrunken width as a smaller canvas: the stamps came out 7 pt
# in the one place Evan reads them, beside 8-10 pt type they were meant to
# match. fb_pane.type_boost() undoes the pane's scale and nothing else.
STAMP_PT_AT_18IN = 10.0
STAMP_PT_MIN, STAMP_PT_MAX = 7.0, 11.0


def _type_size(ax, fontsize=None):
    """Stamp type size in points for this figure. `fontsize` pins it."""
    if fontsize is not None:
        return float(fontsize)
    try:
        fig_w = (float(ax.get_figure().get_size_inches()[0])
                 * fb_pane.type_boost())
    except Exception:                                         # noqa: BLE001
        return STAMP_PT_AT_18IN
    return float(min(STAMP_PT_MAX,
                     max(STAMP_PT_MIN, STAMP_PT_AT_18IN * fig_w / 18.0)))

# ABOVE the fronts, below the pressure centres. The suite's shared z band runs
# roads -> dots -> station plots -> names -> fronts 15 -> H/L 16, and the first
# cut put these numbers at 12, under the front analysis. A WPC trough ran
# straight through a 91 over Chihuahua and left something that read as "$1" --
# a number sliced by a line is not a number any more, whereas a line crossing
# BEHIND a haloed number is still perfectly readable as a line. The H/L keep
# the top of the stack: one centre outranks one reading.
Z_STAMP = 15.5


def _scaled(span, frac, lo, hi):
    return float(min(max(span * frac, lo), hi))


def _step_for(span):
    """Smallest ladder step that keeps the stamp count at or under TARGET_COLS
    across `span`. Falls off the top of the ladder on a hemispheric frame, which
    is what the last entry is for."""
    want = span / float(TARGET_COLS)
    for s in STEP_LADDER:
        if s >= want:
            return s
    return STEP_LADDER[-1]


def _lattice(lo, hi, step):
    """Multiples of `step` inside [lo, hi]. Snapped, not offset from lo."""
    first = np.ceil(lo / step) * step
    if first > hi:
        return np.array([])
    n = int(np.floor((hi - first) / step)) + 1
    return first + step * np.arange(max(n, 0))


def _obs_cols(span, cols=None):
    """How many observed stamps to aim for across a `span`-degree frame."""
    if cols is not None:
        return float(cols)
    if not np.isfinite(span) or span <= 0:
        return float(OBS_TARGET_COLS)
    return float(min(OBS_COLS_MAX,
                     OBS_TARGET_COLS * max(1.0, _CONUS_SPAN / span) ** 0.5))


def _obs_footprint(ax, fontsize, cols):
    """(width, height) in DISPLAY pixels that one observed stamp reserves.

    The target sets it, the TYPE floors it: a reserve smaller than the glyphs
    it is meant to keep apart is not a reserve. Height is floored on the type
    too, plus the dot the number sits on."""
    bb = ax.bbox
    dpi_px = ax.get_figure().dpi / 72.0
    glyph_w = OBS_GAP_W * (STAMP_EM_W * fontsize + 2 * TEXT_PAD_PT) * dpi_px
    glyph_h = (OBS_GAP_EM_H * fontsize + 2 * TEXT_PAD_PT) * dpi_px
    want_w = (bb.x1 - bb.x0) / max(cols, 1.0)
    return max(want_w, glyph_w), max(want_w * OBS_ROW_FRAC, glyph_h)


def _collection_boxes(t, rend):
    """Display boxes of a metpy TextCollection, one per string -- a station
    plot draws each corner of every model as ONE such artist, whose own
    get_text() is empty, so the text test used to see no station plots at all
    and stamped numbers straight onto them. Laid out the way its draw() does.
    [] for any ordinary Text."""
    strings = getattr(t, 'text', None)
    if isinstance(strings, str) or not hasattr(t, 'x') or not hasattr(t, 'offset'):
        return []
    import matplotlib.transforms as mtransforms
    xs = np.asarray(t.convert_xunits(t.x), dtype=float).ravel()
    ys = np.asarray(t.convert_yunits(t.y), dtype=float).ravel()
    strings = list(strings)
    if not len(xs) or not strings:
        return []
    trans = t.get_transform()
    if tuple(t.offset) != (0, 0):
        scale = t.axes.figure.dpi / 72.0
        trans = trans + mtransforms.Affine2D().translate(scale * t.offset[0],
                                                         scale * t.offset[1])
    pts = trans.transform(np.column_stack([xs, ys]))
    keep, layouts, out = t._text, {}, []
    try:
        for i, (px, py) in enumerate(pts):
            s = strings[i % len(strings)]
            if not s or not (np.isfinite(px) and np.isfinite(py)):
                continue
            if s not in layouts:
                t._text = s
                layouts[s] = t._get_layout(rend)[0]
            bb = layouts[s]
            out.append((bb.x0 + px, bb.x1 + px, bb.y0 + py, bb.y1 + py))
    except Exception:                                         # noqa: BLE001
        return []
    finally:
        t._text = keep
    return out


def _text_boxes(ax, pad_x_pt=TEXT_PAD_PT, pad_y_pt=TEXT_PAD_PT):
    """Display-space boxes of every Text already on the axes, padded.

    Returns [] when the figure has no renderer yet rather than raising: a
    caller drawing headless and never saving still gets its numbers, it just
    gets them without the text test."""
    try:
        fig = ax.get_figure()
        try:
            rend = fig.canvas.get_renderer()
        except AttributeError:
            rend = fig._get_renderer()
        px_pad = pad_x_pt * fig.dpi / 72.0
        py_pad = pad_y_pt * fig.dpi / 72.0
        out = []
        for t in list(ax.texts):
            if not t.get_visible():
                continue
            coll = _collection_boxes(t, rend)
            if coll:
                out.extend((x0 - px_pad, x1 + px_pad, y0 - py_pad, y1 + py_pad)
                           for x0, x1, y0, y1 in coll)
                continue
            if not (t.get_text() or '').strip():
                continue
            try:
                bb = t.get_window_extent(renderer=rend)
            except Exception:
                continue
            if bb.width <= 0 or bb.height <= 0:
                continue
            out.append((bb.x0 - px_pad, bb.x1 + px_pad,
                        bb.y0 - py_pad, bb.y1 + py_pad))
        return out
    except Exception:
        return []


def _ink(val, cmap, norm, color):
    """(text colour, casing colour) for one value: the ramp's colour at that
    value, always cased in STAMP_STROKE. Falls back to the flat `color` when
    the caller has no ramp to hand -- a product filling with something other
    than the value it is stamping, or a bad value."""
    if cmap is None or norm is None:
        return color, STAMP_STROKE
    try:
        return cmap(norm(float(val)))[:3], STAMP_STROKE
    except Exception:                                         # noqa: BLE001
        return color, STAMP_STROKE


def _display_xy(ax, lon, lat):
    """(lon, lat) -> pixels. Via the axes' own projection where there is one;
    a plain Axes (a test harness, a non-cartopy caller) falls through to a
    straight data transform rather than taking the whole layer down with it."""
    try:
        pt = ax.projection.transform_point(float(lon), float(lat),
                                           ccrs.PlateCarree())
    except AttributeError:
        pt = (float(lon), float(lat))
    return ax.transData.transform(pt)


# ---------------------------------------------------------------------------
# The live layer
#
# Both stampers register here, and ONE pair of axes callbacks re-places them
# whenever the view changes -- so zooming a chart that is already drawn pulls
# more of the network out and refines the lattice under it, with no re-render
# and nothing re-fetched.
#
# ORDER IS THE REASON THIS IS ONE REGISTRY RATHER THAN TWO. The observations
# must be placed before the lattice, every time, because the lattice fills what
# the obs leave: reversed, the model numbers would take the slots and the
# measurements would be the ones dropped. Two independent callbacks would have
# depended on the order they happened to be connected in, which is not
# something to leave to the order two call sites happen to run in.
#
# WHAT IT COSTS THE FIGURE: the observation triples (a few hundred kB) and the
# temperature field itself. The field is kept as float32 with 1-D axes rather
# than the caller's 2-D meshes -- the placement only ever reads gy[:, 0] and
# gx[0, :] -- which is a third of what was handed in: about 0.8 MB for a CONUS
# 0.1-degree grid, against the ~8 MB the figure already weighs.
LIVE_ATTR = '_fb_temp_stamps'


def _live(ax):
    st = getattr(ax, LIVE_ATTR, None)
    if st is None:
        st = {'obs': None, 'grid': None, 'cids': [], 'busy': False,
              'extent': None}
        setattr(ax, LIVE_ATTR, st)
    return st


def _arm_live(ax, extent):
    """Connect the view-change callbacks once per axes. Idempotent: a chart
    drawn twice into the same axes keeps ONE pair, rather than stacking a
    second that would fight the first over the same artists."""
    st = _live(ax)
    st['extent'] = list(extent)
    if not st['cids']:
        st['cids'] = [ax.callbacks.connect('xlim_changed', _restamp),
                      ax.callbacks.connect('ylim_changed', _restamp)]
    return st


def _restamp(ax):
    """Re-place every registered layer for whatever the axes is showing NOW.

    THE TYPE DOES NOT CHANGE. Everything else is recomputed from the live view
    -- the lattice step refines, the observation column target rises, the
    marker keep-outs shrink with the degrees they are measured in, and every
    label box is measured again where it has moved to. But the type is fixed at
    what the first draw chose, because the paper did not get bigger: numbers
    that shrank as you zoomed IN would be exactly backwards, and it is the
    reserve coming down against a fixed glyph size that lets more through.

    Removes the old artists BEFORE measuring, or each layer would dodge its own
    previous numbers and thin itself out a little more on every zoom."""
    st = getattr(ax, LIVE_ATTR, None)
    if not st or st['busy']:
        return
    try:
        extent = list(ax.get_extent(ccrs.PlateCarree()))
    except Exception:                                         # noqa: BLE001
        return
    if extent == st['extent']:
        return                            # xlim and ylim both fire; do it once
    st['busy'] = True                     # re-entrancy guard, not a lock
    try:
        for layer in ('obs', 'grid'):
            if st[layer]:
                for a in st[layer]['artists']:
                    try:
                        a.remove()
                    except Exception:                         # noqa: BLE001
                        pass
                st[layer]['artists'] = []
        # Measured first, model second -- see this block's header.
        if st['obs']:
            st['obs']['artists'] = _place_obs(ax, extent, st['obs'])[1]
        if st['grid']:
            st['grid']['artists'] = _place_lattice(ax, extent, st['grid'])[1]
        st['extent'] = extent
    except Exception as exc:                                  # noqa: BLE001
        logging.warning(f"Temperature stamps not re-placed ({exc})")
    finally:
        st['busy'] = False


def _place_lattice(ax, extent, k):
    """One lattice pass against `extent`. Returns (placed, artists).

    Split out of stamp_temperatures because a zoom has to run exactly the same
    placement against the new view, and two copies of a collision rule is two
    collision rules."""
    w, e = float(extent[0]), float(extent[1])
    s_, n_ = float(extent[2]), float(extent[3])
    span = max(e - w, n_ - s_)
    if not np.isfinite(span) or span <= 0:
        return 0, []

    fontsize = k['fontsize']
    step = float(k['step_deg'] or _step_for(span))
    edge_deg = (k['edge_deg'] if k['edge_deg'] is not None
                else _scaled(span, EDGE_FRAC, EDGE_MIN, EDGE_MAX))
    clear_deg = (k['clear_deg'] if k['clear_deg'] is not None
                 else min(step * CLEAR_FRAC_OF_STEP_MAX,
                          max(CLEAR_DEG_MIN,
                              span * fontsize * CLEAR_DEG_PER_PT_PER_SPAN)))

    lons = _lattice(w + edge_deg, e - edge_deg, step)
    lats = _lattice(s_ + edge_deg, n_ - edge_deg, step)
    if not len(lons) or not len(lats):
        return 0, []

    ax_lon, ax_lat, vals = k['lon'], k['lat'], k['vals']
    marks = np.asarray(list(k['avoid'] or []), dtype=float).reshape(-1, 2)
    boxes = _text_boxes(ax,
                        TEXT_PAD_PT + 0.5 * STAMP_EM_W * fontsize,
                        TEXT_PAD_PT + 0.5 * fontsize)

    drawn, artists = 0, []
    for lat in lats:
        j = int(np.abs(ax_lat - lat).argmin())
        for lon in lons:
            i = int(np.abs(ax_lon - lon).argmin())
            v = float(vals[j, i])
            if not np.isfinite(v):
                continue
            if len(marks):
                dx = (marks[:, 0] - lon) * np.cos(np.deg2rad(lat))
                if np.any(np.hypot(dx, marks[:, 1] - lat) < clear_deg):
                    continue
            if boxes:
                px, py = _display_xy(ax, lon, lat)
                if any(x0 <= px <= x1 and y0 <= py <= y1
                       for x0, x1, y0, y1 in boxes):
                    continue
            ink, casing = _ink(v, k['cmap'], k['norm'], k['color'])
            artists.append(ax.text(
                float(lon), float(lat), k['fmt'].format(v), color=ink,
                fontsize=fontsize, fontweight='bold', ha='center',
                va='center', zorder=k['zorder'], clip_on=True,
                transform=ccrs.PlateCarree(),
                path_effects=[pe.withStroke(linewidth=STAMP_STROKE_LW,
                                            foreground=casing),
                              pe.Normal()]))
            drawn += 1
    k['step'] = step
    return drawn, artists


def stamp_temperatures(ax, grid_x, grid_y, values, extent=None, step_deg=None,
                       edge_deg=None, clear_deg=None, fontsize=None,
                       color=STAMP_COLOR, zorder=Z_STAMP, fmt='{:.0f}°F',
                       cmap=None, norm=None, avoid=None, live=True):
    """Print the field's value on a snapped lat/lon lattice. Returns the count.

    `values` is in whatever units the chart's colorbar is in -- this stamps the
    number it is handed and never converts, because the surface products are in
    Fahrenheit and the upper-air ones in Celsius and only the caller knows
    which. `fmt` carries the unit for that reason: it defaults to the suite's
    surface products, and the Celsius ones pass their own.

    `cmap`/`norm` are the ones the FILL was drawn with. Given them, each number
    takes its colour from its own value; without them it falls back to flat
    white.

    `avoid` is [(lon, lat), ...] of MARKERS already spoken for -- city dots,
    jet-max stars, vort crosses; anything landing within `clear_deg` of one is
    dropped. Text does not need to be listed: every label already drawn on the
    axes is measured directly, so call this LAST, once the chart's cities,
    contour labels, H/L stamps and observed numbers are down.

    `live` keeps the field on the axes so the lattice REFINES as the view
    narrows -- 5 degrees over CONUS, 1 degree once you have zoomed into a
    state -- rather than staying at the step the whole domain chose and leaving
    two or three numbers stranded in a tight view. See the live-layer header
    for what that costs (about 0.8 MB) and why it is stored as it is.

    Never raises. It runs inside the draw path of every temperature product,
    and a chart with no numbers on it is a far better outcome than no chart.
    """
    try:
        if values is None:
            return 0
        vals = np.asarray(values, dtype=float)
        gx = np.asarray(grid_x, dtype=float)
        gy = np.asarray(grid_y, dtype=float)
        if vals.shape != gx.shape or vals.ndim != 2 or not np.isfinite(vals).any():
            return 0
        if extent is None:
            extent = list(ax.get_extent(ccrs.PlateCarree()))

        # 1-D axes and a float32 copy: the placement only ever reads one row of
        # each mesh, so keeping the caller's three 2-D arrays alive on the
        # figure would be three times the memory for no more information.
        k = {'lon': np.ascontiguousarray(gx[0, :], dtype=np.float64),
             'lat': np.ascontiguousarray(gy[:, 0], dtype=np.float64),
             'vals': np.ascontiguousarray(vals, dtype=np.float32),
             'step_deg': step_deg, 'edge_deg': edge_deg, 'clear_deg': clear_deg,
             'fontsize': _type_size(ax, fontsize), 'color': color,
             'zorder': zorder, 'fmt': fmt, 'cmap': cmap, 'norm': norm,
             'avoid': list(avoid or []), 'artists': [], 'step': None}

        drawn, artists = _place_lattice(ax, extent, k)
        k['artists'] = artists
        if live:
            _arm_live(ax, extent)['grid'] = k
        if drawn:
            print(f"• Temperature stamps: {drawn} on a {k['step']:g}-deg lattice")
        return drawn
    except Exception as e:
        logging.warning(f"Temperature stamps skipped ({e})")
        return 0


def _place_obs(ax, extent, k):
    """One observation pass against `extent`. Returns (placed, artists)."""
    w, e = float(extent[0]), float(extent[1])
    s_, n_ = float(extent[2]), float(extent[3])
    span = max(e - w, n_ - s_)
    if not np.isfinite(span) or span <= 0:
        return [], []

    fontsize = k['fontsize']
    clear_deg = (k['clear_deg'] if k['clear_deg'] is not None
                 else max(CLEAR_DEG_MIN,
                          span * fontsize * CLEAR_DEG_PER_PT_PER_SPAN))

    # Everything below is in DISPLAY pixels: the packing has to be right on a
    # polar stereographic chart too, where equal steps in longitude are nothing
    # like equal steps across the paper.
    pts_in = k['pts']
    xy = np.array([_display_xy(ax, lo, la) for lo, la, _ in pts_in], dtype=float)
    bb = ax.bbox
    foot_w, foot_h = _obs_footprint(ax, fontsize, _obs_cols(span, k['cols']))
    mx, my = 0.5 * foot_w, 0.5 * foot_h

    marks = np.asarray(list(k['avoid'] or []), dtype=float).reshape(-1, 2)
    boxes = _text_boxes(ax,
                        TEXT_PAD_PT + 0.5 * STAMP_EM_W * fontsize,
                        TEXT_PAD_PT + 0.5 * fontsize)

    kept_xy, placed, artists = [], [], []
    for (lon, lat, val), (px, py) in zip(pts_in, xy):
        if not (np.isfinite(px) and np.isfinite(py)):
            continue                      # outside the projection's domain
        if not (bb.x0 + mx <= px <= bb.x1 - mx
                and bb.y0 + my <= py <= bb.y1 - my):
            continue                      # off the frame, or half off it
        if any(abs(px - kx) < foot_w and abs(py - ky) < foot_h
               for kx, ky in kept_xy):
            continue                      # another station holds this ground
        if len(marks):
            dx = (marks[:, 0] - lon) * np.cos(np.deg2rad(lat))
            if np.any(np.hypot(dx, marks[:, 1] - lat) < clear_deg):
                continue
        if boxes and any(x0 <= px <= x1 and y0 <= py <= y1
                         for x0, x1, y0, y1 in boxes):
            continue
        ink, casing = _ink(val, k['cmap'], k['norm'], k['color'])
        if k['dot']:
            # The dot takes the number's colour and casing too, so the pair
            # reads as one mark rather than a white speck under a red one.
            artists.extend(ax.plot(
                lon, lat, marker='o', markersize=max(1.8, fontsize / 4.5),
                markerfacecolor=ink, markeredgecolor=casing,
                markeredgewidth=0.6, linestyle='none', zorder=k['zorder'],
                clip_on=True, transform=ccrs.PlateCarree()))
        # va='bottom' sets the number's baseline at the station, so it sits
        # directly ON TOP of the dot with no offset arithmetic and no
        # projection-dependent nudge to get wrong.
        artists.append(ax.text(
            lon, lat, k['fmt'].format(val), color=ink, fontsize=fontsize,
            fontweight='bold', ha='center',
            va=('bottom' if k['dot'] else 'center'), zorder=k['zorder'] + 0.05,
            clip_on=True, transform=ccrs.PlateCarree(),
            path_effects=[pe.withStroke(linewidth=STAMP_STROKE_LW,
                                        foreground=casing),
                          pe.Normal()]))
        kept_xy.append((px, py))
        placed.append((lon, lat))
    return placed, artists


def stamp_point_temperatures(ax, points, extent=None, cols=None,
                             fontsize=None, color=STAMP_COLOR, zorder=Z_STAMP,
                             fmt='{:.0f}°F', cmap=None, norm=None,
                             avoid=None, clear_deg=None,
                             dot=True, live=True, on_place=None):
    """Print observed values AT THEIR STATIONS, packed so they cannot collide.
    Returns the count.

    `points` is [(lon, lat, value), ...] BEST FIRST -- the caller's own idea of
    which report deserves a slot when two stations are too close to both have
    one (freshest, most complete). Ordering is the caller's because only the
    caller knows what its network's quality field means.

    Each kept number reserves a box, and a candidate overlapping a reserved box
    is skipped -- the same contract draw_metar_obs uses for the full station
    models. `cols` is how many should span the map; left None it rises as the
    domain shrinks (see _obs_cols), so a tighter sector actually brings more of
    the network out rather than showing the same sixteen readings over less
    ground. It is a TARGET, not a promise: the reserve is floored at the type's
    own footprint, so a domain can never be asked for more numbers than
    physically fit.

    `live` keeps that true for the MAGNIFIER as well as the sector picker -- see
    the live-layer header.

    `dot` marks each station with a small point under its number. Worth the
    ink: on a chart that also carries gridded stamps it is the only thing that
    says which numbers are MEASURED and which are read off a model field.

    Never raises -- see stamp_temperatures.
    """
    try:
        pts_in = [(float(lo), float(la), float(v)) for lo, la, v in (points or [])
                  if v is not None and np.isfinite(float(v))]
        if not pts_in:
            return 0
        if extent is None:
            extent = list(ax.get_extent(ccrs.PlateCarree()))

        k = {'pts': pts_in, 'cols': cols, 'fontsize': _type_size(ax, fontsize),
             'color': color, 'zorder': zorder, 'fmt': fmt, 'cmap': cmap,
             'norm': norm, 'avoid': list(avoid or []), 'clear_deg': clear_deg,
             'dot': dot, 'artists': []}

        placed, artists = _place_obs(ax, extent, k)
        k['artists'] = artists
        if live:
            _arm_live(ax, extent)['obs'] = k
        if placed and callable(on_place):
            try:
                on_place(list(placed))
            except Exception:
                pass
        if placed:
            print(f"• Observed temperature stamps: {len(placed)} stations")
        return len(placed)
    except Exception as exc:                                  # noqa: BLE001
        logging.warning(f"Observed temperature stamps skipped ({exc})")
        return 0
