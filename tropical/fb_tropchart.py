#!/usr/bin/env python3
"""fb_tropchart.py — the basin plate the tropical environment charts share.

WHY THIS EXISTS. The Atlantic / E. Pacific / W. Pacific products in this suite
grew as near-identical twins: atl_sst_currents.py, epac_sst_currents.py and
wpac_sst_currents.py each carry their own copy of the same 150 lines of glass
plate, cyan frame, gridliner, colorbar panel, emblem badge and timestamped
save. That was fine for three charts. It is not fine for the environment set
that joined them in 2026-09 (SST anomaly and its two companions, mid-level dry
air, Saharan dust, deep-layer steering, ocean heat) — five products across
three basins is fifteen copies of a plate nobody would remember to fix in all
fifteen places.

So the plate lives here ONCE, and the new products describe what goes on it.
The three original SST scripts are deliberately left alone: they work, it is
peak season, and the whole point of this module is that nothing had to be
rewritten to get the next chart drawn the same way. They are what this module
was copied FROM, so the family still reads as one family — same figure
background, same #00BFFF accent, same margins, same stamp line, same
_YYYY_MM_DD_HHMMZ output name.

WHAT IT DOES NOT DO. No data. No fetching, no caching, no science: a caller
hands it arrays it already has and gets a figure with the house furniture on
it. `fb_gfsbox` is the matching data half for the GFS-driven products.

THE GEOMETRY, because two products already got it wrong by guessing: the map
axes is placed in INCHES from the figure edges (not fractions), because the
bottom margin has to hold the gridliner's longitude labels AND the colorbar
panels below them, and the top margin has to hold the title plate and the
badge without either one touching the map frame. Ask for the plate, draw into
`.ax`, add colorbars by fraction-of-map-width, then `finish()`.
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
import os
from datetime import datetime, timezone

import numpy as np
import matplotlib
matplotlib.use("Agg")                      # headless, like every render here
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib import patheffects
from matplotlib.patches import FancyBboxPatch, Rectangle
import cartopy.crs as ccrs
import cartopy.feature as cfeature

import fb_banner                            # broadcast banner (house header)

try:                                        # in-map watermark (never fatal)
    from fb_watermark import draw_map_watermark
except Exception:                           # noqa: BLE001
    draw_map_watermark = None

log = logging.getLogger("fb_tropchart")

# --- FrostByte glass theme accents (same values the SST charts use) ---
GLASS_ACCENT = "#00BFFF"
GLASS_FILL = "#222A35"
LAND_FILL = "#1C1F28"
SEA_FILL = "#2B2B2B"
FIG_BG = "#333333"
BYLINE_GRAY = "#9AA0A6"

# The basin windows, taken from the products they have to pair with: the
# genesis outlook, the shear map and the SST chart for each basin, so an
# environment chart can be laid beside any of them and read at the same scale.
#
# `ref_box` is the basin's own reference area — the box an areal mean is
# quoted over on charts that quote one. The Atlantic's is the MDR proper
# (10-20N, 20-60W); the Pacific basins have no equally canonical box, so they
# get their main genesis belt, named as such rather than borrowed from the
# Atlantic's literature.
BASINS = {
    "atl": {
        "pretty": "Atlantic",
        "extent": (-100.0, 5.0, 5.0, 50.0),
        "ref_box": (-60.0, -20.0, 10.0, 20.0),
        "ref_name": "Main Development Region (10-20N, 20-60W)",
        "lon_convention": "signed",          # window straddles Greenwich
    },
    "epac": {
        "pretty": "E. Pacific",
        "extent": (-180.0, -75.0, 0.0, 35.0),
        "ref_box": (-140.0, -95.0, 8.0, 18.0),
        "ref_name": "E. Pacific genesis belt (8-18N, 95-140W)",
        "lon_convention": "signed",
    },
    "wpac": {
        "pretty": "W. Pacific",
        "extent": (100.0, 180.0, 0.0, 40.0),
        "ref_box": (130.0, 170.0, 5.0, 20.0),
        "ref_name": "W. Pacific monsoon trough (5-20N, 130-170E)",
        "lon_convention": "positive",        # stays on OISST's own 0-360 axis
    },
}

# Every spelling of a basin the GUI, the rota and a person at a command line
# might use. ATCF basin codes included because fb_trop_auto speaks those, and
# CP (NHC's Central Pacific) shares the E. Pacific window exactly as it shares
# the E. Pacific scripts.
_ALIASES = {
    "atl": "atl", "al": "atl", "atlantic": "atl", "north atlantic": "atl",
    "epac": "epac", "ep": "epac", "cp": "epac", "e. pacific": "epac",
    "east pacific": "epac", "eastern pacific": "epac", "epac/cpac": "epac",
    "wpac": "wpac", "wp": "wpac", "w. pacific": "wpac",
    "west pacific": "wpac", "western pacific": "wpac",
}


def basin_slug(name):
    """'atl' | 'epac' | 'wpac' for any spelling the suite uses. Raises
    ValueError on anything else, because a mistyped basin must not silently
    render the Atlantic and call itself the Pacific."""
    key = str(name or "").strip().lower()
    slug = _ALIASES.get(key)
    if slug is None:
        raise ValueError(
            f"unknown basin {name!r}; try one of: atl, epac, wpac")
    return slug


def basin(name):
    """The basin's record (see BASINS), by any spelling."""
    return BASINS[basin_slug(name)]


def basin_choices():
    """The --basin values to advertise, in the suite's usual basin order."""
    return ("atl", "epac", "wpac")


def ref_box_mean(field, lons, lats, box):
    """Area-weighted mean of `field` inside `box` = (lon0, lon1, lat0, lat1).

    cos(latitude) weighted, because a degree of longitude is not a degree of
    distance and a plain .mean() over a 10-degree-tall box quietly weights its
    poleward rows too heavily. NaN-tolerant (the ocean fields arrive land-
    masked); returns None when the box holds no data at all, which is the
    honest answer for a window that does not reach the box.
    """
    lons = np.asarray(lons, dtype="float64")
    lats = np.asarray(lats, dtype="float64")
    if lons.ndim == 1 and lats.ndim == 1:
        lon2, lat2 = np.meshgrid(lons, lats)
    else:
        lon2, lat2 = lons, lats
    lon0, lon1, lat0, lat1 = (float(v) for v in box)
    # A window kept on a 0-360 axis and a box written in signed degrees are
    # the same place; compare in the field's own convention.
    if float(np.nanmin(lon2)) >= 0.0 and lon0 < 0.0:
        lon0, lon1 = lon0 % 360.0, lon1 % 360.0
    sel = ((lon2 >= min(lon0, lon1)) & (lon2 <= max(lon0, lon1))
           & (lat2 >= lat0) & (lat2 <= lat1))
    vals = np.asarray(field, dtype="float64")
    if vals.shape != sel.shape or not sel.any():
        return None
    w = np.cos(np.deg2rad(lat2)) * sel
    good = np.isfinite(vals) & (w > 0)
    if not good.any():
        return None
    return float(np.sum(vals[good] * w[good]) / np.sum(w[good]))


class BasinPlate:
    """One basin map on the FrostByte glass plate.

    plate = BasinPlate("atl", ...)        # figure + map axes, sized to the box
    plate.ax.contourf(...)                 # whatever the product draws
    plate.features()                       # land, coast, borders, graticule
    plate.colorbar(fill, 0.065, 0.38, "Sea Surface Temperature Anomaly (C)")
    plate.finish(title, subtitle, stamps, out_path)
    """

    def __init__(self, name, fig_width=16.0, top_in=1.6, bottom_in=1.55,
                 side_in=0.5, note_room=False):
        self.slug = basin_slug(name)
        self.rec = BASINS[self.slug]
        self.extent = list(self.rec["extent"])
        lon0, lon1, lat0, lat1 = self.extent

        # The bottom margin is a stack, from the map down: the gridliner's
        # longitude labels, the colorbar panels, and (when asked for) the note
        # panel. Reserving the note's strip here is what keeps a two-line
        # caption from being drawn straight over the colorbar it explains.
        self.note_room = bool(note_room)
        self.note_in = 0.85 if self.note_room else 0.0
        bottom_in = float(bottom_in) + self.note_in

        self.fig_width = float(fig_width)
        ax_w_in = self.fig_width - 2 * side_in
        ax_h_in = ax_w_in / ((lon1 - lon0) / (lat1 - lat0))
        self.fig_height = ax_h_in + top_in + bottom_in

        self.fig = plt.figure(figsize=(self.fig_width, self.fig_height),
                              facecolor=FIG_BG)
        self.x0 = side_in / self.fig_width
        self.y0 = bottom_in / self.fig_height
        self.w = ax_w_in / self.fig_width
        self.h = ax_h_in / self.fig_height

        self.ax = self.fig.add_axes([self.x0, self.y0, self.w, self.h],
                                    projection=ccrs.PlateCarree())
        self.ax.set_facecolor(SEA_FILL)
        self.ax.set_extent(self.extent, crs=ccrs.PlateCarree())

        # What lands in the bottom margin, so finish() can centre it under
        # the map (see _centre_bottom_furniture).
        self._bar_items = []
        self._note_items = []
        self.text_outline = [patheffects.Stroke(linewidth=2.5, foreground="black"),
                             patheffects.Normal()]
        self.line_outline = [patheffects.Stroke(linewidth=1.5, foreground="black"),
                             patheffects.Normal()]
        self._bars = 0

    # --- geography ------------------------------------------------------
    def features(self, states=True, land_zorder=4.0):
        """Dark land under cyan coast/borders, the dashed graticule with
        labels on the left and bottom only, and the cyan map frame. Called
        AFTER the data layers so land covers a field that ran ashore (the
        ocean products all carry land-masked grids, and the ones that do not
        should not paint over Africa)."""
        ax = self.ax
        ax.add_feature(cfeature.LAND.with_scale("10m"), facecolor=LAND_FILL,
                       zorder=land_zorder)
        ax.add_feature(cfeature.LAKES.with_scale("10m"), facecolor=SEA_FILL,
                       zorder=land_zorder + 0.1)
        ax.add_feature(cfeature.COASTLINE.with_scale("10m"), linewidth=1.2,
                       edgecolor=GLASS_ACCENT, zorder=land_zorder + 0.5)
        ax.add_feature(cfeature.BORDERS.with_scale("10m"), linewidth=0.9,
                       edgecolor=GLASS_ACCENT, alpha=0.9, zorder=land_zorder + 0.5)
        if states:
            ax.add_feature(cfeature.STATES.with_scale("10m"), linewidth=0.6,
                           edgecolor=GLASS_ACCENT, alpha=0.8,
                           zorder=land_zorder + 0.5)

        gl = ax.gridlines(draw_labels=True, alpha=0.45, color="#8FA6FF",
                          linestyle=(0, (4, 4)), linewidth=0.6, zorder=5,
                          path_effects=self.line_outline)
        gl.top_labels = False
        gl.right_labels = False
        gl.xlabel_style = {"size": 10, "color": "white",
                           "path_effects": self.text_outline}
        gl.ylabel_style = {"size": 10, "color": "white",
                           "path_effects": self.text_outline}

        mx0, mx1 = ax.get_xlim()
        my0, my1 = ax.get_ylim()
        ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0,
                               transform=ax.transData, fill=False,
                               edgecolor=GLASS_ACCENT, linewidth=2.5,
                               zorder=30, clip_on=False))
        return gl

    def box(self, box, label=None, color="black", lw=1.6):
        """Outline a reference area (the MDR, a genesis belt) on the map, with
        its name at the top-left corner. This is how a quoted areal mean says
        WHERE it was taken — a number with no box on the map is a number
        nobody can check."""
        lon0, lon1, lat0, lat1 = (float(v) for v in box)
        if self.extent[0] >= 0.0 and lon0 < 0.0:
            lon0, lon1 = lon0 % 360.0, lon1 % 360.0
        rect = Rectangle((min(lon0, lon1), lat0),
                         abs(lon1 - lon0), lat1 - lat0,
                         transform=ccrs.PlateCarree(), fill=False,
                         edgecolor=color, linewidth=lw,
                         linestyle=(0, (6, 3)), zorder=6.5)
        # Cased in white: a dashed black box over a pale anomaly fill is
        # invisible, and a dashed white one over a deep-red patch is too.
        rect.set_path_effects([patheffects.Stroke(linewidth=lw + 2.0,
                                                  foreground="white"),
                               patheffects.Normal()])
        self.ax.add_patch(rect)
        if label:
            # White on the black outline, never the box's own color: a black
            # label carrying a black stroke is a smudge.
            self.ax.text(min(lon0, lon1) + 0.4, lat1 + 0.5, label,
                         transform=ccrs.PlateCarree(), color="white",
                         fontsize=9, fontweight="bold", va="bottom",
                         ha="left", path_effects=self.text_outline, zorder=6.6)

    # --- colorbars ------------------------------------------------------
    def colorbar(self, mappable, x_frac, w_frac, title, ticks=None,
                 extend=None, fmt=None):
        """One glass-panel horizontal colorbar in the bottom margin.

        x_frac / w_frac position the BAR as fractions of the map-axes width;
        the panel wraps it with padding. Vertical geometry is in inches from
        the figure bottom: the panel spans 0.30-1.20 in, leaving the strip
        above it (up to the axes) for the gridliner's longitude labels, so a
        bar never covers map data and never clashes with the cyan frame.
        """
        fig, fh = self.fig, self.fig_height
        base = 0.30 + self.note_in
        panel_y, panel_h = base / fh, 0.90 / fh
        cax_y, cax_h = (base + 0.35) / fh, 0.19 / fh
        # NO CYAN RING (Evan, 2026-09-20: "the colorbar doesnt need the cyan
        # ring/box around it"). The panel stays -- it is what keeps the tick
        # labels off the map's own background -- but edgeless, so what reads
        # as a bar is the bar. The note panel below keeps its outline: it is
        # a block of prose and wants an edge to be a block.
        panel = FancyBboxPatch(
            (self.x0 + (x_frac - 0.017) * self.w, panel_y),
            (w_frac + 0.034) * self.w, panel_h,
            boxstyle="round,pad=0,rounding_size=0.008",
            transform=fig.transFigure, facecolor=GLASS_FILL, alpha=0.85,
            edgecolor="none", zorder=30.5, mutation_aspect=0.5)
        fig.add_artist(panel)
        cax = fig.add_axes([self.x0 + x_frac * self.w, cax_y,
                            w_frac * self.w, cax_h], zorder=31)
        self._bar_items += [panel, cax]
        kw = {}
        if extend:
            kw["extend"] = extend
        if ticks is not None:
            kw["ticks"] = ticks
        if fmt is not None:
            kw["format"] = fmt
        cb = fig.colorbar(mappable, cax=cax, orientation="horizontal", **kw)
        cb.outline.set_visible(False)      # ...nor a rim on the bar itself
        cax.tick_params(colors="white", labelsize=9)
        for t in cax.get_xticklabels():
            t.set_fontweight("bold")
            t.set_path_effects(self.text_outline)
        cax.set_title(title, color="white", fontsize=10, fontweight="bold",
                      path_effects=self.text_outline, pad=4)
        self._bars += 1
        return cb

    def note(self, text, x_frac=0.065, w_frac=0.87, fontsize=9.5,
             max_lines=2):
        """A glass note panel in the strip BELOW the colorbars — for the
        sentences a chart needs to be read honestly: what the anomaly is a
        departure from, which cycle the fields came from, what the quoted
        areal mean was taken over.

        The text is WRAPPED and, if it still will not fit, shrunk — measured
        against the panel with the renderer, not guessed at. The first version
        of this ran a sentence straight out of the panel and off the figure,
        which is the one failure mode a caption must not have: the part that
        got cut was the part explaining what the colors meant.

        Needs BasinPlate(note_room=True); without it there is no strip and the
        panel would be drawn over the colorbar.
        """
        if not self.note_room:
            log.warning("note() on a plate with no note_room; skipping it "
                        "rather than drawing over the colorbar.")
            return
        fig, fh = self.fig, self.fig_height
        avail = w_frac * self.w - 0.012          # figure fractions, minus pad
        lines, fs = [text], fontsize
        for fs in (fontsize, fontsize - 0.5, fontsize - 1.0, fontsize - 1.5,
                   fontsize - 2.0):
            lines = _wrap_to_width(fig, text, avail, fs)
            if len(lines) <= max_lines:
                break
        lines = lines[:max_lines]
        panel_h = (0.46 if len(lines) < 2 else 0.70) / fh
        panel_y = 0.26 / fh
        panel = FancyBboxPatch(
            (self.x0 + (x_frac - 0.012) * self.w, panel_y),
            (w_frac + 0.024) * self.w, panel_h,
            boxstyle="round,pad=0,rounding_size=0.008",
            transform=fig.transFigure, facecolor=GLASS_FILL, alpha=0.85,
            edgecolor=GLASS_ACCENT, linewidth=1.2, zorder=30.5,
            mutation_aspect=0.5)
        fig.add_artist(panel)
        self._note_items.append(panel)
        step = panel_h / (len(lines) + 1)
        for i, line in enumerate(lines):
            self._note_items.append(fig.text(
                self.x0 + x_frac * self.w,
                panel_y + panel_h - (i + 1) * step, line, color="white",
                fontsize=fs, fontweight="bold", va="center", ha="left",
                path_effects=self.text_outline, zorder=31))

    # --- bottom margin ----------------------------------------------------
    @staticmethod
    def _xspan(obj):
        """(left, right) of one piece of bottom furniture, in figure x."""
        pos = getattr(obj, "get_position", None)
        if pos is not None and hasattr(obj, "set_position"):
            p = pos()
            if hasattr(p, "x0"):                 # an Axes' Bbox
                return float(p.x0), float(p.x1)
            return float(p[0]), float(p[0])      # a Text
        return float(obj.get_x()), float(obj.get_x() + obj.get_width())

    @staticmethod
    def _xshift(obj, dx):
        pos = getattr(obj, "get_position", None)
        if pos is not None and hasattr(obj, "set_position"):
            p = pos()
            if hasattr(p, "x0"):
                obj.set_position([p.x0 + dx, p.y0, p.width, p.height])
            else:
                obj.set_position((p[0] + dx, p[1]))
            return
        obj.set_x(obj.get_x() + dx)

    def _centre_bottom_furniture(self):
        """Centre the colorbar(s), and the note, under the MAP.

        The bars are placed by fractions of the map width that each product
        chose, and a product asking for one 38%-wide bar at 6.5% got it hard
        against the left edge with half the strip empty beside it -- which is
        what the eye reads as a chart that was not finished (Evan, 2026-09-20:
        "center in the colorbar and legend"). Both looks, because the bottom
        margin is the same in both; only the header differs.

        The GROUP moves, not each piece: a two-bar plate keeps the order and
        the spacing it laid out, and the note's lines travel with the panel
        they sit in."""
        mid = self.x0 + self.w / 2.0
        for group in (self._bar_items, self._note_items):
            if not group:
                continue
            spans = [self._xspan(o) for o in group]
            dx = mid - (min(a for a, _ in spans) + max(b for _, b in spans)) / 2.0
            if abs(dx) < 1e-4:
                continue
            for o in group:
                try:
                    self._xshift(o, dx)
                except Exception:                 # noqa: BLE001
                    pass

    # --- header + save --------------------------------------------------
    def finish(self, title, subtitle, stamps, output_path, dpi=150,
               watermark=True):
        """Title plate, emblem badge, byline, banner, watermark, save.

        `stamps` is the valid line's pieces (data times, ages, the plotted
        time) — joined with the family's "   |   ". Returns the real path
        written, which carries the _YYYY_MM_DD_HHMMZ stamp the outlooks use,
        so a day of runs does not overwrite itself.
        """
        fig = self.fig
        self._centre_bottom_furniture()
        now = datetime.now()
        now_utc = datetime.now(timezone.utc)
        stamps = [s for s in (stamps or []) if s]
        stamps.append(f"Plotted {now_utc.strftime('%d/%H%MZ')} "
                      f"({now.strftime('%I:%M %p %a %b %d %Y')})")
        valid_str = "   |   ".join(stamps)
        title_main = f"{title}\n{subtitle}" if subtitle else title

        # Size the plate and badge to FIT the top margin, so neither sits on
        # the map frame (the fixed fractions this replaced overflowed on the
        # taller basins).
        top_margin = 1.0 - (self.y0 + self.h)
        gap = min(0.012, top_margin * 0.12)
        plate_x = self.x0 - 0.006
        plate_h = min(0.115, top_margin - 2 * gap)
        plate_bottom = (self.y0 + self.h) + gap
        hdr_mark = fb_banner.mark(fig)      # legacy header, lifted off below
        t_main = fig.text(self.x0 + 0.005, plate_bottom + 0.70 * plate_h,
                          title_main, fontsize=14, fontweight="bold",
                          color="white", va="center", ha="left",
                          path_effects=self.text_outline, zorder=9)
        t_valid = fig.text(self.x0 + 0.005, plate_bottom + 0.24 * plate_h,
                           valid_str, fontsize=11, fontweight="bold",
                           color=GLASS_ACCENT, va="center", ha="left",
                           path_effects=self.text_outline, zorder=9)
        try:
            rend = fig.canvas.get_renderer()
        except AttributeError:
            fig.canvas.draw()
            rend = fig.canvas.get_renderer()
        text_right = max(t.get_window_extent(renderer=rend).x1
                         for t in (t_main, t_valid)) / fig.bbox.width
        plate_w = min(text_right + 0.022,
                      (self.x0 + self.w) - 0.13) - plate_x
        fig.add_artist(FancyBboxPatch(
            (plate_x, plate_bottom), plate_w, plate_h,
            boxstyle="round,pad=0,rounding_size=0.012",
            transform=fig.transFigure, facecolor=GLASS_FILL, alpha=0.72,
            edgecolor=GLASS_ACCENT, linewidth=2.0, zorder=8,
            mutation_aspect=0.5))

        badge_left, credit_cy = self._badge(top_margin, gap)
        fig.text(badge_left - 0.006, credit_cy, "created by: Evan J. Lane",
                 ha="right", va="center", fontsize=7, color=BYLINE_GRAY,
                 zorder=13)
        fb_banner.replace_legacy_header(
            fig, title_main.split("\n")[0],
            "   .   ".join(title_main.split("\n")[1:] + [valid_str]),
            marker=hdr_mark)

        out_dir, out_file = os.path.split(output_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        base, ext = os.path.splitext(out_file)
        final = os.path.join(out_dir, f"{base}_"
                             f"{now_utc.strftime('%Y_%m_%d_%H%MZ')}{ext or '.png'}")
        if watermark and draw_map_watermark:
            draw_map_watermark(self.ax)
        plt.savefig(final, dpi=dpi, facecolor=fig.get_facecolor(), pad_inches=0)
        plt.close(fig)
        print(f"✅ Generated {final}")
        return final

    def _badge(self, top_margin, gap):
        """The emblem at the top right, with the drawn-banner fallback for an
        install whose SVG rasterizer is missing. Returns (badge_left,
        credit_center_y) for the byline beside it."""
        fig = self.fig
        right_edge = self.x0 + self.w
        try:
            from tropical_outlook_wpac import draw_frostbyte_icon, BADGE_SIZE
        except Exception as e:                                 # noqa: BLE001
            log.debug("emblem unavailable (%s); drawing the word mark.", e)
            draw_frostbyte_icon, BADGE_SIZE = None, 0.122
        badge_h = min(BADGE_SIZE, top_margin - 2 * gap)
        badge_bottom = (self.y0 + self.h) + (top_margin - badge_h) / 2.0
        badge_left = (draw_frostbyte_icon(fig, right_edge, badge_bottom, badge_h)
                      if draw_frostbyte_icon else None)
        credit_cy = badge_bottom + badge_h / 2.0
        if badge_left is not None:
            return badge_left, credit_cy

        banner_w = 0.115
        banner_h = min(0.052, top_margin - 2 * gap)
        badge_left = right_edge - banner_w
        banner_bottom = (self.y0 + self.h) + (top_margin - banner_h) / 2.0
        bx = fig.add_axes([badge_left, banner_bottom, banner_w, banner_h],
                          zorder=12)
        base = np.array(mcolors.to_rgb(GLASS_ACCENT))
        grad = np.empty((128, 1, 3))
        for i in range(128):
            grad[i, 0] = np.clip(base * (0.55 + 0.75 * (1 - i / 127.0)), 0, 1)
        bx.imshow(grad, extent=[0, 1, 0, 1], aspect="auto", origin="lower")
        bx.set_xlim(0, 1)
        bx.set_ylim(0, 1)
        bx.axis("off")
        bx.add_patch(FancyBboxPatch((0.02, 0.10), 0.96, 0.80,
                                    boxstyle="round,pad=0,rounding_size=0.16",
                                    transform=bx.transAxes, facecolor="none",
                                    edgecolor="white", lw=1.8))
        bx.text(0.5, 0.5, "FROSTBYTE", transform=bx.transAxes, ha="center",
                va="center", color="white", fontsize=13, fontweight="bold",
                path_effects=self.text_outline)
        return badge_left, banner_bottom + banner_h / 2.0


def smooth(field, sigma=2.0):
    """A light Gaussian smooth before CONTOURING a model field.

    Not cosmetic vandalism: a contour of a raw quarter-degree (or interpolated
    twelfth-degree) field is a hundred closed wiggles per line and matplotlib
    labels every one of them, so the map ends up with "50" printed forty times
    and the shape of the thing lost behind its own annotation. Two grid cells
    is well inside the scale anybody reads off a basin chart. FILLS stay raw.
    """
    try:
        from scipy.ndimage import gaussian_filter
    except Exception:                                          # noqa: BLE001
        return field
    if sigma <= 0:
        return field
    arr = np.asarray(field, dtype="float64")
    if np.isfinite(arr).all():
        return gaussian_filter(arr, sigma=sigma)
    mask = np.isfinite(arr)                        # keep NaNs from spreading
    if not mask.any():
        return arr
    filled = np.where(mask, arr, float(np.nanmean(arr[mask])))
    return np.where(mask, gaussian_filter(filled, sigma=sigma), np.nan)


def diverging_cmap(cold="#08306B", warm="#67000D"):
    """The suite's blue-white-red ramp for a departure field: deep blue cold,
    a genuinely white zero band so a near-normal ocean reads as near-normal,
    deep red warm. Built explicitly rather than taken from matplotlib's RdBu_r
    because that one's center is a pale gray that reads as a weak anomaly."""
    stops = [(0.00, cold), (0.15, "#2171B5"), (0.30, "#6BAED6"),
             (0.42, "#C6DBEF"), (0.50, "#FFFFFF"), (0.58, "#FEE0D2"),
             (0.70, "#FC9272"), (0.85, "#EF3B2C"), (1.00, warm)]
    return mcolors.LinearSegmentedColormap.from_list("fb_diverging", stops)


def _wrap_to_width(fig, text, avail_frac, fontsize):
    """Greedy word wrap of `text` into lines no wider than `avail_frac` of the
    figure, measured with the real renderer at `fontsize`. Falls back to the
    whole string when the measurement is unavailable (a backend with no
    renderer yet), because an unwrapped caption beats no caption."""
    try:
        measure = fb_banner.text_frac_w
        measure(fig, "x", fontsize)
    except Exception:                                          # noqa: BLE001
        return [text]
    lines, cur = [], ""
    for word in str(text).split():
        trial = f"{cur} {word}".strip()
        if cur and measure(fig, trial, fontsize) > avail_frac:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines or [text]
