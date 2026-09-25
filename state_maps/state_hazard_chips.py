#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Name chips for the state hazard maps: where a chip goes, and what happens
when one cannot be drawn.

Every <ab>_wwa.py drops a chip ("FLASH FLOOD\\nWARNING") on each hazard polygon
it draws, so the hazard is findable without matching a hatch against the
legend. The 24 files used to carry 24 copies of the placement; they now call
draw_chip() here, and keep only their own wording (_label_text) and ink.

WHERE A CHIP GOES. Just above the polygon's top edge, the way an SPC watch box
carries its 'WW ###', because a storm-based warning is often no bigger than the
label and a centered chip would hide the very box it names. Below the bottom
edge when the top is against the map frame, and inside the polygon
(representative_point, which is interior even on a crescent) when neither edge
has room.

WHEN CHIPS COLLIDE. Training storms put two or three warning boxes side by
side, which is the common case for flash flooding. The old rule moved a
colliding chip straight up by 6% of the map's height, twice, and then placed it
anyway: on Ohio that is 0.27 deg a step, and the Knox County Flash Flood
Warning's chip landed 0.63 deg -- some 70 km -- above its box. Now every
candidate stays against its own polygon. The ladder is sideways by one chip
width at the preferred edge first, then the other edge, then inside; if all of
those are taken the chip goes on its first choice regardless, because a chip
that touches another is still next to its own box, and one that walked off to
find room names empty ground. Chip sizes are measured from the rendered text,
not assumed as a fraction of the map, so a one-line "FLOOD WATCH" and a
two-line "SPECIAL WEATHER STATEMENT" each claim the room they really take.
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

import matplotlib.patheffects as pe
from shapely.geometry import Polygon as ShpPolygon

# Chip styling. The measurement below depends on these, so they live together.
FONTSIZE = 7.5
LINESPACING = 1.15
BOX_PAD = 0.28          # FancyBboxPatch pad, in fractions of the font size
BOX_LW = 1.1            # chip rim, points

# Spacing, as fractions of the map's own span: a chip is a fixed size on the
# page, so what it covers in degrees depends on the state. Fractions keep the
# spacing the same from Louisiana's 5.7-deg window to North Carolina's 9.6.
PAD_FRAC = 0.018        # gap between a chip and its polygon's edge (of the height)
EDGE_FRAC = 0.02        # room a chip keeps from the map frame (of each span)
SIDE_STEP = 1.05        # a sideways move, in chip widths


def _clear(x, y, w, h, placed):
    """True if a w-by-h chip centered on (x, y) misses every (x, y, w, h) chip
    already in `placed`. Both widths count: a wide two-line chip and a short
    one-liner collide by their combined half-widths, not by one of them."""
    for px, py, pw, ph in placed:
        if abs(x - px) < (w + pw) * 0.5 and abs(y - py) < (h + ph) * 0.5:
            return False
    return True


def choose_spot(bounds, inside, size, extent, placed):
    """Center (x, y) for a chip of `size` (w, h degrees) naming the polygon
    whose bounds are (minx, miny, maxx, maxy). `inside` is a point interior to
    that polygon, `extent` the map frame [lon_min, lon_max, lat_min, lat_max],
    and `placed` the (x, y, w, h) chips already on this map. Pure: no drawing.

    Every candidate is next to the polygon -- within one gap plus one chip of
    its edge, and within one chip width sideways -- so no chip ever ends up
    naming ground away from its own box. See the module docstring for the
    order and why it gives up rather than keep looking."""
    minx, miny, maxx, maxy = bounds
    w, h = size
    lon_min, lon_max, lat_min, lat_max = extent
    dlon, dlat = lon_max - lon_min, lat_max - lat_min
    pad = PAD_FRAC * dlat
    edge_x, edge_y = EDGE_FRAC * dlon, EDGE_FRAC * dlat
    cx = (minx + maxx) / 2

    rows = []
    above = maxy + pad + h / 2
    if above + h / 2 <= lat_max - edge_y:
        rows.append((cx, above))
    below = miny - pad - h / 2
    if below - h / 2 >= lat_min + edge_y:
        rows.append((cx, below))
    ix, iy = inside
    y_lo, y_hi = lat_min + edge_y + h / 2, lat_max - edge_y - h / 2
    rows.append((ix, min(max(iy, y_lo), y_hi) if y_lo <= y_hi else iy))

    x_lo, x_hi = lon_min + edge_x + w / 2, lon_max - edge_x - w / 2

    def _in_frame(x):
        return min(max(x, x_lo), x_hi) if x_lo <= x_hi else (lon_min + lon_max) / 2

    first = None
    for rx, ry in rows:
        for k in (0, -1, 1):
            x = _in_frame(rx + k * SIDE_STEP * w)
            if first is None:
                first = (x, ry)
            if _clear(x, ry, w, h, placed):
                return x, ry
    return first


def chip_size(ax, text):
    """(width, height) of a chip reading `text`, in the axes' data degrees,
    measured from the rendered text plus the box's pad and rim.

    Falls back to an estimate from the character count when the canvas has no
    renderer to measure with."""
    fig = ax.figure
    scale = fig.dpi / 72.0
    pad_px = 2 * (BOX_PAD * FONTSIZE + BOX_LW) * scale
    try:
        renderer = fig.canvas.get_renderer()
        probe = fig.text(0, 0, text, fontsize=FONTSIZE, fontweight='bold',
                         linespacing=LINESPACING)
        try:
            bb = probe.get_window_extent(renderer)
        finally:
            probe.remove()
        w_px, h_px = bb.width + pad_px, bb.height + pad_px
    except Exception:
        lines = str(text).split("\n")
        w_px = 0.62 * FONTSIZE * max(len(s) for s in lines) * scale + pad_px
        h_px = 1.2 * LINESPACING * FONTSIZE * len(lines) * scale + pad_px
    ax_bb = ax.bbox
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    return (abs(x1 - x0) * w_px / ax_bb.width,
            abs(y1 - y0) * h_px / ax_bb.height)


def _polygons(rings):
    polys = []
    for ring in rings:
        if len(ring) < 3:
            continue
        p = ShpPolygon(ring)
        if not p.is_valid:
            p = p.buffer(0)
        if not p.is_empty and p.area > 0:
            polys.append(p)
    return polys


def draw_chip(ax, rings, text, color, ink, extent=None, zorder=32,
              clip_patch=None, placed=None):
    """Draw one name chip for the largest of `rings` and return its Text, or
    None when the rings hold no polygon to name.

    `placed` is the per-map list this chip joins, so later chips steer clear of
    it. Raises on a real failure: the caller logs it and records it with
    note_lost_chip(), which is what keeps a broken chip from vanishing in
    silence the way every chip did before bc43bcd."""
    import cartopy.crs as ccrs

    polys = _polygons(rings)
    if not polys:
        return None
    big = max(polys, key=lambda p: p.area)
    if extent is None:
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        extent = [min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)]
    w, h = chip_size(ax, text)
    rp = big.representative_point()
    x, y = choose_spot(big.bounds, (rp.x, rp.y), (w, h), extent,
                       placed if placed is not None else [])
    if placed is not None:
        placed.append((x, y, w, h))
    txt = ax.text(x, y, text, ha='center', va='center',
                  fontsize=FONTSIZE, fontweight='bold', color=ink,
                  linespacing=LINESPACING, zorder=zorder,
                  transform=ccrs.PlateCarree(),
                  bbox=dict(boxstyle=f"round,pad={BOX_PAD}", facecolor=color,
                            edgecolor='black', linewidth=BOX_LW, alpha=0.93))
    txt.set_path_effects([pe.withStroke(linewidth=2.0, foreground='black')]
                         if ink == 'white' else
                         [pe.withStroke(linewidth=2.0, foreground='white')])
    if clip_patch:
        txt.set_clip_path(clip_patch)
    return txt


def note_lost_chip(ax, exc):
    """Record a chip that could not be drawn in the softfail ledger, once per
    map. The caller's own warning names each chip in the log; the ledger and
    the exit census count LAYERS, and a failure that takes out every chip is
    one lost layer, not one per warning on the map. Never raises."""
    try:
        if getattr(ax, "_fb_chip_loss_noted", False):
            return
        ax._fb_chip_loss_noted = True
        import fb_softfail
        # _depth=3 points the entry at the hazard map's handler, not at here.
        fb_softfail.record(fb_softfail.LAYER, "hazard name chips", exc, _depth=3)
    except Exception as e:                                   # noqa: BLE001
        logging.debug(f"hazard chip loss not recorded: {e}")
