#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""The state plates' key band -- the legend as plate furniture, not map furniture.

A key parked in a corner of a state map is a plate sitting on the state. On the
GA mesonet analysis it was thirteen entries two columns wide over north Georgia;
on the wide plates (OK, NC, TN, VA) the same key is a bigger fraction of a
shorter map. It covers the ground it is describing, it sits wherever the corner
happens to be rather than anywhere the eye goes looking for it, and it grows on
exactly the days it has the most to say -- a WWA plate's hazard list is a dozen
warning names deep in an active regime.

So the keys move OUT of the map and UNDER it: a strip below the frame, beneath
the longitude labels, exactly as wide as the drawn map, with the entries laid
ACROSS it rather than down the map. This is the same treatment weather_maps.py
gave the global/sector plates in 05325af (`key_plate` / `draw_key_band`), ported
to the state plates -- which could not just call that module's version, because
every state plate picks its own canvas and its own map slot (16x16 through
18x8.0) and the band has to be measured from whatever those turned out to be.

THE BAND COSTS THE MAP NOTHING. `plate()` buys it from the CANVAS: the figure
grows by however many inches are short, the map keeps its inches and its 1:1
degree aspect, and the header keeps its clear air above the frame -- which is
the one thing that is NOT free arithmetic here. The state header is pinned in
figure FRACTIONS near the top (draw_broadcast_header's sub-bar bottom, 0.88), so
a taller canvas walks the banner away from the map unless the map rises with it.
Hence the `/ header_frac` divisor rather than a straight subtraction: the map
climbs by header_frac * grow, which is exactly the distance the banner climbs,
and the gap between them comes out unchanged.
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

__all__ = ["KeySpec", "band_in", "plate", "band_boxes", "draw_key_bands",
           "WX_ROWS", "FCST_ROWS", "SPC_ROWS", "WWA_ROWS"]

KEY_LABEL_IN = 0.30      # the longitude labels' own room under the map frame
KEY_GAP_IN = 0.16        # clear air between bands, and above whatever is below
KEY_PAD_IN = 0.15        # the legend frame's own top + bottom padding
KEY_TITLE_IN = 0.24      # its title row
KEY_ROW_IN = 0.24        # each row of entries
# The three above are a RESERVATION, quoted at the fontsize the caller asks for
# and therefore always a little generous -- _fit_fontsize usually shrinks the
# type, and a band drawn at 9 pt inside room bought for 12 leaves slack. The
# slack lands at the foot of the plate, below the last band, where it reads as
# bottom margin. Keep them a comfortable margin ABOVE the real drawn heights:
# under-buying is the failure that matters (see _repack).
KEY_FS_FLOOR = 6.5       # never shrink the type past this to make a row fit
CREDIT_IN = 0.24         # the "created by: Evan J. Lane" line at the canvas foot
HEADER_BOTTOM_FRAC = 0.88   # draw_broadcast_header's sub-bar bottom

# Row counts each product reserves up front. `plate()` runs at figure-creation
# time, hundreds of lines before the handles exist, so the plate is sized from
# these rather than from a live count -- and `draw_key_bands` is passed the same
# numbers so the band it fills is the band the canvas paid for.
WX_ROWS = (2, 1)         # the mesonet analysis: data key, then flight rules
FCST_ROWS = (1, 1)       # the NDFD forecast plate's own key is five entries
SPC_ROWS = (1,)          # at most six risk categories are ever active
WWA_ROWS = (2,)          # ...but an active regime runs a dozen hazard names
MD_ROWS = (1,)           # an MCD, an MPD, and the base-layer swatch. Never more.
ERO_ROWS = (1,)          # WPC ships four risk categories; five entries with the swatch

# The urban-area tint is base geography, and a key may name it only on a map
# that drew it. Georgia DOT's layer is the only source today; the other 23 states
# skip it, and their keys used to carry an 'Urban Area' swatch anyway, sending
# readers looking for shaded cities that were not there. The layer tags each
# footprint patch with this gid, and urban_area_handle() looks for one.
URBAN_GID = "fb-urban-area"


def urban_area_handle(ax):
    """The 'Urban Area' key entry when `ax` carries an urban footprint (a patch
    tagged URBAN_GID), else None. The swatch is denser than the tint on the map
    (alpha 0.55 vs 0.35) so it still reads as a dark footprint on a white key."""
    try:
        if not any(p.get_gid() == URBAN_GID for p in ax.patches):
            return None
        import matplotlib.patches as mpatches
        return mpatches.Patch(facecolor='#111111', edgecolor='#555555', lw=0.6,
                              alpha=0.55, label='Urban Area')
    except Exception:
        return None


class KeySpec(object):
    """One band: its handles, its title, and the rows it was allotted.

    `rows` is the row count the canvas was sized for (see WX_ROWS and friends),
    not a count derived from the handles -- a WWA plate that happens to have
    three hazards today still draws into the two-row band its figure bought,
    because the figure was sized before anybody knew.
    """

    def __init__(self, handles, title=None, rows=1, fontsize=10,
                 facecolor='white', edgecolor=None, labelcolor=None,
                 title_color=None, framealpha=0.92, stroke='black'):
        self.handles = list(handles or [])
        self.title = title
        self.rows = max(1, int(rows))
        self.fontsize = fontsize
        self.facecolor = facecolor
        self.edgecolor = edgecolor
        self.labelcolor = labelcolor
        self.title_color = title_color
        self.framealpha = framealpha
        self.stroke = stroke


def widen(rows, map_w_in):
    """Rows a key actually needs once the map's WIDTH is known.

    The row counts above are quoted for a wide plate. On a portrait one they
    are a trap: AL's map is 8.5 in across, and thirteen entries in seven equal
    columns there drives `_fit_fontsize` straight to the 6.5 pt floor, which is
    a key you can see but not read. Another row halves the columns and buys back
    most of the type size, at the cost of one KEY_ROW_IN of canvas.

    A pure function of the width on purpose: `plate()` computes that width from
    the figure it is about to make and `draw_key_bands` measures it off the axes
    it ended up with, and the two have to agree without talking. Single-row keys
    are left alone -- they are five entries at most, and splitting five across
    two rows makes a tall narrow plate instead of a strip.
    """
    if rows <= 1:
        return rows
    if map_w_in >= 12.0:
        return rows
    return rows + (1 if map_w_in >= 9.5 else 2)


def band_in(rows=1, titled=True):
    """Inches of band a key needs: its frame padding, its title row if it has
    one, and `rows` rows of entries."""
    return (KEY_PAD_IN + (KEY_TITLE_IN if titled else 0.0)
            + max(1, int(rows)) * KEY_ROW_IN)


def _stack_in(rows_spec):
    """Inches the whole stack of bands occupies, gaps between them included."""
    rows_spec = tuple(rows_spec)
    if not rows_spec:
        return 0.0
    return (sum(band_in(r) for r in rows_spec)
            + KEY_GAP_IN * (len(rows_spec) - 1))


def plate(figsize, rect, rows_spec, extent=None, floor_in=CREDIT_IN,
          header_frac=HEADER_BOTTOM_FRAC):
    """(figsize, map_rect) for a state plate whose keys live UNDER the map.

    Drop this in front of the plate's ``plt.figure(figsize=...)`` and unpack the
    rect where the map slot is declared::

        _FIG_IN, _MAP_RECT = fb_statekey.plate((18.0, 8.0), (0.095, 0.06, 0.83, 0.74),
                                               fb_statekey.WX_ROWS, extent=MAP_EXTENT)
        fig = plt.figure(figsize=_FIG_IN, facecolor=FIG_BG_COLOR)
        ...
        map_x, map_y, map_w, map_h = _MAP_RECT

    The stack needs its own inches plus the longitude labels' strip between the
    map and whatever is already parked at the foot of the canvas (`floor_in` --
    the creator credit on every state plate).

    A domain WIDER than its slot brings some of that room with it: cartopy
    centres the shrunk map in the slot and the slack underneath counts, which is
    why `extent` is worth passing. Most state slots were hand-tuned to be filled
    exactly, so most pay full price. Either way the FIGURE grows by whatever is
    still short and the MAP keeps its inches -- only the canvas gets taller.
    """
    fig_w, fig_h = figsize
    x0, bottom_frac, w_frac, h_frac = rect
    box_w, box_h = w_frac * fig_w, h_frac * fig_h
    bottom = bottom_frac * fig_h

    slack, drawn_w = 0.0, box_w
    if extent:
        lon_span = abs(extent[1] - extent[0]) or 1.0
        lat_span = abs(extent[3] - extent[2]) or 1.0
        drawn_h = min(box_h, box_w * (lat_span / lon_span))
        drawn_w = min(box_w, box_h * (lon_span / lat_span))
        slack = max(0.0, (box_h - drawn_h) / 2.0)   # cartopy centres the shrink

    rows_spec = [widen(r, drawn_w) for r in rows_spec]
    need = KEY_LABEL_IN + _stack_in(rows_spec) + KEY_GAP_IN + floor_in
    grow = max(0.0, (need - bottom - slack) / max(1e-6, header_frac))
    new_h = fig_h + grow
    return ((fig_w, new_h),
            [x0, (bottom + header_frac * grow) / new_h, w_frac, box_h / new_h])


def band_boxes(fig, ax, rows_spec):
    """[(x0, y0, w, h), ...] in FIGURE coords, top band first: the map's own
    DRAWN width (apply_aspect first, so a letterboxed domain gives the width it
    actually occupies rather than its slot's), hung under the longitude labels
    and stacked downward.

    Downward only. What is parked at the foot of the canvas is `plate()`'s
    problem -- it bought the room -- and if the arithmetic ever came up short,
    running onto the credit line is a blemish where riding back up over the map
    is the whole failure this module exists to prevent.
    """
    try:
        ax.apply_aspect()
    except Exception:
        pass
    pos = ax.get_position()
    fig_h = fig.get_size_inches()[1]

    boxes = []
    y = pos.y0 - KEY_LABEL_IN / fig_h
    for r in tuple(rows_spec):
        h = band_in(r) / fig_h
        y -= h
        boxes.append((pos.x0, y, pos.width, h))
        y -= KEY_GAP_IN / fig_h
    return boxes


def _fit_fontsize(handles, map_w_in, fontsize, ncol):
    """Point size at which `ncol` equal columns of `handles` fit across a map
    `map_w_in` wide. ``mode="expand"`` gives every column the SAME width, so the
    binding entry is the longest label, not the total: one 'IFR (Low Clouds/Vis)'
    decides the whole row. Estimated from DejaVu Sans' ~0.55 em average glyph,
    plus the 4.1 em the handle, its pad and the column gap take.
    """
    try:
        widest = max(len(h.get_label() or '') for h in handles)
    except ValueError:
        return fontsize
    want = ncol * (4.1 + 0.55 * widest) * fontsize / 72.0
    if want <= map_w_in or want <= 0:
        return fontsize
    return max(KEY_FS_FLOOR, fontsize * map_w_in / want)


def draw_key_bands(fig, ax, specs, accent='#00BFFF', outline=None):
    """Draw each KeySpec ACROSS its band under the map and return the legends.

    Call this AFTER everything that can move the map's drawn edge -- the header,
    the veil, the colorbars -- since every band is measured from the axes as it
    actually sits. Specs with no handles are skipped, and their band is skipped
    with them so the ones below close up.

    ``mode="expand"`` is the part that matters: without it a legend is as wide as
    its longest label, and the whole point is that this one is as wide as the
    map. ``borderaxespad=0`` too, or matplotlib's default inset leaves it a few
    pixels narrower on each side, which reads as a mistake rather than a margin.
    """
    specs = [s for s in specs if s is not None and s.handles]
    if not specs:
        return []

    fig_w = fig.get_size_inches()[0]
    try:
        ax.apply_aspect()
    except Exception:
        pass
    # the same width `plate()` reserved against, measured rather than predicted
    rows = [widen(s.rows, ax.get_position().width * fig_w) for s in specs]
    boxes = band_boxes(fig, ax, rows)
    legs = []

    for spec, r, (x0, y0, width, band) in zip(specs, rows, boxes):
        ncol = (len(spec.handles) + r - 1) // r
        fs = _fit_fontsize(spec.handles, width * fig_w, spec.fontsize, ncol)
        try:
            leg = fig.legend(handles=spec.handles, loc='upper left',
                             bbox_to_anchor=(x0, y0, width, band),
                             bbox_transform=fig.transFigure, mode='expand',
                             borderaxespad=0.0, ncol=ncol,
                             facecolor=spec.facecolor,
                             edgecolor=spec.edgecolor or accent,
                             framealpha=spec.framealpha, fancybox=True,
                             fontsize=fs, title=spec.title,
                             title_fontsize=max(fs + 1.0, KEY_FS_FLOOR),
                             borderpad=0.45, labelspacing=0.35,
                             handletextpad=0.5, columnspacing=1.2)
        except Exception as e:                # never let a key take a plate down
            logging.warning(f"draw_key_bands: band '{spec.title}' failed: {e}")
            continue

        leg.set_zorder(100)
        # The accent rim, here rather than only in the caller's outline_legend:
        # the forecast plates never had that helper in scope, and a band with a
        # hairline frame next to one with a 1.6 pt cyan rim reads as two
        # different products.
        try:
            leg.get_frame().set_linewidth(1.6)
        except Exception:
            pass
        _style(leg, spec, accent)
        if outline is not None:
            try:
                outline(leg)
            except Exception:
                pass
        legs.append(leg)

    _repack(fig, ax, legs)
    return legs


def _repack(fig, ax, legs):
    """Close the stack up against its MEASURED heights.

    The band each key was allotted is a worst case: `plate()` had to size the
    canvas hundreds of lines before the handles existed, from the fontsize the
    caller ASKED for -- and `_fit_fontsize` then routinely shrinks a thirteen-
    entry key to half that to get it across the map. A band sized for 12 pt with
    7 pt type in it leaves a hole, and the hole lands between the two keys where
    it reads as a mistake rather than as a margin.

    So once they are drawn and measurable, they are re-hung: same top edge under
    the longitude labels, real heights, one KEY_GAP_IN between. The canvas keeps
    the inches it over-bought -- that surplus is background at the foot of the
    plate, where nothing is looking.
    """
    if not legs:
        return
    try:
        renderer = fig.canvas.get_renderer()
    except Exception:
        return                      # no renderer: leave the reserved layout be

    fig_h = fig.get_size_inches()[1]
    px_h = fig_h * fig.dpi
    heights = []
    for leg in legs:
        try:
            heights.append(leg.get_window_extent(renderer).height / px_h)
        except Exception:
            return                  # can't measure one, don't move any of them

    gap = KEY_GAP_IN / fig_h
    pos = ax.get_position()
    # Hung from the map, never pushed back up toward it. If a key ever came out
    # TALLER than the room bought for it, the stack should run down into the
    # bottom margin -- crowding the credit line is a blemish, covering the map
    # is the whole thing this exists to prevent.
    y = pos.y0 - KEY_LABEL_IN / fig_h

    for leg, h in zip(legs, heights):
        y -= h
        leg.set_bbox_to_anchor((pos.x0, y, pos.width, h))
        y -= gap


def _style(leg, spec, accent):
    """House lettering: the accent, bold, over a thin black stroke so the type
    holds up against the plate whichever way the theme goes."""
    import matplotlib.patheffects as pe

    stroke = ([pe.withStroke(linewidth=2.0, foreground=spec.stroke), pe.Normal()]
              if spec.stroke else None)
    color = spec.labelcolor or accent
    for t in leg.get_texts():
        t.set_color(color)
        t.set_fontweight('bold')
        if stroke:
            t.set_path_effects(stroke)
    title = leg.get_title()
    if title is not None:
        title.set_color(spec.title_color or color)
        title.set_fontweight('bold')
        if stroke:
            title.set_path_effects(stroke)
