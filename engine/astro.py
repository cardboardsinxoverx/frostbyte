#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone Astronomical Data Generator.
Refitted for FrostByte Dark Theme Aesthetics.

This script fetches and plots detailed astronomical information for a given
location and time. It includes:
- Sun and Moon altitude/azimuth paths.
- Sunrise, sunset, and twilight times.
- Moon phase.
- Solar noon and optimal solar panel tilt.
- Top-down and side-on orbital plots for the inner, outer, and
  interstellar solar system, including planets, dwarf planets, and comets.
"""

import ephem
import matplotlib.pyplot as plt

# Anti-tamper dynamic background (guarded; never fatal). The ghost-logo
# watermark calls are gone by request, but they were ALSO the hook that
# painted this texture across the suite -- so astro paints it explicitly
# right before saving each figure.
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None
from matplotlib.gridspec import GridSpec
import matplotlib.patheffects as pe 
import numpy as np
import pytz
import sys
from timezonefinder import TimezoneFinder
import airportsdata
from datetime import datetime, timedelta
from io import BytesIO
import logging
import os
import contextlib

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
# --- end FrostByte paths ---
import re 
from matplotlib.colors import LinearSegmentedColormap 
import matplotlib.colors as mcolors
from matplotlib.patches import FancyBboxPatch, Rectangle, Circle
import colorsys
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from matplotlib.collections import LineCollection
from matplotlib.font_manager import FontProperties
import fb_softfail            # records a layer this file draws but loses

# --- Setup Logging ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# --- APPLYING FROSTBYTE THEME GLOBALS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
GRIDLINE_COLOR = '#3932A0'

TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

# Save resolution of the main poster. Text metrics are hinted per pixel, so a
# string measured at one dpi does not land glyph-for-glyph where it is drawn at
# another -- anything that measures text in order to overlay it (see
# _two_tone_text) has to measure at the dpi the figure is finally written at.
POSTER_DPI = 150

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

# ====================================================================
# FROSTBYTE GLASSY THEME EXTENSION
# Frosted-glass panels, glossy "gel" header bar — matching the
# FROSTBYTE Skew-T / weather-map / meteogram look.
# ====================================================================
GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL   = '#222A35'   # Cool dark slate for the frosted body
GLASS_ALPHA  = 0.62        # Frosted translucency
GLASS_SHINE  = 0.10        # Strength of the top sheen

# Light/print theme: only the OUTER figure background goes light. The sky and
# solar-system panels stay dark on purpose -- a night sky / deep space reads
# correctly as a dark inset even on a white page (like a framed photo), and a
# white star map is neither legible nor honest. Set via --light or the GUI box.
LIGHT_PRINT = False
FIG_BG_LIGHT = '#ECEEF2'


def twilight_figure_bg(sun_alt_deg):
    """Outer-figure background tint driven by the Sun's altitude: neutral by
    day, a touch warmer through civil dusk, settling cool for deep night. Kept
    deliberately subtle (all within a step of the original #333). Light/print
    mode ignores this and uses a fixed pale background."""
    if LIGHT_PRINT:
        return FIG_BG_LIGHT
    a = float(sun_alt_deg)
    # anchor stops: (alt, rgb)
    stops = [(10.0,  (0.215, 0.215, 0.220)),   # day: neutral grey
             (-2.0,  (0.232, 0.207, 0.190)),   # civil dusk: faint warm
             (-9.0,  (0.205, 0.197, 0.205)),   # nautical: neutral
             (-18.0, (0.172, 0.180, 0.205))]   # night: cool & darker
    if a >= stops[0][0]:
        rgb = stops[0][1]
    elif a <= stops[-1][0]:
        rgb = stops[-1][1]
    else:
        rgb = stops[-1][1]
        for (a0, c0), (a1, c1) in zip(stops, stops[1:]):
            if a1 <= a <= a0:
                t = (a - a0) / (a1 - a0)
                rgb = tuple(c0[i] + t * (c1[i] - c0[i]) for i in range(3))
                break
    return mcolors.to_hex(rgb)


# Per-star colours by spectral class for the chromatically notable stars; the
# rest fall back to a magnitude-based tint (bright -> white, faint -> cool grey).
STAR_COLOR = {
    'Betelgeuse': '#FFB079', 'Antares': '#FFAE73',                 # M, red
    'Aldebaran': '#FFCB91', 'Arcturus': '#FFC98C', 'Pollux': '#FFD0A0',
    'Dubhe': '#FFD4A6', 'Schedar': '#FFCE9A', 'Kochab': '#FFD0A0',
    'NaviCas': '#FFE6C8', 'Tarazed': '#FFCB91', 'Tejat': '#FFC392',
    'Capella': '#FFF3C8', 'Menkalinan': '#FFFBEF',                 # G, yellow
    'Procyon': '#FFF7E6', 'Polaris': '#FFF6E6', 'Muphrid': '#FFF3DD',
    'Sirius': '#EFF2FF', 'Vega': '#EAF0FF', 'Altair': '#F2F5FF',
    'Castor': '#EDF1FF', 'Deneb': '#E7EEFF', 'Denebola': '#EEF2FF',
    'Regulus': '#D7E2FF', 'Rigel': '#CFDCFF', 'Bellatrix': '#CFDCFF',
    'Mintaka': '#CFDCFF', 'Alnilam': '#CCDAFF', 'Alnitak': '#CCDAFF',
    'Saiph': '#CFDCFF', 'Shaula': '#CBD9FF', 'Acrab': '#CBD9FF',
    'Elnath': '#D7E2FF', 'Mirzam': '#CFDCFF', 'Adhara': '#CCDAFF',
    'Alkaid': '#D2DEFF', 'Spica': '#C8D7FF', 'Alhena': '#EAF0FF',
    'Hamal': '#FFD0A0', 'Algieba': '#FFD4A6',
    'Fomalhaut': '#EFF2FF', 'Achernar': '#CFDCFF', 'Canopus': '#FFF7E6',
    'Alphard': '#FFCB91', 'Diphda': '#FFD0A0', 'Menkar': '#FFB079',
    'Acrux': '#CFDCFF', 'Mimosa': '#CBD9FF', 'Gacrux': '#FFB079',
    'RigilKent': '#FFF3DD', 'HadarBetaCen': '#CBD9FF', 'Menkent': '#FFCB91',
    'Eltanin': '#FFCB91', 'Rastaban': '#FFF3DD', 'Mirfak': '#FFF7E6',
    'Algol': '#CFDCFF', 'Alphecca': '#EAF0FF', 'Rasalhague': '#EFF2FF',
    'Nunki': '#CBD9FF', 'KausAustralis': '#CFDCFF', 'Enif': '#FFCB91',
    'Scheat': '#FFB079', 'Markab': '#CFDCFF', 'Alpheratz': '#CFDCFF',
    'Mirach': '#FFB079', 'Almach': '#FFCB91', 'Sadalsuud': '#FFF3DD',
}


def _default_star_color(mag):
    """White for the brightest, cooling to a soft blue-grey for faint stars."""
    t = float(np.clip(mag / 4.2, 0.0, 1.0))
    r = 1.0 - 0.28 * t
    g = 1.0 - 0.21 * t
    b = 1.0 - 0.08 * t
    return (r, g, b)


def star_color(name, mag):
    c = STAR_COLOR.get(name)
    return mcolors.to_rgb(c) if c is not None else _default_star_color(mag)


def star_alpha(mag, night_factor):
    """Opacity from apparent magnitude: bright stars near-opaque, faint stars
    sheer; the whole field strengthens at night."""
    base = float(np.clip(1.06 - (mag + 1.5) * 0.125, 0.30, 1.0))
    return float(np.clip(base * (0.45 + 0.55 * float(np.clip(night_factor, 0, 1))),
                         0.0, 1.0))


def _box_shadow(offset=(2.4, -2.4), alpha=0.38):
    """A soft drop shadow path-effect for panel/legend frames, matching the
    glass header's depth."""
    return pe.withSimplePatchShadow(offset=offset, shadow_rgbFace='black',
                                    alpha=alpha)


# In-process capture, set by render_interactive() while the GUI renders astro
# inside its own process. Two things follow from it: the run hands its hover
# panels over ON THE FIGURE instead of standing up the Tk window below (the Qt
# viewer owns the window and binds the hover itself -- a second toolkit's
# mainloop inside the Qt app hangs it, and the render runs off the UI thread
# besides), and the interactive path is taken whether or not argv asked for it,
# because an in-process render is the interactive view by definition.
_INTERACTIVE_CAPTURE = False


def show_figure_scrollable(fig, attach=None, win_title="FrostByte \u2014 interactive"):
    """Show `fig` in a scrollable Tk window at its NATIVE size instead of letting
    the backend squash a tall portrait figure into a landscape window (which
    collapses the row gaps and jumbles titles/labels). The figure is rendered
    fit-to-width; you scroll vertically -- so the on-screen layout is identical
    to the saved PNG, and hover still works because it's the real canvas.

    `attach(fig)` is called AFTER the Tk canvas is installed, so event handlers
    bind to the live canvas. Falls back to plt.show() on any failure.
    Returns True if the scrollable window ran, False if it fell back."""
    try:
        import tkinter as tk
        from matplotlib.backends.backend_tkagg import (FigureCanvasTkAgg,
                                                       NavigationToolbar2Tk)
    except Exception:
        if attach:
            try:
                attach(fig)
            except Exception:
                pass
        plt.show()
        return False

    try:
        root = tk.Tk()
        root.title(win_title)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        # Fit the figure WIDTH to ~80% of the screen; height scrolls. dpi is
        # chosen so width*dpi lands there, clamped to a sane range.
        target_w = int(sw * 0.80)
        dpi = float(np.clip(target_w / max(fig.get_figwidth(), 1.0), 40.0, 100.0))
        fig.set_dpi(dpi)
        fig_w = int(fig.get_figwidth() * dpi)
        fig_h = int(fig.get_figheight() * dpi)
        win_w = min(fig_w + 24, int(sw * 0.92))
        win_h = min(fig_h + 64, int(sh * 0.92))
        root.geometry(f"{win_w}x{win_h}")
        try:
            root.configure(bg="#222222")
        except Exception:
            pass

        # Toolbar at the bottom (pan/zoom/save), scroll area fills the rest.
        bottom = tk.Frame(root, bg="#222222")
        bottom.pack(side="bottom", fill="x")
        area = tk.Frame(root, bg="#222222")
        area.pack(side="top", fill="both", expand=True)

        canvas_scroll = tk.Canvas(area, bg="#333333", highlightthickness=0)
        vbar = tk.Scrollbar(area, orient="vertical", command=canvas_scroll.yview)
        hbar = tk.Scrollbar(area, orient="horizontal", command=canvas_scroll.xview)
        canvas_scroll.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
        vbar.pack(side="right", fill="y")
        hbar.pack(side="bottom", fill="x")
        canvas_scroll.pack(side="left", fill="both", expand=True)

        holder = tk.Frame(canvas_scroll, bg="#333333")
        canvas_scroll.create_window((0, 0), window=holder, anchor="nw")

        fcanvas = FigureCanvasTkAgg(fig, master=holder)   # rebinds fig.canvas
        if attach:                                        # hook hover to it now
            try:
                attach(fig)
            except Exception:
                pass
        fcanvas.draw()
        widget = fcanvas.get_tk_widget()
        widget.configure(width=fig_w, height=fig_h)
        widget.pack()
        holder.update_idletasks()
        canvas_scroll.configure(scrollregion=canvas_scroll.bbox("all"))

        try:
            NavigationToolbar2Tk(fcanvas, bottom)
        except Exception:
            pass

        def _wheel(e):
            d = -1 if getattr(e, "delta", 0) > 0 or getattr(e, "num", 0) == 4 else 1
            canvas_scroll.yview_scroll(d, "units")
        canvas_scroll.bind_all("<MouseWheel>", _wheel)
        canvas_scroll.bind_all("<Button-4>", _wheel)   # Linux wheel up
        canvas_scroll.bind_all("<Button-5>", _wheel)   # Linux wheel down

        def _close():
            try:
                canvas_scroll.unbind_all("<MouseWheel>")
            except Exception:
                pass
            root.quit()
            root.destroy()
        root.protocol("WM_DELETE_WINDOW", _close)
        root.mainloop()
        return True
    except Exception:
        if attach:
            try:
                attach(fig)
            except Exception:
                pass
        try:
            plt.show()
        except Exception:
            pass
        return False


def _glossy_gradient(base_color, n_points=256):
    """Vertical 'hard gel' gradient as an (n,1,3) image array for imshow."""
    rgb = mcolors.to_rgb(base_color)
    h, s, v = colorsys.rgb_to_hsv(*rgb)
    c_top       = colorsys.hsv_to_rgb(h, max(0.0, s - 0.30), min(1.0, v * 1.6 + 0.12))
    c_mid_upper = rgb
    c_mid_lower = colorsys.hsv_to_rgb(h, min(1.0, s + 0.10), v * 0.55)
    c_bot       = colorsys.hsv_to_rgb(h, s, min(1.0, v * 0.95))
    half = n_points // 2
    R = np.concatenate([np.linspace(c_top[0], c_mid_upper[0], half), np.linspace(c_mid_lower[0], c_bot[0], half)])
    G = np.concatenate([np.linspace(c_top[1], c_mid_upper[1], half), np.linspace(c_mid_lower[1], c_bot[1], half)])
    B = np.concatenate([np.linspace(c_top[2], c_mid_upper[2], half), np.linspace(c_mid_lower[2], c_bot[2], half)])
    return np.stack([R, G, B], axis=-1).reshape(len(R), 1, 3)


def add_glass_panel(fig, x, y, w, h, accent=GLASS_ACCENT, fill=GLASS_FILL,
                    alpha=GLASS_ALPHA, radius=0.010, zorder=2, shine=False):
    """Frosted-glass rounded panel built from figure-level artists."""
    fig.add_artist(FancyBboxPatch(
        (x + 0.0012, y - 0.0016), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor='black', edgecolor='none', alpha=0.30,
        transform=fig.transFigure, zorder=zorder - 0.2, clip_on=False))
    fig.add_artist(FancyBboxPatch(
        (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fill, edgecolor='none', alpha=alpha,
        transform=fig.transFigure, zorder=zorder, clip_on=False))
    if shine:
        fig.add_artist(FancyBboxPatch(
            (x + radius * 0.4, y + h * 0.5), max(w - radius * 0.8, 0.001), h * 0.46,
            boxstyle=f"round,pad=0,rounding_size={radius * 0.7}",
            facecolor='white', edgecolor='none', alpha=GLASS_SHINE,
            transform=fig.transFigure, zorder=zorder + 0.1, clip_on=False))
    fig.add_artist(FancyBboxPatch(
        (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor='none', edgecolor=accent, linewidth=1.6, alpha=0.9,
        transform=fig.transFigure, zorder=zorder + 0.2, clip_on=False))


def _gel_bar(fig, x, y, w, h, base_color, accent, rim_color):
    """Rounded glossy 'gel' bar (gradient + shine + rim) in its own axes."""
    axb = fig.add_axes([x, y, w, h], zorder=30)
    axb.set_axis_off(); axb.set_xlim(0, 1); axb.set_ylim(0, 1)
    im = axb.imshow(_glossy_gradient(base_color), aspect='auto', extent=[0, 1, 0, 1], zorder=1)
    clip = FancyBboxPatch((0.0, 0.0), 1.0, 1.0, boxstyle="round,pad=0,rounding_size=0.06",
                          transform=axb.transAxes, facecolor='none', edgecolor='none')
    axb.add_patch(clip); im.set_clip_path(clip)
    axb.plot([0.01, 0.99], [0.93, 0.93], color='white', alpha=0.45, lw=1.2, transform=axb.transAxes, zorder=3)
    axb.add_patch(FancyBboxPatch((0.003, 0.04), 0.994, 0.92, boxstyle="round,pad=0,rounding_size=0.06",
                                 transform=axb.transAxes, facecolor='none', edgecolor=rim_color, linewidth=2.0, zorder=4))
    return axb


def _frost_legend(leg, alpha=0.85):
    """Apply the frosted-glass frame look to an existing legend, with entry
    labels in the house cyan-in-black (legend entries are words, and words
    wear GLASS_ACCENT across the suite; numbers stay white)."""
    if leg is None:
        return
    try:
        for _t in leg.get_texts():
            _t.set_color(GLASS_ACCENT)
            _t.set_path_effects(TEXT_OUTLINE)
    except Exception:
        pass
    fr = leg.get_frame()
    fr.set_facecolor(GLASS_FILL)
    fr.set_edgecolor(GLASS_ACCENT)
    fr.set_alpha(alpha)
    fr.set_linewidth(1.6)
    try:
        # rounding_size is in multiples of the legend font size, so 0.55
        # gives a clearly curved corner (0.03 was sub-pixel, i.e. square).
        fr.set_boxstyle("round,pad=0.55,rounding_size=0.55")
    except Exception:
        pass
    try:
        fr.set_path_effects([_box_shadow(), pe.Normal()])
    except Exception:
        pass


def _cyan_frame(ax, lw=2.2):
    """FrostByte blue-line frame on a panel, matching the weather products.
    Works on plain and polar axes (polar exposes a 'polar' spine)."""
    if ax is None:
        return
    try:
        for sp in ax.spines.values():
            sp.set_visible(True)
            sp.set_edgecolor(GLASS_ACCENT)
            sp.set_linewidth(lw)
    except Exception:
        pass


def _color_segments(line, accent=GLASS_ACCENT, value_color='white'):
    """Split one line into consecutive (text, color) segments.

    A whitespace-delimited token carrying any digit is a VALUE (times, angles,
    distances, percentages) and keeps `value_color`; everything else is a WORD
    and wears the house accent. Neighbouring tokens of the same kind -- and the
    blanks between them -- stay in one segment, so a line is drawn in as few
    pieces as it has color changes."""
    segs = []                       # [start, end, color] runs, in reading order
    for m in re.finditer(r'\S+', line):
        col = value_color if any(c.isdigit() for c in m.group()) else accent
        if segs and segs[-1][2] == col:
            segs[-1][1] = m.end()   # same kind: extend, blanks included
        else:
            segs.append([segs[-1][1] if segs else 0, m.end(), col])
    return [(line[_s:_e], _c) for _s, _e, _c in segs]


@contextlib.contextmanager
def _measuring(fig, dpi=POSTER_DPI):
    """Renderer for measuring text, at the dpi the figure will be SAVED at.

    Two things matter here. The poster is expensive to draw, so this hands back
    a renderer instead of forcing a full draw; and it pins the figure to the
    save dpi while measuring, because hinted glyph advances are rounded in
    pixels -- widths taken at 100 dpi drift a few pixels along a line rendered
    at 150. Take any transform you need INSIDE the block: inverted() freezes
    the matrix at the dpi it was called at.

    The renderer is the block's own, never the canvas's. FigureCanvasAgg keeps
    one renderer, keyed on pixel size and dpi, and that renderer IS the pixel
    buffer the canvas paints into: asking the canvas for one at the save dpi
    swapped a blank buffer in, and the next draw at the figure's own dpi swapped
    in another. Live Sky blits -- it restores its cached background, draws the
    bodies over it and reads the buffer back -- and draw_sky_bodies measures in
    between, so every frame came out as chips and glyphs over nothing: no dome,
    no stars, no grid. Text metrics come from the font and the dpi, not from
    the size of a buffer, so a 1x1 renderer measures exactly what a full one
    does and leaves the canvas alone."""
    from matplotlib.backends.backend_agg import RendererAgg
    old = fig.get_dpi()
    changed = abs(old - dpi) > 1e-6
    if changed:
        fig.set_dpi(dpi)
    try:
        yield RendererAgg(1, 1, dpi)
    finally:
        if changed:
            fig.set_dpi(old)


def _two_tone_text(ax, x, y, line, fontsize, accent=GLASS_ACCENT,
                   value_color='white', ha='center', va='top', weight='bold',
                   transform=None, zorder=6, rend=None):
    """Draw one line of chrome text in the house two-tone: words in the cyan
    accent, figures in `value_color` -- the split the polar dome uses.

    A text artist carries one color, so a mixed line is drawn as one artist per
    segment, laid end to end at their measured widths. Nothing is drawn twice.
    If the line is all words or all figures it is a single artist, and if the
    renderer can't be reached the line falls back to `value_color`. Pass `rend`
    from an open _measuring() block when drawing many lines, so they all measure
    with one renderer at the one pinned dpi."""
    transform = ax.transAxes if transform is None else transform
    segs = _color_segments(line, accent, value_color)
    kw = dict(fontsize=fontsize, weight=weight, va=va, transform=transform,
              zorder=zorder, path_effects=TEXT_OUTLINE)
    if len(segs) < 2:
        return ax.text(x, y, line, ha=ha,
                       color=(segs[0][1] if segs else value_color), **kw)
    def _spots(_r):
        prop = FontProperties(family=plt.rcParams['font.family'],
                              size=fontsize, weight=weight)
        widths = [_r.get_text_width_height_descent(t, prop, False)[0]
                  for t, _c in segs]
        px, py = transform.transform((x, y))
        if ha == 'center':
            px -= sum(widths) / 2.0
        elif ha == 'right':
            px -= sum(widths)
        inv, out, run = transform.inverted(), [], 0.0
        for w in widths:
            out.append(inv.transform((px + run, py)))
            run += w
        return out

    try:
        if rend is not None:
            spots = _spots(rend)
        else:
            with _measuring(ax.get_figure()) as _r:
                spots = _spots(_r)
    except Exception:
        logging.debug("Two-tone line skipped; single-color text kept.",
                      exc_info=True)
        return ax.text(x, y, line, ha=ha, color=value_color, **kw)
    drawn = [ax.text(_sx, _sy, _t, ha='left', color=_c, **kw)
             for (_t, _c), (_sx, _sy) in zip(segs, spots)]
    return drawn[0]


def _two_tone_block(ax, x, text, fontsize, box_artist, **kw):
    """Two-tone a whole multi-line block that `box_artist` already lays out.

    The block keeps the glass box it came with: the original artist stays on as
    the (now blank) master that sizes the frame, and its measured extent is
    divided evenly among the lines, so the re-drawn text can never grow past
    the border it was fitted to."""
    lines = text.split("\n")
    try:
        with _measuring(ax.get_figure()) as rend:
            inv = ax.transAxes.inverted()
            bb = box_artist.get_window_extent(renderer=rend)
            _, y_top = inv.transform((bb.x0, bb.y1))
            _, y_bot = inv.transform((bb.x0, bb.y0))
            step = (y_top - y_bot) / max(len(lines), 1)
            box_artist.set_color('none')     # keep the frame, drop the glyphs
            box_artist.set_path_effects([])
            for _i, _ln in enumerate(lines):
                if _ln.strip():
                    _two_tone_text(ax, x, y_top - _i * step, _ln, fontsize,
                                   rend=rend, **kw)
    except Exception:
        logging.debug("Two-tone block skipped; single-color text kept.",
                      exc_info=True)


def _moon_phase_name(illum_pct, waning):
    """Human phase name from illumination % + waxing/waning flag."""
    if illum_pct < 2:
        return "New Moon"
    if illum_pct > 98:
        return "Full Moon"
    if 45 <= illum_pct <= 55:
        return "Last Quarter" if waning else "First Quarter"
    side = "Waning" if waning else "Waxing"
    return f"{side} Gibbous" if illum_pct > 55 else f"{side} Crescent"


# ---------------------------------------------------------------------------
# FROSTBYTE EMBLEM BADGE
# Point ICON_DIR/FROSTBYTE_ICON at your SVG. The loader tries, in order: a
# same-named .png sitting next to the SVG (no runtime deps), cairosvg, then
# ImageMagick `convert`. Each result is sanity-checked, so a weak renderer's
# black-disc output is rejected and the header falls back to the drawn
# "FROSTBYTE" gel badge instead.
# ---------------------------------------------------------------------------
ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
FROSTBYTE_ICON = os.path.join(ICON_DIR, 'frostbyte_metoc_icon.svg')
BADGE_EMBLEM_SCALE = 1.8   # emblem height as a multiple of the header-bar height
_ICON_CACHE = {}


def _icon_looks_valid(arr):
    """Reject a degenerate rasterization (the 'black circle' a weak SVG renderer
    produces when it drops the clipped/filtered/gradient interior). A correct
    emblem spans navy/cyan/white/silver, so it has real color spread and a
    meaningful fraction of bright pixels; a flattened dark disc has neither."""
    if arr is None or getattr(arr, 'ndim', 0) != 3 or arr.shape[2] < 3:
        return False
    opaque = arr[..., 3] > 30 if arr.shape[2] == 4 else np.ones(arr.shape[:2], bool)
    if opaque.sum() < 0.05 * opaque.size:
        return False
    rgb = arr[..., :3].astype(np.float32)[opaque]
    spread = float(rgb.std())
    lum = 0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]
    bright_frac = float((lum > 120).mean())
    return spread > 22.0 and bright_frac > 0.03


def load_badge_icon(path=FROSTBYTE_ICON, px=512):
    """Rasterize the FrostByte emblem to an RGBA array (cached). Tries, in order:
    a same-named .png next to the SVG, cairosvg, then ImageMagick `convert`. Each
    result is sanity-checked, so a weak renderer's black-disc output is rejected
    and the caller falls back to the drawn gel badge instead. Returns the array
    or None."""
    if path in _ICON_CACHE:
        return _ICON_CACHE[path]
    arr = None

    def _try(loader, why):
        nonlocal arr
        if arr is not None:
            return
        try:
            cand = loader()
        except Exception as e:
            logging.debug(f"badge: {why} failed ({e}).")
            return
        if cand is None:
            return
        if _icon_looks_valid(cand):
            arr = cand
        else:
            logging.debug(f"badge: {why} produced a degenerate (likely all-dark) "
                          f"image; rejecting. Use librsvg/cairosvg for the emblem.")

    png_path = os.path.splitext(path)[0] + '.png'

    def _from_png():
        from PIL import Image
        return np.asarray(Image.open(png_path).convert('RGBA')) if os.path.exists(png_path) else None

    def _from_cairosvg():
        if not os.path.exists(path):
            return None
        import cairosvg
        from PIL import Image
        png = cairosvg.svg2png(url=path, output_width=px, output_height=px)
        return np.asarray(Image.open(BytesIO(png)).convert('RGBA'))

    def _from_convert():
        if not os.path.exists(path):
            return None
        import subprocess, tempfile
        from PIL import Image
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
            tmp = tf.name
        subprocess.run(['convert', '-background', 'none', '-density', '300',
                        path, '-resize', f'{px}x{px}', f'png32:{tmp}'],
                       check=True, capture_output=True, timeout=30)
        out = np.asarray(Image.open(tmp).convert('RGBA'))
        try: os.remove(tmp)
        except Exception: pass
        return out

    _try(_from_png, "PNG next to SVG")
    _try(_from_cairosvg, "cairosvg")
    _try(_from_convert, "ImageMagick convert")

    if arr is None:
        logging.info(f"Badge emblem unavailable/garbled for {path}; using the drawn "
                     f"FROSTBYTE gel badge. For the emblem, install librsvg2-bin and run "
                     f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None):
    """Place the square FrostByte emblem with its right edge at x_right and its
    bottom at y_bottom (figure fractions), kept square in inches and sized to
    `size_frac` of the figure height. Returns the badge's left x for layout, or
    None if the icon couldn't be loaded."""
    if icon is None:
        icon = load_badge_icon()
    if icon is None:
        return None
    fig_w_in, fig_h_in = fig.get_size_inches()
    w_frac = (size_frac * fig_h_in) / fig_w_in        # square in inches
    x0 = x_right - w_frac
    iax = fig.add_axes([x0, y_bottom, w_frac, size_frac], zorder=34)
    iax.imshow(icon, interpolation='antialiased')
    iax.axis('off')
    iax.patch.set_alpha(0.0)
    return x0


def draw_glass_astro_header(fig, title, subtitle, badge_text="FROSTBYTE", accent=GLASS_ACCENT,
                            x0=0.125, width=0.775, by=0.905, bh=0.034, badge_fontsize=18):
    """TV-style glossy header bar (two-line title left, FrostByte emblem right)."""
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        # The legacy plate/emblem geometry args no longer apply — the
        # banner spans the image and sizes itself off the figure.
        fb_banner.draw_top_banner(fig, title, subtitle)
        return

    badge_w = 0.085
    gap = 0.012
    bar_w = max(width - badge_w - gap, 0.2)
    _gel_bar(fig, x0, by, bar_w, bh, '#11314d', accent, accent)
    n = len(title)
    _figW, _figH = fig.get_size_inches()
    bar_w_pts = bar_w * _figW * 72.0
    bar_h_pts = bh * _figH * 72.0
    # Fit the title to BOTH the bar width (title length) and the bar height (two
    # stacked lines must share the bar), so a long title or a thin bar shrinks
    # the text instead of spilling out of the box. Capped at 22 so roomy bars
    # (e.g. the big main figure) keep their original size.
    ts_w = (bar_w_pts * 0.95) / max(n, 1) / 0.60
    ts_h = bar_h_pts * 0.46
    ts = max(11.0, min(22.0, ts_w, ts_h))
    ss = max(8.0, min(14.0, bar_h_pts * 0.32))
    fig.text(x0 + 0.010, by + bh * 0.66, title, color='white', fontsize=ts, fontweight='bold',
             ha='left', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=3, foreground='black')])
    fig.text(x0 + 0.010, by + bh * 0.26, subtitle, color='#CFEFFF', fontsize=ss, fontweight='bold',
             ha='left', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])
    cx = x0 + width - badge_w
    # FrostByte emblem badge, right-aligned to the header and centered vertically
    # on the bar. Falls back to the drawn "FROSTBYTE" gel badge if the emblem
    # can't be rasterized (see load_badge_icon).
    _icon = load_badge_icon()
    if _icon is not None:
        _fw, _fh = fig.get_size_inches()
        cy = by + bh / 2.0
        size_frac = bh * BADGE_EMBLEM_SCALE
        size_frac = min(size_frac, badge_w * _fw / _fh)                 # keep square within the reserved slot
        size_frac = min(size_frac, 2.0 * (0.999 - cy), 2.0 * (cy - 0.001))  # don't spill off the figure
        draw_frostbyte_icon(fig, x0 + width, cy - size_frac / 2.0, size_frac, icon=_icon)
    else:
        _gel_bar(fig, cx, by, badge_w, bh, accent, accent, 'white')
        fig.text(cx + badge_w / 2, by + bh / 2, badge_text, color='white', fontsize=badge_fontsize, fontweight='bold',
                 ha='center', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])
    # Quiet creator credit nested just UNDER the title bar's right end (same
    # idiom as weather_maps' byline; drawn in every astro header so both the
    # dome and polar figures carry it). Anchored to the BAR, not the full
    # header width -- the emblem hangs below the bar and would cover it there.
    fig.text(x0 + bar_w, by - 0.006, "created by: Evan J. Lane",
             color='#9AA0A6', fontsize=8, ha='right', va='top', zorder=33)
# ====================================================================

# ====================================================================
# "BRIGHT & SHINY" SKY GLYPHS
# A soft radial bloom (no starburst spikes) for the Sun, Moon and the
# brighter stars when they are above the horizon, plus a Moon rendered
# as the actual waxing/waning phase it is currently in.
# ====================================================================

# If True, the Sun, Moon and stars only glow when the Sun AND Moon are
# BOTH above the horizon at once. If False (default), each body glows
# on its own whenever it is above the horizon -- the "as if you were
# looking up right now" behaviour.
GLOW_REQUIRE_ALL_UP = False

# On-figure size of the Moon / Sun glyphs (tweak to taste). The Sun is
# drawn at the SAME zoom as the Moon, so the two discs are identical in
# size -- important when a body straddles the horizon.
# These are SYMBOLS, not a scale drawing: the real Sun and Moon are half a
# degree across, which on this dome is three pixels -- too small to carry a
# phase, an eclipse bite or a click target. So the disc is deliberately
# exaggerated, and the only question is by how much. Was 0.42, then 0.27
# (~18.6 deg of drawn altitude, ~35x life), which read as a balloon parked on
# the sky and swamped the planets beside it. 0.15 puts the disc near 10 deg --
# still the biggest thing in the sky, as it should be, but in proportion to the
# markers around it. Anything under ~0.11 and the Moon shrinks below Jupiter's
# marker and stops reading as the Moon at all.
MOON_ZOOM = 0.15

# Fixed half-width of the glyph images, in disc-radii. Keeping this
# constant (instead of shrinking it when there's no glow) guarantees the
# disc is the exact same on-screen size in every state -- above OR below
# the horizon, shiny or not -- so the Sun's lit top half and dark bottom
# half match as it rises and sets.
GLYPH_SPAN = 2.2

# Altitude radius (degrees) of the Moon/Sun glyph DISC as drawn in the top sky
# panel, measured from the figure geometry (figsize, GridSpec, MOON_ZOOM, the
# -90..90 y-range). Used to decide when "part of the disc is above the horizon"
# so a rising/setting Moon can be shown at full opacity rather than ghosted.
# If the figure layout or MOON_ZOOM changes, re-measure this: it is strictly
# proportional to MOON_ZOOM, since OffsetImage scales the bitmap linearly and
# nothing else about the panel moves. Re-measured at MOON_ZOOM 0.15 -- the disc
# comes out 4.90 deg, and this keeps the same slim margin over the measurement
# that 9.3 kept over 8.81 at 0.27.
GLYPH_ALT_RADIUS_DEG = 5.2

# --- True-to-life glyph sizing -------------------------------------------------
# The Sun and Moon are NOT a fixed size in the sky: both orbits are ellipses, so
# their angular diameter changes with distance. The Moon swings ~29.4'(apogee) to
# ~33.5'(perigee) -- a ~14% swing -- while the Sun only swings ~31.5'(July) to
# ~32.5'(January). Their ranges overlap, which is exactly why an eclipse is TOTAL
# when the Moon looks bigger than the Sun and ANNULAR ("ring of fire") when it
# looks smaller. ephem gives us each body's true `.size` (arcsec), so we scale
# the glyphs by it. REF is the angular size that maps to MOON_ZOOM (~32.0' = the
# Sun's average, so the Sun glyph stays ~constant and the Moon grows/shrinks
# around it). EXAGGERATION amplifies the (real but subtle) deviation: 1.0 = true
# scale, 2-3 makes perigee/apogee and total-vs-annular pop.
GLYPH_REF_ARCSEC = 1920.0
GLYPH_SIZE_EXAGGERATION = 1.0


def _angular_zoom(size_arcsec):
    """MOON_ZOOM scaled by a body's true angular size (arcsec), optionally
    exaggerated about the reference. Falls back to MOON_ZOOM on bad input."""
    try:
        r = float(size_arcsec) / GLYPH_REF_ARCSEC
    except Exception:
        return MOON_ZOOM
    r = 1.0 + (r - 1.0) * GLYPH_SIZE_EXAGGERATION
    return MOON_ZOOM * max(r, 0.05)


# --- Horizon "Moon illusion" enlargement --------------------------------------
# A body low on the horizon is DRAWN larger, fading to normal up high. This is a
# PERCEPTUAL effect, not physics: the true angular size barely changes with
# altitude (it is actually ~1.5% SMALLER at the horizon, where you're one Earth-
# radius farther away, and refraction flattens the disc into an oval). We add it
# because it's the look people expect -- the big "moonset" Moon. It is keyed to
# ALTITUDE (not azimuth): maximal at/below the horizon, easing to 1.0 by
# HORIZON_ENLARGE_FADE_DEG via a cosine falloff. HORIZON_ENLARGE is the extra
# fraction at the horizon (0 disables; ~0.4 = +40%; push toward 0.8 for drama).
# Held at 0.35: the illusion is worth keeping -- a setting Sun that does not
# swell looks wrong to anyone who has watched one -- but 1.0 DOUBLED the disc,
# and since a body below the horizon is pinned at the maximum, every night the
# panel carried two ghost blobs the size of the twilight band.
HORIZON_ENLARGE = 0.35
HORIZON_ENLARGE_FADE_DEG = 32.0

# The same effect, harder, for a FIRST-PERSON view. fb_space_sky's browser sky
# is not a chart of the sky; it is a picture of standing outside looking at it,
# and there 0.35 is a number rather than a moonrise. It can also afford more
# than the poster can, for two reasons that are about the surface and not about
# the astronomy:
#
#   * The poster is dense. Its dome carries the diurnal tracks, the twilight
#     annuli, the planet markers and the labels, and a disc pushed toward
#     double crowds all of them -- which is half of why 0.35 was chosen here.
#     The browser sky is mostly empty air at the horizon.
#   * The ghost-blob failure this comment records does not exist there. It is
#     specifically about a body BELOW the horizon being pinned at the maximum,
#     and the browser sky draws nothing below -2 degrees at all.
#
# It is a separate constant rather than a multiplier because the honest thing
# to say is "these two surfaces sit at different points in the same documented
# range", and the range is right here to be read. Retune one and look at the
# other; they are three lines apart.
HORIZON_ENLARGE_FIRST_PERSON = 0.8


def _horizon_size_factor(alt_deg):
    """Size multiplier (>=1) for the horizon enlargement; 1.0 high in the sky,
    1+HORIZON_ENLARGE at/below the horizon, cosine-eased between."""
    if HORIZON_ENLARGE <= 0.0:
        return 1.0
    a = max(float(alt_deg), 0.0)
    if a >= HORIZON_ENLARGE_FADE_DEG:
        return 1.0
    f = 0.5 * (1.0 + np.cos(np.pi * a / HORIZON_ENLARGE_FADE_DEG))   # 1 -> 0
    return 1.0 + HORIZON_ENLARGE * f


# --- Eclipse detection altitude floor -----------------------------------------
# An eclipse must keep rendering for as long as the Sun/Moon glyph DISC is still
# (partly) drawn -- not just while the body's centre is above the horizon. The
# discs are large symbolic glyphs (half-height ~GLYPH_ALT_RADIUS_DEG, enlarged up
# to (1+HORIZON_ENLARGE)x near the horizon), and the script intentionally draws
# them straddling and just below the horizon as they set. The old hard -1.0 deg
# cut-off dropped the eclipse the moment the centre dipped a hair below the
# horizon (e.g. Sun at -3 deg), even though most of the disc was still on screen,
# making a setting eclipse vanish. Tie the floor to the actual drawn disc extent
# so the eclipse stays locked into the glyph until the whole disc has set.
ECLIPSE_ALT_FLOOR_DEG = -(GLYPH_ALT_RADIUS_DEG * (1.0 + HORIZON_ENLARGE))


# --- Planet marker size from real apparent angular diameter -------------------
# The sky panels draw each planet's marker scaled to how big it actually looks
# from Earth right now -- i.e. proportional to its apparent angular diameter
# (ephem's .size, in arcsec), which already folds in both the planet's true
# diameter AND its current Earth distance. So Jupiter (always ~30-50") dwarfs
# Neptune (~2.3"), and a planet swells as it nears Earth. Caveat: by true disk,
# Venus near inferior conjunction (up to ~66") can briefly exceed Jupiter, and
# Saturn's DISK (~16-18") is smaller than Mars at a close opposition -- so Saturn
# gets a ring-span boost so it reads as large as it looks through a telescope.
def planet_marker_size(body):
    """Scatter marker area (pts^2) from a planet's current apparent angular
    diameter (ephem .size, arcsec). Saturn is boosted for its rings. Clamped so
    Neptune stays visible and Venus/Jupiter don't blow the panel out."""
    try:
        ang = float(body.size)                       # arcsec, apparent disk
    except Exception:
        ang = 6.0
    try:
        if str(body.name) == 'Saturn':
            ang *= 2.3                                # approximate ring span
    except Exception:
        pass
    # sqrt mapping keeps the huge 2"->66" dynamic range legible
    s = 40.0 + 48.0 * (max(ang, 1.0) ** 0.5)
    return float(np.clip(s, 90.0, 430.0))


# --- Read-only hover tooltips -------------------------------------------------
# Makes a finished figure interactive WITHOUT letting anyone change the scene:
# hovering near a body pops a tooltip; hovering empty sky shows a live readout.
# There is deliberately no click-to-drag, no time scrubbing -- the chart stays a
# snapshot, you just inspect it. `panels` is a list of dicts:
#   {'ax': Axes,
#    'bodies': [{'x','y','title','lines':[...],'color'}, ...],   # data coords
#    'cursor': callable(xdata, ydata) -> str | None }            # optional
# Hit-testing is done in DISPLAY (pixel) space via ax.transData, so it works
# identically for the rectangle panel, the polar dome, and the polar system
# plots despite their very different data coordinates.
def attach_hover_tooltips(fig, panels, hit_radius_px=22.0):
    anns = {}
    panel_by_ax = {id(p['ax']): p for p in panels}

    def _ann(ax):
        a = anns.get(id(ax))
        if a is None:
            a = ax.annotate(
                "", xy=(0, 0), xytext=(14, 14), textcoords="offset points",
                fontsize=8.0, color="white", weight="bold", zorder=60,
                ha="left", va="bottom", visible=False, annotation_clip=False,
                bbox=dict(boxstyle="round,pad=0.4", fc=GLASS_FILL,
                          ec=GLASS_ACCENT, alpha=0.96))
            try:
                a.set_path_effects(TEXT_OUTLINE)
            except Exception:
                pass
            anns[id(ax)] = a
        return a

    def _on_move(event):
        changed = False
        ax = event.inaxes
        for k, a in anns.items():               # hide tooltips off the hovered ax
            if (ax is None or k != id(ax)) and a.get_visible():
                a.set_visible(False); changed = True
        p = panel_by_ax.get(id(ax)) if ax is not None else None
        if p is not None and event.x is not None:
            a = _ann(ax)
            best, best_d = None, hit_radius_px
            for b in p.get('bodies', []):
                try:
                    px, py = ax.transData.transform((b['x'], b['y']))
                    d = ((px - event.x) ** 2 + (py - event.y) ** 2) ** 0.5
                    if d <= best_d:
                        best_d, best = d, b
                except Exception:
                    continue
            if best is not None:
                a.xy = (best['x'], best['y'])
                a.set_text(best['title'] + "\n" + "\n".join(best['lines']))
                try:
                    a.get_bbox_patch().set_edgecolor(best.get('color', GLASS_ACCENT))
                except Exception:
                    pass
                a.set_visible(True); changed = True
            elif p.get('cursor') is not None and event.xdata is not None:
                txt = None
                try:
                    txt = p['cursor'](event.xdata, event.ydata)
                except Exception:
                    txt = None
                if txt:
                    a.xy = (event.xdata, event.ydata)
                    a.set_text(txt)
                    try:
                        a.get_bbox_patch().set_edgecolor(GLASS_ACCENT)
                    except Exception:
                        pass
                    a.set_visible(True); changed = True
                elif a.get_visible():
                    a.set_visible(False); changed = True
            elif a.get_visible():
                a.set_visible(False); changed = True
        if changed:
            try:
                fig.canvas.draw_idle()
            except Exception:
                pass

    fig.canvas.mpl_connect("motion_notify_event", _on_move)
    return _on_move


# --- Procedural lunar surface texture -----------------------------------------
# Dark maria + fine mottling, generated as sums of random sinusoids in spherical
# (longitude, latitude) coordinates so features foreshorten toward the limb like
# a real sphere. Deterministic (fixed seed) -> the same face every render. This
# is a generic, believable lunar surface, NOT the exact real maria map (that
# would need a downloaded albedo image). Depths are tunable; 0 disables.
MOON_MARIA_DEPTH = 0.34       # how dark the maria patches get (0..~0.5)
MOON_MOTTLE_DEPTH = 0.085     # fine crater/highland speckle (+/- this fraction)


def _make_lunar_basis(rng, n, fmin, fmax):
    return [(rng.uniform(-1.0, 1.0),
             rng.uniform(fmin, fmax),
             rng.uniform(fmin, fmax),
             rng.uniform(0.0, 2.0 * np.pi)) for _ in range(n)]


_LUNAR_RNG = np.random.default_rng(20290413)
_MARIA_BASIS = _make_lunar_basis(_LUNAR_RNG, 10, 0.8, 4.2)
_MOTTLE_BASIS = _make_lunar_basis(_LUNAR_RNG, 20, 5.0, 22.0)


def _eval_lunar_basis(basis, lam, phi):
    acc = np.zeros_like(lam)
    norm = 0.0
    for a, fl, fp, p in basis:
        acc += a * np.sin(fl * lam + fp * phi + p)
        norm += abs(a)
    return acc / max(norm, 1e-6)                       # ~[-1, 1]


def _lunar_texture(X, Y):
    """Albedo multiplier (px,px) for the Moon's disc: <1 in the maria, gently
    mottled elsewhere. X, Y are the glyph grids (disc radius 1)."""
    if MOON_MARIA_DEPTH <= 0.0 and MOON_MOTTLE_DEPTH <= 0.0:
        return np.ones_like(X)
    Z = np.sqrt(np.clip(1.0 - X * X - Y * Y, 0.0, None))
    lam = np.arctan2(X, np.maximum(Z, 1e-6))           # longitude  (-pi/2..pi/2)
    phi = np.arcsin(np.clip(Y, -1.0, 1.0))             # latitude
    maria = _eval_lunar_basis(_MARIA_BASIS, lam, phi)
    mottle = _eval_lunar_basis(_MOTTLE_BASIS, lam, phi)
    maria_dark = np.clip((maria - 0.05) / 0.38, 0.0, 1.0)   # blotches, soft edges
    deep = np.clip((maria - 0.42) / 0.40, 0.0, 1.0)         # darker maria cores
    tex = (1.0 - MOON_MARIA_DEPTH * maria_dark) * (1.0 - 0.16 * deep)
    tex *= (1.0 + MOON_MOTTLE_DEPTH * mottle)
    return np.clip(tex, 0.40, 1.10)


# --- Optional real lunar map (instead of the procedural texture) --------------
# MOON_MAP_PROJECTION selects how MOON_TEXTURE_MAP is read:
#   'orthographic' : a square near-side DISC image (the Moon as it faces Earth);
#                    sampled straight onto the glyph -- no distortion. This is
#                    what the bundled 'moon_nearside.png' is (cleaned from the
#                    ARC-1 Lunar Albedo Reference Chart: real albedo, with the
#                    isophote contours, lat/long graticule and labels removed).
#   'equirectangular' : a 2:1 global map, lon -180..+180 across the width,
#                    lat +90 (top)..-90 (bottom).
# Leave MOON_TEXTURE_MAP = "" to use the built-in procedural texture. A missing
# or unreadable file silently falls back to procedural, so it can't break a run.
try:
    _ASTRO_DIR = _fb_sources.ROOT
except Exception:
    _ASTRO_DIR = "."
MOON_TEXTURE_MAP = _os.path.join(fb_paths.BASE_DIR, 'icons', 'moon_nearside.png')
MOON_MAP_PROJECTION = "orthographic"   # 'orthographic' | 'equirectangular'
MOON_MAP_ROT_DEG = 0.0        # rotate the disc/map (deg) to orient north
MOON_MAP_LON_OFFSET = 0.0     # equirectangular only: rotate the map in longitude
MOON_MAP_FLIP_LON = False     # mirror east-west if the map reads reversed
MOON_MAP_CONTRAST = 1.35      # >1 deepens maria-vs-highland difference
MOON_MAP_BRIGHTNESS = 1.0     # overall scale of the sampled albedo

_MOON_MAP_CACHE = None        # None=untried, ndarray=loaded, False=load failed


def _load_moon_map():
    """Lazy-load MOON_TEXTURE_MAP as a 2-D grayscale array in [0,1]. Returns the
    array, or None if no path is set or the load fails (caller falls back). Only
    a SUCCESSFUL load is cached, so an accidental early run before the file is in
    place won't pin the fallback for the rest of the session -- it retries."""
    global _MOON_MAP_CACHE
    if isinstance(_MOON_MAP_CACHE, np.ndarray):
        return _MOON_MAP_CACHE
    if not MOON_TEXTURE_MAP:
        return None
    try:
        try:
            from PIL import Image
            arr = np.asarray(Image.open(MOON_TEXTURE_MAP).convert('L'),
                             dtype=float) / 255.0
        except Exception:
            import matplotlib.image as mpimg
            a = np.asarray(mpimg.imread(MOON_TEXTURE_MAP), dtype=float)
            arr = a[..., :3].mean(-1) if a.ndim == 3 else a
            if arr.max() > 1.0:
                arr /= 255.0
        _MOON_MAP_CACHE = arr
        logging.info(f"🌕 Moon texture loaded: {MOON_TEXTURE_MAP}")
        return arr
    except Exception as e:
        logging.warning(f"Moon texture not loaded ({MOON_TEXTURE_MAP}): {e} "
                        f"-- using procedural fallback.")
        return None


def _moon_map_texture(X, Y):
    """Albedo multiplier sampled from MOON_TEXTURE_MAP. For an orthographic
    near-side disc the glyph grid maps straight through (no distortion); for an
    equirectangular map we convert each glyph pixel to (lon,lat) so features
    foreshorten at the limb. Returns None when no map is loaded."""
    amap = _load_moon_map()
    if amap is None:
        return None
    H, W = amap.shape[:2]
    disc = (X * X + Y * Y) <= 1.0
    if str(MOON_MAP_PROJECTION).lower().startswith("ortho"):
        x = -X if MOON_MAP_FLIP_LON else X
        y = Y
        if MOON_MAP_ROT_DEG:
            t = np.radians(MOON_MAP_ROT_DEG)
            ct, st = np.cos(t), np.sin(t)
            x, y = ct * x - st * y, st * x + ct * y
        rad = min(W, H) / 2.0
        col = np.clip((W - 1) / 2.0 + x * rad, 0, W - 1).astype(int)
        row = np.clip((H - 1) / 2.0 - y * rad, 0, H - 1).astype(int)
        samp = amap[row, col]
    else:
        Z = np.sqrt(np.clip(1.0 - X * X - Y * Y, 0.0, None))
        lon = np.degrees(np.arctan2(X, np.maximum(Z, 1e-6)))
        if MOON_MAP_FLIP_LON:
            lon = -lon
        lon = (lon + MOON_MAP_LON_OFFSET + 180.0) % 360.0 - 180.0
        lat = np.degrees(np.arcsin(np.clip(Y, -1.0, 1.0)))
        col = np.clip(((lon + 180.0) / 360.0) * (W - 1), 0, W - 1).astype(int)
        row = np.clip(((90.0 - lat) / 180.0) * (H - 1), 0, H - 1).astype(int)
        samp = amap[row, col]
    mean = float(np.mean(samp[disc])) if disc.any() else float(np.mean(samp))
    mult = MOON_MAP_BRIGHTNESS * (1.0 + MOON_MAP_CONTRAST * (samp - mean))
    return np.clip(mult, 0.25, 1.25)

# --- Procedural solar surface (granulation + optional sunspots) ----------------
# The Sun has no fixed map -- it's plasma -- so we generate its look instead of
# loading a chart. Granulation is the fine convective mottling over the whole
# disc; sunspots are dark umbra+penumbra blots. Sunspots are decorative (real
# ones are tiny and transient): each is (longitude, latitude, angular_radius);
# set SUN_SPOTS = [] for a clean disc. Deterministic, foreshortens at the limb.
SUN_GRANULE_DEPTH = 0.085     # granulation contrast (0 disables)
SUN_SPOTS = [(20.0, -14.0, 0.13), (-28.0, 16.0, 0.09)]   # (lon,lat,ang-radius)
SUN_SPOT_DARKNESS = 0.50      # umbra brightness as a fraction of the disc

# Optional REAL Sun disc (e.g. an SDO/AIA 171A EUV image): a square near-side
# disc, sampled orthographically like the Moon map. When present it replaces the
# procedural granulation/sunspots (a 171A image is the corona -- it has no white-
# light sunspots, so don't add fake ones). SUN_MAP_BLEND mixes it with the smooth
# gold disc: 0 = plain disc, 1 = full photo. A missing file falls back to the
# procedural surface. The bundled 'sun_disk.png' is a cleaned AIA 171A disc.
try:
    SUN_TEXTURE_MAP = _os.path.join(fb_paths.BASE_DIR, 'icons', 'sun_disk.png')
except Exception:
    SUN_TEXTURE_MAP = "sun_disk.png"
SUN_MAP_BLEND = 0.72          # 0 = smooth gold, 1 = full photographic texture
SUN_MAP_CONTRAST = 1.25       # >1 deepens active-region vs quiet-Sun difference
SUN_MAP_BRIGHTNESS = 1.0
SUN_MAP_ROT_DEG = 0.0
_SUN_MAP_CACHE = None

# Optional REAL solar corona for totality (e.g. a white-light total-eclipse
# photo, or a coronagraph/special-camera image): pearly streamers radiating
# from the eclipsed disc on a dark background. When present it REPLACES the
# procedural streamer corona during a total solar eclipse (the only time the
# corona is actually visible). The loader AUTO-CALIBRATES the photo -- it
# finds the Moon disc's centre and limb radius from the image itself (bright-
# pixel centroid, then the steepest brightening on the radial luminance
# profile), so a swapped-in photo of any framing just works. The photo's own
# earthshine-lit Moon face is also sampled into the glyph's silhouette.
# CORONA_MAP_DISC_FRAC is the FALLBACK scale (disc radius / image half-width,
# centred) used only if calibration fails; a missing file falls back to the
# procedural corona.
try:
    CORONA_TEXTURE_MAP = _os.path.join(fb_paths.BASE_DIR, 'icons', 'corona.png')
except Exception:
    CORONA_TEXTURE_MAP = "corona.png"
CORONA_MAP_DISC_FRAC = 0.17    # FALLBACK disc radius / image half-width
CORONA_MAP_REACH = 2.2         # how far out (in disc radii) the corona fades to 0
CORONA_MAP_BG = 0.16           # background level subtracted when no alpha channel
CORONA_MAP_BRIGHTNESS = 1.10   # overall corona gain
CORONA_MAP_GAMMA = 0.85        # <1 lifts the faint outer streamers
CORONA_MAP_STORE_LIMB = 320.0  # prefilter: downscale so the limb is ~this many px
_CORONA_MAP_CACHE = None

_SUN_RNG = np.random.default_rng(1859)
_GRAN_BASIS = _make_lunar_basis(_SUN_RNG, 40, 14.0, 40.0)


def _sun_surface(X, Y):
    """Brightness multiplier (px,px) for the Sun's disc: fine granulation plus
    any sunspots, both foreshortened toward the limb."""
    if SUN_GRANULE_DEPTH <= 0.0 and not SUN_SPOTS:
        return np.ones_like(X)
    Z = np.sqrt(np.clip(1.0 - X * X - Y * Y, 0.0, None))
    lam = np.arctan2(X, np.maximum(Z, 1e-6))
    phi = np.arcsin(np.clip(Y, -1.0, 1.0))
    mult = 1.0 + SUN_GRANULE_DEPTH * _eval_lunar_basis(_GRAN_BASIS, lam, phi)
    for lon_d, lat_d, rad in SUN_SPOTS:
        lo, la = np.radians(lon_d), np.radians(lat_d)
        sx = np.cos(la) * np.sin(lo); sy = np.sin(la); sz = np.cos(la) * np.cos(lo)
        if sz <= 0.0:                                  # spot is on the far side
            continue
        d = np.arccos(np.clip(X * sx + Y * sy + Z * sz, -1.0, 1.0))  # ang. dist
        inner = rad * 0.55
        umbra = d < inner
        pen = (d >= inner) & (d < rad)
        mult[umbra] *= SUN_SPOT_DARKNESS
        t = np.clip((d - inner) / max(rad - inner, 1e-6), 0.0, 1.0)
        mult_pen = SUN_SPOT_DARKNESS + (1.0 - SUN_SPOT_DARKNESS) * t
        mult[pen] *= mult_pen[pen]
    return np.clip(mult, 0.2, 1.2)


def _load_sun_map():
    """Lazy-load SUN_TEXTURE_MAP as a 2-D grayscale array in [0,1], or None.
    Only a successful load is cached, so it retries instead of pinning the
    fallback if the file isn't there on an early run."""
    global _SUN_MAP_CACHE
    if isinstance(_SUN_MAP_CACHE, np.ndarray):
        return _SUN_MAP_CACHE
    if not SUN_TEXTURE_MAP:
        return None
    try:
        try:
            from PIL import Image
            arr = np.asarray(Image.open(SUN_TEXTURE_MAP).convert('L'),
                             dtype=float) / 255.0
        except Exception:
            import matplotlib.image as mpimg
            a = np.asarray(mpimg.imread(SUN_TEXTURE_MAP), dtype=float)
            arr = a[..., :3].mean(-1) if a.ndim == 3 else a
            if arr.max() > 1.0:
                arr /= 255.0
        _SUN_MAP_CACHE = arr
        logging.info(f"☀️ Sun texture loaded: {SUN_TEXTURE_MAP}")
        return arr
    except Exception as e:
        logging.warning(f"Sun texture not loaded ({SUN_TEXTURE_MAP}): {e} "
                        f"-- using procedural fallback.")
        return None


def _sun_map_texture(X, Y):
    """Brightness multiplier sampled from a real solar disc (orthographic),
    normalised around the disc mean and blended toward 1 by SUN_MAP_BLEND so it
    tempers into the smooth gold disc. Returns None when no map is loaded."""
    amap = _load_sun_map()
    if amap is None:
        return None
    H, W = amap.shape[:2]
    disc = (X * X + Y * Y) <= 1.0
    x, y = X, Y
    if SUN_MAP_ROT_DEG:
        t = np.radians(SUN_MAP_ROT_DEG); ct, st = np.cos(t), np.sin(t)
        x, y = ct * x - st * y, st * x + ct * y
    rad = min(W, H) / 2.0
    col = np.clip((W - 1) / 2.0 + x * rad, 0, W - 1).astype(int)
    row = np.clip((H - 1) / 2.0 - y * rad, 0, H - 1).astype(int)
    samp = amap[row, col]
    mean = float(np.mean(samp[disc])) if disc.any() else float(np.mean(samp))
    mult = SUN_MAP_BRIGHTNESS * (1.0 + SUN_MAP_CONTRAST * (samp - mean))
    mult = np.clip(mult, 0.30, 1.60)
    return (1.0 - SUN_MAP_BLEND) + SUN_MAP_BLEND * mult


def _calibrate_corona_photo(lum):
    """Locate the eclipsed disc in a totality photo: (cx, cy, limb_px) or None.
    The brightest pixels in such a photo hug the inner-corona ring, so fit a
    CIRCLE through them (Kasa least-squares) with two outlier-trim passes to
    shed streamer tips. A brightness-weighted centroid + radial-profile
    approach was tried first and REMOVED: asymmetric inner-corona lobes drag
    the centroid off-centre, and the profile then measures centroid-to-
    nearest-limb instead of the radius (~30% small on the shipped photo).
    The fit is sanity-checked so a photo this logic doesn't suit falls back
    to the configured constants."""
    H, W = lum.shape
    half = min(W, H) / 2.0

    def _fit(xs, ys):
        A = np.column_stack([xs, ys, np.ones_like(xs)])
        sol, *_ = np.linalg.lstsq(A, xs * xs + ys * ys, rcond=None)
        cx, cy = sol[0] / 2.0, sol[1] / 2.0
        return cx, cy, np.sqrt(max(sol[2] + cx * cx + cy * cy, 0.0))

    yy, xx = np.mgrid[0:H, 0:W]
    sel = lum >= np.quantile(lum, 0.995)
    if sel.sum() < 50:
        return None
    xs, ys = xx[sel].astype(float), yy[sel].astype(float)
    try:
        cx, cy, r = _fit(xs, ys)
        for _ in range(2):                     # trim streamer tips, refit
            res = np.abs(np.hypot(xs - cx, ys - cy) - r)
            keep = res < 3.0 * max(np.median(res), 1.0)
            if keep.sum() < 50:
                return None
            xs, ys = xs[keep], ys[keep]
            cx, cy, r = _fit(xs, ys)
    except Exception:
        return None
    if not (0.1 * W < cx < 0.9 * W and 0.1 * H < cy < 0.9 * H):
        return None
    if not (0.05 * half < r < 0.9 * half):
        return None
    return float(cx), float(cy), float(r)


def _load_corona_map():
    """Lazy-load CORONA_TEXTURE_MAP, auto-calibrate the disc (see
    _calibrate_corona_photo) and prefilter-downscale so the limb is
    ~CORONA_MAP_STORE_LIMB px (cheap to hold, and LANCZOS averaging beats the
    aliasing a raw nearest-pixel gather made of the fine streamers). Returns
    (rgba float32, cx, cy, limb_px) with the calib fields None when
    calibration failed. Only a successful load is cached, so a missing file
    keeps retrying instead of pinning the procedural fallback on an early
    run."""
    global _CORONA_MAP_CACHE
    if isinstance(_CORONA_MAP_CACHE, tuple):
        return _CORONA_MAP_CACHE
    if not CORONA_TEXTURE_MAP:
        return None
    try:
        from PIL import Image
        im = Image.open(CORONA_TEXTURE_MAP).convert('RGBA')
        W, H = im.size
        # Calibrate on a bounded probe so 4k+ photos stay quick.
        pf = min(1.0, 1000.0 / max(W, H))
        probe = np.asarray(
            im.resize((max(int(W * pf), 8), max(int(H * pf), 8)),
                      Image.LANCZOS).convert('L'), dtype=float) / 255.0
        calib = _calibrate_corona_photo(probe)
        cx = cy = limb = None
        sf = 1.0
        if calib is not None:
            cx, cy, limb = (v / pf for v in calib)     # full-res coordinates
            sf = min(1.0, CORONA_MAP_STORE_LIMB / limb)
        if sf < 1.0:
            im = im.resize((int(W * sf), int(H * sf)), Image.LANCZOS)
            cx, cy, limb = cx * sf, cy * sf, limb * sf
        arr = np.asarray(im, dtype=np.float32) / 255.0
        _CORONA_MAP_CACHE = (arr, cx, cy, limb)
        if limb:
            logging.info(f"🌑 Corona texture loaded: {CORONA_TEXTURE_MAP} "
                         f"(disc auto-calibrated: centre {cx:.0f},{cy:.0f}, "
                         f"limb {limb:.0f}px)")
        else:
            logging.info(f"🌑 Corona texture loaded: {CORONA_TEXTURE_MAP} "
                         f"(calibration failed; using CORONA_MAP_DISC_FRAC)")
        return _CORONA_MAP_CACHE
    except Exception as e:
        logging.warning(f"Corona texture not loaded ({CORONA_TEXTURE_MAP}): {e} "
                        f"-- using procedural corona.")
        return None


def _bilinear_sample(arr, row, col):
    """Bilinear gather from arr (H,W,C) at fractional (row, col) grids."""
    H, W = arr.shape[:2]
    r = np.clip(row, 0.0, H - 1.001)
    c = np.clip(col, 0.0, W - 1.001)
    r0 = r.astype(int); c0 = c.astype(int)
    fr = (r - r0)[..., None]; fc = (c - c0)[..., None]
    return (arr[r0, c0] * (1 - fr) * (1 - fc) + arr[r0, c0 + 1] * (1 - fr) * fc
            + arr[r0 + 1, c0] * fr * (1 - fc) + arr[r0 + 1, c0 + 1] * fr * fc)


def _corona_map(X, Y, rm, ox=0.0, oy=0.0):
    """Sample a real corona photo into the glyph frame for totality. The photo's
    auto-calibrated disc (centre + limb radius) is mapped to the glyph's unit
    disc -- falling back to a centred CORONA_MAP_DISC_FRAC scale if calibration
    failed -- and the corona radiates outward, wrapped in a ROUND radial
    envelope that fades to 0 by CORONA_MAP_REACH, so it's a circular glow tied
    to the (apsis-scaled) disc, never the source image's frame. Transparency
    comes from the photo's own alpha if it has one, else from background-
    subtracted luminance so a flat sky drops out. Returns (rgb, alpha); pixels
    inside the Moon (R < rm) and beyond the photo are zero. None when no
    corona map is configured/loadable."""
    cm = _load_corona_map()
    if cm is None:
        return None
    cmap, ccx, ccy, limb = cm
    H, W = cmap.shape[:2]
    if limb:
        scale, cx0, cy0 = limb, ccx, ccy
    else:
        scale = max(CORONA_MAP_DISC_FRAC, 1e-3) * min(W, H) / 2.0
        cx0, cy0 = W / 2.0, H / 2.0
    col = cx0 + X * scale
    row = cy0 - Y * scale
    inb = (col >= 0) & (col < W) & (row >= 0) & (row < H)
    samp = _bilinear_sample(cmap, row, col)
    rgb = samp[..., :3]
    if samp.shape[-1] == 4 and float(samp[..., 3].min()) < 0.999:
        a = samp[..., 3].copy()                          # photo's own alpha
    else:                                                # derive from luminance,
        lum = rgb.max(-1)                                # dropping a flat background
        a = np.clip((lum - CORONA_MAP_BG) / max(1.0 - CORONA_MAP_BG, 1e-3),
                    0.0, 1.0)
    a = a * inb                                          # nothing beyond the photo
    R = np.sqrt(X * X + Y * Y)
    # Round envelope: full weight at the disc, smoothly to 0 by CORONA_MAP_REACH.
    env = np.clip((CORONA_MAP_REACH - R) / max(CORONA_MAP_REACH - 1.0, 1e-3),
                  0.0, 1.0)
    a = a * env
    # Nothing over the Moon disc -- centred on the MOON (ox, oy), not the Sun.
    # A sun-centred keep-out circle overhangs the Moon's limb on the side away
    # from the offset, erasing corona there and leaving a black crescent gap
    # between silhouette and glow.
    a = np.where(np.hypot(X - ox, Y - oy) < rm * 0.98, 0.0, a)
    a = np.clip(CORONA_MAP_BRIGHTNESS * (a ** max(CORONA_MAP_GAMMA, 1e-3)),
                0.0, 1.0)
    rgb = np.clip(rgb * CORONA_MAP_BRIGHTNESS, 0.0, 1.0)
    return rgb, a


def _corona_moon_face(Xn, Yn):
    """Sample the corona photo's OWN Moon face (earthshine-lit maria) for the
    glyph's totality silhouette. (Xn, Yn) are coordinates normalised to the
    glyph Moon's unit disc; they are mapped into the photo's calibrated disc.
    Returns an (..,3) RGB array, or None when there's no calibrated photo."""
    cm = _load_corona_map()
    if cm is None:
        return None
    cmap, ccx, ccy, limb = cm
    if not limb:
        return None
    s = limb * 0.93                        # stay clear of the limb's glare ring:
                                           # the HDR photo's inner corona bleeds
                                           # onto its Moon's edge, and sampling
                                           # right up to it painted that glare
                                           # back as a bright sliver on the
                                           # glyph's silhouette
    return np.clip(_bilinear_sample(cmap, ccy - Yn * s, ccx + Xn * s)[..., :3],
                   0.0, 1.0)


# Atmospheric reddening near the horizon: low in the sky, the Sun/Moon's light
# passes through much more air, which scatters out blue (and some green), so
# they shift toward yellow -> orange -> red. These set how strong that is.
HORIZON_REDDEN_START = 20.0   # altitude (deg) where reddening begins
HORIZON_REDDEN_G = 0.28       # max fraction of GREEN removed at/below horizon
HORIZON_REDDEN_B = 0.60       # max fraction of BLUE removed at/below horizon

# Brightness of the glowing rim along the CONCAVE edge of an eclipse crescent
# (where the photosphere meets the Moon's limb); it also spills a little onto
# the dark Moon, like light wrapping the limb. 0 disables.
ECLIPSE_RIM_STRENGTH = 0.85

# Realistic sky tint above the horizon, driven by the current Sun
# altitude + azimuth: blue day sky, warm orange glow low near the Sun at
# sunrise/sunset, brightening toward the Sun at solar noon, near-black at
# night. Set SKY_TINT = False to restore the old flat panel; lower
# SKY_TINT_ALPHA for a more subtle wash.
SKY_TINT = True
SKY_TINT_ALPHA = 0.92


def add_radial_glow(ax, x, y, color, base_s=160, n=7, max_mult=7.0,
                    peak_alpha=0.16, zorder=8):
    """Soft circular bloom built from stacked translucent discs.

    Marker sizes are in points (display units), so the glow stays round
    regardless of the axes' data aspect ratio, and it survives layout /
    tight_layout changes. No spikes -- just a smooth halo."""
    for i in range(n):
        f = i / (n - 1)
        s = base_s * (1.0 + (max_mult - 1.0) * f)
        a = peak_alpha * (1.0 - f) ** 2
        ax.scatter([x], [y], s=s, color=color, alpha=a,
                   edgecolors='none', zorder=zorder)


_GLOW_SPRITES = {}


def _glow_sprite_rgba(color, px=128):
    """Cached RGBA bloom sprite: a smooth two-scale gaussian halo in `color`
    with a whitened hot core. Same photographic falloff family as the
    Sun/Moon glyph bloom (continuous gradient, no stepped rings) -- for
    point sources like stars and planets."""
    try:
        rgb = np.asarray(mcolors.to_rgb(color), dtype=float)
    except Exception:
        rgb = np.ones(3)
    key = (round(float(rgb[0]), 3), round(float(rgb[1]), 3),
           round(float(rgb[2]), 3), int(px))
    spr = _GLOW_SPRITES.get(key)
    if spr is None:
        g = np.linspace(-1.0, 1.0, int(px))
        xx, yy = np.meshgrid(g, g)
        r = np.hypot(xx, yy)
        # Tight hot core + wide soft tail, both smooth gaussians.
        a = 0.85 * np.exp(-(r / 0.16) ** 2) + 0.45 * np.exp(-(r / 0.45) ** 2)
        core = np.exp(-(r / 0.14) ** 2)          # whiten the very centre
        spr = np.empty((int(px), int(px), 4), dtype=float)
        spr[..., :3] = rgb * (1.0 - core[..., None]) + core[..., None]
        spr[..., 3] = np.clip(a, 0.0, 1.0)
        _GLOW_SPRITES[key] = spr
    return spr


def add_glow_sprite(ax, x, y, color, dia_pts, alpha=1.0, zorder=1.6):
    """Smooth image-based bloom centred on (x, y) in data coords -- the
    'real' glow the Sun/Moon glyphs get, for stars and planets. dia_pts is
    the halo's full width in points (display units), so it renders the same
    on the rectangle and the dome and survives layout changes."""
    try:
        spr = _glow_sprite_rgba(color)
        oi = OffsetImage(spr, zoom=float(dia_pts) / spr.shape[0],
                         alpha=float(np.clip(alpha, 0.0, 1.0)))
        ab = AnnotationBbox(oi, (float(x), float(y)), frameon=False,
                            box_alignment=(0.5, 0.5), pad=0.0, zorder=zorder)
        ax.add_artist(ab)
        # Keep the halo inside the panel frame (same guarded reach-in as
        # _clip_glyph_to_horizon; skip clipping if matplotlib changes).
        inner = getattr(oi, 'image', None)
        if inner is None:
            kids = oi.get_children()
            inner = kids[0] if kids else None
        if inner is not None:
            inner.set_clip_path(ax.patch)
    except Exception:
        pass


def _surface_shine(base, R, mask, strength=0.42):
    """Give a body's bright face a luminous sheen so the lit crescent looks
    shiny INSIDE its edge, not just glowing past the limb. The same helper
    serves the white Moon crescent, the gold Sun crescent of a partial solar
    eclipse, and the coppery-red shadowed part of a lunar eclipse.

    Multiplicative, so it brightens while preserving each surface's own hue;
    it covers the whole masked face and is weighted a little toward the limb.
    `mask` selects which pixels count as bright surface (everything else, e.g.
    the unlit night side, is left dark)."""
    prox = 0.55 + 0.45 * np.clip((R - 0.30) / 0.70, 0.0, 1.0) ** 1.3
    s = np.where(mask, prox * strength, 0.0)
    return np.clip(base * (1.0 + s[..., None]), 0.0, 1.0)


def _atmospheric_tint(alt_deg):
    """RGB transmittance multiplier for a body at altitude `alt_deg`, modelling
    atmospheric reddening: low in the sky the light crosses far more air, which
    scatters out blue (and some green), so the Sun/Moon shift toward yellow,
    then orange/red near the horizon. Returns ~[1,1,1] when high up, leaving the
    colour unchanged. Same physics for both -- a white Moon goes warm yellow, a
    gold Sun goes deep orange -- because each starts from a different colour."""
    a = max(float(alt_deg), -2.0)
    r = np.clip((HORIZON_REDDEN_START - a) / (HORIZON_REDDEN_START + 2.0),
                0.0, 1.0) ** 1.5
    return np.array([1.0, 1.0 - HORIZON_REDDEN_G * r, 1.0 - HORIZON_REDDEN_B * r])


def _airlight_moon_color(alt_deg, veil=1.0):
    """Colour of the Moon's silhouette during a solar eclipse. High in the sky
    it reads as essentially black; low on the horizon, atmospheric airlight --
    the same sunset glow that veils distant hills -- fills it in, so it takes on
    a dark sunset tone and blends into the scene instead of being a black hole
    with the Sun's shine wrapped around it.

    veil (0..1) scales that airlight with eclipse depth: ~1 for a shallow bite
    (the sunset air in front of the silhouette is still fully sunlit), ~0 deep
    in the eclipse -- the air along the sightline sits in the Moon's shadow
    too, so near totality the silhouette stays essentially BLACK even on the
    horizon (a real sunset totality looks like a high one, just low)."""
    a = max(float(alt_deg), -2.0)
    s = np.clip((HORIZON_REDDEN_START - a) / (HORIZON_REDDEN_START + 2.0),
                0.0, 1.0) ** 1.3
    s = s * float(np.clip(veil, 0.0, 1.0))
    dark = np.array([0.05, 0.05, 0.07])
    airlit = np.array([0.42, 0.21, 0.10])      # dark sunset airlight (haze tone)
    return dark * (1.0 - s) + airlit * s


def _gauss_blur(a, sigma):
    """Isotropic Gaussian blur via FFT -- fast and, crucially, free of the
    directional streaks a radial colour-sample produces. Works on (H,W) or
    (H,W,C). It's circular, but the glow never reaches the image edge so
    wrap-around is negligible."""
    if sigma <= 0.3:
        return a
    H, W = a.shape[:2]
    fy = np.fft.fftfreq(H)[:, None]
    fx = np.fft.fftfreq(W)[None, :]
    G = np.exp(-2.0 * (np.pi ** 2) * (sigma ** 2) * (fy * fy + fx * fx))
    if a.ndim == 2:
        return np.real(np.fft.ifft2(np.fft.fft2(a) * G))
    out = np.empty_like(a)
    for c in range(a.shape[2]):
        out[..., c] = np.real(np.fft.ifft2(np.fft.fft2(a[..., c]) * G))
    return out


def _bloom_under_disc(img, sigma_radii=0.34, strength=1.15):
    """Add a soft, colour-matched halo by blurring the disc and compositing it
    UNDER the disc. Each part glows in its OWN colour -- the lit face white, the
    gold Sun gold, the eclipsed face red -- while dark parts (night side, the
    Moon covering the Sun) glow almost nothing. Being an isotropic blur, it has
    no rays and no mismatched ring at the limb; brighter areas are weighted to
    glow more so the unlit side stays dark."""
    px = img.shape[0]
    sigma_px = sigma_radii * (px / (2.0 * GLYPH_SPAN))      # radii -> pixels
    rgb = img[..., :3]
    a = img[..., 3]
    lum = 0.30 * rgb[..., 0] + 0.59 * rgb[..., 1] + 0.11 * rgb[..., 2]
    w = a * (0.32 + 0.68 * np.clip(lum, 0.0, 1.0))          # weight bright pixels
    prb = _gauss_blur(rgb * w[..., None], sigma_px)
    wb = _gauss_blur(w, sigma_px)
    bloom_rgb = prb / np.clip(wb[..., None], 1e-6, None)
    bloom_a = np.clip(wb * strength, 0.0, 1.0)

    out_a = a + bloom_a * (1.0 - a)
    denom = np.clip(out_a, 1e-6, None)
    new_rgb = (rgb * a[..., None] +
               bloom_rgb * (bloom_a * (1.0 - a))[..., None]) / denom[..., None]
    out = img.copy()
    out[..., :3] = new_rgb
    out[..., 3] = out_a
    return out


def _clip_glyph_to_horizon(ax, offset_image, above=True):
    """Clip an OffsetImage's image to above (or below) the horizon line (alt 0)
    so a rising/setting body shines only on its visible part and its glow does
    not bleed past the horizon. Clips in altitude only (azimuth is left wide).

    Reaches into the OffsetImage's inner image, which is a non-public matplotlib
    attribute; if that isn't available in the installed matplotlib, we simply
    skip clipping rather than letting it break the whole figure."""
    try:
        inner = getattr(offset_image, 'image', None)
        if inner is None:
            kids = offset_image.get_children()
            inner = kids[0] if kids else None
        if inner is None:
            return
        # Bounded to roughly the panel (az 0..360, alt -90..90) plus a small
        # margin -- NOT a huge rectangle, so it can't balloon a bbox_inches=
        # 'tight' save on matplotlib versions that count clip patches.
        y0, h = (0.0, 150.0) if above else (-150.0, 150.0)
        rect = Rectangle((-50.0, y0), 460.0, h, transform=ax.transData)
        ax.add_patch(rect)
        rect.set_visible(False)
        inner.set_clip_path(rect)
    except Exception:
        pass


# Earthshine: the colour the Moon's night side takes when the Earth is lighting
# it. Cool and blue-grey because that is what it is -- sunlight off ocean and
# cloud. Well above the unlit dark_col below, nowhere near the sunlit limb.
EARTHSHINE_COL = np.array([0.33, 0.385, 0.48])


def make_moon_image(illum_frac, waning, px=420, with_glow=True,
                    glow_color=(0.82, 0.90, 1.0), glow_reach=1.95,
                    glow_strength=0.55, eclipse=None, alt_deg=None,
                    limb_angle=None, earthshine=True):
    """RGBA image of the Moon showing its current phase.

    illum_frac : fraction illuminated, 0..1 (ephem's moon.phase / 100).
    waning     : True -> lit limb on the LEFT (waning); False -> RIGHT
                 (waxing). Pass already-flipped for the Southern sky.
    The terminator is the standard half-ellipse with horizontal
    semi-axis r*(1-2f): f=0.5 gives a straight terminator (quarter),
    f<0.5 a crescent, f>0.5 a gibbous, f->1 a full disc.

    eclipse: optional dict for a lunar eclipse, all in MOON-RADII:
        ox, oy : Earth umbra centre offset from the Moon's centre
        ur     : umbra radius / Moon radius (~2.5-2.8)
        total  : True when the Moon is fully inside the umbra (blood moon)
    The shadowed part of the disc is darkened and tinted coppery-red with a
    curved umbra edge; a total eclipse paints the whole disc blood-red.

    earthshine: light the night side with earthlight, strongest at a thin
    crescent. Physical rather than decorative -- the Earth's phase seen from the
    Moon is the complement of the Moon's seen from here, so a thin crescent for
    us means a nearly full Earth for the Moon's dark side. It is why "the old
    Moon in the new Moon's arms" is a crescent-only sight and never a gibbous
    one, and the ramp below follows that rather than a taste in glows.
    """
    illum_frac = float(np.clip(illum_frac, 0.0, 1.0))
    span = GLYPH_SPAN
    lin = np.linspace(-span, span, px)
    X, Y = np.meshgrid(lin, -lin)          # -lin so +Y points up
    R = np.sqrt(X * X + Y * Y)

    lit_col = np.array([0.96, 0.955, 0.90])
    dark_col = np.array([0.15, 0.16, 0.21])

    inside = np.clip(1.0 - Y * Y, 0.0, None)
    term_x = (1.0 - 2.0 * illum_frac) * np.sqrt(inside)
    if limb_angle is None:
        # Legacy: lit limb purely on the LEFT (waning) or RIGHT (waxing).
        lit_full = (X <= -term_x) if waning else (X >= term_x)
    else:
        # Physical: the bright limb faces the Sun. limb_angle is the on-screen
        # direction to the Sun, measured from glyph-up (+Y) toward glyph-right
        # (+X). Project the disc onto that direction (Xp) and its perpendicular
        # (Yp), then light the Sun-facing side -- so a low crescent tips its
        # horns up into the "boat" just like the real Moon. (waning is ignored;
        # the Sun's position already determines which side is lit.)
        _ch = float(limb_angle)
        _c, _s = np.cos(_ch), np.sin(_ch)
        Xp = X * _s + Y * _c
        Yp = -X * _c + Y * _s
        _inside_p = np.clip(1.0 - Yp * Yp, 0.0, None)
        _term_p = (1.0 - 2.0 * illum_frac) * np.sqrt(_inside_p)
        lit_full = Xp >= _term_p
    # The disc's anti-aliased limb reaches a hair OUTSIDE the unit circle
    # (alpha ramps out to R=1.03), and out there the terminator test always
    # calls the sunward side "lit" -- even at 0%, which painted a phantom
    # white sliver on the new moon's limb (in the phase panel, and on the
    # near-new Moon drawn beside the Sun around conjunctions). At the
    # extremes there is no terminator on the disc at all, so pin the mask:
    # below ~1% a true crescent is thinner than the AA rim anyway.
    if illum_frac <= 0.01:
        lit_full = np.zeros_like(lit_full)
    elif illum_frac >= 0.99:
        lit_full = np.ones_like(lit_full)

    base = np.empty((px, px, 3))
    base[:] = dark_col
    base[lit_full] = lit_col
    if earthshine:
        # Full by ~2% illuminated, gone by ~45%, which is about where the real
        # thing stops being visible: past a fat crescent the Earth lighting the
        # night side is itself only a crescent, and the sunlit limb beside it is
        # bright enough to drown what is left. Applied BEFORE the albedo map
        # multiplies in, so the maria still read through the earthlight -- which
        # is exactly how it looks in a photograph.
        _es = _smoothstep(0.45, 0.02, illum_frac)
        if _es > 0.0:
            base[~lit_full] = dark_col + _es * (EARTHSHINE_COL - dark_col)
    shade = np.clip(1.0 - 0.16 * R, 0.80, 1.0)     # gentle 3-D shading
    base *= shade[..., None]
    tex = _moon_map_texture(X, Y)                    # real albedo map if configured
    if tex is None:
        tex = _lunar_texture(X, Y)                   # else procedural maria/mottling
    base *= tex[..., None]

    disc_mask = R <= 1.0

    if eclipse:
        # Earth's umbra sweeping across the Moon. Rather than stamping a flat
        # blood disc over the surface (a hard red/white edge that hid the maria),
        # TINT the actual textured, shaded surface coppery-red and darken it
        # toward the umbra centre, with a soft penumbral feather at the shadow
        # edge. The maria still show through and the surface-shine below keeps it
        # reading as a lit red sphere -- so a PARTIAL eclipse is a smooth shiny-
        # red wash creeping over the textured disc instead of a red-to-white step.
        ox = float(eclipse.get('ox', 0.0)); oy = float(eclipse.get('oy', 0.0))
        ur = float(eclipse.get('ur', 2.6))
        Ru = np.sqrt((X - ox) ** 2 + (Y - oy) ** 2)   # dist from umbra centre
        in_umbra = Ru <= ur
        # Depth inside the umbra: 0 at the edge -> 1 at the centre.
        depth_in = np.clip((ur - Ru) / max(ur, 1e-6), 0.0, 1.0)
        # Coppery tint applied MULTIPLICATIVELY, so bright highlands go orange-red
        # and dark maria stay a deep brick-red -- the texture survives. The HUE
        # follows depth like the real thing: near the umbra's edge the light
        # has grazed the least atmosphere, so it lands coppery-ORANGE; the
        # core, lit only by the most-refracted reddest rays, goes brick-red.
        _d = depth_in[..., None]
        red_tint = (np.array([1.50, 0.78, 0.42]) * (1.0 - _d)
                    + np.array([1.38, 0.42, 0.28]) * _d)
        # Dimmer toward the centre (deeper shadow), with a floor so even total
        # totality glows rather than going black; a touch brighter at the rim.
        dim = 0.40 + 0.32 * (1.0 - depth_in)
        # Whole-disc luminance also follows how DEEP the Moon as a whole sits:
        # an edge-graze totality stays bright copper end to end, a dead-central
        # one (umbral mag pushing 1.8) goes a visibly darker brick -- the only
        # light reaching the umbra's middle has bent through the most air.
        # Per-pixel depth_in can't express this: it always spans edge->centre
        # values across the disc no matter where the disc sits in the shadow.
        _gdepth = np.clip((ur - float(np.hypot(ox, oy))) / max(ur, 1e-6), 0.0, 1.0)
        dim = dim * (1.0 - 0.30 * _gdepth ** 1.5)
        tinted = np.clip(base * red_tint * dim[..., None], 0.0, 1.0)
        # Soft membership: full red well inside, feathering out over a thin
        # penumbral band so a partial eclipse has no hard red line. NOT gated
        # to the geometric disc: the anti-aliased skirt just outside R=1 must
        # redden too, or an untinted full-moon ring outlines the whole
        # eclipse (the same skirt bug as the solar glyphs).
        feather = max(0.10 * ur, 0.06)
        amt = np.clip((ur + feather - Ru) / (2.0 * feather), 0.0, 1.0)[..., None]
        base = base * (1.0 - amt) + tinted * amt
        # Ozone fringe: the sliver of limb just OUTSIDE the umbra edge takes a
        # faint teal-grey cast (sunlight filtered through the ozone layer) --
        # the pale blue band photographers catch flanking the red during the
        # partial phases. Sits beyond the red feather; invisible at totality
        # (the whole disc is then inside the umbra).
        _fr = np.exp(-(((Ru - ur - feather) / (1.6 * feather)) ** 2))
        _oz = 0.22 * _fr[..., None]
        base = base * (1.0 - _oz) + base * np.array([0.75, 0.95, 1.18]) * _oz

    # ---- Surface shine: make the bright face luminous, not just the sky. ----
    # The lit crescent (and, during an eclipse, the coppery-red shadowed part)
    # gets a sheen so it reads as shiny INSIDE its edge, brightest near the limb.
    if with_glow:
        shine_mask = disc_mask & lit_full
        if eclipse:
            shine_mask = shine_mask | (disc_mask & in_umbra)
        base = _surface_shine(base, R, shine_mask, strength=0.42)

    alpha = np.clip((1.03 - R) / 0.03, 0.0, 1.0)   # disc + anti-aliased limb

    img = np.zeros((px, px, 4))
    img[..., :3] = base
    img[..., 3] = alpha

    if with_glow:
        # Soft halo blurred from the disc itself: the lit face haloes white, an
        # eclipsed face haloes red, the night side barely glows -- so the bloom
        # follows the phase and the eclipse colour automatically, with no rays
        # and no edge ring.
        img = _bloom_under_disc(img, sigma_radii=0.34, strength=1.25)

    if alt_deg is not None:
        # Redden disc + halo together when the Moon is low (more air to shine
        # through): white -> warm yellow near the horizon.
        img[..., :3] = np.clip(img[..., :3] * _atmospheric_tint(alt_deg), 0.0, 1.0)
    return img


def make_sun_image(px=420, with_glow=True, glow_reach=2.0, glow_strength=0.60,
                   eclipse=None, alt_deg=None):
    """RGBA image of the Sun as a limb-darkened gold sphere.

    Same disc radius and image span as make_moon_image, so at a shared
    zoom the Sun and Moon are exactly the same on-screen size. The warm
    bloom is included only when with_glow is True (Sun above the horizon);
    below the horizon the identical disc is drawn without the glow.

    eclipse: optional dict for a solar eclipse, all in SUN-RADII:
        ox, oy : Moon-disc centre offset from the Sun's centre
        rm     : Moon radius / Sun radius (~1.0)
        total  : True at/inside totality -> draw the corona, hide photosphere
    A partial eclipse "bites" a dark Moon silhouette out of the disc; a
    total eclipse blacks out the disc and surrounds it with a pearly corona.
    """
    span = GLYPH_SPAN
    lin = np.linspace(-span, span, px)
    X, Y = np.meshgrid(lin, -lin)
    R = np.sqrt(X * X + Y * Y)

    core_col = np.array([1.00, 0.95, 0.74])     # warm near-white centre
    edge_col = np.array([1.00, 0.80, 0.40])     # gentler gold limb (less ring)
    tt = np.clip(R, 0.0, 1.0) ** 0.8
    disc = (1.0 - tt)[..., None] * core_col + tt[..., None] * edge_col
    sun_tex = _sun_map_texture(X, Y)                 # real disc if configured
    if sun_tex is None:
        sun_tex = _sun_surface(X, Y)                 # else granulation + spots
    disc *= sun_tex[..., None]
    disc = np.clip(disc, 0.0, 1.0)

    alpha = np.clip((1.03 - R) / 0.03, 0.0, 1.0)
    img = np.zeros((px, px, 4))
    img[..., :3] = disc
    img[..., 3] = alpha

    total = bool(eclipse and eclipse.get('total'))
    disc_mask = R <= 1.0
    moon_dark = np.array([0.05, 0.05, 0.07])
    silhouette = np.zeros_like(disc_mask)      # Moon pixels drawn as silhouette
    earthshine = False                         # photo Moon face applied (totality)

    # Moon geometry (for an eclipse).
    moon_mask = np.zeros_like(disc_mask)
    rm = 1.0
    if eclipse:
        ox = float(eclipse.get('ox', 0.0)); oy = float(eclipse.get('oy', 0.0))
        rm = float(eclipse.get('rm', 1.0))
        Rm = np.sqrt((X - ox) ** 2 + (Y - oy) ** 2)     # dist from Moon centre
        moon_mask = Rm <= rm

    # ---- Surface shine on the visible gold face (the bright crescent left
    #      uncovered in a partial eclipse, or the whole disc otherwise). ----
    if with_glow and not total:
        sun_face = disc_mask & (~moon_mask)
        img[..., :3] = _surface_shine(img[..., :3], R, sun_face, strength=0.30)

    # ---- Draw the dark bite BEFORE the bloom (partial eclipse), so the
    #      limb-matched bloom samples "dark" along any covered edge and does
    #      not glow there. ----
    if eclipse and not total:
        bite = moon_mask & disc_mask
        img[bite, :3] = moon_dark
        img[bite, 3] = 1.0
        silhouette = bite
        # The photosphere's anti-aliased skirt reaches R=1.03, past the
        # geometric disc the bite is limited to -- where the Moon covers the
        # limb, that soft gold edge is blocked light and must vanish, not
        # glow through as a thin arc along the covered side.
        _skirt = moon_mask & ~disc_mask
        img[_skirt, :3] = moon_dark
        img[_skirt, 3] = 0.0

    # ---- Soft halo blurred from the disc (gold off the visible crescent,
    #      nothing off the covered edge). Drawn with the bite already in place,
    #      so a covered limb doesn't glow; no rays, no gold ring. ----
    if with_glow and not total:
        img = _bloom_under_disc(img, sigma_radii=0.36, strength=1.2)

    # ---- Totality: pearly corona + black Moon over the photosphere. ----
    if eclipse and total:
        # NOTHING of the photosphere shows at totality -- including its
        # anti-aliased skirt (alpha out to R=1.03). The silhouette stamp
        # below only covers Rm <= rm, and with the Moon barely larger than
        # the Sun (rm - sep can be ~1.001) the skirt poked out past the
        # silhouette as a bright sliver on the side opposite the Moon's
        # offset. Clear the disc outright; the glyph is corona + Moon only.
        img[...] = 0.0
        # Source-over compositing weighted by the disc's OWN alpha: outside
        # the disc the RGB buffer still holds the gold limb gradient at
        # alpha 0, and blending straight against it tinted the pearly corona
        # amber (the disc is fully hidden at totality, so none of that gold
        # should leak into the corona at all).
        def _over(base, src_rgb, src_a):
            sa = src_a[..., None]
            ba = base[..., 3:4]
            out_a = np.clip(sa + ba * (1.0 - sa), 0.0, 1.0)
            rgb = (src_rgb * sa + base[..., :3] * ba * (1.0 - sa))
            base[..., :3] = rgb / np.maximum(out_a, 1e-6)
            base[..., 3] = out_a[..., 0]
            return base
        # Low totality: the corona competes with the bright 360-degree
        # twilight ring hugging the horizon, so boost it as the Sun drops --
        # real sunset totalities show a conspicuous corona, not a faint wisp.
        _cb = 1.0
        if alt_deg is not None:
            _cb = 1.0 + 0.8 * (1.0 - _smoothstep(2.0, 18.0, float(alt_deg)))
        cm = _corona_map(X, Y, rm, ox=ox, oy=oy)
        if cm is not None:
            # Real eclipse/coronagraph photo, scaled so its disc sits on ours.
            cor_rgb, cor_a = cm
            img = _over(img, np.clip(cor_rgb * (0.5 + 0.5 * _cb), 0.0, 1.0),
                        np.clip(cor_a * _cb, 0.0, 1.0))
        else:
            # Procedural fallback: radial falloff modulated by angular
            # streamers. Reach capped at the glyph half-span so the halo fades
            # out before the square image border (2.7 overran GLYPH_SPAN and
            # the glow was guillotined into a straight-edged square).
            ang = np.arctan2(Y, X)
            streaks = 0.78 + 0.22 * (np.sin(ang * 6.0) ** 2 + np.sin(ang * 13.0 + 0.7) ** 2) / 2.0
            reach = min(2.7, GLYPH_SPAN)
            corona = np.clip((reach - R) / (reach - rm), 0.0, 1.0) ** 1.7
            corona = np.clip(corona * streaks * 0.9 * _cb, 0.0, 1.0)
            corona[Rm < rm * 0.98] = 0.0       # moon-centred, matching the photo path
            cor_col = np.array([0.93, 0.95, 1.00])
            img = _over(img, cor_col[None, None, :] * np.ones_like(img[..., :3]),
                        corona)
        img[moon_mask, :3] = moon_dark
        img[moon_mask, 3] = 1.0
        silhouette = moon_mask
        # The photo's own earthshine Moon face -- maria faintly lit by
        # earthlight, exactly what a real totality shows -- instead of a flat
        # dark disc. Mapped through the same calibration as the corona.
        if cm is not None:
            _face = _corona_moon_face((X - ox) / rm, (Y - oy) / rm)
            if _face is not None:
                # At the photo's own exposure the face read as a big grey
                # ball; to the eye the totality disc is essentially BLACK
                # with only a ghost of maria, so keep ~30% of the photo's
                # face over the dark base. Feather it into the dark limb over
                # the outer few percent of the disc, so any residual photo-
                # limb glare fades instead of ringing the silhouette.
                _w = np.clip((0.965 - Rm / max(rm, 1e-6)) / 0.05,
                             0.0, 1.0)[..., None] * 0.30
                img[moon_mask, :3] = (_face * _w
                                      + moon_dark * (1.0 - _w))[moon_mask]
                earthshine = True

    if alt_deg is not None:
        # Redden disc + halo together when the Sun is low (more air to shine
        # through): gold -> deep orange/red near the horizon.
        _tint = _atmospheric_tint(alt_deg)
        if eclipse and total:
            # Totality: redden the corona, don't extinguish it. Sunset-
            # totality photos show a bright warm corona, not a smudge -- the
            # full transmittance curve (tuned for the overwhelming photosphere)
            # crushed its green/blue and left it nearly invisible. Soften the
            # tint toward neutral (sqrt keeps the hue shift, halves the loss).
            _tint = _tint ** 0.5
        img[..., :3] = np.clip(img[..., :3] * _tint, 0.0, 1.0)
        # The Moon's silhouette is veiled by sunset airlight when low, so it
        # takes on a dark sunset tone instead of pure black. Set AFTER the
        # reddening so it lands on the intended colour rather than being
        # darkened a second time. The veil fades with eclipse depth (see
        # _airlight_moon_color): a deep eclipse darkens the very air in front
        # of the silhouette, so it stays black instead of going haze-brown.
        # An earthshine face keeps its texture (the tint above already
        # reddened it) rather than being flattened.
        if eclipse and silhouette.any() and not earthshine:
            _cover = float(np.clip((1.0 + rm - float(np.hypot(ox, oy))) / 2.0,
                                   0.0, 1.0))
            img[silhouette, :3] = _airlight_moon_color(alt_deg,
                                                       veil=1.0 - _cover)

    if eclipse and not total and with_glow and ECLIPSE_RIM_STRENGTH > 0.0:
        # Brilliant rim where the photosphere meets the Moon's edge -- the bright
        # CONCAVE edge of the crescent. A tight bright core plus a softer bleed,
        # so the shine sits on the crescent's inner edge AND spills a little onto
        # the dark Moon (light wrapping the limb). Drawn last, over the silhouette.
        dm = Rm - rm                                    # signed dist from Moon limb
        rim = np.exp(-(dm / 0.075) ** 2) + 0.5 * np.exp(-(dm / 0.20) ** 2)
        # Light the limb ONLY where it sits inside the Sun's disc with exposed
        # photosphere behind it (R < 1). The old looser gate (R < 1.08) lit the
        # WHOLE limb once the discs were nearly concentric, so the last minutes
        # before totality wore a full ring of fire and read as ANNULAR. With the
        # exposure gate a deep partial keeps its one-sided crescent (the far
        # limb, already off the disc, stays dark), while a true annular eclipse
        # (rm < 1, Moon fully interior) still lights all the way around --
        # which is exactly the real distinction between the two.
        rim *= np.clip((1.0 - R) / 0.05, 0.0, 1.0)
        rim = np.clip(rim, 0.0, 1.0)
        rim_col = np.array([1.0, 0.93, 0.74])           # bright warm white
        if alt_deg is not None:
            # The rim is drawn after the atmospheric reddening above, so tint
            # it too -- otherwise a sunset eclipse wears a cool white-hot line
            # on an otherwise deep-orange disc.
            rim_col = rim_col * _atmospheric_tint(alt_deg)
        k = (rim * ECLIPSE_RIM_STRENGTH)[..., None]
        img[..., :3] = np.clip(img[..., :3] * (1.0 - k) + rim_col * k, 0.0, 1.0)
        img[..., 3] = np.clip(np.maximum(img[..., 3], rim * ECLIPSE_RIM_STRENGTH),
                              0.0, 1.0)
    return img


def _smoothstep(a, b, x):
    t = np.clip((x - a) / (b - a + 1e-9), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def make_sky_image(sun_alt_deg, sun_plot_az_deg, width=361, height=181,
                   alpha=0.92, eclipse_frac=0.0, eclipse_total=False):
    """RGBA image of the daytime/twilight sky for the above-horizon panel.

    The colour at each (azimuth, altitude) pixel is driven by where the
    Sun is *right now*:
      * Sun high   -> blue sky, brightening/whitening toward the Sun
                      (its azimuth = solar-noon high point).
      * Sun ~0deg  -> warm orange/red glow hugging the horizon around the
                      Sun's azimuth (i.e. exactly the sunrise / sunset look).
      * Sun low    -> deep indigo dusk.
      * Sun well below -> near-black night.

    During a partial solar eclipse (eclipse_frac 0..1) the whole sky dims
    and takes on the eerie, metallic amber-grey cast people describe -- it
    barely changes until the eclipse is deep, then drops fast. At totality
    (eclipse_total) it falls to a 360-degree twilight with an orange glow
    all around the horizon.
    Returned with origin='lower' in mind: row 0 is the horizon (alt 0)."""
    A = np.linspace(0.0, 360.0, width)
    H = np.linspace(0.0, 90.0, height)
    AA, HH = np.meshgrid(A, H)                      # row 0 -> alt 0 (horizon)
    SA = float(sun_alt_deg)

    # Angular azimuth separation from the Sun (0..180).
    dz = np.abs(((AA - sun_plot_az_deg + 180.0) % 360.0) - 180.0)

    # Altitude blend (horizon -> zenith), eased.
    t_alt = (HH / 90.0) ** 0.65

    # Time-of-day palette stops (horizon colour, zenith colour).
    hor_night = np.array([0.03, 0.04, 0.10]); zen_night = np.array([0.015, 0.02, 0.06])
    hor_dusk  = np.array([0.38, 0.26, 0.42]); zen_dusk  = np.array([0.09, 0.17, 0.42])
    hor_day   = np.array([0.62, 0.78, 0.93]); zen_day   = np.array([0.16, 0.40, 0.76])

    # The twilight ramp is anchored on the tiers it is drawing, because the sky
    # itself is: the definitions ARE the appearance. Astronomical twilight ends
    # at -18 because that is where the sky stops changing, so that is where this
    # reaches night -- and it holds a real blue up to about -3, because a sky
    # with the Sun three degrees down is still plainly blue overhead.
    #
    # It used to run -15 to +2, which put the sky at the night floor by -15,
    # three degrees early, and left the zenith at -10 (mid nautical twilight)
    # sitting at 0.023/0.029/0.086 -- black with a hint of blue, when the real
    # thing overhead is still unmistakably blue. Measured against the sky.
    duskness = _smoothstep(-18.0, -3.0, SA)        # night -> twilight
    dayness  = _smoothstep(-6.0, 10.0, SA)         # twilight -> full day
    hor = hor_night + (hor_dusk - hor_night) * duskness
    zen = zen_night + (zen_dusk - zen_night) * duskness
    hor = hor + (hor_day - hor) * dayness
    zen = zen + (zen_day - zen) * dayness

    sky = (1.0 - t_alt)[..., None] * hor + t_alt[..., None] * zen

    # Brighten toward the Sun's disc by day (the noon "high point" glow).
    if SA > -2.0:
        sun_prox = np.exp(-((dz / 26.0) ** 2)) * np.exp(-(((HH - max(SA, 0.0)) / 30.0) ** 2))
        sky = sky + sun_prox[..., None] * np.array([0.30, 0.28, 0.18]) * _smoothstep(0.0, 12.0, SA)

    # Warm sunrise/sunset band: strongest when the Sun is near the horizon,
    # concentrated low and toward the Sun's azimuth. Widened so the warm "golden
    # hour" glow starts showing while the Sun is still ~15-20 deg up, not only at
    # the last moment before it sets.
    warm = np.exp(-((SA / 12.0) ** 2))
    az_fac = 0.30 + 0.70 * np.exp(-((dz / 42.0) ** 2))
    alt_fac = np.exp(-((HH / 20.0) ** 2))
    wstr = np.clip(warm * az_fac * alt_fac, 0.0, 1.0) * 0.95
    warm_col = np.array([1.0, 0.46, 0.18])
    sky = sky * (1.0 - wstr[..., None]) + warm_col * wstr[..., None]

    # --- Solar-eclipse modifiers -------------------------------------------
    # The eclipse can only change a sky the Sun still lights. Detection runs
    # down to ECLIPSE_ALT_FLOOR_DEG (~-7 deg) so a setting eclipsed GLYPH
    # keeps its bite, but with the Sun well below the horizon the sky above is
    # ordinary twilight/night already -- an eclipse happening behind the Earth
    # must not repaint a dark sky as eclipse twilight (on 2026-08-12 that
    # painted a 360-degree "totality glow" over night skies as far east as
    # Cyprus, hours past local dusk). Fade the whole effect out across late
    # civil twilight.
    esky = _smoothstep(-10.0, -1.0, SA)
    ef = float(np.clip(eclipse_frac, 0.0, 1.0)) * esky
    if ef > 0.0:
        # Dimming is heavily non-linear: ~unchanged until the eclipse is deep,
        # then plunges. (Eyes/cameras auto-adjust until the last ~10%.)
        dim = 1.0 - 0.88 * ef ** 3.2
        sky = sky * dim
        # Eerie metallic amber-grey cast ("like looking through a flame"):
        # desaturate toward grey and warm it slightly, growing with depth.
        luma = sky[..., 0:1] * 0.299 + sky[..., 1:2] * 0.587 + sky[..., 2:3] * 0.114
        amber = luma * np.array([1.18, 1.0, 0.62])        # warm-tinted grey
        cast = 0.55 * ef ** 1.6
        sky = sky * (1.0 - cast) + amber * cast

    if eclipse_total and esky > 0.0:
        # A TOTALITY sky, not a sunset sky: steel blue-grey twilight, darkest
        # at the zenith, with only a narrow amber band hugging the horizon
        # (sunlit air beyond the umbra tens of km away, gone by ~10 deg up).
        # This REPLACES the deep-partial sky instead of flooring it: the
        # partial branch's metallic amber cast is the colour of the last
        # sliver of sunlight, and at second contact it snaps out -- keeping
        # it as a base warmed the whole lower dome into a brown sunset wash.
        # Comparable overall brightness to the ef->1 partial sky (slightly
        # darker), so second contact still darkens rather than jumping.
        # Colours sampled against a phone frame of the 2024-04-08 Arlington
        # totality: the sky reads as a REAL steel blue (R:G:B roughly 2:3:4),
        # noticeably brighter than the near-black first guess -- totality
        # photos look like mid-twilight, not night.
        twi_hor = np.array([0.130, 0.170, 0.240])
        twi_zen = np.array([0.058, 0.082, 0.148])
        t2 = np.clip(HH / 55.0, 0.0, 1.0) ** 0.8      # keep blue well up the dome
        total_sky = (1.0 - t2)[..., None] * twi_hor + t2[..., None] * twi_zen
        # Yellow-amber, not brick-orange: deep red-orange is what says
        # "sunset"; the totality ring in fisheye frames is a paler gold.
        glow = np.exp(-((HH / 4.0) ** 2))             # narrow horizon band
        total_sky = total_sky + glow[..., None] * np.array([0.26, 0.19, 0.09])
        sky = sky * (1.0 - esky) + total_sky * esky

    img = np.zeros((height, width, 4))
    img[..., :3] = np.clip(sky, 0.0, 1.0)
    img[..., 3] = alpha
    return img


# ======================= POLAR "DOME" SKY PANEL ===============================
# Optional all-sky azimuthal-equidistant view of the top panel:
#   radius = (90 - altitude) / 180  ->  zenith at centre (r=0), horizon a ring
#   at r=0.5, nadir at the rim (r=1);  angle = azimuth (N up, clockwise).
# Diurnal paths become clean closed loops (no 0/360 seam), the zenith is a
# single well-behaved point, and the twilight zones fall out as concentric
# rings just outside the horizon circle. Toggle with POLAR_SKY below.
POLAR_SKY = False     # True -> draw the top panel as a polar dome instead of
                      # the rectangular azimuth/altitude chart. Set False to
                      # fall straight back to the original rectangle.

POLAR_IMAGE = True    # Also save a SEPARATE full-size polar-dome image (just
                      # the dome, no other panels) next to the main figure.
                      # Independent of POLAR_SKY, so you get the rectangle +
                      # solar plots AND a big standalone dome. Per-call override:
                      # generate_astro_plot(..., also_polar=True/False), or the
                      # "polar"/"nopolar" CLI keyword.

_DOME_TW_STOPS = np.array([0.0, 0.499, 0.501, 0.533, 0.567, 0.600, 0.601, 1.0])
_DOME_TW_COLS = np.array([
    [0.04, 0.10, 0.24], [0.22, 0.36, 0.55],   # (above horizon -- unused here)
    [0.16, 0.24, 0.36], [0.16, 0.24, 0.36],   # civil      0 .. -6
    [0.09, 0.15, 0.25],                        # nautical end -12
    [0.04, 0.08, 0.15],                        # astronomical end -18
    [0.02, 0.03, 0.06], [0.02, 0.03, 0.06]])   # night


def _dome_xy(az, alt):
    """(azimuth, altitude) deg -> (x, y) on the unit dome. N up, clockwise."""
    r = (90.0 - np.asarray(alt, dtype=float)) / 180.0
    a = np.radians(np.asarray(az, dtype=float))
    return r * np.sin(a), r * np.cos(a)


# Foreshortening of the dome (how far it is tilted from a flat top-down view).
# 1.0 = face-on circle; smaller squashes it vertically so the horizon and every
# alt/az grid ring read as nested ellipses -- a tilted 3-D bowl. Applied as the
# axes aspect, so backdrop, grid, stars, glyphs and paths all foreshorten
# together. Glyphs, markers, labels and line widths keep their true size.
DOME_TILT = 0.64
# Half-width of the dome panel's view box. The bowl runs to r=1, so this leaves
# a margin for the cardinal labels hung just outside it. Named because the live
# view puts an overlay axes in this same frame, and an overlay half a percent
# out of register would sit every body slightly off the track drawn under it.
DOME_VIEW = 1.13

# Cyan dotted wireframe of the *true* dome curving up over the flat map: meridian
# ribs that grow out of the horizon ellipse and arc up to a lifted zenith apex,
# plus a couple of latitude arcs. It uses the orthographic-hemisphere projection
# scaled so its horizon ellipse coincides with the flat dome's horizon (so the
# ribs' feet sit on it). This is the 3-D shape the squashed plate only hints at;
# the stars/Sun/Moon still ride the flat plate beneath it.
DOME_BOWL_SHOW = True
_BOWL_COL = GLASS_ACCENT
# Recoloured wireframe scheme: meridian ribs blue, altitude rings green
# (matching cardinal N #5FBF6F), azimuth spokes orange (matching cardinal E
# #E0703A).
_RIB_COL = "#5B9BFF"          # bowl ribs / azimuth meridians (the lifted curves)
_RING_COL = "#5FBF6F"         # altitude rings (green)
_SPOKE_COL = "#E0703A"        # flat azimuth spokes (orange)


def _bowl_xy(az, alt):
    """(az, alt) deg -> dome data coords on the lifted 3-D bowl. Horizon (alt 0)
    lands on the r=0.5 circle (== the flat horizon); the zenith (alt 90) lifts to
    the apex. y is pre-divided by DOME_TILT so the bowl keeps true proportions
    after the panel's vertical squash."""
    t = max(DOME_TILT, 1e-3)
    c2 = np.sqrt(max(1.0 - t * t, 0.0)) / t          # zenith lift factor
    a = np.radians(np.asarray(az, dtype=float))
    e = np.radians(np.asarray(alt, dtype=float))
    x = 0.5 * np.cos(e) * np.sin(a)
    y = 0.5 * np.cos(e) * np.cos(a) + 0.5 * np.sin(e) * c2
    return x, y


def _limb_angle_dome(moon_az, moon_alt, sun_az, sun_alt):
    """On-dome angle (rad) from glyph-up toward glyph-right pointing at the Sun,
    for orienting the Moon's lit limb. The dome axes are squashed by DOME_TILT
    on screen while the glyph sprite is not, so flatten the chord's y by the
    same factor to get the true screen bearing. Returns None if the two are
    essentially coincident (phase orientation then doesn't matter)."""
    mx, my = _dome_xy(moon_az, moon_alt)
    sx, sy = _dome_xy(sun_az, sun_alt)
    dx, dy = float(sx - mx), float(sy - my) * DOME_TILT
    if dx * dx + dy * dy < 1e-9:
        return None
    return float(np.arctan2(dx, dy))


# Colored coordinate axes built into the dome grid. Instead of a corner gnomon,
# the principal directions are drawn ON the dome as dashed, white-outlined arrows
# from the zenith (centre) out to the horizon: N in green, E in orange, carrying
# an altitude scale (90 deg at the zenith -> 0 at the rim) that numbers the grid
# rings, with a cyan Zenith mark at the centre. Colours kept from the old gnomon.
DOME_AXES_SHOW = True
_AXIS_N_COL = "#5FBF6F"
_AXIS_E_COL = "#E0703A"
_AXIS_Z_COL = GLASS_ACCENT


def _draw_dome_axes(ax):
    """N / E / Zenith coordinate axes on the dome with an altitude scale, kept
    dim so the sky reads first: each element in its own colour at modest alpha,
    no white outline (only a thin dark stroke so numbers stay legible)."""
    _dk = [pe.withStroke(linewidth=1.4, foreground="black"), pe.Normal()]
    _txt_a = 0.70
    # No separate N/E direction bars/arrows/letters any more -- the cardinal
    # labels (recoloured N=green, E=orange) carry the directions. Keep only the
    # altitude scale numbers along the N and E radials, in matching colours.
    for az_c, col in [(0.0, _AXIS_N_COL), (90.0, _AXIS_E_COL)]:
        for _a in (30, 60):                             # altitude scale numbers
            tx, ty = _dome_xy(az_c, _a)
            # Push well off the meridian (N: +x, E: +y) so the number clears the
            # constellation name that tends to sit on the radial.
            if az_c == 0.0:
                tx += 0.055
            else:
                ty += 0.055
            ax.text(tx, ty, f"{_a}\u00b0", color=col, fontsize=5.5,
                    fontweight="bold", ha="center", va="center", zorder=5,
                    alpha=_txt_a, path_effects=_dk)
    # Zenith: altitude 90, the axis pointing up out of the dome at you. With the
    # bowl on it labels the lifted apex; otherwise it sits by the flat centre.
    if DOME_BOWL_SHOW:
        _zx, _zy = _bowl_xy(0.0, 90.0)
        ax.text(_zx + 0.045, _zy, "Zenith 90\u00b0", color=_AXIS_Z_COL,
                fontsize=7.5, fontweight="bold", ha="left", va="center",
                zorder=5, alpha=_txt_a, path_effects=_dk)
    else:
        ax.text(0.085, -0.055, "Zenith 90\u00b0", color=_AXIS_Z_COL,
                fontsize=7.5, fontweight="bold", ha="left", va="center",
                zorder=5, alpha=_txt_a, path_effects=_dk)


def _draw_dome_bowl(ax):
    """Cyan dotted wireframe of the real dome: meridian ribs rising from the
    horizon to the lifted zenith apex, a couple of latitude arcs, and the apex
    marker. Kept dim (no white outline) so the sky stays the subject."""
    _alt = np.linspace(0.0, 90.0, 80)
    for _az in range(0, 360, 45):                    # meridian ribs (blue curves)
        bx, by = _bowl_xy(np.full_like(_alt, _az), _alt)
        ax.plot(bx, by, color=_RIB_COL, lw=1.0, ls=(0, (1, 3)),
                alpha=0.60, zorder=3.9)
    _azc = np.linspace(0.0, 360.0, 160)
    for _a0 in (30, 60):                             # latitude arcs (green rings)
        bx, by = _bowl_xy(_azc, np.full_like(_azc, _a0))
        ax.plot(bx, by, color=_RING_COL, lw=0.9, ls=(0, (1, 4)),
                alpha=0.50, zorder=3.9)
    _apx, _apy = _bowl_xy(0.0, 90.0)                 # lifted zenith apex
    ax.scatter([_apx], [_apy], s=18, color=_RIB_COL, edgecolors="none",
               alpha=0.7, zorder=4.5)


def make_sky_dome(sun_alt_deg, sun_plot_az_deg, size=620, **sky_kwargs):
    """RGBA dome image (size x size) for extent [-1,1]x[-1,1]: the real sky tint
    above the horizon (remapped from make_sky_image) and concentric twilight
    rings below it, transparent outside the disc."""
    sky = make_sky_image(sun_alt_deg, sun_plot_az_deg, **sky_kwargs)
    H, W = sky.shape[:2]
    g = np.linspace(-1.0, 1.0, size)
    X, Y = np.meshgrid(g, -g)
    r = np.sqrt(X * X + Y * Y)
    az = np.degrees(np.arctan2(X, Y)) % 360.0
    alt = 90.0 - 180.0 * r
    out = np.zeros((size, size, 4))
    inside = r <= 1.0
    above = inside & (alt >= 0.0)
    rr = np.clip(alt / 90.0 * (H - 1), 0, H - 1).astype(int)
    cc = np.clip(az / 360.0 * (W - 1), 0, W - 1).astype(int)
    out[above] = sky[rr[above], cc[above]]
    below = inside & (alt < 0.0)
    for k in range(3):
        ring = np.interp(r, _DOME_TW_STOPS, _DOME_TW_COLS[:, k])
        out[..., k] = np.where(below, ring, out[..., k])
    out[..., 3] = np.where(inside, 1.0, 0.0)
    return out


def _clip_glyph_to_dome_horizon(ax, offset_image, inside=True, r=0.5):
    """Clip a glyph's image to inside (above-horizon) or outside (below-horizon)
    the dome's horizon circle, so a rising/setting body shines on its risen part
    and dims on the set part -- even while straddling. The circular analogue of
    _clip_glyph_to_horizon. Guarded: skips cleanly if matplotlib internals move."""
    try:
        from matplotlib.path import Path as _MPath
        from matplotlib.patches import PathPatch as _PathPatch, Circle as _Circle
        inner = getattr(offset_image, 'image', None)
        if inner is None:
            kids = offset_image.get_children()
            inner = kids[0] if kids else None
        if inner is None:
            return
        if inside:
            patch = _Circle((0.0, 0.0), r, transform=ax.transData)
        else:
            n = 120
            t = np.linspace(0.0, 2 * np.pi, n)
            circ = np.column_stack([r * np.cos(t), r * np.sin(t)])[::-1]   # CW hole
            big = 3.0
            rect = np.array([[-big, -big], [big, -big], [big, big],
                             [-big, big], [-big, -big]])
            verts = np.vstack([rect, circ])
            codes = ([_MPath.MOVETO, _MPath.LINETO, _MPath.LINETO,
                      _MPath.LINETO, _MPath.CLOSEPOLY]
                     + [_MPath.MOVETO] + [_MPath.LINETO] * (n - 2)
                     + [_MPath.CLOSEPOLY])
            patch = _PathPatch(_MPath(verts, codes), transform=ax.transData)
        ax.add_patch(patch)
        patch.set_visible(False)
        inner.set_clip_path(patch)
    except Exception:
        pass


def geostationary_look(lat_deg, lon_deg, sat_lon_deg):
    """Azimuth & elevation (deg) of a geostationary satellite at sub-longitude
    sat_lon_deg seen from (lat_deg, lon_deg). el < 0 => below the horizon (not
    visible from this site). Analytic -- needs no ephemeris."""
    phi = np.radians(lat_deg)
    dlon = np.radians(sat_lon_deg - lon_deg)
    cosg = np.cos(phi) * np.cos(dlon)
    sing = np.sqrt(max(1.0 - cosg * cosg, 1e-9))
    el = np.degrees(np.arctan2(cosg - 0.15127, sing))         # R_earth / r_geo
    az = np.degrees(np.arctan2(np.sin(dlon),
                               -np.sin(phi) * np.cos(dlon))) % 360.0
    return az, el


# Major geostationary weather birds people aim dishes/antennas at (sub-longitude).
GEOSTATIONARY_SATS = [
    ("GOES-W",        -137.0, "#3FD0E0"),
    ("GOES-E",         -75.2, "#3FD0E0"),
    ("Himawari-9",     140.7, "#3FD0E0"),
    ("Meteosat-0\u00b0",  0.0, "#7FE0A0"),
    ("Meteosat-IODC",   45.5, "#7FE0A0"),
]
# Optional ISS marker (current position, no track). Paste a CURRENT 3-line TLE
# (name + 2 lines) from celestrak.org/NORAD/elements/stations.txt to override;
# when left empty, a current TLE is auto-fetched from CelesTrak (NORAD 25544)
# with an on-disk cache and offline fallback — same pattern as sat_tcweb.py.
ISS_TLE = ""

ISS_NORAD = 25544
_ISS_TLE_CACHE = os.path.join("data", "astro_tle_cache.json")
_ISS_TLE_URL = ("https://celestrak.org/NORAD/elements/gp.php"
                f"?CATNR={ISS_NORAD}&FORMAT=TLE")


def get_iss_tle(max_age_h=18):
    """(name, line1, line2) for the ISS, or None. Priority: pasted ISS_TLE,
    fresh cache, CelesTrak fetch, stale cache (offline fallback)."""
    if ISS_TLE.strip():
        _tl = [l for l in ISS_TLE.strip().splitlines() if l.strip()]
        if len(_tl) >= 3:
            return _tl[0], _tl[1], _tl[2]
        if len(_tl) == 2:
            return "ISS (ZARYA)", _tl[0], _tl[1]
        return None
    import json
    import time
    ent = None
    try:
        with open(_ISS_TLE_CACHE) as fh:
            ent = json.load(fh).get(str(ISS_NORAD))
    except Exception:
        ent = None
    if ent and (time.time() - ent.get("ts", 0)) < max_age_h * 3600:
        return ent["name"], ent["l1"], ent["l2"]
    try:
        import requests
        txt = requests.get(_ISS_TLE_URL, timeout=15).text.strip()
        lines = [ln.rstrip() for ln in txt.splitlines() if ln.strip()]
        if len(lines) >= 3 and lines[1].startswith("1 ") and lines[2].startswith("2 "):
            try:
                os.makedirs(os.path.dirname(_ISS_TLE_CACHE), exist_ok=True)
                with open(_ISS_TLE_CACHE, "w") as fh:
                    json.dump({str(ISS_NORAD): dict(name=lines[0], l1=lines[1],
                                                    l2=lines[2], ts=time.time())}, fh)
            except Exception as e:
                logging.warning(f"Could not write ISS TLE cache: {e}")
            return lines[0], lines[1], lines[2]
        logging.warning(f"CelesTrak returned no ISS TLE: {txt[:80]!r}")
    except Exception as e:
        logging.warning(f"ISS TLE fetch failed: {e}")
    if ent:
        logging.info("Using stale cached ISS TLE (offline fallback).")
        return ent["name"], ent["l1"], ent["l2"]
    return None


_MASK_DIGITS_TABLE = str.maketrans({**{d: "\N{FIGURE SPACE}"
                                       for d in '0123456789'},
                                    ':': "\N{PUNCTUATION SPACE}"})


def _mask_digits(txt):
    """The chip string with digits swapped for U+2007 FIGURE SPACE (exactly a
    tabular-digit wide in DejaVu Sans) and ':' for U+2008 PUNCTUATION SPACE.
    The masked string keeps the same centred extent as the original (drift is
    ~0.1 pt across a whole time stamp), so overlaying it on a white chip
    paints the WORDS house-cyan while the numbers' white glyphs show through
    the glyphless spaces -- one artist per colour, no text measuring."""
    return txt.translate(_MASK_DIGITS_TABLE)


def draw_sky_bodies(ax, *, sun_alt, sun_az, moon_alt, moon_az,
                    sun_zoom, moon_zoom, sun_img, moon_img,
                    sun_ghost_img=None, moon_ghost_img=None,
                    labels=None, moon_labels=None, highs=None,
                    extra_markers=None, eclipse_callout=None,
                    planets=None, satellites=None, starlink_zone=None,
                    moon_alpha=1.0):
    """Everything on the dome that MOVES: the Sun and Moon glyphs, the hour and
    culmination chips, the planets, the satellites, the Starlink cone.

    Split out of make_polar_sky_panel (which calls it, so the poster keeps one
    code path) because the live view needs these separable from the dome behind
    them. The dome, its twilight annuli, the wireframe, the star field and the
    diurnal tracks all change on the scale of minutes or of a whole day; these
    change every frame. Drawing them into their own axes lets the live panel
    cache the slow half as a bitmap and repaint only this on top -- 63 ms
    against 400 for the whole panel, measured at 1080p.

    Coordinates are dome coordinates, so this only makes sense on an axes that
    make_polar_sky_panel has set up (or one sharing its limits and aspect).
    """
    from matplotlib.patches import Circle
    def _place(img, ghost, az, alt, zoom, alpha=1.0):
        if img is None:
            return
        x, y = _dome_xy(az, alt)
        # above-horizon part: full glyph, clipped INSIDE the horizon circle
        oi = OffsetImage(img, zoom=zoom, alpha=alpha)
        ax.add_artist(AnnotationBbox(oi, (float(x), float(y)), frameon=False,
                                     pad=0.0, zorder=6))
        _clip_glyph_to_dome_horizon(ax, oi, inside=True)
        # below-horizon part: dim ghost, clipped OUTSIDE the horizon circle, so
        # the body dims on its set part even while straddling the horizon.
        below_alpha = (0.5 if alt > -GLYPH_ALT_RADIUS_DEG else 0.30) * alpha
        og = OffsetImage(ghost if ghost is not None else img, zoom=zoom,
                         alpha=below_alpha)
        ax.add_artist(AnnotationBbox(og, (float(x), float(y)), frameon=False,
                                     pad=0.0, zorder=5))
        _clip_glyph_to_dome_horizon(ax, og, inside=False)
    try:
        _place(sun_img, sun_ghost_img, sun_az, sun_alt, sun_zoom)
        _place(moon_img, moon_ghost_img, moon_az, moon_alt, moon_zoom,
               alpha=moon_alpha)
    except Exception:
        pass
    # TEXT RIDES ON TOP. The Sun/Moon glyphs sit at zorder 6, and every text
    # chip used to sit at or below that -- so a setting eclipse swallowed its
    # own hour stamps and the "high" boxes vanished under the disc. All chip/
    # label text now lives in the 7.x band: markers stay under the glyphs,
    # words never do.
    # Parity-stagger the clock labels: alternate ones are pushed further off the
    # track so the marks that bunch near the horizon don't pile into each other.
    for _i, (az, alt, txt) in enumerate(labels or []):
        x, y = _dome_xy(az, alt)
        _dy = 0.0 if _i % 2 == 0 else 0.030
        ax.text(x, y + _dy, txt, fontsize=6.0, ha="center", va="bottom",
                color="white", weight="bold", zorder=7.0, path_effects=TEXT_OUTLINE,
                bbox=dict(boxstyle="round,pad=0.10", fc=GLASS_FILL,
                          ec=GLASS_ACCENT, alpha=0.85))
    # Moon-path clock labels: same idea as the Sun's, but tagged with a pale
    # moon-blue edge and hung below the track so the two don't collide.
    for _i, (az, alt, txt) in enumerate(moon_labels or []):
        x, y = _dome_xy(az, alt)
        _dy = -0.018 if _i % 2 == 0 else -0.048
        ax.text(x, y + _dy, txt, fontsize=6.0, ha="center", va="top",
                color="white", weight="bold", zorder=7.0, path_effects=TEXT_OUTLINE,
                bbox=dict(boxstyle="round,pad=0.10", fc=GLASS_FILL,
                          ec="#CFE8FF", alpha=0.85))
    # THE TWO "high" CHIPS, STAGGERED AND THEN MEASURED.
    #
    # Each is hung off its OWN marker -- first above, second below, far
    # enough out (0.065 vs the old 0.02) that at a midday eclipse, with Sun
    # and Moon culminating on the same spot, the pair frames the glyph
    # instead of lying across the corona. That is right when the two
    # culminate together and wrong just short of it: at KATL on 30 Sep 2026
    # the Sun tops out at 53 degrees and the Moon at 80 on nearly the same
    # bearing, which in dome units is about twice the stagger -- so the
    # Moon's chip, hung BELOW its marker, landed exactly on the Sun's,
    # hung above its own, and only the Moon's could be read.
    #
    # A fixed offset cannot know that, because the thing it has to clear is
    # a box whose size is a font size and a dpi rather than a dome
    # coordinate. So the placement is measured: each chip is pushed further
    # along the side it was given until it clears the ones already placed.
    # Nothing moves when nothing collides, which is the ordinary night.
    _chips = []
    for _i, (az, alt, txt, col) in enumerate(highs or []):
        x, y = _dome_xy(az, alt)
        ax.scatter([x], [y], s=80, color=col, edgecolors="white", marker="^",
                   zorder=6.2)
        _out = 1.0 if _i % 2 == 0 else -1.0
        _hy, _hva = (y + 0.065, "bottom") if _i % 2 == 0 else (y - 0.065, "top")
        _t1 = ax.text(x, _hy, txt, fontsize=7, ha="center", va=_hva,
                      color="white", weight="bold", zorder=7.2,
                      path_effects=TEXT_OUTLINE,
                      bbox=dict(boxstyle="round,pad=0.10", fc=GLASS_FILL,
                                ec=col, alpha=0.9))
        # Words cyan, numbers white, inside ONE chip: see _mask_digits.
        _t2 = ax.text(x, _hy, _mask_digits(txt), fontsize=7, ha="center",
                      va=_hva, color=GLASS_ACCENT, weight="bold", zorder=7.3,
                      path_effects=TEXT_OUTLINE)
        _chips.append((_t1, _t2, x, _hy, _out))
    if len(_chips) > 1:
        try:
            with _measuring(ax.get_figure()) as _rend:
                _boxes = []
                for _t1, _t2, _cx, _cy, _out in _chips:
                    for _step in range(12):
                        # a little wider than the glyphs, because the chip
                        # is a rounded box around them
                        _bb = _t1.get_window_extent(
                            renderer=_rend).expanded(1.12, 1.45)
                        if not any(_bb.overlaps(_b) for _b in _boxes):
                            break
                        _cy += _out * 0.035
                        _t1.set_position((_cx, _cy))
                        _t2.set_position((_cx, _cy))
                    _boxes.append(_t1.get_window_extent(
                        renderer=_rend).expanded(1.12, 1.45))
        except Exception:
            logging.debug("Dome high chips left where they were placed.",
                          exc_info=True)
    # Eclipse callout: (az, alt, text, edge_colour) anchored on the eclipsed
    # glyph, offset RADIALLY -- +12 deg altitude walks the chip toward the
    # zenith (dome centre) whatever the azimuth, so it never slides off the
    # rim the way a fixed screen-y offset would; a near-zenith glyph pushes
    # it outward instead. Same content as the rectangle panel's chip.
    if eclipse_callout is not None:
        try:
            _eaz, _ealt, _etxt, _eec = eclipse_callout
            # Clear of the disc by a fixed pad rather than a fixed distance, so
            # the chip keeps hugging the glyph at whatever MOON_ZOOM is set to.
            _eoff = GLYPH_ALT_RADIUS_DEG + 2.7
            _calt = (_ealt + _eoff if _ealt <= 90.0 - (_eoff + 2.0)
                     else _ealt - _eoff)
            _ex, _ey = _dome_xy(_eaz, _calt)
            ax.text(_ex, _ey, _etxt, fontsize=7.5, ha="center", va="center",
                    color="white", weight="bold", zorder=7.5,
                    path_effects=TEXT_OUTLINE,
                    bbox=dict(boxstyle="round,pad=0.22", fc=GLASS_FILL,
                              ec=_eec, alpha=0.92))
        except Exception:
            pass
    for az, alt, txt, col, marker in (extra_markers or []):
        x, y = _dome_xy(az, alt)
        ax.scatter([x], [y], marker=marker, s=130, color=col, edgecolors="black",
                   zorder=6.1, path_effects=TEXT_OUTLINE)
        ax.text(x, y + 0.02, txt, fontsize=8.5, ha="center", va="bottom",
                color=col, weight="bold", zorder=7.1, path_effects=TEXT_OUTLINE)
    # --- Planets visible from here: colour from the system plots, size by the
    #     planet's apparent angular diameter, a shine in the planet's OWN colour
    #     when it's up, and a dimmed/ghosted look when it's below the horizon
    #     (same idea as the Sun & Moon ghosts). ---
    for pname, paz, palt, pcol, psize, pshine in (planets or []):
        x, y = _dome_xy(paz, palt)
        up = palt > 0.0
        a_main = 1.0 if up else 0.40
        if up:
            # Bloom like the Sun/Moon glyphs: smooth image-based halo in
            # the planet's OWN colour, scaled by its brightness (pshine
            # 0..1) and the night factor -- same sprite as the star glow.
            _nf_pl = night_factor(sun_alt)
            add_glow_sprite(ax, x, y, pcol,
                            dia_pts=3.6 * np.sqrt(psize) + 10.0,
                            alpha=(0.16 + 0.42 * _nf_pl)
                                  * (0.35 + 0.65 * float(pshine)),
                            zorder=5.2)
        ax.scatter([x], [y], s=psize * (1.0 if up else 0.72), color=pcol,
                   edgecolors="white" if up else "#cfd6e6", linewidths=0.5,
                   alpha=a_main, zorder=5.6)
        ax.text(x, y + 0.022, pname, fontsize=6.6, ha="center", va="bottom",
                color=pcol, weight="bold", alpha=1.0 if up else 0.5,
                zorder=7.0, path_effects=TEXT_OUTLINE)
    # --- Satellites: geostationary birds are FIXED aim points (no tracks);
    #     a LEO point (ISS) is a single snapshot. People aim dishes at these. ---
    for sname, saz, salt, scol, skind in (satellites or []):
        x, y = _dome_xy(saz, salt)
        mk = "s" if skind == "geo" else "P"
        ax.scatter([x], [y], marker=mk, s=72, color=scol, edgecolors="black",
                   linewidths=0.6, zorder=5.8, path_effects=TEXT_OUTLINE)
        ax.text(x, y - 0.028, sname, fontsize=6.0, ha="center", va="top",
                color=scol, weight="bold", zorder=7.0, path_effects=TEXT_OUTLINE)
    # --- Starlink: terminals auto-track, so show the clear-sky aim cone (the
    #     region a dish needs unobstructed) rather than the moving sats. ---
    if starlink_zone is not None:
        try:
            # 3-tuple (az, alt, radius) keeps the classic 0.07 fill; a 4th
            # element scales the fill down (night/eclipse skies, where the
            # pale wash reads as a smudge -- same logic as the rectangle).
            caz, calt, rad = starlink_zone[:3]
            _stk_fa = 0.07 * (float(starlink_zone[3])
                              if len(starlink_zone) > 3 else 1.0)
            cx, cy = _dome_xy(caz, calt)
            from matplotlib.colors import to_rgba as _to_rgba
            ax.add_patch(Circle((cx, cy), rad, fill=True,
                                fc=_to_rgba("#9AB7FF", _stk_fa),
                                ec="#9AB7FF", lw=1.1, ls=(0, (4, 3)),
                                zorder=1.2))
            ax.text(cx, cy + rad + 0.012, "Starlink aim cone", fontsize=7,
                    ha="center", va="bottom", color=GLASS_ACCENT, alpha=0.9,
                    zorder=1.3, path_effects=TEXT_OUTLINE)
        except Exception:
            pass


def make_polar_sky_panel(ax, *, sun_segments, moon_segments,
                         sun_alt, sun_az, moon_alt, moon_az,
                         sun_zoom, moon_zoom, sun_img, moon_img,
                         sun_ghost_img=None, moon_ghost_img=None,
                         labels=None, highs=None, extra_markers=None,
                         sky_kwargs=None, draw_stars=None, moon_labels=None,
                         satellites=None, planets=None, starlink_zone=None,
                         eclipse_callout=None, draw_bodies=True,
                         moon_alpha=1.0, legend_loc="upper right", legend_bbox=None,
                         legend_fontsize=7.0, legend_ncol=1,
                         legend_labelspacing=0.38, legend_columnspacing=1.1,
                         legend_bbox_transform=None, legend_handleheight=None):
    """Draw the whole top panel as a polar dome. Every piece is guarded so a
    failure in one element can't blank the panel.

    `draw_bodies=False` draws everything EXCEPT the moving half (see
    draw_sky_bodies) while still taking the body lists, so the legend keeps its
    planet / satellite / Starlink entries. That is the live view's background
    pass, which caches this as a bitmap and paints the bodies on top itself.
    """
    from matplotlib.patches import Circle, Wedge
    ax.set_facecolor(AXES_BG_COLOR)
    try:
        dome = make_sky_dome(sun_alt, sun_az, **(sky_kwargs or {}))
        ax.imshow(dome, extent=[-1, 1, -1, 1], origin="upper", zorder=0.5)
    except Exception:
        fb_softfail.note_current('sky dome')
    # Twilight bands, same stages/colours as the rectangle panel. Altitude maps
    # to dome radius as r = (90 - alt)/180, so the horizon (alt 0) is r=0.5 and
    # the -6/-12/-18 deg twilight edges fall at r = 0.533/0.567/0.600. Fill the
    # annuli between them (Civil 0..-6, Nautical -6..-12, Astronomical -12..-18)
    # plus Night beyond -18, exactly mirroring ax1's axhspan colours/alphas.
    for _r_out, _r_in, _col, _al in [(0.533, 0.500, '#234973', 0.5),
                                     (0.567, 0.533, '#142b47', 0.5),
                                     (0.600, 0.567, '#0a0a2a', 0.5),
                                     (1.000, 0.600, '#000000', 0.55)]:
        try:
            ax.add_patch(Wedge((0, 0), _r_out, 0, 360, width=_r_out - _r_in,
                               facecolor=_col, edgecolor='none', alpha=_al,
                               zorder=0.9))
        except Exception:
            pass
    # constellations / stars (reprojected onto the dome via the callback)
    if draw_stars is not None:
        try:
            draw_stars(ax)
        except Exception:
            pass
    # Built-in alt/az wireframe grid: almucantars (rings of constant altitude)
    # every 15 deg, and meridians (constant-azimuth lines from the zenith down to
    # the horizon) every 30 deg. Once the panel is tilted (DOME_TILT) these become
    # nested ellipses and radial spokes -- the scaffolding that makes the dome
    # read as a 3-D bowl. Kept faint and low so stars/paths sit on top.
    for _alt_ring in (15, 30, 45, 60, 75):           # altitude rings -> green
        ax.add_patch(Circle((0, 0), (90 - _alt_ring) / 180.0, fill=False,
                            ec=_RING_COL, lw=0.7, ls=(0, (2, 3)),
                            alpha=0.42, zorder=1.5))
    for _az_m in range(0, 360, 30):                  # azimuth spokes -> orange
        _gx, _gy = _dome_xy([_az_m, _az_m], [90.0, 0.0])
        ax.plot(_gx, _gy, color=_SPOKE_COL, lw=0.7, alpha=0.38, zorder=1.45)
    # altitude rings, horizon, twilight ring edges, nadir rim, cardinal spokes
    for a0 in (60, 30):                              # heavier altitude rings -> green
        ax.add_patch(Circle((0, 0), (90 - a0) / 180.0, fill=False, ec=_RING_COL,
                            lw=0.8, ls=":", alpha=0.5, zorder=2))
    ax.add_patch(Circle((0, 0), 0.5, fill=False, ec="white", lw=2.0,
                        ls=(0, (6, 4)), zorder=3))
    for r0 in (0.533, 0.567, 0.600):
        ax.add_patch(Circle((0, 0), r0, fill=False, ec="#5a6f93",
                            lw=0.7, alpha=0.5, zorder=2))
    ax.add_patch(Circle((0, 0), 1.0, fill=False, ec="#33405e", lw=1.2, zorder=3))
    # Cardinal + intercardinal labels with spokes.
    for az_c, lab, fs in [(0, "N", 12), (45, "NE", 9), (90, "E", 12),
                          (135, "SE", 9), (180, "S", 12), (225, "SW", 9),
                          (270, "W", 12), (315, "NW", 9)]:
        x2, y2 = _dome_xy(az_c, -90)
        _main = (fs == 12)
        ax.plot([0, x2], [0, y2], color="#33405e",
                lw=0.7 if _main else 0.5, alpha=0.4 if _main else 0.22, zorder=1)
        xl, yl = _dome_xy(az_c, -3)
        _lab_col = (_AXIS_N_COL if lab == "N" else
                    _AXIS_E_COL if lab == "E" else
                    GLASS_ACCENT if _main else "#C6D3EC")
        ax.text(xl * 1.05, yl * 1.05, f"{lab}\n{az_c}\u00b0",
                color=_lab_col, fontsize=fs,
                fontweight="bold", ha="center", va="center", zorder=5,
                alpha=0.9, linespacing=0.95, path_effects=TEXT_OUTLINE)
    # Faint compass rose at the zenith: long cardinal spikes, short diagonals,
    # a centre hub, and a small gold pip marking North.
    _rl, _rs = 0.060, 0.026
    for _k, _ac in enumerate(range(0, 360, 45)):
        _rr = _rl if _k % 2 == 0 else _rs
        _px, _py = _dome_xy(_ac, 90 - 180 * _rr)
        ax.plot([0, _px], [0, _py], color="#9FB2D6",
                lw=1.1 if _k % 2 == 0 else 0.7,
                alpha=0.55 if _k % 2 == 0 else 0.32, zorder=3.5)
    ax.add_patch(Circle((0, 0), 0.012, facecolor="#9FB2D6", edgecolor="white",
                        lw=0.5, alpha=0.85, zorder=3.6))
    _nx, _ny = _dome_xy(0, 90 - 180 * (_rl + 0.018))
    ax.scatter([_nx], [_ny], marker="^", s=22, color="#E7C66B",
               edgecolors="white", linewidths=0.4, zorder=3.7)
    # diurnal paths (each split segment projected; no seam to bridge)
    # Sun/Moon day-paths with a 3D "lift" shadow: each point casts a soft shadow
    # on the dome whose offset from the line GROWS WITH ALTITUDE, so the arc reads
    # as rising off the dome toward its high point and lying flat near the horizon.
    # The path itself stays at its true dome position (so it still meets the
    # Sun/Moon glyphs and hour stamps); only the shadow is displaced. Below the
    # horizon the lift is zero, so the dashed underground arcs stay flat.
    _LIFT = 0.055                                    # max shadow drop (dome units)
    _shd = np.array([0.30, -1.0]); _shd = _shd / np.hypot(*_shd)
    for segs, color in [(sun_segments, "#FFD700"), (moon_segments, "white")]:
        for segment, ls in (segs or []):
            if len(segment) < 2:
                continue
            azs, alts = zip(*segment)
            azs = np.array(azs); alts = np.array(alts)
            xs, ys = _dome_xy(azs, alts)
            lift = _LIFT * np.clip(np.sin(np.radians(alts)), 0.0, 1.0)
            ax.plot(xs + _shd[0] * lift, ys + _shd[1] * lift, color="#070A11",
                    lw=4.6, linestyle=ls, zorder=1.8, alpha=0.33,
                    solid_capstyle='round')
            ax.plot(xs, ys, color=color, lw=2.6, linestyle=ls, zorder=2,
                    path_effects=TEXT_OUTLINE)

    if draw_bodies:
        draw_sky_bodies(
            ax, sun_alt=sun_alt, sun_az=sun_az,
            moon_alt=moon_alt, moon_az=moon_az,
            sun_zoom=sun_zoom, moon_zoom=moon_zoom,
            sun_img=sun_img, moon_img=moon_img,
            sun_ghost_img=sun_ghost_img, moon_ghost_img=moon_ghost_img,
            labels=labels, moon_labels=moon_labels, highs=highs,
            extra_markers=extra_markers, eclipse_callout=eclipse_callout,
            planets=planets, satellites=satellites, starlink_zone=starlink_zone,
            moon_alpha=moon_alpha)
    # Legend: the same entries (and order) as the rectangle panel.
    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    _h = [Patch(facecolor='#000000', alpha=0.6, label='Night'),
          Patch(facecolor='#0a0a2a', alpha=0.5, label='Astronomical Twilight'),
          Patch(facecolor='#142b47', alpha=0.5, label='Nautical Twilight'),
          Patch(facecolor='#234973', alpha=0.5, label='Civil Twilight')]
    if draw_stars is not None:
        _h.append(Line2D([], [], color='#CFE8FF', lw=2.5, label='Constellations'))
    _h.append(Line2D([], [], marker='o', color='none', markerfacecolor='#FFD700',
                     markeredgecolor='white', markersize=10,
                     label='Current Sun Position'))
    _h.append(Line2D([], [], marker='o', color='none', markerfacecolor='white',
                     markeredgecolor='white', markersize=10,
                     label='Current Moon Position'))
    _h.append(Line2D([], [], marker='*', color='none', markerfacecolor=APOPHIS_COLOR,
                     markeredgecolor='white', markersize=12, label='Apophis (NEO)'))
    if planets:
        _h.append(Line2D([], [], marker='o', color='none', markerfacecolor='#EEDD82',
                         markeredgecolor='white', markersize=10, label='Planets'))
    if satellites:
        _h.append(Line2D([], [], marker='s', color='none', markerfacecolor='#3FD0E0',
                         markeredgecolor='black', markersize=9,
                         label='Geostationary sats'))
    if starlink_zone is not None:
        _h.append(Line2D([], [], color='#9AB7FF', lw=2, ls=(0, (4, 3)),
                         label='Starlink aim'))
    _h.append(Line2D([], [], color='white', lw=2, ls=(0, (6, 4)), label='Horizon'))
    _h += [Line2D([], [], color='#FFD700', lw=3, ls='-', label='Sun Path (above horizon)'),
           Line2D([], [], color='#FFD700', lw=3, ls='--', label='Sun Path (below horizon)'),
           Line2D([], [], color='white', lw=3, ls='-', label='Moon Path (above horizon)'),
           Line2D([], [], color='white', lw=3, ls='--', label='Moon Path (below horizon)')]
    if DOME_BOWL_SHOW:
        try:
            _draw_dome_bowl(ax)
        except Exception:
            pass
    if DOME_AXES_SHOW:
        try:
            _draw_dome_axes(ax)
        except Exception:
            pass
    ax.set_xlim(-DOME_VIEW, DOME_VIEW)
    ax.set_ylim(-DOME_VIEW, DOME_VIEW)
    ax.set_aspect(DOME_TILT)
    ax.axis("off")
    # borderaxespad=0 when an explicit bbox_to_anchor is given: the default
    # 0.4-em inset shifts the frame off the anchor, which broke alignment
    # with the panels stacked above/beside it.
    _leg_kw = dict(loc=legend_loc, fontsize=legend_fontsize, framealpha=0.85,
                   borderaxespad=(0.0 if legend_bbox is not None else 0.4),
                   ncol=legend_ncol, columnspacing=legend_columnspacing,
                   handletextpad=0.6, labelspacing=legend_labelspacing,
                   borderpad=0.9)
    # borderpad: the frosted frame is rounded (rounding_size 0.55em), and the
    # corner arcs begin right at the content bbox -- with the default 0.4em
    # padding the corner-row labels sat ON the cyan border. 0.9em keeps every
    # label clear of the curve.
    # Row height comes from the FONT, not from the handles: at the default 0.7
    # a 6 pt legend gives every row 4.2 pt to hold markers drawn at 9 to 12,
    # so the icons overflow into each other. Callers running small type with
    # house-sized markers set this to at least markersize/fontsize.
    if legend_handleheight is not None:
        _leg_kw['handleheight'] = legend_handleheight
    if legend_bbox is not None:
        _leg_kw['bbox_to_anchor'] = legend_bbox
        # An anchor is resolved through a transform, and the default one is the
        # AXES', which moves with the axes box. Callers that want the anchor
        # pinned to the figure instead pass transFigure here.
        if legend_bbox_transform is not None:
            _leg_kw['bbox_transform'] = legend_bbox_transform
    _frost_legend(ax.legend(handles=_h, **_leg_kw))


# --- What kind of thing is it -----------------------------------------------
# Spectral types for the stars the chart names, from the standard catalogues.
# Curated rather than complete: a star that is not in here falls back to the
# colour class below, which is derived from the colour the chart is already
# drawing it with, so it can never disagree with the picture.
STAR_SPECTRAL = {
    'Sirius': 'A1V', 'Canopus': 'A9II', 'Arcturus': 'K1.5III',
    'Vega': 'A0V', 'Capella': 'G8III + G0III', 'Rigel': 'B8Ia',
    'Procyon': 'F5IV-V', 'Achernar': 'B6Vep', 'Betelgeuse': 'M1-2Ia-Iab',
    'Altair': 'A7Vn', 'Aldebaran': 'K5III', 'Antares': 'M1.5Iab',
    'Spica': 'B1III-IV', 'Pollux': 'K0III', 'Fomalhaut': 'A3V',
    'Deneb': 'A2Ia', 'Regulus': 'B8IVn', 'Castor': 'A1V',
    'Bellatrix': 'B2III', 'Elnath': 'B7III', 'Alnilam': 'B0Ia',
    'Alnitak': 'O9.7Ib', 'Mintaka': 'O9.5II', 'Saiph': 'B0.5Ia',
    'Adhara': 'B2II', 'Mirzam': 'B1II-III', 'Wezen': 'F8Ia',
    'Alphard': 'K3II-III', 'Hamal': 'K2III', 'Dubhe': 'K0III',
    'Alkaid': 'B3V', 'Shaula': 'B2IV', 'Polaris': 'F7Ib',
    'Denebola': 'A3V', 'Alhena': 'A1IV', 'Kochab': 'K4III',
    'Schedar': 'K0IIIa', 'Algieba': 'K1III', 'Diphda': 'K0III',
    'Menkar': 'M1.5IIIa', 'Merak': 'A1V',
}

# Luminosity class -> what to call it, so "K1.5III" reads as something.
_LUM_WORD = (('Ia', 'bright supergiant'), ('Iab', 'supergiant'),
             ('Ib', 'supergiant'), ('II', 'bright giant'), ('III', 'giant'),
             ('IV', 'subgiant'), ('V', 'main-sequence star'))
_SPEC_WORD = {'O': 'blue', 'B': 'blue-white', 'A': 'white', 'F': 'yellow-white',
              'G': 'yellow', 'K': 'orange', 'M': 'red'}


def star_kind(name, mag):
    """A phrase for what sort of star this is.

    From the catalogued spectral type where the chart has one, and otherwise
    from the colour it is being DRAWN with — which keeps the words and the dot
    agreeing even for the stars there is no type on file for.
    """
    spec = STAR_SPECTRAL.get(name)
    if spec:
        letter = _SPEC_WORD.get(spec[0], '')
        lum = ''
        for suffix, word in sorted(_LUM_WORD, key=lambda t: -len(t[0])):
            if suffix in spec.replace('-', ''):
                lum = word
                break
        return f"{spec} — {letter} {lum}".strip() if lum else f"{spec} — {letter} star"
    # No catalogued type: name the colour the chart gave it.
    r, g, b = star_color(name, mag)
    if b > r + 0.04:
        return 'blue-white star'
    if r > b + 0.16:
        return 'red or orange star'
    if r > b + 0.05:
        return 'yellow star'
    return 'white star'


# Sub-types for the deep-sky showpieces. DEEP_SKY only knows galaxy / open /
# globular / nebula, which does not distinguish a planetary nebula from the
# Orion Nebula, or a spiral from an elliptical.
DSO_DETAIL = {
    'Andromeda Galaxy (M31)':  'barred spiral galaxy',
    'Triangulum Galaxy (M33)': 'spiral galaxy',
    'Whirlpool Galaxy (M51)':  'interacting spiral galaxy',
    "Bode's Galaxy (M81)":     'spiral galaxy',
    'Sombrero Galaxy (M104)':  'lenticular / spiral galaxy',
    'Pleiades (M45)':          'open cluster with reflection nebulosity',
    'Beehive Cluster (M44)':   'open cluster',
    'Double Cluster':          'pair of open clusters',
    'Ptolemy Cluster (M7)':    'open cluster',
    'Hercules Cluster (M13)':  'globular cluster',
    'Sagittarius Cluster (M22)': 'globular cluster',
    'Great Cluster (M3)':      'globular cluster',
    'M5':                      'globular cluster',
    'Omega Centauri':          'globular cluster — the largest in the Galaxy',
    'Orion Nebula (M42)':      'emission nebula — a star-forming region',
    'Lagoon Nebula (M8)':      'emission nebula',
    'Ring Nebula (M57)':       'planetary nebula',
    'Dumbbell Nebula (M27)':   'planetary nebula',
}

# What sort of world each planet is.
PLANET_KIND = {
    'Mercury': 'terrestrial planet', 'Venus': 'terrestrial planet',
    'Mars': 'terrestrial planet', 'Jupiter': 'gas giant',
    'Saturn': 'gas giant', 'Uranus': 'ice giant', 'Neptune': 'ice giant',
}


_COMPASS_16 = ('N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
               'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW')


def compass_point(az_deg):
    """16-point compass name for a TRUE azimuth. Chart azimuth is mirrored in
    the southern sky, so pass the real one, not the plotted one."""
    return _COMPASS_16[int((float(az_deg) % 360.0) / 22.5 + 0.5) % 16]


def airmass(alt_deg):
    """Air mass at an apparent altitude, or None below the horizon.

    Kasten & Young (1989) rather than a plain secant: at 10 degrees up the two
    differ by a couple of percent, and near the horizon secant runs away
    entirely (it goes to infinity at 0, where the real value is about 38).
    """
    h = float(alt_deg)
    if h <= 0.0:
        return None
    return 1.0 / (np.sin(np.radians(h))
                  + 0.50572 * (h + 6.07995) ** -1.6364)


def body_almanac(obs, when_utc, obj, tz=None):
    """Rise / transit / set around `when_utc`, plus apparent coordinates.

    Computed on a COPY of the observer, because ephem's rising/setting search
    walks the observer's date forward and would otherwise leave the caller's
    looking at some other time. Geometric, matching the observer it is handed --
    the chart draws geometric altitudes, so a card that disagreed with the dot
    it is describing would be worse than no card.

    Returns a dict of datetimes (aware, UTC) and strings; any of the three may
    be None for a body that is circumpolar or never up from here.
    """
    out = {'events': [], 'ra': None, 'dec': None,
           'circumpolar': False, 'never_up': False, 'up': None}
    try:
        o = obs.copy()
        o.date = ephem.Date(when_utc)
        body = obj.copy() if hasattr(obj, 'copy') else obj
        body.compute(o)
        out['ra'], out['dec'] = str(body.ra), str(body.dec)
        up = float(body.alt) > 0.0
        out['up'] = up

        def _ev(fn):
            try:
                o.date = ephem.Date(when_utc)
                return ephem_to_utc_datetime(fn(body))
            except ephem.AlwaysUpError:
                out['circumpolar'] = True
            except ephem.NeverUpError:
                out['never_up'] = True
            except Exception:
                pass
            return None

        # Which rising is worth naming depends on whether it has happened yet.
        # For a body already up, ephem's NEXT rising is tomorrow's -- true, and
        # a strange thing to read about something you are looking at. Report the
        # one it actually came up on.
        nxt_set = _ev(o.next_setting)
        nxt_tr, prv_tr = _ev(o.next_transit), _ev(o.previous_transit)
        if up:
            out['events'].append(('Rose', _ev(o.previous_rising)))
            if nxt_tr and nxt_set and nxt_tr < nxt_set:
                out['events'].append(('Transits', nxt_tr))
            else:
                out['events'].append(('Transited', prv_tr))
            out['events'].append(('Sets', nxt_set))
        else:
            out['events'].append(('Rises', _ev(o.next_rising)))
            out['events'].append(('Transits', nxt_tr))
            out['events'].append(('Sets', nxt_set))
        out['events'] = [(k, v) for k, v in out['events'] if v is not None]
    except Exception:
        pass
    return out


def sky_body_readouts(obs, when_utc, lat, lon, plot_az, project=None,
                      moon_phase=0.0, moon_waning=False, apophis_hz=None):
    """Every body worth naming, with where it is and what to say about it.

    Returns [{x, y, title, color, lines}] in whatever coordinates `project`
    maps into -- the dome for the polar panel, plain (az, alt) for the
    rectangle. The Sun, the Moon, the seven planets, Apophis, the geostationary
    birds, the named stars and the deep-sky showpieces, each with its azimuth
    and altitude and whatever else is worth knowing: phase and distance for the
    Moon, magnitude and constellation for a planet, type and distance for a
    galaxy.

    Split out of generate_astro_plot's hover-tooltip builder (which calls it, so
    the poster keeps one code path) because the live sky panel wants the same
    answers when you click something. Nothing here draws -- it is only the
    readout -- so it can be called for a pointer position without touching a
    figure.
    """
    if project is None:
        def project(az, alt):
            return (az, alt)

    sun, moon = ephem.Sun(), ephem.Moon()
    _AU_KM = AU_KM
    _phase_names = [(0.04, 'New'), (0.18, 'Waxing crescent'),
                    (0.32, 'First quarter'), (0.68, 'Waxing gibbous'),
                    (0.82, 'Full'), (0.96, 'Waning gibbous'),
                    (1.0, 'Last quarter')]

    def _ud(alt):
        return 'up' if alt > 0 else 'below horizon'

    southern = float(lat) < 0

    def _true_az(plotted):
        """Undo the southern mirror, so a compass point names the real quarter
        of the sky rather than the chart's."""
        return (-plotted + 180.0) % 360.0 if southern else plotted % 360.0

    sky = []
    obs.date = ephem.Date(when_utc)
    sun.compute(obs); moon.compute(obs)
    s_az = plot_az(np.degrees(float(sun.az)))
    s_alt = np.degrees(float(sun.alt))
    sx, sy = project(s_az, s_alt)
    sky.append(dict(x=sx, y=sy, title='Sun', color='#FFD700', obj=sun,
                    az=s_az, alt=s_alt, kind='G2V main-sequence star', lines=[
        f"Az {s_az:.1f}\u00b0  Alt {s_alt:.1f}\u00b0  ({_ud(s_alt)})",
        "G2V main-sequence star",
        f"App. size {float(sun.size)/60.0:.1f}\u2032   "
        f"Dist {float(sun.earth_distance):.3f} AU"]))
    m_az = plot_az(np.degrees(float(moon.az)))
    m_alt = np.degrees(float(moon.alt))
    mx, my = project(m_az, m_alt)
    _ph = moon_phase / 100.0
    _pname = next((nm for thr, nm in _phase_names if _ph <= thr), 'Full')
    sky.append(dict(x=mx, y=my, title='Moon', color='white', obj=moon,
                    az=m_az, alt=m_alt, kind='natural satellite', lines=[
        f"Az {m_az:.1f}\u00b0  Alt {m_alt:.1f}\u00b0  ({_ud(m_alt)})",
        "Natural satellite \u2014 Earth's",
        f"Phase {moon_phase:.1f}% "
        f"{'waning' if moon_waning else 'waxing'} ({_pname})",
        f"App. size {float(moon.size)/60.0:.1f}\u2032   "
        f"Dist {float(moon.earth_distance)*_AU_KM:,.0f} km"]))
    for _pn, _pcls, _pc in [
            ('Mercury', ephem.Mercury, '#B0B0B0'),
            ('Venus', ephem.Venus, '#EEDD82'),
            ('Mars', ephem.Mars, '#FF6B6B'),
            ('Jupiter', ephem.Jupiter, '#FFA500'),
            ('Saturn', ephem.Saturn, '#FFD700'),
            ('Uranus', ephem.Uranus, '#00FFFF'),
            ('Neptune', ephem.Neptune, '#4D96FF')]:
        try:
            _pl = _pcls(); _pl.compute(obs)
            _paz = plot_az(np.degrees(float(_pl.az)))
            _palt = np.degrees(float(_pl.alt))
            _px, _py = project(_paz, _palt)
            _lines = [f"Az {_paz:.1f}\u00b0  Alt {_palt:.1f}\u00b0  "
                      f"({_ud(_palt)})",
                      f"Mag {float(_pl.mag):+.1f}   "
                      f"App. size {float(_pl.size):.1f}\u2033"]
            try:
                _cons = ephem.constellation(_pl)[1]
            except Exception:
                _cons = None
            _dl = f"Dist {float(_pl.earth_distance):.3f} AU"
            if _cons:
                _dl += f"   in {_cons}"
            _lines.append(_dl)
            if _pn in ('Mercury', 'Venus'):
                try:
                    _lines.append(f"Illuminated {float(_pl.phase):.0f}%")
                except Exception:
                    pass
            _pkind = PLANET_KIND.get(_pn, 'planet')
            _lines.insert(1, _pkind[0].upper() + _pkind[1:])   # under az/alt, as the rest do
            sky.append(dict(x=_px, y=_py, title=_pn, color=_pc, obj=_pl,
                            az=_paz, alt=_palt, kind=_pkind, lines=_lines))
        except Exception:
            pass
    try:
        _ap = make_apophis(); _ap.compute(obs)
        if apophis_hz and ('az' in apophis_hz):
            _aaz = plot_az(np.degrees(apophis_hz['az']))
            _aalt = np.degrees(apophis_hz['alt'])
        else:
            _aaz = plot_az(np.degrees(float(_ap.az)))
            _aalt = np.degrees(float(_ap.alt))
        _ax_, _ay_ = project(_aaz, _aalt)
        if apophis_hz and ('gx' in apophis_hz):
            _d = (apophis_hz['gx']**2 + apophis_hz['gy']**2 +
                  apophis_hz['gz']**2) ** 0.5 * _AU_KM
            _dl = f"Dist {_d:,.0f} km  [Horizons]"
        else:
            _dl = (f"Dist {float(_ap.earth_distance):.4f} AU  "
                   f"[two-body est.]")
        sky.append(dict(x=_ax_, y=_ay_, title='Apophis (99942 NEO)',
                        color=APOPHIS_COLOR, obj=_ap, az=_aaz, alt=_aalt,
                        kind='near-Earth asteroid (Aten group)', lines=[
            f"Az {_aaz:.1f}\u00b0  Alt {_aalt:.1f}\u00b0  ({_ud(_aalt)})",
            'Near-Earth asteroid \u2014 Aten group',
            _dl, f"Mag {float(_ap.mag):.1f}"]))
    except Exception:
        pass
    for _sn, _slon, _sc in GEOSTATIONARY_SATS:
        try:
            _saz, _sel = geostationary_look(lat, lon, _slon)
            if _sel <= 2.0:
                continue
            _sp = plot_az(_saz)
            _gx, _gy = project(_sp, _sel)
            _hemi = f"{abs(_slon):.1f}\u00b0{'E' if _slon >= 0 else 'W'}"
            sky.append(dict(x=_gx, y=_gy, title=f"{_sn} ({_hemi})",
                            color=_sc, az=_sp, alt=_sel,
                            kind='geostationary satellite', lines=[
                f"Az {_sp:.0f}\u00b0  Alt {_sel:.0f}\u00b0",
                "Geostationary \u2014 fixed aim point"]))
        except Exception:
            pass
    # Bright named stars: name, magnitude, constellation, az/alt.
    for _starnm, (_ra_h, _dec_d, _mag) in STAR_DATA.items():
        try:
            _st = ephem.readdb("%s,f,%s,%s,%.2f,2000" % (
                _starnm, _hms(_ra_h), _dms(_dec_d), _mag))
            _st.compute(obs)
            _saz2 = plot_az(np.degrees(float(_st.az)))
            _salt2 = np.degrees(float(_st.alt))
            _stx, _sty = project(_saz2, _salt2)
            try:
                _scon = ephem.constellation(_st)[1]
            except Exception:
                _scon = None
            _skind = star_kind(_starnm, _mag)
            _slines = [f"Az {_saz2:.1f}\u00b0  Alt {_salt2:.1f}\u00b0  "
                       f"({_ud(_salt2)})",
                       _skind[0].upper() + _skind[1:],
                       f"Star \u00b7 mag {_mag:+.2f}"]
            if _scon:
                _slines.append(f"in {_scon}")
            sky.append(dict(x=_stx, y=_sty, title=_starnm,
                            color=mcolors.to_hex(star_color(_starnm, _mag)),
                            obj=_st, az=_saz2, alt=_salt2, kind=_skind,
                            lines=_slines))
        except Exception:
            pass
    # Deep-sky objects: type, magnitude, distance, az/alt.
    for _dn, (_dra, _ddec, _dtyp, _dmag, _ddist, _dshort) in DEEP_SKY.items():
        try:
            _do = ephem.readdb("%s,f,%s,%s,%.2f,2000" % (
                _dshort.encode('ascii', 'replace').decode(),
                _hms(_dra), _dms(_ddec), _dmag))
            _do.compute(obs)
            _daz = plot_az(np.degrees(float(_do.az)))
            _dalt = np.degrees(float(_do.alt))
            _dx, _dy = project(_daz, _dalt)
            _dkind = DSO_DETAIL.get(_dn, DSO_STYLE.get(_dtyp, ('', _dtyp))[1])
            sky.append(dict(x=_dx, y=_dy, title=_dn,
                            color=DSO_STYLE.get(_dtyp, ('#CCCCCC',))[0],
                            obj=_do, az=_daz, alt=_dalt, kind=_dkind, lines=[
                f"Az {_daz:.1f}\u00b0  Alt {_dalt:.1f}\u00b0  ({_ud(_dalt)})",
                _dkind[0].upper() + _dkind[1:],
                f"mag {_dmag:.1f}",
                f"Dist {_ddist}"]))
        except Exception:
            pass
    return sky


def detect_eclipses(sun, moon, sun_az_plot, sun_alt_deg, moon_az_plot, moon_alt_deg):
    """Compute local solar/lunar eclipse geometry from already-computed Sun
    and Moon (topocentric .size in arcsec, .earth_distance in AU).

    Returns (solar, solar_frac, lunar):
      solar : dict(ox, oy, rm, total) glyph params for make_sun_image, or None
      solar_frac : fraction of the Sun's DIAMETER covered (drives sky dimming)
      lunar : dict(ox, oy, ur, total) glyph params for make_moon_image, or None
    Offsets are in the chart frame (plot azimuth), so they render correctly in
    either hemisphere. Solar geometry self-restricts to new Moon, lunar to full
    Moon. Heavily guarded: any problem yields 'no eclipse'."""
    solar = None
    solar_frac = 0.0
    lunar = None
    try:
        r_sun = (float(sun.size) / 3600.0) / 2.0      # Sun angular radius, deg
        r_moon = (float(moon.size) / 3600.0) / 2.0    # Moon angular radius, deg
    except Exception:
        return None, 0.0, None
    if r_sun <= 0 or r_moon <= 0:
        return None, 0.0, None

    def _wrap(d):
        return (d + 180.0) % 360.0 - 180.0

    def _tangent_offset(az0, alt0, az1, alt1):
        """Offset of direction 1 from direction 0 in degrees: tangent-plane
        components (for the on-glyph bite direction) rescaled so their length
        is the EXACT great-circle separation (haversine). The raw daz*cos(alt)
        tangent plane collapses within a fraction of a degree of the zenith --
        the azimuth wedge between two near-zenith directions can be enormous
        for a tiny true separation -- which overstated sep by tens of percent
        and could flip a genuinely total eclipse to partial for an observer
        near the sub-lunar point."""
        daz = _wrap(az1 - az0) * np.cos(np.radians(alt0))
        dalt = alt1 - alt0
        h = (np.sin(np.radians(dalt) / 2.0) ** 2
             + np.cos(np.radians(alt0)) * np.cos(np.radians(alt1))
             * np.sin(np.radians(_wrap(az1 - az0)) / 2.0) ** 2)
        sep = np.degrees(2.0 * np.arcsin(np.sqrt(np.clip(h, 0.0, 1.0))))
        t = float(np.hypot(daz, dalt))
        if t > 1e-12:
            daz, dalt = daz * sep / t, dalt * sep / t
        return daz, dalt

    # ---- Solar eclipse: Moon in front of the Sun. Keep detecting while any
    #      part of the Sun's drawn disc is still above the horizon (a setting
    #      eclipse), not only while its centre is up. The disc-overlap test below
    #      (sep < 1 + rm) is what actually distinguishes a real eclipse from an
    #      ordinary new Moon, so this looser altitude floor is safe.
    if sun_alt_deg > ECLIPSE_ALT_FLOOR_DEG:
        try:
            daz, dalt = _tangent_offset(sun_az_plot, sun_alt_deg,
                                        moon_az_plot, moon_alt_deg)
            ox, oy = daz / r_sun, dalt / r_sun        # Moon offset, in Sun-radii
            rm = r_moon / r_sun
            sep = float(np.hypot(ox, oy))
            if sep < 1.0 + rm:                         # discs overlap
                # Eclipse magnitude (diameter fraction). While the limbs
                # intersect it is (1+rm-sep)/2; once the Moon's disc is fully
                # interior (annular phase) it saturates at rm -- without the
                # cap a central annular read ~0.975 instead of ~0.95 and the
                # sky dimmed noticeably too far.
                solar_frac = float(np.clip(min((1.0 + rm - sep) / 2.0, rm),
                                           0.0, 1.0))
                total = (sep + 1.0) <= rm              # Moon fully covers Sun
                solar = dict(ox=ox, oy=oy, rm=rm, total=bool(total))
        except Exception:
            solar, solar_frac = None, 0.0

    # ---- Lunar eclipse: Moon opposite the Sun, inside Earth's umbra. Same
    #      reasoning as above -- keep it while any part of the Moon's drawn disc
    #      is still above the horizon, so a setting lunar eclipse doesn't vanish.
    if moon_alt_deg > ECLIPSE_ALT_FLOOR_DEG:
        try:
            # The umbra/Moon geometry is a spatial relationship out at the
            # Moon's distance and is the SAME for every observer (a lunar
            # eclipse looks identical worldwide) -- i.e. it is geocentric by
            # nature. ephem's topocentric quantities bend two ways with the
            # observer: .earth_distance/.size grow up to ~1.7% with the Moon
            # high, and the topocentric altitude rides ~1 deg low (parallax).
            # So work fully GEOCENTRIC: recover the geocentric distance
            # (first-order: the observer sits R_earth*sin(alt) closer along
            # the line of sight), lift the topocentric Moon back up by its
            # parallax, and compare it to the (already geocentric) anti-solar
            # point. Mixing frames here inflated the shadow ~0.6%, biased the
            # umbral magnitude ~+0.02 and stretched every contact ~2 min
            # outward with the Moon high; left entirely uncorrected, a real
            # totality renders as a shallow bite on the Moon's TOP edge (the
            # umbra centre floats ~1 deg above the disc).
            anti_alt = -sun_alt_deg
            anti_az = (sun_az_plot + 180.0) % 360.0
            d_topo_km = float(moon.earth_distance) * 149597870.7
            d_geo_km = d_topo_km + 6378.137 * np.sin(np.radians(moon_alt_deg))
            r_moon_g = r_moon * d_topo_km / d_geo_km    # geocentric Moon radius
            pi_moon = np.degrees(np.arcsin(np.clip(6378.137 / d_geo_km,
                                                   -1.0, 1.0)))
            pi_sun = 0.00244                            # solar parallax, deg
            umbra = 1.02 * (pi_moon + pi_sun - r_sun)   # umbra radius, deg
            ur = umbra / r_moon_g                       # in Moon-radii (~2.6-2.8)
            # Geocentric Moon altitude (parallax undone; azimuth parallax is
            # negligible along the horizon, so only alt needs it).
            moon_alt_g = moon_alt_deg + pi_moon * np.cos(np.radians(moon_alt_deg))
            daz, dalt = _tangent_offset(moon_az_plot, moon_alt_g,
                                        anti_az, anti_alt)
            ox, oy = daz / r_moon_g, dalt / r_moon_g
            sep = float(np.hypot(ox, oy))
            if ur > 0.0 and sep < ur + 1.0:             # umbra touches the Moon
                total = (sep + 1.0) <= ur               # Moon fully in umbra
                lunar = dict(ox=ox, oy=oy, ur=ur, total=bool(total))
        except Exception:
            lunar = None

    return solar, solar_frac, lunar


def ephem_to_utc_datetime(ephem_date):
    y, m, d, h, mn, s = ephem_date.tuple()
    return datetime(y, m, d, h, mn, int(s), tzinfo=pytz.UTC)

# --- 99942 Apophis (near-Earth object) -------------------------------------
# Authoritative JPL/HORIZONS osculating elements, IAU76/J2000 ecliptic,
# epoch JD 2459215.5 = 2021-Jan-01.0 TDB:
#   e=0.1915217  a=0.9225072 AU  i=3.336751 deg  node=204.038927 deg
#   peri=126.652052 deg  M=127.322563 deg  n=1.112370 deg/day  H=19.09 G=0.24
# Built as an XEphem 'e' line in the SAME field layout as the working dwarf-
# planet lines, with the epoch field set to Apophis's own M-epoch so the
# propagation is anchored correctly. Apophis is only ~340 m across, so on the
# sky it is a fast-moving POINT of light, never a resolvable disc. Two-body
# propagation also degrades badly within days of the 2029-Apr-13 flyby, where
# Earth's gravity (unmodelled here) dominates -- fine for the wider approach,
# not for pinpoint flyby positions.
APOPHIS_COLOR = '#CCFF00'
APOPHIS_EDB = ("Apophis,e,3.336751,204.038927,126.652052,0.9225072,"
               "1.112370,0.1915217,127.322563,2459215.5,19.09,0.24,0.34,0")


def make_apophis():
    """Return a fresh ephem body for 99942 Apophis (see APOPHIS_EDB)."""
    return ephem.readdb(APOPHIS_EDB)


# --- JPL Horizons high-accuracy Apophis position (optional) -------------------
# The two-body model above is fine months out from the 2029-Apr-13 flyby but is
# badly wrong DURING the encounter, because it does not model Earth's gravity
# bending Apophis's path. When astroquery is installed AND the network is
# reachable, pull a fully-perturbed state straight from JPL Horizons (which
# models Earth, the Moon, the planets, the big asteroids, solar radiation
# pressure and the Yarkovsky effect) and use it for the marker positions and
# the flyby inset. ANY failure -- astroquery missing, offline, bad response,
# or an astroquery version quirk -- falls back to the two-body model so the
# script still runs fully offline, and logs a clear reason WHY (look for
# "Apophis:" lines in the console output) so a missing correction is diagnosable.
AU_KM = 149597870.7
_APOPHIS_HZ_CACHE = {}


def _jd_from_utc(when_utc):
    """Julian Date (UT) from a UTC datetime, via ephem's day count.
    ephem.Date(0) == 1899/12/31 12:00 UT == JD 2415020.0."""
    dt = when_utc.replace(tzinfo=None) if getattr(when_utc, 'tzinfo', None) else when_utc
    return float(ephem.Date(dt)) + 2415020.0


def _hz_query(Horizons, kind, location, epochs, refplane='ecliptic'):
    """Run one Horizons query, trying several target-id / id_type forms so it
    works across astroquery versions and avoids the numbered-asteroid vs
    major-body ambiguity ('99942;' forces a small-body lookup). `kind` is
    'vectors' or 'ephemerides'. Raises the last error if all forms fail."""
    last = None
    for tid, idt in (('99942', 'smallbody'), ('99942;', None), ('99942', None),
                     ('Apophis', 'smallbody')):
        try:
            kw = dict(id=tid, location=location, epochs=epochs)
            if idt is not None:
                kw['id_type'] = idt
            h = Horizons(**kw)
            return h.vectors(refplane=refplane) if kind == 'vectors' else h.ephemerides()
        except Exception as e:
            last = e
            continue
    raise last if last is not None else RuntimeError('Horizons query failed')


def apophis_horizons(when_utc, lat=None, lon=None, elev_m=0.0):
    """Horizons-derived Apophis geometry at `when_utc`, or None on any failure.
    Keys when present: hlon, hlat, r_sun (heliocentric ecliptic, rad/rad/AU);
    gx, gy, gz (geocentric ecliptic, AU); az, alt (topocentric, rad, if lat/lon
    given). Cached per (minute, rounded location). Logs WHY it falls back."""
    key = (when_utc.strftime('%Y%m%d%H%M'),
           None if lat is None else (round(float(lat), 3), round(float(lon), 3)))
    if key in _APOPHIS_HZ_CACHE:
        return _APOPHIS_HZ_CACHE[key]

    try:
        from astroquery.jplhorizons import Horizons
    except Exception:
        logging.warning("Apophis: astroquery is not installed -> two-body "
                        "fallback (inaccurate near the 2029-04-13 flyby). "
                        "Enable the correction with:  pip install astroquery")
        _APOPHIS_HZ_CACHE[key] = None
        return None

    out = None
    try:
        jd = _jd_from_utc(when_utc)
        helio = _hz_query(Horizons, 'vectors', '@sun', jd)
        x, y, z = float(helio['x'][0]), float(helio['y'][0]), float(helio['z'][0])
        r = (x * x + y * y + z * z) ** 0.5
        out = dict(hlon=np.arctan2(y, x) % (2 * np.pi),
                   hlat=np.arcsin(np.clip(z / r, -1.0, 1.0)),
                   r_sun=r)
        try:  # geocentric vector for the flyby inset
            geo = _hz_query(Horizons, 'vectors', '@399', jd)
            out.update(gx=float(geo['x'][0]), gy=float(geo['y'][0]),
                       gz=float(geo['z'][0]))
        except Exception as e:
            logging.info(f"Apophis: Horizons geocentric vector unavailable ({e})")
        if lat is not None and lon is not None:  # topocentric apparent az/alt
            try:
                site = {'lon': float(lon), 'lat': float(lat),
                        'elevation': max(float(elev_m), 0.0) / 1000.0}
                eph = _hz_query(Horizons, 'ephemerides', site, jd)
                out.update(az=np.radians(float(eph['AZ'][0])),
                           alt=np.radians(float(eph['EL'][0])))
            except Exception as e:
                logging.info(f"Apophis: Horizons az/alt unavailable ({e})")
        if 'gx' in out:
            d_km = (out['gx']**2 + out['gy']**2 + out['gz']**2) ** 0.5 * AU_KM
            logging.info(f"Apophis: position from JPL Horizons "
                         f"(geocentric {d_km:,.0f} km).")
        else:
            logging.info("Apophis: heliocentric position from JPL Horizons.")
    except Exception as e:
        logging.warning(f"Apophis: Horizons query failed ({e!r}) -> two-body "
                        f"fallback. Check network access to ssd.jpl.nasa.gov.")
        out = None
    _APOPHIS_HZ_CACHE[key] = out
    return out


_APOPHIS_TRACK_CACHE = {}


def apophis_horizons_geo_track(t0_utc, hours=6.0, step_min=15):
    """Single-call Horizons geocentric-ecliptic track (km) of Apophis over
    +/- `hours` about t0. Returns (x_km, y_km) arrays, or None on failure.
    Memoised per (t0, span, step): a run draws the flyby on both the panel
    plate and the dome plate, and that is the same track twice."""
    key = (t0_utc, hours, step_min)
    if key in _APOPHIS_TRACK_CACHE:
        return _APOPHIS_TRACK_CACHE[key]
    try:
        from astroquery.jplhorizons import Horizons
        start = t0_utc - timedelta(hours=hours)
        stop = t0_utc + timedelta(hours=hours)
        epochs = {'start': start.strftime('%Y-%m-%d %H:%M'),
                  'stop': stop.strftime('%Y-%m-%d %H:%M'),
                  'step': f'{int(step_min)}m'}
        v = _hz_query(Horizons, 'vectors', '@399', epochs)
        track = (np.array(v['x'], dtype=float) * AU_KM,
                 np.array(v['y'], dtype=float) * AU_KM)
    except Exception as e:
        logging.info(f"Apophis flyby track unavailable ({e}).")
        track = None
    _APOPHIS_TRACK_CACHE[key] = track
    return track


def apophis_flyby_track_span(lim_km):
    """(hours, step_min) for a geocentric track that covers a view of half-width
    `lim_km`, instead of the short stub a fixed span leaves once the box is
    zoomed out. Apophis crosses the Earth's neighbourhood at roughly 7 km/s, so
    covering the box takes ~1.6*lim/v either side of now. The step then cuts
    that span into a fixed number of points, which keeps the hyperbolic bend at
    closest approach smooth (the view is tight there, so the span is short and
    the step fine) without asking Horizons for thousands of rows out at the edge
    of the window. Capped at 3 days: past ~1.5 million km Apophis is well
    outside Earth's sphere of influence and the path is a straight line, which
    _extend_track_to_view can carry the rest of the way for free."""
    V_KM_S = 7.0                                 # typical geocentric speed
    hours = min(72.0, max(3.0, (lim_km * 1.6 / V_KM_S) / 3600.0))
    return hours, max(1, int(round(hours * 0.4)))


def _extend_track_to_view(x, y, lim):
    """Run the track's two ends out past the view box. Horizons hands back a
    finite arc and how far it reaches depends on Apophis's actual speed, so
    rather than guess a span that always clears the frame, take the end
    segments -- effectively straight that far from Earth -- and push them out
    to 3x the view half-width. The axes clip the overshoot, so the path reads
    edge to edge whatever the zoom."""
    if len(x) < 2:
        return x, y
    reach = 3.0 * lim

    def _out(x0, y0, x1, y1):
        """Point `reach` km beyond (x1,y1) along the (x0,y0)->(x1,y1) heading."""
        dx, dy = x1 - x0, y1 - y0
        n = (dx * dx + dy * dy) ** 0.5
        if n <= 0:
            return x1, y1
        return x1 + dx / n * reach, y1 + dy / n * reach

    hx, hy = _out(x[1], y[1], x[0], y[0])        # backwards off the head
    tx, ty = _out(x[-2], y[-2], x[-1], y[-1])    # forwards off the tail
    return (np.concatenate(([hx], x, [tx])),
            np.concatenate(([hy], y, [ty])))


def apophis_flyby_km(hz):
    """Geocentric distance (km) of Apophis from a Horizons vector, but only
    while it is inside its close-approach window (< ~3 million km). None
    otherwise -- which is what keeps the flyby graphic off the plates on every
    date except the run-up to the 2029-Apr-13 encounter."""
    if not hz or 'gx' not in hz:
        return None
    gx, gy, gz = hz['gx'] * AU_KM, hz['gy'] * AU_KM, hz['gz'] * AU_KM
    d = (gx * gx + gy * gy + gz * gz) ** 0.5
    return d if d <= 0.02 * AU_KM else None


def _paint_apophis_flyby(ax, hz, when_utc, d, glass=False, fontscale=1.0,
                         title='Apophis flyby (geocentric)', box_aspect=1.0):
    """Paint the flyby geometry -- Earth, the GEO ring, Apophis's track and its
    current position -- into an axes that the caller has already placed. Set
    `glass` when the host supplies its own frosted frame, which drops the opaque
    fill and the cyan spines so the panel shows through. `box_aspect` is the
    axes' physical width/height: the view is widened along the axes' long side
    to match it, so equal aspect has no square to shrink to and the drawing
    fills the frame it was given."""
    gx, gy = hz['gx'] * AU_KM, hz['gy'] * AU_KM
    if not glass:
        ax.set_facecolor('#0B1020')
    else:
        ax.set_facecolor('none')
    R_E, R_GEO = 6371.0, 42164.0
    # `lim` is the half-width of the SHORT side of the view; the long side is
    # stretched to the box aspect so equal aspect has no square to shrink the
    # axes to, and the drawing fills the frame it was given.
    lim = max(R_GEO * 1.45, d * 1.3)
    xlim = lim * max(1.0, box_aspect)
    ylim = lim * max(1.0, 1.0 / box_aspect)
    th = np.linspace(0, 2 * np.pi, 240)
    ax.plot(R_GEO * np.cos(th), R_GEO * np.sin(th), color='#5AA9E6',
            lw=1.0, ls='--', alpha=0.85, zorder=1)
    ax.add_patch(Circle((0, 0), R_E, facecolor='#2E6FB7',
                        edgecolor='white', lw=0.6, zorder=3))
    # Track span is sized to the view, then its straight ends are run out past
    # the frame, so the path crosses the whole box instead of stubbing out.
    track = apophis_horizons_geo_track(when_utc, *apophis_flyby_track_span(lim))
    if track is not None:
        tx, ty = _extend_track_to_view(track[0], track[1], max(xlim, ylim))
        ax.plot(tx, ty, color=APOPHIS_COLOR, lw=1.3, alpha=0.75, zorder=2)
    ax.scatter([gx], [gy], marker='*', s=90 * fontscale, color=APOPHIS_COLOR,
               edgecolor='white', linewidths=0.6, zorder=4)
    ax.set_xlim(-xlim, xlim)
    ax.set_ylim(-ylim, ylim)
    ax.set_aspect('equal')
    ax.set_xticks([])
    ax.set_yticks([])
    ax.set_title(title,
                 fontsize=8 * fontscale,
                 color=GLASS_ACCENT if glass else 'white',
                 fontweight='bold' if glass else 'normal',
                 path_effects=TEXT_OUTLINE)
    # Earth reads BELOW its dot and GEO above-right of the ring: at the wide
    # zoom the approach opens with, both Earth and the ring collapse toward the
    # centre, and two labels stacked on the same side land on top of each other.
    ax.text(0, -max(R_E * 2.4, lim * 0.05), 'Earth', fontsize=6.5 * fontscale,
            ha='center', va='top', color='white', path_effects=TEXT_OUTLINE)
    ax.text(R_GEO * 0.70 + lim * 0.015, R_GEO * 0.70 + lim * 0.015, 'GEO',
            fontsize=6.0 * fontscale, color='#9CCBF0',
            path_effects=TEXT_OUTLINE)
    ax.text(0.5, -0.04, f'miss \u2248 {d:,.0f} km', transform=ax.transAxes,
            ha='center', va='top', fontsize=6.5 * fontscale, color='#CFEFFF',
            fontweight='bold' if glass else 'normal',
            path_effects=TEXT_OUTLINE)
    for s in ax.spines.values():
        s.set_visible(not glass)
        s.set_color(GLASS_ACCENT)
        s.set_linewidth(1.2)


def draw_apophis_flyby_inset(ax_parent, hz, when_utc):
    """If Apophis is inside its close-approach window and we have a geocentric
    Horizons vector, draw a small Earth-centred inset off `ax_parent` showing
    the flyby geometry. No-op otherwise."""
    d = apophis_flyby_km(hz)
    if d is None:
        return
    try:
        _paint_apophis_flyby(ax_parent.inset_axes([0.60, -0.04, 0.44, 0.44]),
                             hz, when_utc, d)
    except Exception:
        pass


def draw_apophis_flyby_panel(fig, rect, hz, when_utc, fontscale=1.0,
                             title='Apophis flyby'):
    """The same flyby graphic as a standalone frosted-glass panel on `fig`. The
    dome plate has no solar-system axes to hang an inset off, so it gets the
    figure-level version instead. `rect` is (x, y, w, h) in figure fractions;
    the plot fills it wall to wall, leaving room for the title above and the
    miss distance below. No-op away from the close approach (the corner just
    stays empty), returns True when it drew."""
    d = apophis_flyby_km(hz)
    if d is None:
        return False
    try:
        x, y, w, h = rect
        add_glass_panel(fig, x, y, w, h, alpha=0.85, radius=0.012, zorder=6)
        aw, ah = w - 0.012, h - 0.068         # plot area, minus title/caption
        ax = fig.add_axes([x + 0.006, y + 0.030, aw, ah], zorder=7)
        # Physical (inch) aspect, not the fraction one: the dome plate is not
        # square, so a 'wider than tall' rect in figure units may be neither.
        fw, fh = fig.get_size_inches()
        _paint_apophis_flyby(ax, hz, when_utc, d, glass=True,
                             fontscale=fontscale, title=title,
                             box_aspect=(aw * fw) / (ah * fh))
        return True
    except Exception:
        logging.info("Apophis flyby panel skipped.", exc_info=True)
        return False


def load_celestial_bodies():
    bodies = {}
    bodies['Pluto'] = ephem.Pluto() 
    ceres_line = "Ceres,e,10.593,80.322,73.168,2.7680,0.21396,0.0760,74.56,2451545.0,3.34,0.12,939,0"
    haumea_line = "Haumea,e,28.216,122.144,239.06,43.132,0.00319,0.1944,213.6,2451545.0,-0.4,0.0,1960,0"
    makemake_line = "Makemake,e,28.983,79.673,293.94,45.430,0.00342,0.1645,355.8,2451545.0,-0.3,0.0,1434,0"
    eris_line = "Eris,e,44.045,35.951,151.91,67.864,0.00176,0.4377,19.8,2451545.0,-1.12,0.0,2326,0"
    
    bodies['Ceres'] = ephem.readdb(ceres_line)
    bodies['Haumea'] = ephem.readdb(haumea_line)
    bodies['Makemake'] = ephem.readdb(makemake_line)
    bodies['Eris'] = ephem.readdb(eris_line)

    halley_line = "1P/Halley,e,162.26,58.42,111.33,17.834,0.01279,0.967,2451545.0,5.5,4.0,20,0"
    bodies['Halley'] = ephem.readdb(halley_line)
    
    lemmon_line = "C/2025 A6 (Lemmon),h,2025/11/08.4852,143.63,132.995,108.098,0.52918,0.99576,2025/11/08.4852,4.5,4.0"
    bodies['Lemmon'] = ephem.readdb(lemmon_line)
    bodies['Apophis'] = make_apophis()
    return bodies

ORBITAL_PERIODS = {
    'Ceres': 4.6,
    'Pluto': 248.0,
    'Haumea': 283.0,
    'Makemake': 306.0,
    'Eris': 559.0,
    'Halley': 76.0,
    'Lemmon': 1400.0,
    'Apophis': 0.886
}

# --- Closed orbit tracks ------------------------------------------------------
# A track must satisfy two things at once: it has to CLOSE (no gap), and the
# body's current-position dot has to sit ON it. Two earlier approaches failed:
# sampling over TIME with a guessed period left gaps; hand-rolling the ellipse
# from elements landed in a different frame than ephem's hlon/hlat so the dots
# drifted; and stepping ephem's _M attribute didn't sweep the orbit in this
# build (the tracks collapsed to tiny stubs).
#
# What DOES work here is date-based body.compute() -- it's exactly how the dots
# are placed. So we walk each body once around its orbit by computing it at a
# sequence of DATES, then read ephem's hlon/hlat/sun_distance. Same code path as
# the dots => the dot is guaranteed to fall on the track. Dates are chosen dense
# near perihelion (uniform in true anomaly) for a clean line, and span exactly
# one period so the loop closes.
#
# The date that puts a body at mean anomaly M is  epoch + (M - M0)/n. For a real
# 'e' body, M0/epoch come from the body itself (the M0 algebraically cancels, so
# even a quirky stored value still yields the right position). Pluto (perturbation
# theory) and the 'h'-format Lemmon comet have no readable M0, so we anchor them
# at a known perihelion time instead.
PLUTO_ELEMENTS = (39.482, 0.2488, np.radians(17.16), np.radians(110.299), np.radians(113.834))
PLUTO_TP = '1989/09/05'   # Pluto perihelion passage

# C/2025 A6 (Lemmon): an 'h'-format comet. XEphem 'h' fields after the angles are
# ECCENTRICITY then PERIHELION DISTANCE (e, q) -- not (q, e). Reading them the
# wrong way round inflates a = q/(1-e) ~59x, so the date span covers hundreds of
# real periods and the track spiderwebs. Use ephem's reading so the dot matches.
_LEMMON_e, _LEMMON_q = 0.52918, 0.99576
LEMMON_ELEMENTS = (_LEMMON_q / (1.0 - _LEMMON_e), _LEMMON_e,
                   np.radians(143.63), np.radians(132.995), np.radians(108.098))
LEMMON_TP = '2025/11/08.4852'   # perihelion passage from the element line

def _get_orbit_elements(body):
    """Return (a, e, inc, Om, om) with a in AU and angles in radians, or None
    when the body has no readable bound-ellipse elements."""
    name = getattr(body, 'name', '')
    if name == 'Pluto':
        return PLUTO_ELEMENTS
    if 'Lemmon' in name:
        return LEMMON_ELEMENTS
    try:
        a = float(body._a)
        e = float(body._e)
        if not np.isfinite(a) or a <= 0 or e >= 1.0:
            return None
        return (a, e, float(body._inc), float(body._Om), float(body._om))
    except Exception:
        return None

def _true_to_mean_anomaly_deg(e, n_points):
    """Mean anomalies (degrees, 0..360) for true anomalies uniformly spaced over
    one revolution. Monotonic and perihelion-aligned (dense near perihelion).
    Endpoints are both perihelion, so the path closes exactly."""
    nu = np.linspace(0.0, 2.0 * np.pi, n_points)
    E = 2.0 * np.arctan2(np.sqrt(1.0 - e) * np.sin(nu / 2.0),
                         np.sqrt(1.0 + e) * np.cos(nu / 2.0))
    return np.degrees(E - e * np.sin(E))

def _orbit_track_hlonlatr(body, observer, n_points):
    """Closed orbit track (hlon, hlat, sun_distance) built by computing the body
    at a sequence of dates that walk it once around its orbit. Same compute()
    path the dots use, and one sample is pinned to the current date, so the dot
    lands exactly on the track. Returns None if no ellipse is available."""
    el = _get_orbit_elements(body)
    if el is None:
        return None
    a, e, inc, Om, om = el
    n_deg = 0.9856076686 / (a ** 1.5)          # mean motion, deg/day
    period_days = 360.0 / n_deg
    Mdeg = _true_to_mean_anomaly_deg(e, n_points)

    # Anchor (reference epoch + mean anomaly there) for the date<->anomaly map.
    name = getattr(body, 'name', '')
    ref_epoch = None; M0 = 0.0
    if name != 'Pluto' and 'Lemmon' not in name:
        try:
            M0 = np.degrees(float(body._M))    # body's mean anomaly at its epoch
            ref_epoch = float(body._epoch)
        except Exception:
            ref_epoch = None
    if ref_epoch is None:
        try:
            tp = LEMMON_TP if 'Lemmon' in name else PLUTO_TP
            ref_epoch = float(ephem.Date(tp))
            M0 = 0.0                            # perihelion => M = 0 at Tp
        except Exception:
            return None

    # Monotonic sweep (no wrap) keeps the line from spiderwebbing; perihelion-
    # aligned so density stays correct.
    dates = ref_epoch + (Mdeg - M0) / n_deg
    # Shift by whole periods (same orbit points) so the span is centred on NOW,
    # then pin the nearest sample exactly to now -> that track point IS the dot.
    now = float(observer.date)
    dates = dates + period_days * np.round((now - dates.mean()) / period_days)
    dates[int(np.argmin(np.abs(dates - now)))] = now

    current_date = observer.date
    obs_temp = observer.copy()
    hlon = np.empty(n_points); hlat = np.empty(n_points); r = np.empty(n_points)
    try:
        for k in range(n_points):
            obs_temp.date = ephem.Date(dates[k])
            body.compute(obs_temp)
            hlon[k] = body.hlon; hlat[k] = body.hlat; r[k] = body.sun_distance
    except Exception:
        try:
            body.compute(observer)
        except Exception:
            pass
        return None
    body.compute(observer)                     # restore body to the current date
    observer.date = current_date
    if np.ptp(r) < 1e-9 and np.ptp(hlon) < 1e-9:
        return None
    return hlon, hlat, r

def _draw_orbit_runs_polar(ax, theta, r, above, color):
    """Polar orbit drawn solid above the ecliptic and dashed below, with the
    runs kept connected at the crossings. Theta is unwrapped so the line never
    sweeps a spurious arc across the 0/360 seam."""
    theta = np.unwrap(np.asarray(theta, dtype=float))
    n = len(theta)
    i = 0
    while i < n - 1:
        sign = above[i]
        j = i
        while j < n - 1 and above[j + 1] == sign:
            j += 1
        end = min(j + 1, n - 1)
        ax.plot(theta[i:end + 1], r[i:end + 1], color=color, lw=1.5,
                linestyle='-' if sign else '--', zorder=2, alpha=0.8)
        i = j + 1
# ------------------------------------------------------------------------------

# --- Constellation overlay for the alt-az sky chart ---------------------------
# A starter set of the most recognizable constellations. Each star is (RA hours,
# Dec degrees, visual magnitude), J2000. Figures are drawn by connecting named
# stars. Built via ephem fixed bodies (readdb 'f' lines use sexagesimal strings
# so there's no float/radian ambiguity), computed to alt/az at the chart's time
# and place. Once this renders correctly we can expand to all 88.
STAR_DATA = {
    # Orion
    'Betelgeuse': (5.91953, 7.40706, 0.50), 'Rigel': (5.24230, -8.20164, 0.18),
    'Bellatrix': (5.41885, 6.34970, 1.64), 'Mintaka': (5.53344, -0.29909, 2.25),
    'Alnilam': (5.60356, -1.20192, 1.69), 'Alnitak': (5.67931, -1.94258, 1.74),
    'Saiph': (5.79594, -9.66961, 2.07),
    # Canis Major / Minor
    'Sirius': (6.75248, -16.71612, -1.46), 'Mirzam': (6.37833, -17.95592, 1.98),
    'Wezen': (7.13986, -26.39320, 1.83), 'Adhara': (6.97710, -28.97208, 1.50),
    'Aludra': (7.40158, -29.30311, 2.45), 'Procyon': (7.65503, 5.22499, 0.34),
    'Gomeisa': (7.45271, 8.28937, 2.89),
    # Taurus
    'Aldebaran': (4.59868, 16.50930, 0.85), 'Elnath': (5.43819, 28.60745, 1.65),
    'ZetaTau': (5.62742, 21.14257, 3.00),
    # Gemini
    'Castor': (7.57667, 31.88828, 1.58), 'Pollux': (7.75528, 28.02620, 1.16),
    'Alhena': (6.62853, 16.39926, 1.92), 'Mebsuta': (6.73228, 25.13115, 3.06),
    'Tejat': (6.38281, 22.51360, 2.87),
    # Auriga
    'Capella': (5.27815, 45.99799, 0.08), 'Menkalinan': (5.99216, 44.94743, 1.90),
    'HassalehAur': (4.94989, 33.16609, 2.69), 'AlmaazAur': (5.03242, 43.82331, 3.03),
    # Ursa Major (Big Dipper)
    'Dubhe': (11.06213, 61.75103, 1.79), 'Merak': (11.03069, 56.38264, 2.37),
    'Phecda': (11.89720, 53.69476, 2.44), 'Megrez': (12.25709, 57.03261, 3.31),
    'Alioth': (12.90047, 55.95982, 1.77), 'Mizar': (13.39873, 54.92540, 2.23),
    'Alkaid': (13.79234, 49.31327, 1.86),
    # Ursa Minor
    'Polaris': (2.53030, 89.26411, 1.98), 'Kochab': (14.84509, 74.15550, 2.07),
    'Pherkad': (15.34548, 71.83397, 3.00),
    # Cassiopeia
    'Caph': (0.15280, 59.14978, 2.28), 'Schedar': (0.67513, 56.53733, 2.24),
    'NaviCas': (0.94514, 60.71674, 2.15), 'Ruchbah': (1.43028, 60.23529, 2.68),
    'SeginCas': (1.90657, 63.67010, 3.35),
    # Cygnus
    'Deneb': (20.69053, 45.28034, 1.25), 'Sadr': (20.37047, 40.25668, 2.23),
    'GienahCyg': (20.77011, 33.97026, 2.46), 'DeltaCyg': (19.74956, 45.13081, 2.87),
    'Albireo': (19.51210, 27.95968, 3.05),
    # Lyra
    'Vega': (18.61561, 38.78369, 0.03), 'Sheliak': (18.83466, 33.36267, 3.52),
    'Sulafat': (18.98239, 32.68955, 3.25), 'ZetaLyr': (18.74610, 37.60516, 4.36),
    # Aquila
    'Altair': (19.84639, 8.86832, 0.76), 'Tarazed': (19.77099, 10.61327, 2.72),
    'Alshain': (19.92189, 6.40676, 3.71),
    # Bootes
    'Arcturus': (14.26103, 19.18241, -0.05), 'Izar': (14.74978, 27.07417, 2.35),
    'Seginus': (14.53466, 38.30788, 3.04), 'Nekkar': (15.03244, 40.39061, 3.49),
    'Muphrid': (13.91142, 18.39859, 2.68),
    # Leo
    'Regulus': (10.13953, 11.96720, 1.40), 'Denebola': (11.81772, 14.57206, 2.14),
    'Algieba': (10.33287, 19.84151, 2.01), 'Zosma': (11.23509, 20.52372, 2.56),
    'Chort': (11.23728, 15.42955, 3.33), 'Adhafera': (10.27804, 23.41733, 3.43),
    'EtaLeo': (10.12220, 16.76266, 3.48),
    # Scorpius
    'Antares': (16.49013, -26.43200, 1.06), 'Dschubba': (16.00556, -22.62171, 2.29),
    'Acrab': (16.09057, -19.80545, 2.56), 'PiSco': (15.98090, -26.11401, 2.89),
    'TauSco': (16.59804, -28.21598, 2.82), 'EpsSco': (16.83609, -34.29323, 2.29),
    'MuSco': (16.86433, -38.01747, 3.00), 'Shaula': (17.56014, -37.10375, 1.62),
    'Lesath': (17.51269, -37.29578, 2.69), 'Sargas': (17.62199, -42.99782, 1.86),
    # Virgo
    'Spica': (13.41989, -11.16124, 0.98), 'Porrima': (12.69437, -1.44952, 2.74),
    'Vindemiatrix': (13.03629, 10.95915, 2.83), 'Heze': (13.57847, -0.59593, 3.38),
    # Aries
    'Hamal': (2.11955, 23.46243, 2.00), 'Sheratan': (1.91065, 20.80829, 2.64),
    'Mesarthim': (1.89234, 19.29407, 3.86),
    # Pegasus
    'Markab': (23.07934, 15.20527, 2.49), 'Scheat': (23.06290, 28.08279, 2.42),
    'Algenib': (0.22060, 15.18360, 2.83), 'Enif': (21.73643, 9.87501, 2.40),
    'Matar': (22.71700, 30.22132, 2.93),
    # Andromeda
    'Alpheratz': (0.13979, 29.09043, 2.06), 'Mirach': (1.16217, 35.62083, 2.07),
    'Almach': (2.06498, 42.32975, 2.10),
    # Perseus
    'Mirfak': (3.40538, 49.86118, 1.79), 'Algol': (3.13614, 40.95565, 2.12),
    'Atik': (3.90227, 31.88363, 2.84),
    # Sagittarius (Teapot)
    'KausAustralis': (18.40287, -34.38462, 1.85), 'Nunki': (18.92109, -26.29672, 2.05),
    'KausMedia': (18.34990, -29.82805, 2.70), 'KausBorealis': (18.46619, -25.42168, 2.81),
    'Ascella': (19.04345, -29.88011, 2.60), 'PhiSgr': (18.76402, -26.99078, 3.17),
    # Crux (Southern Cross)
    'Acrux': (12.44331, -63.09909, 0.77), 'Mimosa': (12.79537, -59.68873, 1.25),
    'Gacrux': (12.51943, -57.11320, 1.63), 'DeltaCru': (12.25238, -58.74890, 2.79),
    # Centaurus
    'RigilKent': (14.66014, -60.83399, -0.27), 'HadarBetaCen': (14.06373, -60.37300, 0.61),
    'Menkent': (14.11139, -36.36995, 2.06),
    # Draco
    'Eltanin': (17.94344, 51.48895, 2.23), 'Rastaban': (17.50723, 52.30135, 2.79),
    'Thuban': (14.07317, 64.37585, 3.65),
    # Ophiuchus
    'Rasalhague': (17.58224, 12.56039, 2.08), 'Sabik': (17.17296, -15.72515, 2.43),
    # Bright isolated stars
    'Fomalhaut': (22.96080, -29.62224, 1.16), 'Achernar': (1.62857, -57.23675, 0.46),
    'Canopus': (6.39920, -52.69566, -0.74), 'Alphard': (9.45979, -8.65860, 1.98),
    'Diphda': (0.72649, -17.98660, 2.04), 'Menkar': (3.03799, 4.08974, 2.53),
    'Alphecca': (15.57813, 26.71469, 2.22), 'Sadalsuud': (21.52597, -5.57117, 2.87),
}

CONSTELLATIONS = {
    'Orion':      ('Betelgeuse', [('Betelgeuse','Bellatrix'),('Betelgeuse','Alnitak'),
                   ('Bellatrix','Mintaka'),('Mintaka','Alnilam'),('Alnilam','Alnitak'),
                   ('Alnitak','Saiph'),('Saiph','Rigel'),('Mintaka','Rigel')]),
    'Canis Major':('Sirius', [('Mirzam','Sirius'),('Sirius','Wezen'),('Wezen','Adhara'),
                   ('Wezen','Aludra'),('Adhara','Aludra')]),
    'Canis Minor':('Procyon', [('Procyon','Gomeisa')]),
    'Taurus':     ('Aldebaran', [('Aldebaran','Elnath'),('Aldebaran','ZetaTau')]),
    'Gemini':     ('Pollux', [('Castor','Pollux'),('Castor','Mebsuta'),('Mebsuta','Tejat'),
                   ('Pollux','Alhena')]),
    'Auriga':     ('Capella', [('Capella','Menkalinan'),('Menkalinan','Elnath'),
                   ('Elnath','HassalehAur'),('HassalehAur','AlmaazAur'),('AlmaazAur','Capella')]),
    'Ursa Major': ('Alioth', [('Dubhe','Merak'),('Merak','Phecda'),('Phecda','Megrez'),
                   ('Megrez','Dubhe'),('Megrez','Alioth'),('Alioth','Mizar'),('Mizar','Alkaid')]),
    'Ursa Minor': ('Polaris', [('Polaris','Kochab'),('Kochab','Pherkad')]),
    'Cassiopeia': ('Schedar', [('Caph','Schedar'),('Schedar','NaviCas'),('NaviCas','Ruchbah'),
                   ('Ruchbah','SeginCas')]),
    'Cygnus':     ('Deneb', [('Deneb','Sadr'),('Sadr','Albireo'),('DeltaCyg','Sadr'),
                   ('Sadr','GienahCyg')]),
    'Lyra':       ('Vega', [('Vega','ZetaLyr'),('ZetaLyr','Sheliak'),('Sheliak','Sulafat'),
                   ('Sulafat','ZetaLyr')]),
    'Aquila':     ('Altair', [('Tarazed','Altair'),('Altair','Alshain')]),
    'Bootes':     ('Arcturus', [('Arcturus','Izar'),('Izar','Seginus'),('Seginus','Nekkar'),
                   ('Arcturus','Muphrid')]),
    'Leo':        ('Regulus', [('Regulus','EtaLeo'),('EtaLeo','Algieba'),('Algieba','Adhafera'),
                   ('Regulus','Chort'),('Chort','Zosma'),('Zosma','Denebola'),('Zosma','Algieba')]),
    'Scorpius':   ('Antares', [('Acrab','Dschubba'),('Dschubba','PiSco'),('Dschubba','Antares'),
                   ('Antares','TauSco'),('TauSco','EpsSco'),('EpsSco','MuSco'),('MuSco','Shaula'),
                   ('Shaula','Lesath'),('Shaula','Sargas')]),
    'Virgo':      ('Spica', [('Spica','Porrima'),('Porrima','Vindemiatrix'),
                   ('Porrima','Heze'),('Heze','Spica')]),
    'Aries':      ('Hamal', [('Hamal','Sheratan'),('Sheratan','Mesarthim')]),
    'Pegasus':    ('Markab', [('Markab','Scheat'),('Scheat','Alpheratz'),
                   ('Alpheratz','Algenib'),('Algenib','Markab'),('Markab','Enif'),
                   ('Scheat','Matar')]),
    'Andromeda':  ('Mirach', [('Alpheratz','Mirach'),('Mirach','Almach')]),
    'Perseus':    ('Mirfak', [('Mirfak','Algol'),('Mirfak','Atik'),('Mirfak','Almach')]),
    'Sagittarius':('Nunki', [('KausMedia','KausAustralis'),('KausMedia','KausBorealis'),
                   ('KausBorealis','Nunki'),('Nunki','Ascella'),('Ascella','KausAustralis'),
                   ('KausBorealis','PhiSgr'),('PhiSgr','Nunki')]),
    'Crux':       ('Acrux', [('Acrux','Gacrux'),('Mimosa','DeltaCru')]),
    'Centaurus':  ('RigilKent', [('RigilKent','HadarBetaCen')]),
    'Draco':      ('Eltanin', [('Eltanin','Rastaban'),('Rastaban','Thuban')]),
    'Ophiuchus':  ('Rasalhague', [('Rasalhague','Sabik')]),
}

DSO_STYLE = {
    'galaxy':   ('#E2A6FF', 'galaxy'),
    'open':     ('#9BE3FF', 'open cluster'),
    'globular': ('#FFD79A', 'globular cluster'),
    'nebula':   ('#9CF0C4', 'nebula'),
}

# Bright deep-sky showpieces: (RA hours, Dec deg J2000, type, vis. magnitude,
# distance text, short label). Drawn on the sky panels with a soft extended-
# object glow + a type-coloured marker, and exposed to hover.
DEEP_SKY = {
    'Andromeda Galaxy (M31)':   (0.71231, 41.26875, 'galaxy',   3.4, '2.5 Mly',   'M31'),
    'Triangulum Galaxy (M33)':  (1.56413, 30.66018, 'galaxy',   5.7, '2.7 Mly',   'M33'),
    'Whirlpool Galaxy (M51)':   (13.49795, 47.19526, 'galaxy',  8.4, '23 Mly',    'M51'),
    "Bode's Galaxy (M81)":      (9.92588, 69.06529, 'galaxy',   6.9, '12 Mly',    'M81'),
    'Sombrero Galaxy (M104)':   (12.66651, -11.62306, 'galaxy', 8.0, '29 Mly',    'M104'),
    'Pleiades (M45)':           (3.79000, 24.10000, 'open',     1.6, '444 ly',    'M45'),
    'Beehive Cluster (M44)':    (8.67000, 19.67000, 'open',     3.7, '577 ly',    'M44'),
    'Double Cluster':           (2.33000, 57.13000, 'open',     3.7, '7,500 ly',  'h+\u03c7'),
    'Ptolemy Cluster (M7)':     (17.89722, -34.79333, 'open',   3.3, '980 ly',    'M7'),
    'Hercules Cluster (M13)':   (16.69489, 36.46028, 'globular', 5.8, '22,200 ly', 'M13'),
    'Sagittarius Cluster (M22)':(18.60639, -23.90475, 'globular', 5.1, '10,600 ly','M22'),
    'Great Cluster (M3)':       (13.70322, 28.37728, 'globular', 6.2, '33,900 ly', 'M3'),
    'M5':                       (15.30922, 2.08103, 'globular',  5.6, '24,500 ly', 'M5'),
    'Omega Centauri':           (13.44639, -47.47944, 'globular',3.9, '17,300 ly', '\u03c9Cen'),
    'Orion Nebula (M42)':       (5.58811, -5.39111, 'nebula',   4.0, '1,344 ly',  'M42'),
    'Lagoon Nebula (M8)':       (18.06000, -24.38667, 'nebula', 6.0, '4,100 ly',  'M8'),
    'Ring Nebula (M57)':        (18.89308, 33.02906, 'nebula',  8.8, '2,300 ly',  'M57'),
    'Dumbbell Nebula (M27)':    (19.99359, 22.72139, 'nebula',  7.4, '1,360 ly',  'M27'),
}


def draw_deep_sky(ax, observer, get_plot_az, project=None, night_factor=1.0,
                  enable_glow=True):
    """Overlay deep-sky showpieces (galaxies/clusters/nebulae) for the current
    instant. Each gets a soft extended-object glow + a type-coloured marker;
    above-horizon objects are bright, below-horizon ones ghosted. Rectangle by
    default; pass project=(az,alt)->(x,y) for the dome."""
    nf = float(np.clip(night_factor, 0.0, 1.0))
    # NOT batched, deliberately. Grouping these into a ring scatter and a disc
    # scatter reorders them: they are drawn in catalog order today, and the two
    # groups interleave. Where an open cluster overlaps a galaxy the compositing
    # changes, which is 976 pixels of difference for 12 ms on a 319 ms
    # background -- and the deep-sky pass is already dropped at the compressed
    # rates, where the frames would actually be worth something.
    for name, (ra_h, dec_d, typ, mag, dist, short) in DEEP_SKY.items():
        try:
            obj = ephem.readdb("%s,f,%s,%s,%.2f,2000" %
                               (short.encode('ascii', 'replace').decode(),
                                _hms(ra_h), _dms(dec_d), mag))
            obj.compute(observer)
            az = get_plot_az(np.degrees(float(obj.az)))
            alt = np.degrees(float(obj.alt))
        except Exception:
            continue
        up = alt > 0
        col = DSO_STYLE.get(typ, ('#CCCCCC', ''))[0]
        px, py = (project(az, alt) if project is not None else (az, alt))
        s = float(np.clip((6.0 - mag) * 9.0 + 26.0, 16.0, 84.0))
        a_main = (0.85 if up else 0.20) * (0.5 + 0.5 * nf)
        if enable_glow and up:
            if project is not None:
                ax.scatter([px], [py], s=s * 3.0, color=col,
                           alpha=0.05 + 0.10 * nf, edgecolors='none', zorder=1.5)
            else:
                add_radial_glow(ax, az, alt, col, base_s=s * 1.6, n=4,
                                max_mult=3.5, peak_alpha=0.05 + 0.10 * nf,
                                zorder=1.5)
        is_open = (typ == 'open')
        ax.scatter([px], [py], s=s,
                   facecolors='none' if is_open else col,
                   edgecolors=col if is_open else 'white',
                   linewidths=1.2 if is_open else 0.7,
                   alpha=a_main, marker='o', zorder=1.66)
        if up and mag < 7.5:
            dy = 0.018 if project is not None else 2.0
            ax.text(px, py - dy, short, color=col,
                    fontsize=5.8 if project is not None else 6.5, ha='center',
                    va='top', alpha=0.55 + 0.4 * nf, zorder=1.72,
                    path_effects=TEXT_OUTLINE)


def _hms(hours):
    h = int(hours); m = int((hours - h) * 60); s = ((hours - h) * 60 - m) * 60
    return "%d:%d:%05.2f" % (h, m, s)

def _dms(deg):
    sign = '-' if deg < 0 else ''; deg = abs(deg)
    d = int(deg); m = int((deg - d) * 60); s = ((deg - d) * 60 - m) * 60
    return "%s%d:%d:%04.1f" % (sign, d, m, s)

def _star_marker_size(mag):
    return float(np.clip((2.7 - mag) * 7.0 + 7.0, 3.0, 54.0))

def _az_segments(a1, y1, a2, y2):
    """The segment(s) for a line in plot-azimuth space, split across the 0/360
    seam. Returns [((x,y), (x,y)), ...] for a LineCollection rather than drawing:
    the star field is a hundred of these and they go down in one artist."""
    if abs(a1 - a2) > 180.0:
        if a1 < a2:
            return [((a1 + 360, y1), (a2, y2)), ((a1, y1), (a2 - 360, y2))]
        return [((a1, y1), (a2 + 360, y2)), ((a1 - 360, y1), (a2, y2))]
    return [((a1, y1), (a2, y2))]

def draw_constellations(ax, observer, get_plot_az, enable_glow=True,
                        project=None, night_factor=1.0):
    """Overlay a current-instant star map. Above-horizon stars are bright;
    below-horizon ones are ghosted. With project=(az,alt)->(x,y) it draws on the
    polar dome instead of the rectangle. night_factor (0 day .. 1 night) scales
    the shine: brighter at night, washed out by day."""
    above_c, below_c = '#CFE8FF', '#4A5A70'
    nf = float(np.clip(night_factor, 0.0, 1.0))

    def XY(az, alt):
        return project(az, alt) if project is not None else (az, alt)

    pos = {}
    for name, (ra_h, dec_d, mag) in STAR_DATA.items():
        try:
            star = ephem.readdb("%s,f,%s,%s,%.2f,2000" % (name, _hms(ra_h), _dms(dec_d), mag))
            star.compute(observer)
            az = get_plot_az(np.degrees(float(star.az)))
            alt = np.degrees(float(star.alt))
            pos[name] = (az, alt, mag)
        except Exception:
            continue
    # Asterism lines first (under the dots). One LineCollection, not a hundred
    # Line2Ds: the segments are independent paths inside it, so they render
    # exactly as the separate plots did -- same order, same per-segment colour --
    # for a twentieth of the artist-building cost. capstyle is set explicitly
    # because Line2D takes its solid caps from rcParams ('projecting') while a
    # Collection defaults to 'butt', and that difference shows on every stub.
    _segs, _cols = [], []
    for cname, (label_star, segs) in CONSTELLATIONS.items():
        for s1, s2 in segs:
            if s1 not in pos or s2 not in pos:
                continue
            a1, y1, _ = pos[s1]; a2, y2, _ = pos[s2]
            up = (y1 > 0) or (y2 > 0)
            lcol = above_c if up else below_c
            if project is not None:
                x1, yy1 = XY(a1, y1); x2, yy2 = XY(a2, y2)
                _segs.append(((x1, yy1), (x2, yy2)))
                _cols.append(mcolors.to_rgba(
                    lcol, (0.55 if up else 0.18) * (0.4 + 0.6 * nf)))
            else:
                _a = mcolors.to_rgba(lcol, 0.55 if up else 0.18)
                for _s in _az_segments(a1, y1, a2, y2):
                    _segs.append(_s)
                    _cols.append(_a)
    if _segs:
        ax.add_collection(LineCollection(
            _segs, colors=_cols, linewidths=1.0, zorder=1.5,
            capstyle='projecting'), autolim=False)
    # Star dots (+ bloom). Brighter stars are bigger, more opaque, and bloom in
    # their own spectral colour; the whole field strengthens at night.
    # Same again for the dots: one scatter carrying per-star size and colour
    # instead of a PathCollection each. The glow sprites stay individual -- they
    # are images, and only the few stars brighter than glow_cut get one.
    glow_cut = 2.0 + 0.8 * nf
    _sx, _sy, _ss, _sc = [], [], [], []
    for name, (az, alt, mag) in pos.items():
        up = alt > 0
        px, py = XY(az, alt)
        scol = star_color(name, mag) if up else below_c
        if enable_glow and up and mag < glow_cut:
            gs = _star_marker_size(mag)
            add_glow_sprite(ax, px, py, scol,
                            dia_pts=4.6 * np.sqrt(gs) + 6.0,
                            alpha=0.20 + 0.50 * nf, zorder=1.6)
        _sx.append(px); _sy.append(py); _ss.append(_star_marker_size(mag))
        _sc.append(mcolors.to_rgba(
            scol, star_alpha(mag, nf) if up else 0.05 + 0.20 * nf))
    if _sx:
        ax.scatter(_sx, _sy, s=_ss, facecolors=_sc, edgecolors='none', zorder=1.7)
    # Constellation labels at the brightest star, only if it's well up.
    for cname, (label_star, segs) in CONSTELLATIONS.items():
        if label_star in pos and pos[label_star][1] > 3:
            az, alt, _ = pos[label_star]
            px, py = XY(az, alt)
            dy = 0.02 if project is not None else 2.0
            ax.text(px, py + dy, cname, color=GLASS_ACCENT,
                    fontsize=6.2 if project is not None else 7, ha='center',
                    va='bottom', alpha=0.5 + 0.4 * nf, zorder=1.8,
                    path_effects=TEXT_OUTLINE)

def draw_ecliptic(ax, observer, get_plot_az, project=None, color='#E7C66B'):
    """Faint dashed great circle of the ecliptic -- the highway the Sun, Moon
    and planets all ride along -- for the current time & place. Rectangle by
    default; pass project=(az,alt)->(x,y) for the polar dome."""
    pts = []
    for i in range(0, 361, 2):
        try:
            ec = ephem.Ecliptic(np.radians(i), 0.0, epoch=observer.date)
            eq = ephem.Equatorial(ec, epoch=observer.date)
            b = ephem.FixedBody()
            b._ra, b._dec, b._epoch = eq.ra, eq.dec, observer.date
            b.compute(observer)
            pts.append((get_plot_az(np.degrees(float(b.az))),
                        np.degrees(float(b.alt))))
        except Exception:
            pts.append(None)
    # 180 two-point dashes, in one artist. They stay SEPARATE paths inside the
    # collection, so each restarts the dash pattern exactly as its own plot call
    # did -- batching them into a single polyline instead would run one
    # continuous pattern along the curve and look different.
    _segs = []
    last = None
    for p in pts + [None]:
        if p is None:
            last = None
            continue
        if last is not None:
            a1, y1 = last
            a2, y2 = p
            if project is not None:
                x1, yy1 = project(a1, y1)
                x2, yy2 = project(a2, y2)
                _segs.append(((x1, yy1), (x2, yy2)))
            elif abs(a1 - a2) <= 180.0:      # skip the 0/360 seam segment
                _segs.append(((a1, y1), (a2, y2)))
        last = p
    if _segs:
        ax.add_collection(LineCollection(
            _segs, colors=[mcolors.to_rgba(color, 0.42)], linewidths=1.1,
            linestyles=[(0, (5, 4))], zorder=1.45, capstyle='butt'),
            autolim=False)
    # Label at the ecliptic's highest visible point.
    up = [(a, al) for q in pts if q is not None for (a, al) in [q] if al > 8]
    if up:
        a, al = max(up, key=lambda t: t[1])
        lx, ly = (project(a, al) if project is not None else (a, al))
        dy = 0.02 if project is not None else 2.2
        ax.text(lx, ly + dy, 'Ecliptic', color=color, fontsize=7,
                ha='center', va='bottom', alpha=0.7, zorder=1.46,
                path_effects=TEXT_OUTLINE)


def plot_body_orbit_topdown(body, observer, ax, color, orbit_points=500):
    current_date = observer.date
    period_years = ORBITAL_PERIODS.get(body.name, 100.0)

    # Preferred path: track sampled through ephem so the dot lands on it.
    track = _orbit_track_hlonlatr(body, observer, max(orbit_points, 720))
    if track is not None:
        hlon, hlat, r3 = track
        _draw_orbit_runs_polar(ax, hlon, r3, hlat > 0, color)
        observer.date = current_date
        return

    # --- Fallback: time-sampled propagation (only when no elements are available) ---
    # Tightened overlap multiplier to 1.01 to close loops without messy crossing
    period_days = (period_years * 365.25) * 1.01 
    
    if period_years > 1000: 
        perihelion_jd = 2460987.9852
        perihelion_date = ephem.Date(perihelion_jd - 2415020.0)
        arc_days = 200 * 365.25 
        start_date = perihelion_date - arc_days
        end_date = perihelion_date + arc_days
    else:
        start_date = current_date - period_days
        end_date = current_date
        
    orbit_dates = [ephem.Date(d) for d in np.linspace(start_date, end_date, orbit_points)]
    
    orbit_segments = []
    current_segment = []
    current_linestyle = None
    
    for date in orbit_dates:
        obs_temp = observer.copy()
        obs_temp.date = date
        body.compute(obs_temp)
        
        theta = body.hlon
        r = body.sun_distance
        hlat = body.hlat 
            
        linestyle = '-' if hlat > 0 else '--'
        
        if current_linestyle and linestyle != current_linestyle:
            orbit_segments.append((current_segment, current_linestyle))
            current_segment = [current_segment[-1]] 
            current_linestyle = linestyle
        
        if not current_segment:
            current_linestyle = linestyle
            
        current_segment.append((theta, r))
    
    if current_segment:
        orbit_segments.append((current_segment, current_linestyle))
        
    for segment, linestyle in orbit_segments:
        if len(segment) < 2:
            continue
        thetas, rs = zip(*segment)
        ax.plot(thetas, rs, color=color, lw=1.5, linestyle=linestyle, zorder=2, alpha=0.8)
        
    observer.date = current_date

def plot_body_orbit_sideon(body, observer, ax, color, orbit_points=500):
    current_date = observer.date
    period_years = ORBITAL_PERIODS.get(body.name, 100.0)

    # Preferred path: track sampled through ephem, projected the same way the
    # dots are: x = r*cos(hlon), y = r*sin(hlat).
    track = _orbit_track_hlonlatr(body, observer, max(orbit_points, 720))
    if track is not None:
        hlon, hlat, r3 = track
        ax.plot(r3 * np.cos(hlon), r3 * np.sin(hlat), color=color, lw=1.5, zorder=2, alpha=0.8)
        observer.date = current_date
        return

    # --- Fallback: time-sampled propagation (only when no elements are available) ---
    # Tightened overlap multiplier to 1.01
    period_days = (period_years * 365.25) * 1.01
    
    if period_years > 1000:
        perihelion_jd = 2460987.9852
        perihelion_date = ephem.Date(perihelion_jd - 2415020.0)
        arc_days = 200 * 365.25
        start_date = perihelion_date - arc_days
        end_date = perihelion_date + arc_days
    else:
        start_date = current_date - period_days
        end_date = current_date
        
    orbit_dates = [ephem.Date(d) for d in np.linspace(start_date, end_date, orbit_points)]
    orbit_points_xy = []
    
    for date in orbit_dates:
        obs_temp = observer.copy()
        obs_temp.date = date
        body.compute(obs_temp)
        
        r = body.sun_distance
        hlon = body.hlon
        hlat = body.hlat
        
        x = r * np.cos(hlon)
        y = r * np.sin(hlat)
        
        orbit_points_xy.append((x, y))
    
    if len(orbit_points_xy) > 1:
        xs, ys = zip(*orbit_points_xy)
        ax.plot(xs, ys, color=color, lw=1.5, zorder=2, alpha=0.8)
        
    observer.date = current_date

# --- Diurnal Coordinate Generator ---
def generate_path_segments(body, times, base_obs, is_southern, freeze_time=None):
    """
    Robust generator for celestial paths using Local Sidereal Time longitude shifting.
    This entirely freezes the object's orbital motion to produce a visually 
    flawless, 100% closed diurnal circle, eliminating spiral disconnects/overlaps.
    """
    segments = []
    current_segment = []
    current_linestyle = None
    
    obs_temp = base_obs.copy()
    base_lon = float(base_obs.lon)
    
    if freeze_time:
        obs_temp.date = ephem.Date(freeze_time)
        frozen_lst = float(obs_temp.sidereal_time())

    for t in times:
        if freeze_time:
            obs_temp.date = ephem.Date(t)
            obs_temp.lon = base_lon
            target_lst = float(obs_temp.sidereal_time())
            
            # Reset time to lock orbital motion, but adjust longitude to 
            # mimic Earth's sidereal rotation for the specific hour.
            obs_temp.date = ephem.Date(freeze_time)
            obs_temp.lon = target_lst - frozen_lst + base_lon
        else:
            obs_temp.date = ephem.Date(t)
            
        body.compute(obs_temp)
        az = np.degrees(body.az)
        if is_southern:
            az = (-az + 180) % 360
        else:
            az = az % 360
        alt = np.degrees(body.alt)
        ls = '-' if alt >= 0 else '--'

        if not current_segment:
            current_linestyle = ls
            current_segment.append((az, alt))
            continue

        prev_az, prev_alt = current_segment[-1]
        
        diff_az = az - prev_az
        is_wrap = abs(diff_az) > 180
        is_cross = (prev_alt * alt <= 0) and (prev_alt != alt)

        if is_wrap:
            segments.append((current_segment, current_linestyle))
            current_linestyle = ls
            current_segment = [(az, alt)]
        elif is_cross:
            frac = -prev_alt / (alt - prev_alt)
            interp_az = prev_az + frac * diff_az
            interp_alt = 0.0
            
            current_segment.append((interp_az, interp_alt))
            segments.append((current_segment, current_linestyle))
            
            current_linestyle = ls
            current_segment = [(interp_az, interp_alt), (az, alt)]
        else:
            current_segment.append((az, alt))
            
    if current_segment:
        segments.append((current_segment, current_linestyle))
        
    return segments

def get_diurnal_az_alt(body, target_time, base_obs, freeze_time, is_southern):
    """Retrieves locked-declination Az/Alt to ensure labels snap perfectly to the diurnal line."""
    obs_t = base_obs.copy()
    base_lon = float(base_obs.lon)
    
    obs_t.date = ephem.Date(freeze_time)
    frozen_lst = float(obs_t.sidereal_time())
    
    obs_t.date = ephem.Date(target_time)
    obs_t.lon = base_lon
    target_lst = float(obs_t.sidereal_time())
    
    obs_t.date = ephem.Date(freeze_time)
    obs_t.lon = target_lst - frozen_lst + base_lon
    
    body.compute(obs_t)
    az_deg = np.degrees(body.az)
    if is_southern:
        az_deg = (-az_deg + 180) % 360
    else:
        az_deg = az_deg % 360
    return az_deg, np.degrees(body.alt)

def resolve_location(location):
    """`(lat, lon, label, file_slug)` for an ICAO code or a "lat/lon" pair.

    Module level because the live sky view resolves the same box the poster
    does: one place decides what "KATL" and "34.1/-84.8" mean, so the two can
    never disagree about where the user is standing.
    """
    if '/' in location:
        lat, lon = map(float, location.split('/'))
        lat, lon = round(lat, 4), round(lon, 4)
        return lat, lon, f"Lat: {lat}, Lon: {lon}", \
            f"{lat}_{lon}".replace('-', 'M').replace('.', 'p')
    airports = airportsdata.load('icao')
    airport = airports.get(location.upper())
    if not airport:
        raise ValueError(f"Airport ICAO code '{location.upper()}' not found.")
    lat, lon = round(airport['lat'], 4), round(airport['lon'], 4)
    return lat, lon, f"{location.upper()} ({airport.get('name', 'N/A')})", \
        location.upper()


def local_when(lat, lon, date_str=None, time_str=None):
    """The Date and Time boxes as an aware datetime on the LOCATION'S OWN
    clock. Returns (local_time, tzinfo, tz_name).

    Empty boxes mean now. A date with no time keeps the current time of day
    and a time with no date keeps today, which is what somebody who filled
    in one of the two boxes meant by leaving the other alone.

    Localized against the REQUESTED date, so the offset and any daylight
    saving are that date's rather than today's -- a July time asked for in
    January is otherwise an hour out, and on the two changeover weekends it
    is an hour out in the interesting direction.

    LOCAL and not UTC: this is the sky over one spot, and "14:00" typed
    against Sydney means two in the afternoon there. generate_sun_map is the
    deliberate exception -- it reads the same two boxes as UTC, because a
    map of the whole planet has no local anything to be in.

    It lives here rather than inside generate_astro_plot because TWO
    products now read those two boxes -- the poster and fb_space_sky's
    browser sky -- and a date one accepts and the other refuses is the kind
    of difference nobody can see until it bites.
    """
    tf = TimezoneFinder()
    timezone_str = tf.timezone_at(lng=lon, lat=lat)
    if not timezone_str:
        raise ValueError("Could not determine timezone for the given coordinates.")

    timezone = pytz.timezone(timezone_str)
    now_local_base = datetime.now(timezone)

    # Start from "now", then override the date and/or time if supplied.
    year, month, day = now_local_base.year, now_local_base.month, now_local_base.day
    hour, minute = now_local_base.hour, now_local_base.minute

    if date_str:
        ds = str(date_str).strip()
        ym = re.match(r'^(\d{4})(\d{2})(\d{2})$', ds)                 # YYYYMMDD (e.g. 20260628)
        md = re.match(r'^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$', ds)   # MM/DD/YYYY (also accepted)
        if ym:
            year, month, day = int(ym.group(1)), int(ym.group(2)), int(ym.group(3))
        elif md:
            month, day, year = int(md.group(1)), int(md.group(2)), int(md.group(3))
            if year < 100:                 # allow 2-digit years -> 20xx
                year += 2000
        else:
            raise ValueError("Date must be in 'YYYYMMDD' format (e.g., '20260628').")

    if time_str:
        tm = re.match(r'^([01]?[0-9]|2[0-3]):([0-5][0-9])$', str(time_str).strip())
        if not tm:
            raise ValueError("Time must be in 'HH:MM' format (e.g., '14:30').")
        hour, minute = int(tm.group(1)), int(tm.group(2))

    if date_str or time_str:
        # Build the requested wall-clock time and localize it, so the UTC
        # offset / DST is correct for THAT date rather than today's.
        try:
            naive_dt = datetime(year, month, day, hour, minute, 0, 0)
        except ValueError as e:
            raise ValueError(f"Invalid date/time ({e}).")
        local_time = timezone.localize(naive_dt)
    else:
        local_time = now_local_base
    return local_time, timezone, timezone_str


def generate_astro_plot(location: str, time_str: str = None, date_str: str = None,
                        also_polar: bool = None, interactive: bool = False,
                        light: bool = False):
    try:
        global LIGHT_PRINT
        LIGHT_PRINT = bool(light)
        if also_polar is None:
            also_polar = POLAR_IMAGE
        logging.info(f"🛰️ Generating astronomical data for {location}...")
        
        lat, lon, location_str, loc_file_slug = resolve_location(location)
        
        local_time, timezone, timezone_str = local_when(lat, lon,
                                                        date_str, time_str)

        now_utc = local_time.astimezone(pytz.utc)

        start_of_day_local = local_time.replace(hour=0, minute=0, second=0, microsecond=0)
        start_of_day_utc = start_of_day_local.astimezone(pytz.utc)
        noon_local = local_time.replace(hour=12, minute=0, second=0, microsecond=0)
        noon_utc = noon_local.astimezone(pytz.utc)
        
        obs = ephem.Observer()
        obs.lat, obs.lon = str(lat), str(lon)
        obs.elevation = 0
       
        if POLAR_SKY:
            # The dome is square (equal aspect), so it can only grow as tall as
            # the top row. Give that row a tall, near-square allotment and a
            # taller figure so the dome fills most of the width instead of
            # floating small in a wide, short strip. Everything below keeps its
            # original size (only the figure height and row-0 ratio change).
            fig = plt.figure(figsize=(30, 54))
            _mL, _mR, _mT, _mB = 0.125, 0.90, 0.88, 0.11
            _hdr_by = 0.905
            gs = GridSpec(5, 3,
                          height_ratios=[6.5, 2, 2, 0.3, 0.8],
                          width_ratios=[1, 1, 1],
                          left=_mL, right=_mR, top=_mT, bottom=_mB,
                          hspace=0.3, wspace=0.3)
            # Row map: the dome carries its own legend inside the circle, so
            # there is no sky-legend strip in this layout.
            (_R_SKY, _R_SKYLEG, _R_TOP,
             _R_SIDE, _R_LEG, _R_TXT) = 0, None, 1, 2, 3, 4
        else:
            # Tight outer margins + small row/col gaps so the sky strip and the
            # six solar-system panels fill the poster instead of floating small
            # in wide dark borders. Graph rows (1,2) grow relative to the sky
            # strip; the header bar is realigned to _mL/_mR below.
            # Six rows: sky strip, its own full-width legend strip, the two
            # solar-system panel rows, the panel legends, and the data band.
            # The figure is tall enough that the two added bands (row 1 and the
            # roomier data row) come out of new canvas rather than out of the
            # panels -- the row unit stays ~3.2 in, as it was at 5 rows / 36 in.
            fig = plt.figure(figsize=(30, 40.5))
            # Header rides near the top and the content band starts just under it
            # (top=0.925) so there's no dead strip above the title; a real bottom
            # margin (0.05) keeps the data box from spilling off the background.
            _mL, _mR, _mT, _mB = 0.045, 0.965, 0.925, 0.033
            _hdr_by = 0.95
            gs = GridSpec(6, 3,
                          height_ratios=[2.3, 0.42, 2.4, 2.4, 0.32, 1.5],
                          width_ratios=[1, 1, 1],
                          left=_mL, right=_mR, top=_mT, bottom=_mB,
                          hspace=0.26, wspace=0.10)
            (_R_SKY, _R_SKYLEG, _R_TOP,
             _R_SIDE, _R_LEG, _R_TXT) = 0, 1, 2, 3, 4, 5
        fig.set_facecolor(FIG_BG_COLOR)
        # Page identity for the GUI's interactive viewer (see render_interactive).
        # The location already rides in the figure header and the job title, so
        # the label says which page this is, not where it is.
        fig._fb_page_title = "Sky & Solar System"
        fig._fb_page_order = 0
        
        ax1 = fig.add_subplot(gs[_R_SKY, :])
        ax1.set_facecolor(AXES_BG_COLOR)
        
        day_colors = ['#383838', AXES_BG_COLOR]
        for i in range(0, 9): 
            alt_start = i * 10
            alt_end = (i + 1) * 10
            color = day_colors[i % 2]
            ax1.axhspan(alt_start, alt_end, color=color, alpha=0.3, zorder=0)
        
        sun, moon = ephem.Sun(), ephem.Moon()
        obs.date = ephem.Date(noon_utc)
       
        # At high latitudes a given horizon depth may never be crossed on this
        # date -- midnight sun / polar night at 0 deg, or a twilight tier that
        # never arrives (e.g. London in July never gets darker than -18 deg).
        # PyEphem signals that with AlwaysUpError / NeverUpError; catch it per
        # event so the missing tier becomes a note in the info panel instead
        # of killing the whole plot. Returns a local datetime, or the note
        # string to print in its place.
        def _sun_cross(fn_name, horizon_deg, use_center=True):
            obs.horizon = str(horizon_deg)
            try:
                ev = getattr(obs, fn_name)(sun, use_center=use_center)
                return ephem_to_utc_datetime(ev).astimezone(timezone)
            except ephem.AlwaysUpError:
                return ("None (midnight sun)" if horizon_deg == 0
                        else f"None (sun never sinks below {horizon_deg}°)")
            except ephem.NeverUpError:
                return ("None (polar night)" if horizon_deg == 0
                        else f"None (sun never climbs above {horizon_deg}°)")

        sunrise = _sun_cross('previous_rising', 0, use_center=False)
        sunset = _sun_cross('next_setting', 0, use_center=False)
        civil_twilight_begin = _sun_cross('previous_rising', -6)
        civil_twilight_end = _sun_cross('next_setting', -6)
        nautical_twilight_begin = _sun_cross('previous_rising', -12)
        nautical_twilight_end = _sun_cross('next_setting', -12)
        astronomical_twilight_begin = _sun_cross('previous_rising', -18)
        astronomical_twilight_end = _sun_cross('next_setting', -18)

        # The rise/set/twilight times above were computed with PyEphem's default
        # refraction (pressure ~1010 mbar) so they match the conventional almanac.
        # From here on we place the Sun/Moon GLYPHS, sample their day paths, and
        # run the eclipse test -- and for ALL of that we switch refraction OFF.
        #
        # Why: ephem's apparent (refracted) altitude is steeply non-linear at and
        # below the horizon. Refraction leaves azimuth untouched but lifts the
        # altitude, and the lift shrinks fast as a body sinks -- so the *apparent*
        # descent isn't smooth near the horizon. With the Sun and Moon at slightly
        # different altitudes they get slightly different lift, which makes their
        # altitude GAP lurch from one minute to the next (e.g. 0.5 deg -> 1.0 deg
        # in two minutes at sunset). detect_eclipses keys off exactly that gap
        # (moon_alt - sun_alt), so the jitter made the eclipse bite flip on and
        # off and the Moon appear to "teleport" between adjacent times. Geometric
        # (airless) altitudes descend smoothly, so the conjunction and the eclipse
        # bite grow and shrink continuously instead of snapping. The ~0.5 deg
        # horizon lift we give up is negligible for these big symbolic glyphs.
        obs.pressure = 0

        obs.horizon = '0'
        obs.date = ephem.Date(now_utc)
        moon.compute(obs)
        moon_phase = moon.phase
        m_next = ephem.next_new_moon(obs.date)
        m_prev = ephem.previous_new_moon(obs.date)
        
        moon_is_waning = (obs.date - m_prev) > ((m_next - m_prev) / 2)
        moon_phase_text = f"Moon Phase: {moon_phase:.1f}% illuminated{' (Waning)' if moon_is_waning else ' (Waxing)'}"
        
        # --- FIXED MOON GAP & OVERLAP: DIURNAL CIRCLES ---
        # Returning duration down to exactly 24 hours (289 steps). 
        # Using the LST-Shifting generator to draw perfect loop tracks.
        times = [start_of_day_utc + timedelta(minutes=5 * i) for i in range(289)]
        is_southern = lat < 0

        def get_plot_az(az_deg):
            if is_southern: return (-az_deg + 180) % 360
            else: return az_deg % 360

        # --- Eclipse geometry FIRST (it's cheap): the hour chips and
        #     culmination stamps drawn below need to know whether -- and
        #     where -- an eclipsed glyph sits on the chart, so they can keep
        #     off the corona / blood Moon. obs.date is already now_utc with
        #     pressure=0 here, matching the glyph placement further down.
        #     Fully guarded: worst case, no eclipse is drawn. ---
        sun.compute(obs)                          # moon computed just above
        try:
            eclipse_solar, eclipse_solar_frac, eclipse_lunar = detect_eclipses(
                sun, moon, get_plot_az(np.degrees(sun.az)), np.degrees(sun.alt),
                get_plot_az(np.degrees(moon.az)), np.degrees(moon.alt))
        except Exception:
            eclipse_solar, eclipse_solar_frac, eclipse_lunar = None, 0.0, None

        _ecl_glyph_pos = None
        if eclipse_solar is not None:
            _ecl_glyph_pos = (get_plot_az(np.degrees(sun.az)),
                              np.degrees(sun.alt))
        elif eclipse_lunar is not None:
            _ecl_glyph_pos = (get_plot_az(np.degrees(moon.az)),
                              np.degrees(moon.alt))

        def _near_eclipse_glyph(az_plot, alt_deg, pad=1.0):
            """True when (az, alt) would land on the active eclipsed glyph
            (disc + corona reach). The box is wider in azimuth than altitude
            because the panel squashes altitude ~2:1 on screen. Everything
            decorative (hour chips, stamps, labels) stays out of it; with no
            eclipse it always returns False and the chart is unchanged."""
            if _ecl_glyph_pos is None:
                return False
            daz = abs((az_plot - _ecl_glyph_pos[0] + 180.0) % 360.0 - 180.0)
            return (daz < GLYPH_ALT_RADIUS_DEG * 1.72 * pad
                    and abs(alt_deg - _ecl_glyph_pos[1]) < GLYPH_ALT_RADIUS_DEG * pad)

        # Shared eclipse-callout content -- (text, edge colour) or None --
        # consumed by BOTH the rectangle panel and the polar dome, so the two
        # can never disagree about what the eclipse is. Anchored at
        # _ecl_glyph_pos; each panel does its own above/below placement.
        _ecl_callout = None
        try:
            if eclipse_solar is not None:
                _esep = float(np.hypot(eclipse_solar['ox'], eclipse_solar['oy']))
                _erm = float(eclipse_solar['rm'])
                if eclipse_solar.get('total'):
                    _ecl_callout = ('TOTAL SOLAR ECLIPSE — totality', '#FFD700')
                elif _esep + _erm <= 1.0:
                    _ecl_callout = ('ANNULAR SOLAR ECLIPSE — ring of fire',
                                    '#FFD700')
                else:
                    _ecl_callout = ('PARTIAL SOLAR ECLIPSE — mag '
                                    f'{float(eclipse_solar_frac):.2f}',
                                    '#FFD700')
            elif eclipse_lunar is not None:
                _usep = float(np.hypot(eclipse_lunar['ox'], eclipse_lunar['oy']))
                _umag = (float(eclipse_lunar['ur']) + 1.0 - _usep) / 2.0
                if eclipse_lunar.get('total'):
                    _ecl_callout = ('TOTAL LUNAR ECLIPSE — Moon in umbra',
                                    '#FF9E7A')
                else:
                    _ecl_callout = ('PARTIAL LUNAR ECLIPSE — umbral mag '
                                    f'{_umag:.2f}', '#FF9E7A')
        except Exception:
            _ecl_callout = None

        sun_segments = generate_path_segments(sun, times, obs, is_southern, freeze_time=now_utc)
        for segment, linestyle in sun_segments:
            if len(segment) < 2: continue
            azimuths, altitudes = zip(*segment)
            ax1.plot(azimuths, altitudes, color='#FFD700', lw=3, linestyle=linestyle, path_effects=TEXT_OUTLINE, zorder=2)
            
        moon_segments = generate_path_segments(moon, times, obs, is_southern, freeze_time=now_utc)
        for segment, linestyle in moon_segments:
            if len(segment) < 2: continue
            azimuths, altitudes = zip(*segment)
            ax1.plot(azimuths, altitudes, color='white', lw=3, linestyle=linestyle, path_effects=TEXT_OUTLINE, zorder=2)

        for i in range(8):
            hour_to_plot = i * 3
            time_for_label_local = start_of_day_local + timedelta(hours=hour_to_plot)
            time_for_label_utc = time_for_label_local.astimezone(pytz.utc)
            
            # Pull Az/Alt from the frozen diurnal function so labels snap perfectly to the track
            az, alt = get_diurnal_az_alt(sun, time_for_label_utc, obs, now_utc, is_southern)
            label_str = time_for_label_local.strftime('%H:%M')

            # During an eclipse the glyph owns its patch of sky: an hour chip
            # that would land on the corona / blood Moon is simply dropped.
            if not _near_eclipse_glyph(az, alt + 1.5):
                ax1.text(az, alt + 1.5, label_str, fontsize=9, ha='center', va='bottom',
                         color='white', weight='bold',
                         bbox=dict(boxstyle='round,pad=0.2', fc=GLASS_FILL, ec=GLASS_ACCENT, alpha=0.85),
                         zorder=5, path_effects=TEXT_OUTLINE)

            # Same clock label on the MOON path -- pale-blue edge and hung below
            # the track so the Sun's and Moon's hour stamps stay legible.
            maz, malt = get_diurnal_az_alt(moon, time_for_label_utc, obs, now_utc, is_southern)
            if not _near_eclipse_glyph(maz, malt - 1.5):
                ax1.text(maz, malt - 1.5, label_str, fontsize=9, ha='center', va='top',
                         color='white', weight='bold',
                         bbox=dict(boxstyle='round,pad=0.2', fc=GLASS_FILL, ec='#CFE8FF', alpha=0.85),
                         zorder=5, path_effects=TEXT_OUTLINE)

        # --- Dynamic "highest point" (culmination) stamps -----------------
        # The Sun and Moon are highest as they cross the meridian. We scan
        # each drawn path with the same frozen-declination helper the clock
        # labels use -- so the stamp lands exactly on the curve -- find the
        # apex, and label that local time. This is latitude-correct (due
        # south here, due north in the Southern Hemisphere) rather than
        # assuming azimuth 180 deg.
        def _stamp_high_point(body, edge_color, prefix, dy, va):
            best_alt, best_az, best_local = -1.0e9, 0.0, None
            for _mins in range(0, 24 * 60):
                t_local = start_of_day_local + timedelta(minutes=_mins)
                az_h, alt_h = get_diurnal_az_alt(
                    body, t_local.astimezone(pytz.utc), obs, now_utc, is_southern)
                if alt_h > best_alt:
                    best_alt, best_az, best_local = alt_h, az_h, t_local
            if best_local is None:
                return
            # An eclipse at/near culmination (Dallas 2024: totality 14 min
            # after solar noon) parks this stamp under the corona -- skip it.
            if _near_eclipse_glyph(best_az, best_alt):
                return
            ax1.scatter(best_az, best_alt, s=90, color=edge_color,
                        edgecolors='white', marker='^', zorder=6)
            _htxt = f"{prefix} {best_local.strftime('%H:%M')}"
            ax1.text(best_az, best_alt + dy, _htxt,
                     fontsize=9, ha='center', va=va, color='white', weight='bold',
                     bbox=dict(boxstyle='round,pad=0.2', fc=GLASS_FILL,
                               ec=edge_color, alpha=0.9),
                     zorder=6, path_effects=TEXT_OUTLINE)
            # Words cyan, numbers white, inside ONE chip: see _mask_digits.
            ax1.text(best_az, best_alt + dy, _mask_digits(_htxt),
                     fontsize=9, ha='center', va=va, color=GLASS_ACCENT,
                     weight='bold', zorder=6.05, path_effects=TEXT_OUTLINE)

        _stamp_high_point(sun, '#FFD700', 'Sun high', dy=2.5, va='bottom')
        _stamp_high_point(moon, '#FFFFFF', 'Moon high', dy=-2.5, va='top')

        obs.date = ephem.Date(now_utc)
        sun.compute(obs)
        moon.compute(obs)

        current_sun_az_deg = np.degrees(sun.az)
        current_sun_az = get_plot_az(current_sun_az_deg)
        current_sun_alt = np.degrees(sun.alt)
        # Tie the outer figure background to the twilight stage (or light/print).
        try:
            fig.set_facecolor(twilight_figure_bg(current_sun_alt))
        except Exception:
            pass
        current_moon_az_deg = np.degrees(moon.az)
        current_moon_az = get_plot_az(current_moon_az_deg)
        current_moon_alt = np.degrees(moon.alt)

        # (Eclipse geometry -- eclipse_solar / eclipse_solar_frac /
        #  eclipse_lunar -- was computed further up, before the hour chips,
        #  from the same now_utc pressure=0 observer state. It drives the
        #  Sun/Moon glyphs and the sky tint below.)

        # High-accuracy Apophis state from JPL Horizons (fully perturbed); used
        # for every Apophis marker and the flyby inset. Returns None offline or
        # if astroquery is missing, in which case the two-body model is used.
        try:
            apophis_hz = apophis_horizons(now_utc, lat=lat, lon=lon)
        except Exception:
            apophis_hz = None
        if apophis_hz and ('hlon' in apophis_hz):
            logging.info("Apophis marker: Horizons-corrected position in use.")
        else:
            logging.info("Apophis marker: two-body model in use "
                         "(Horizons unavailable -- see warning above).")

        # --- "Bright & shiny" gating: a body glows only when it's up. ---
        sun_up = current_sun_alt > 0
        moon_up = current_moon_alt > 0
        if GLOW_REQUIRE_ALL_UP:
            both_up = sun_up and moon_up
            glow_sun = glow_moon = glow_stars = both_up
        else:
            glow_sun, glow_moon, glow_stars = sun_up, moon_up, True

        # --- Sun glare: a near-new Moon sitting close to the Sun is lost in its
        #     glare. Because the glyphs are large symbolic discs, such a Moon
        #     would otherwise be painted right over the Sun and masquerade as an
        #     eclipse (e.g. any new moon, like 2029-04-13). Fade the Moon by its
        #     elongation from the Sun while the Sun is up, so it simply isn't
        #     drawn when it would be invisible in real life. (A genuine eclipse
        #     is handled separately by detect_eclipses and is unaffected.) ---
        try:
            _sa, _ma = np.radians(current_sun_alt), np.radians(current_moon_alt)
            _daz = np.radians(current_moon_az_deg - current_sun_az_deg)
            _cos = (np.sin(_sa) * np.sin(_ma) +
                    np.cos(_sa) * np.cos(_ma) * np.cos(_daz))
            elong_deg = float(np.degrees(np.arccos(np.clip(_cos, -1.0, 1.0))))
        except Exception:
            elong_deg = 180.0
        glare_vis = _smoothstep(7.0, 15.0, elong_deg)         # 0 next to Sun -> 1 clear
        sun_glare = _smoothstep(-6.0, 1.0, current_sun_alt)   # real glare only while Sun is up
        moon_glare_fade = 1.0 - sun_glare * (1.0 - glare_vis)
        # A Moon sitting almost on top of the Sun glyph paints a dark disc over
        # it and reads as a fake eclipse. The sun_glare term above only thins it
        # while the Sun is genuinely up, so at dusk (Sun just set, new Moon a
        # degree away) the old disc still came through dark. So, INDEPENDENTLY of
        # the Sun's altitude, cap the Moon's alpha by elongation: it drops to a
        # faint disc right next to the Sun and returns to solid once it pulls a
        # glyph-width clear. It floors low rather than vanishing, so the
        # conjunction stays faintly marked instead of masquerading as an eclipse.
        # (A real eclipse is the silhouette bite from detect_eclipses and is
        # unaffected -- this path is skipped entirely when eclipse_solar is set.)
        conj_alpha_cap = 0.16 + 0.84 * _smoothstep(3.0, 14.0, elong_deg)
        moon_glare_fade = min(moon_glare_fade, conj_alpha_cap)

        # True-to-life glyph sizes from each body's real angular diameter, so the
        # Moon visibly swells near perigee / shrinks near apogee and the Moon-vs-
        # Sun size is honest (total when the Moon is the larger disc, annular when
        # it is the smaller). Guarded: falls back to the fixed MOON_ZOOM.
        try:
            # The horizon "Moon illusion" enlargement is a perceptual flourish
            # for the everyday product; during an eclipse it balloons the
            # eclipsed disc into a beach ball dominating the frame. A real
            # sunset eclipse looks like a high-sky one, just low (with a
            # reddened corona), so eclipse glyphs render at true symbolic size.
            sun_hfac = (1.0 if eclipse_solar
                        else _horizon_size_factor(current_sun_alt))
            moon_hfac = (1.0 if (eclipse_solar or eclipse_lunar)
                         else _horizon_size_factor(current_moon_alt))
            sun_zoom = _angular_zoom(sun.size) * sun_hfac
            moon_zoom = _angular_zoom(moon.size) * moon_hfac
        except Exception:
            sun_zoom = moon_zoom = MOON_ZOOM
            sun_hfac = moon_hfac = 1.0
        
        ax1.axhspan(-90, -18, color='#000000', alpha=0.6, label='Night', zorder=1)
        ax1.axhspan(-18, -12, color='#0a0a2a', alpha=0.5, label='Astronomical Twilight', zorder=1)
        ax1.axhspan(-12, -6, color='#142b47', alpha=0.5, label='Nautical Twilight', zorder=1)
        ax1.axhspan(-6, 0, color='#234973', alpha=0.5, label='Civil Twilight', zorder=1)

        # Realistic sky above the horizon for the current Sun position
        # (blue day / warm sunrise-sunset / dusk / night). Drawn under the
        # constellations and the Sun & Moon glyphs.
        if SKY_TINT:
            sky_img = make_sky_image(current_sun_alt, current_sun_az,
                                     alpha=SKY_TINT_ALPHA,
                                     eclipse_frac=eclipse_solar_frac,
                                     eclipse_total=bool(eclipse_solar and
                                                        eclipse_solar.get('total')))
            ax1.imshow(sky_img, extent=[0, 360, 0, 90], origin='lower',
                       aspect='auto', interpolation='bilinear', zorder=0.5)

        # Night factor with the eclipse folded in. Totality turns midday into
        # deep twilight and the bright stars and planets genuinely come out
        # (2024-04-08: Venus and Jupiter naked-eye either side of the corona);
        # the last few percent of a deep partial start teasing them in. Gated
        # by the same late-civil-twilight ramp as the sky tint, so an eclipse
        # happening with the Sun below the horizon changes nothing.
        _ecl_gate = _smoothstep(-10.0, -1.0, current_sun_alt)
        if eclipse_solar is not None and eclipse_solar.get('total'):
            _nf_ecl = 0.78 * _ecl_gate
        else:
            _nf_ecl = (0.45 * _smoothstep(0.85, 1.0, float(eclipse_solar_frac))
                       * _ecl_gate)
        night_factor_now = max(night_factor(current_sun_alt), _nf_ecl)

        # Star map snapshot for this location & time (above-horizon bright, below ghosted).
        try:
            draw_constellations(ax1, obs, get_plot_az, enable_glow=glow_stars,
                                night_factor=night_factor_now)
            ax1.plot([], [], color='#CFE8FF', lw=2.5, label='Constellations')
            draw_ecliptic(ax1, obs, get_plot_az)
            ax1.plot([], [], color='#E7C66B', lw=1.4, ls=(0, (5, 4)),
                     label='Ecliptic')
            draw_deep_sky(ax1, obs, get_plot_az,
                          night_factor=night_factor_now,
                          enable_glow=glow_stars)
            ax1.scatter([], [], facecolors='none', edgecolors='#9BE3FF',
                        s=60, label='Deep sky (galaxy/cluster/nebula)')
        except Exception:
            fb_softfail.note_current('constellations')

        # --- Sun: shines on the part that's above the horizon. The glowing
        #     glyph is clipped at the horizon line, so a rising/setting Sun lights
        #     up only its risen part instead of bleeding into the dark below-
        #     horizon band; a faint ghost keeps marking its position once set. ---
        sun_box = OffsetImage(make_sun_image(with_glow=True, eclipse=eclipse_solar,
                                             alt_deg=current_sun_alt),
                              zoom=sun_zoom)
        sun_ab = AnnotationBbox(sun_box, (current_sun_az, current_sun_alt),
                                frameon=False, pad=0.0, xycoords='data',
                                zorder=11, annotation_clip=True)
        ax1.add_artist(sun_ab)
        _clip_glyph_to_horizon(ax1, sun_box, above=True)

        # Half alpha for the below-horizon part while the Sun straddles the
        # horizon (matches the Moon), dropping to a faint ghost once fully set.
        sun_part_up = current_sun_alt > -(GLYPH_ALT_RADIUS_DEG * sun_hfac)
        sun_below_alpha = 0.5 if sun_part_up else 0.30
        sun_ghost = OffsetImage(make_sun_image(with_glow=False, eclipse=eclipse_solar,
                                               alt_deg=current_sun_alt),
                                zoom=sun_zoom, alpha=sun_below_alpha)
        sun_ghost_ab = AnnotationBbox(sun_ghost, (current_sun_az, current_sun_alt),
                                      frameon=False, pad=0.0, xycoords='data',
                                      zorder=10, annotation_clip=True)
        ax1.add_artist(sun_ghost_ab)
        _clip_glyph_to_horizon(ax1, sun_ghost, above=False)
        # legend proxy
        ax1.scatter([], [], color='#FFD700', edgecolors='white', s=150,
                    label='Current Sun Position')

        # --- Moon: drawn as its real current phase (waxing/waning) ---
        # In the Southern Hemisphere the phase appears mirrored, so flip
        # the lit side to match what you'd actually see overhead.
        # During a SOLAR eclipse the Moon is the dark disc already biting the
        # Sun glyph, so we skip drawing a second (new) Moon on top of it.
        moon_waning_view = bool(moon_is_waning) ^ bool(is_southern)
        if eclipse_solar is None and moon_glare_fade > 0.02:
            # Same horizon treatment as the Sun: the lit, glowing glyph is
            # clipped to above the horizon (so a rising/setting Moon shines only
            # on its risen part), with a faint ghost below to mark its position.
            # The Moon is drawn at the SAME zorder as the Sun but AFTER it, so a
            # near-Sun Moon sits ON TOP and stays visible -- matching the polar
            # dome. (It used to be tucked below the Sun, which hid it whenever the
            # two overlapped, so the conjunction never showed in this panel.)
            moon_box = OffsetImage(
                make_moon_image(moon_phase / 100.0, moon_waning_view,
                                with_glow=True, eclipse=eclipse_lunar,
                                alt_deg=current_moon_alt),
                zoom=moon_zoom, alpha=moon_glare_fade)
            moon_ab = AnnotationBbox(moon_box, (current_moon_az, current_moon_alt),
                                     frameon=False, pad=0.0, xycoords='data',
                                     zorder=11, annotation_clip=True)
            ax1.add_artist(moon_ab)
            _clip_glyph_to_horizon(ax1, moon_box, above=True)

            # Below-horizon part: shown at FULL opacity while any part of the
            # disc is still above the horizon (so a rising/setting Moon reads as
            # one solid disc, not a faded one), and only dimmed to a faint ghost
            # once the whole disc has set.
            moon_part_up = current_moon_alt > -(GLYPH_ALT_RADIUS_DEG * moon_hfac)
            # Straddling the horizon: show the BELOW-horizon part at half alpha
            # (so the disc fades as it sinks/rises through the line), and only
            # the faint position-ghost once it has fully set.
            below_alpha = (0.5 if moon_part_up else 0.30) * moon_glare_fade
            moon_ghost = OffsetImage(
                make_moon_image(moon_phase / 100.0, moon_waning_view,
                                with_glow=False, eclipse=eclipse_lunar,
                                alt_deg=current_moon_alt),
                zoom=moon_zoom, alpha=below_alpha)
            moon_ghost_ab = AnnotationBbox(moon_ghost, (current_moon_az, current_moon_alt),
                                           frameon=False, pad=0.0, xycoords='data',
                                           zorder=10, annotation_clip=True)
            ax1.add_artist(moon_ghost_ab)
            _clip_glyph_to_horizon(ax1, moon_ghost, above=False)
        # legend proxy (the glyph itself isn't a legend handle)
        ax1.scatter([], [], color='white', edgecolors='white', s=150,
                    label='Current Moon Position')

        # --- Eclipse callout: a poster rendered mid-eclipse should SAY so. ---
        # One compact chip in the hour-chip style, pinned just above the
        # eclipsed glyph (below it when the glyph rides high). Content comes
        # from the shared _ecl_callout built beside the eclipse detection, so
        # this chip and the polar dome's always agree.
        try:
            if _ecl_callout and _ecl_glyph_pos is not None:
                _ecl_txt, _ecl_ec = _ecl_callout
                _ecl_x, _ecl_y = _ecl_glyph_pos
                _eoff = GLYPH_ALT_RADIUS_DEG + 2.2      # pad past the disc
                _above = _ecl_y < 90.0 - (_eoff + 10.5)
                _ecl_dy, _ecl_va = ((_eoff, 'bottom') if _above
                                    else (-_eoff, 'top'))
                ax1.text(_ecl_x, _ecl_y + _ecl_dy, _ecl_txt, fontsize=9.5,
                         ha='center', va=_ecl_va, color='white', weight='bold',
                         bbox=dict(boxstyle='round,pad=0.32', fc=GLASS_FILL,
                                   ec=_ecl_ec, alpha=0.92),
                         zorder=11.6, path_effects=TEXT_OUTLINE)
        except Exception:
            pass

        # --- 99942 Apophis in the sky: a NEO is a fast-moving point of light,
        #     not a disc (its ~340 m size is far below naked-eye resolution),
        #     so it's drawn as a star marker you can watch slide past the Sun
        #     and Moon. Bright above the horizon, ghosted below. (Position is
        #     two-body and drifts near the 2029 flyby -- see APOPHIS notes.) ---
        try:
            apophis_sky = make_apophis()
            apophis_sky.compute(obs)                 # obs.date is now_utc here
            if apophis_hz and ('az' in apophis_hz):
                ap_az = get_plot_az(np.degrees(apophis_hz['az']))
                ap_alt = np.degrees(apophis_hz['alt'])
            else:
                ap_az = get_plot_az(np.degrees(apophis_sky.az))
                ap_alt = np.degrees(apophis_sky.alt)
            ap_up = ap_alt > 0
            ax1.scatter(ap_az, ap_alt, marker='*',
                        s=200 if ap_up else 80,
                        color=APOPHIS_COLOR, edgecolors='white', linewidths=0.8,
                        alpha=1.0 if ap_up else 0.35, zorder=10)
            ax1.text(ap_az, ap_alt + 2.2, 'Apophis', fontsize=8.5, ha='center',
                     va='bottom', weight='bold', color=APOPHIS_COLOR,
                     alpha=1.0 if ap_up else 0.45, zorder=10,
                     path_effects=TEXT_OUTLINE)
            ax1.scatter([], [], marker='*', color=APOPHIS_COLOR,
                        edgecolors='white', s=150, label='Apophis (NEO)')
        except Exception:
            fb_softfail.note_current('Apophis')

        # --- Planets / satellites / Starlink (carried over from the dome) -----
        #     The rectangle already has stars, straddle dimming, sky glow and
        #     eclipse natively; these are the pieces that only lived on the dome.
        # Planets up now (Mercury..Neptune, no Pluto): colour matches the system
        # plots, size grows as the planet nears Earth, soft shine; only when up.
        _pdefs = [('Mercury', ephem.Mercury, '#B0B0B0'),
                  ('Venus', ephem.Venus, '#EEDD82'),
                  ('Mars', ephem.Mars, '#FF6B6B'),
                  ('Jupiter', ephem.Jupiter, '#FFA500'),
                  ('Saturn', ephem.Saturn, '#FFD700'),
                  ('Uranus', ephem.Uranus, '#00FFFF'),
                  ('Neptune', ephem.Neptune, '#4D96FF')]
        _planet_drawn = False
        for _pn, _pcls, _pc in _pdefs:
            try:
                _pl = _pcls(); _pl.compute(obs)            # obs.date is now_utc
                _palt = np.degrees(float(_pl.alt))
                _paz = get_plot_az(np.degrees(float(_pl.az)))
                _psize = planet_marker_size(_pl)           # apparent angular size
                _up = _palt > 0.0
                _a_main = 1.0 if _up else 0.35
                if _up:
                    # Bloom like the Sun/Moon glyphs: smooth image-based
                    # halo in the planet's OWN colour, stronger for bright
                    # planets and at night (same sprite as the star glow).
                    # night_factor_now folds in eclipse darkness, so Venus
                    # and Jupiter light up beside a totality like they do
                    # in real life.
                    _nf_pl = night_factor_now
                    _br = _smoothstep(3.0, -2.5, float(_pl.mag))
                    add_glow_sprite(ax1, _paz, _palt, _pc,
                                    dia_pts=3.6 * np.sqrt(_psize) + 10.0,
                                    alpha=(0.16 + 0.42 * _nf_pl)
                                          * (0.35 + 0.65 * _br),
                                    zorder=7.2)
                # The disc itself: full when up, dimmed/ghosted below the horizon
                # (same look as the Sun & Moon ghosts).
                ax1.scatter([_paz], [_palt], s=_psize * (1.0 if _up else 0.72),
                            color=_pc, edgecolors='white' if _up else '#cfd6e6',
                            linewidths=0.5, alpha=_a_main, zorder=7.6)
                # Label above the marker as usual; if that lands on an
                # eclipsed glyph try below, and if the planet is basically
                # inside the corona (Mercury on 2024-04-08) leave the dot
                # unlabelled rather than stamp text across the eclipse.
                _lby, _lbva = _palt + 2.4, 'bottom'
                if _near_eclipse_glyph(_paz, _lby):
                    _lby, _lbva = _palt - 2.4, 'top'
                if not _near_eclipse_glyph(_paz, _lby):
                    ax1.text(_paz, _lby, _pn, fontsize=8, ha='center',
                             va=_lbva, color=_pc, weight='bold',
                             alpha=1.0 if _up else 0.5, zorder=7.7,
                             path_effects=TEXT_OUTLINE)
                _planet_drawn = True
            except Exception:
                fb_softfail.note_current('markers (astro plot)')
        if _planet_drawn:
            ax1.scatter([], [], color='#EEDD82', edgecolors='white', s=90,
                        label='Planets')
        # Geostationary weather birds: fixed aim points, shown only above horizon.
        _geo_drawn = False
        for _sn, _slon, _sc in GEOSTATIONARY_SATS:
            try:
                _saz, _sel = geostationary_look(lat, lon, _slon)
                if _sel <= 2.0:
                    continue
                _sazp = get_plot_az(_saz)
                ax1.scatter([_sazp], [_sel], marker='s', s=85, color=_sc,
                            edgecolors='black', linewidths=0.6, zorder=7.8,
                            path_effects=TEXT_OUTLINE)
                if not _near_eclipse_glyph(_sazp, _sel - 3.2):
                    ax1.text(_sazp, _sel - 3.2, _sn, fontsize=7.2, ha='center',
                             va='top', color=_sc, weight='bold', zorder=7.9,
                             path_effects=TEXT_OUTLINE)
                _geo_drawn = True
            except Exception:
                fb_softfail.note_current('geostationary satellites')
        if _geo_drawn:
            ax1.scatter([], [], marker='s', color='#3FD0E0', edgecolors='black',
                        s=85, label='Geostationary sats')
        # ISS snapshot (no track): pasted TLE wins, else auto-fetched/cached.
        _iss_tle = get_iss_tle()
        if _iss_tle:
            try:
                _iss = ephem.readtle(*_iss_tle)
                _iss.compute(obs)
                _ialt = np.degrees(float(_iss.alt))
                if _ialt > 0:
                    _iaz = get_plot_az(np.degrees(float(_iss.az)))
                    ax1.scatter([_iaz], [_ialt], marker='P', s=95,
                                color='#FF5DAE', edgecolors='black',
                                linewidths=0.6, zorder=7.8,
                                path_effects=TEXT_OUTLINE, label='ISS')
                    if not _near_eclipse_glyph(_iaz, _ialt - 3.2):
                        ax1.text(_iaz, _ialt - 3.2, 'ISS', fontsize=7.2,
                                 ha='center', va='top', color='#FF5DAE',
                                 weight='bold', zorder=7.9,
                                 path_effects=TEXT_OUTLINE)
            except Exception:
                fb_softfail.note_current('ISS track')
        # Starlink: terminals auto-track, so show the clear-sky aim cone (toward
        # the zenith, tilted toward the equator with latitude) rather than sats.
        # The pale fill only reads right against a LIT sky -- on night skies
        # (and the darkened deep-eclipse sky) it becomes a big oval smudge with
        # a visible rim, and at Dallas-2024 geometry it sat square on the
        # corona. So: fill follows dayness, and the whole marker fades out as
        # a solar eclipse deepens (continuously, so time-lapse steps don't
        # pop), leaving the eclipse to own that patch of sky.
        try:
            from matplotlib.patches import Ellipse as _Ellipse
            from matplotlib.colors import to_rgba as _to_rgba
            _stk_deep = (float(eclipse_solar_frac)
                         * _smoothstep(-10.0, -1.0, current_sun_alt))
            _stk_vis = 1.0 - _smoothstep(0.55, 0.90, _stk_deep)
            _stk_fill = 0.08 * _smoothstep(-8.0, 4.0, current_sun_alt) * _stk_vis
            if _stk_vis > 0.05:
                _stk_az = get_plot_az(180.0 if lat >= 0 else 0.0)
                _stk_alt = 90.0 - min(abs(lat) * 0.6, 55.0)
                ax1.add_patch(_Ellipse((_stk_az, _stk_alt), width=70, height=34,
                                       facecolor=_to_rgba('#9AB7FF', _stk_fill),
                                       edgecolor=_to_rgba('#9AB7FF', 0.85 * _stk_vis),
                                       lw=1.1, ls=(0, (4, 3)),
                                       zorder=1.2))
                ax1.text(_stk_az, _stk_alt + 18.5, 'Starlink aim cone', fontsize=7.5,
                         ha='center', va='bottom', color='#9AB7FF',
                         alpha=0.9 * _stk_vis,
                         zorder=1.3, path_effects=TEXT_OUTLINE)
                ax1.plot([], [], color='#9AB7FF', lw=2, ls=(0, (4, 3)),
                         label='Starlink aim')
        except Exception:
            pass

        ax1.axhline(0, color='white', linestyle='--', lw=1.5, label='Horizon', zorder=3)
        
        ax1.plot([], [], color='#FFD700', lw=3, linestyle='-', label='Sun Path (above horizon)', path_effects=TEXT_OUTLINE)
        ax1.plot([], [], color='#FFD700', lw=3, linestyle='--', label='Sun Path (below horizon)', path_effects=TEXT_OUTLINE)
        ax1.plot([], [], color='white', lw=3, linestyle='-', label='Moon Path (above horizon)', path_effects=TEXT_OUTLINE)
        ax1.plot([], [], color='white', lw=3, linestyle='--', label='Moon Path (below horizon)', path_effects=TEXT_OUTLINE)
        
        obs.date = ephem.Date(start_of_day_utc)
        solar_noon_utc_ephem = obs.next_transit(sun)
        solar_noon_utc = ephem_to_utc_datetime(solar_noon_utc_ephem)
        solar_noon_local = solar_noon_utc.astimezone(timezone)
       
        obs.date = solar_noon_utc_ephem 
        sun.compute(obs)
        solar_noon_alt = np.degrees(sun.alt)
        optimal_angle_tilt_from_horizontal = 90.0 - solar_noon_alt
       
        time_format = '%Y-%m-%d %I:%M %p %Z'
       
        # Compact "currently up" summary of plotted bodies for the data box
        # bottom -- the same kind of info the interactive hover shows, but static.
        _save_date = obs.date
        obs.date = ephem.Date(now_utc)
        _up_planets = []
        for _pn, _pcls in [('Mercury', ephem.Mercury), ('Venus', ephem.Venus),
                           ('Mars', ephem.Mars), ('Jupiter', ephem.Jupiter),
                           ('Saturn', ephem.Saturn), ('Uranus', ephem.Uranus),
                           ('Neptune', ephem.Neptune)]:
            try:
                _p = _pcls(); _p.compute(obs)
                _al = np.degrees(float(_p.alt))
                if _al > 0:
                    _az = get_plot_az(np.degrees(float(_p.az)))
                    _up_planets.append(f"{_pn} {_az:.0f}\u00b0/{_al:.0f}\u00b0")
            except Exception:
                pass
        _up_sats = []
        for _sn, _slon, _sc in GEOSTATIONARY_SATS:
            try:
                _sa, _se = geostationary_look(lat, lon, _slon)
                if _se > 2.0:
                    _up_sats.append(f"{_sn} {get_plot_az(_sa):.0f}\u00b0/{_se:.0f}\u00b0")
            except Exception:
                pass
        obs.date = _save_date

        def _chunk(items, n=3):
            return ["   ".join(items[i:i + n]) for i in range(0, len(items), n)]
        _extra = ""
        if _up_planets:
            _extra += "\n\nPlanets up (Az/Alt):\n" + "\n".join(_chunk(_up_planets, 3))
        if _up_sats:
            # Two birds per line: three-bird regions (Madrid sees GOES-E plus
            # both Meteosats) ran the single line out of the data box.
            _sat_chunks = _chunk(_up_sats, 2)
            _extra += "\nGeo-sats (Az/Alt):  " + ",  ".join(_sat_chunks[:1])
            for _c in _sat_chunks[1:]:
                _extra += ",\n    " + _c

        # _sun_cross yields a datetime, or a "None (...)" note for tiers the
        # Sun never crosses on this date -- print either as-is.
        def _fmt_event(ev):
            return ev.strftime(time_format) if hasattr(ev, 'strftime') else ev

        textstr = (f"Location: {location_str}\n"
                   f"Time: {local_time.strftime(time_format)}\n"
                   f"Sun Az/Alt: {current_sun_az_deg:.1f}° / {current_sun_alt:.1f}°\n"
                   f"Moon Az/Alt: {current_moon_az_deg:.1f}° / {current_moon_alt:.1f}°\n"
                   f"{moon_phase_text}\n\n"
                   f"Sunrise: {_fmt_event(sunrise)}\n"
                   f"Sunset: {_fmt_event(sunset)}\n"
                   f"Solar Noon: {solar_noon_local.strftime(time_format)}\n\n"
                   f"Civil Twilight Begin: {_fmt_event(civil_twilight_begin)}\n"
                   f"Civil Twilight End: {_fmt_event(civil_twilight_end)}\n"
                   f"Nautical Twilight Begin: {_fmt_event(nautical_twilight_begin)}\n"
                   f"Nautical Twilight End: {_fmt_event(nautical_twilight_end)}\n"
                   f"Astronomical Twilight Begin: {_fmt_event(astronomical_twilight_begin)}\n"
                   f"Astronomical Twilight End: {_fmt_event(astronomical_twilight_end)}\n\n"
                   f"Optimal Solar Panel Tilt (from horizontal): {optimal_angle_tilt_from_horizontal:.1f}°{_extra}")
       
        # Raw-coordinate runs already carry the numbers in location_str; only
        # named locations get the parenthesized coords appended.
        _hdr_coords = "" if location_str.startswith("Lat:") else f"  ({lat:.4f}, {lon:.4f})"
        header_title = f"Sun/Moon & Solar System  \u2014  {location_str}{_hdr_coords}"
        draw_glass_astro_header(
            fig,
            header_title,
            f"{local_time.strftime('%b %d %Y %H:%M')} Local Time ({timezone_str})",
            badge_text="FROSTBYTE",
            x0=_mL, width=_mR - _mL, by=_hdr_by,
        )
        ax1.set_xlabel("Azimuth (degrees)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE) 
        ax1.set_ylabel("Altitude (degrees)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE) 
        ax1.set_xlim(0, 360)
        ax1.set_ylim(-90, 90)
        if is_southern:
            ax1.set_xticks([0, 45, 90, 135, 180, 225, 270, 315, 360])
            ax1.set_xticklabels(['S\n180°', 'SE\n135°', 'E\n90°', 'NE\n45°', 'N\n0°', 'NW\n315°', 'W\n270°', 'SW\n225°', 'S\n180°'], fontsize=10)
        else:
            ax1.set_xticks([0, 45, 90, 135, 180, 225, 270, 315, 360])
            ax1.set_xticklabels(['N\n0°', 'NE\n45°', 'E\n90°', 'SE\n135°', 'S\n180°', 'SW\n225°', 'W\n270°', 'NW\n315°', 'N\n360°'], fontsize=10)
        
        for label in ax1.get_xticklabels() + ax1.get_yticklabels():
            label.set_path_effects(TEXT_OUTLINE)

        # --- Sky-map legend -------------------------------------------------
        # Rectangular mode parks it on the poster background in its own strip
        # UNDER the panel, matched to the sky map's exact width, so it stops
        # covering the north-east sky. The dome (POLAR_SKY) keeps the in-panel
        # legend -- it draws its own inside the circle anyway, and ax1.clear()
        # below would drop a figure-level one on the floor.
        if POLAR_SKY:
            leg1 = ax1.legend(fontsize=10, loc='upper right', fancybox=True)
            _frost_legend(leg1)
        else:
            leg1 = None
            _sky_lh, _sky_ll = ax1.get_legend_handles_labels()
            if _sky_lh:
                _leg_cell = gs[_R_SKYLEG, :].get_position(fig)
                _sky_pos = ax1.get_position()
                _sky_leg_fs = 15.0
                # bbox_to_anchor sizes the legend's CONTENT; the frosted frame
                # then grows outward by its boxstyle pad (0.55 * fontsize, in
                # points). Inset the anchor by that pad so the drawn frame lands
                # exactly on the sky map's left and right edges.
                _fw_in, _fh_in = fig.get_size_inches()
                _lpad = 0.55 * _sky_leg_fs / 72.0
                _lpx, _lpy = _lpad / _fw_in, _lpad / _fh_in
                # Three rows of entries, however many that takes -- the strip is
                # as wide as the whole sky map, so columns are never cramped.
                _sky_ncol = max(1, -(-len(_sky_lh) // 3))
                leg1 = fig.legend(_sky_lh, _sky_ll, fontsize=_sky_leg_fs,
                                  ncol=_sky_ncol,
                                  loc='upper left', mode='expand', frameon=True,
                                  fancybox=True, borderaxespad=0.0,
                                  columnspacing=1.6, handlelength=2.4,
                                  labelspacing=0.55,
                                  bbox_to_anchor=(_sky_pos.x0 + _lpx,
                                                  _leg_cell.y1 - _lpy,
                                                  _sky_pos.width - 2 * _lpx, 0.0),
                                  bbox_transform=fig.transFigure)
                _frost_legend(leg1)
                # Now that the strip has a measured height, center it in its row
                # so it clears both the axis label above and the titles below.
                try:
                    fig.draw_without_rendering()
                    _lbb = leg1.get_window_extent().transformed(
                        fig.transFigure.inverted())
                    _ltop = (_leg_cell.y0
                             + max(_leg_cell.height - _lbb.height, 0.0) / 2.0
                             + _lbb.height - _lpy)
                    leg1.set_bbox_to_anchor((_sky_pos.x0 + _lpx, _ltop,
                                             _sky_pos.width - 2 * _lpx, 0.0),
                                            transform=fig.transFigure)
                except Exception:
                    logging.debug("Sky legend centering skipped.", exc_info=True)

        ax1.grid(True, color='#555555', linestyle=':', alpha=0.5, zorder=0)

        # ---- Optional polar "dome" rendering of the top panel ---------------
        # Opt-in via POLAR_SKY (top of file). The rectangular panel is drawn
        # first and simply replaced here, so the rectangle stays the safe
        # default and an instant fallback. Uses the data already computed above
        # (paths, positions, zooms, eclipse state). Fully guarded: if anything
        # fails it logs and leaves the panel as-is. NOTE (v1): constellations
        # are deferred -- draw_constellations is still rectangular-only.
        # Reusable dome renderer: gathers everything the polar panel needs
        # (paths, glyphs + ghosts, stars, planets, satellites, Starlink) and
        # draws it onto whatever axes it's handed -- the top-row axes of the main
        # figure (POLAR_SKY) and/or a standalone full-frame image (also_polar).
        # It closes over the state computed above, so both outputs are identical.
        def _render_polar_dome(_ax, legend_loc="upper right", legend_bbox=None,
                               legend_fontsize=7.0, legend_ncol=1,
                               legend_labelspacing=0.38):
            obs.date = ephem.Date(now_utc)   # planets/stars/ISS at "now"
            _labels = []
            _moon_labels = []
            for _i in range(8):
                _tl = start_of_day_local + timedelta(hours=_i * 3)
                _az, _al = get_diurnal_az_alt(
                    sun, _tl.astimezone(pytz.utc), obs, now_utc, is_southern)
                if not _near_eclipse_glyph(_az, _al):
                    _labels.append((_az, _al, _tl.strftime('%H:%M')))
                _maz, _mal = get_diurnal_az_alt(
                    moon, _tl.astimezone(pytz.utc), obs, now_utc, is_southern)
                if not _near_eclipse_glyph(_maz, _mal):
                    _moon_labels.append((_maz, _mal, _tl.strftime('%H:%M')))
            _highs = []
            for _body, _col, _pre in [(sun, '#FFD700', 'Sun high'),
                                      (moon, '#FFFFFF', 'Moon high')]:
                _ba, _baz, _bl = -1.0e9, 0.0, None
                for _m in range(0, 24 * 60):
                    _tl = start_of_day_local + timedelta(minutes=_m)
                    _a, _al = get_diurnal_az_alt(
                        _body, _tl.astimezone(pytz.utc), obs, now_utc, is_southern)
                    if _al > _ba:
                        _ba, _baz, _bl = _al, _a, _tl
                if _bl is not None and not _near_eclipse_glyph(_baz, _ba):
                    _highs.append((_baz, _ba,
                                   f"{_pre} {_bl.strftime('%H:%M')}", _col))
            _extra = []
            try:
                _extra.append((ap_az, ap_alt, 'Apophis', APOPHIS_COLOR, '*'))
            except NameError:
                pass
            # The eclipse bite is baked into the glyph along its +azimuth(right)/
            # +altitude(up) axes -- correct for the rectangle, whose axes ARE
            # az/alt. On the dome those axes rotate (altitude -> toward the
            # centre, azimuth -> tangential), so the raw offset would put the
            # Moon on the wrong side. Reproject (ox,oy) into the dome frame at the
            # body's plot azimuth before baking the glyph.
            def _ecl_to_dome(ecl, az_deg):
                if not ecl:
                    return ecl
                A = np.radians(az_deg)
                ca, sa = np.cos(A), np.sin(A)
                ox, oy = float(ecl.get('ox', 0.0)), float(ecl.get('oy', 0.0))
                rx, ry = ox * ca - oy * sa, -ox * sa - oy * ca
                # The dome axes are squashed on screen by DOME_TILT, but the
                # glyph is a screen-aligned sprite that is NOT -- flatten the
                # direction's y the same way (length preserved) so the bite
                # points where the dome actually points on screen (up to ~13
                # deg of bearing otherwise).
                m = float(np.hypot(rx, ry))
                fy = ry * DOME_TILT
                fm = float(np.hypot(rx, fy))
                if fm > 1e-9:
                    rx, fy = rx * m / fm, fy * m / fm
                return dict(ecl, ox=rx, oy=fy)
            _ecl_solar_d = _ecl_to_dome(eclipse_solar, current_sun_az)
            _ecl_lunar_d = _ecl_to_dome(eclipse_lunar, current_moon_az)
            # with_glow=True matches the rectangle: the glow rides on the glyph
            # but is clipped to the risen (above-horizon) part, so a setting Sun
            # keeps its bloom on the bit that's still up instead of going flat.
            _sun_img = make_sun_image(with_glow=True, eclipse=_ecl_solar_d,
                                      alt_deg=current_sun_alt)
            _moon_limb_d = _limb_angle_dome(current_moon_az, current_moon_alt,
                                            current_sun_az, current_sun_alt)
            _moon_img = (None if (eclipse_solar is not None or
                                  moon_glare_fade <= 0.02)
                         else make_moon_image(moon_phase / 100.0,
                                              moon_waning_view,
                                              with_glow=True,
                                              eclipse=_ecl_lunar_d,
                                              alt_deg=current_moon_alt,
                                              limb_angle=_moon_limb_d))
            # No-glow "ghost" discs for the dimmed below-horizon part.
            _sun_ghost = make_sun_image(with_glow=False, eclipse=_ecl_solar_d,
                                        alt_deg=current_sun_alt)
            _moon_ghost = (None if _moon_img is None else
                           make_moon_image(moon_phase / 100.0, moon_waning_view,
                                           with_glow=False, eclipse=_ecl_lunar_d,
                                           alt_deg=current_moon_alt,
                                           limb_angle=_moon_limb_d))
            # Stars: reproject the constellation map onto the dome, brighter at
            # night and washed out by day -- with the eclipse folded in, same
            # as the rectangle (stars out at totality).
            _nf = night_factor_now
            def _draw_stars(_a):
                draw_constellations(_a, obs, get_plot_az, enable_glow=glow_stars,
                                    project=_dome_xy, night_factor=_nf)
                draw_ecliptic(_a, obs, get_plot_az, project=_dome_xy)
                draw_deep_sky(_a, obs, get_plot_az, project=_dome_xy,
                              night_factor=_nf, enable_glow=glow_stars)
            # Geostationary weather birds: fixed aim points (no tracks).
            _sats = []
            for _sn, _slon, _sc in GEOSTATIONARY_SATS:
                try:
                    _saz, _sel = geostationary_look(lat, lon, _slon)
                    if _sel > 2.0:
                        _sats.append((_sn, get_plot_az(_saz), _sel, _sc, 'geo'))
                except Exception:
                    pass
            # ISS snapshot (no track): pasted TLE wins, else auto-fetched/cached.
            _iss_tle = get_iss_tle()
            if _iss_tle:
                try:
                    _iss = ephem.readtle(*_iss_tle)
                    _iss.compute(obs)
                    _ialt = np.degrees(float(_iss.alt))
                    if _ialt > 0:
                        _sats.append(('ISS',
                                      get_plot_az(np.degrees(float(_iss.az))),
                                      _ialt, '#FF5DAE', 'leo'))
                except Exception:
                    pass
            # Planets up right now (Mercury..Neptune): colour matches the system
            # plots; size grows as the planet nears Earth; shine if up.
            _planets = []
            _pdefs = [('Mercury', ephem.Mercury, '#B0B0B0'),
                      ('Venus', ephem.Venus, '#EEDD82'),
                      ('Mars', ephem.Mars, '#FF6B6B'),
                      ('Jupiter', ephem.Jupiter, '#FFA500'),
                      ('Saturn', ephem.Saturn, '#FFD700'),
                      ('Uranus', ephem.Uranus, '#00FFFF'),
                      ('Neptune', ephem.Neptune, '#4D96FF')]
            for _pn, _pcls, _pc in _pdefs:
                try:
                    _pl = _pcls(); _pl.compute(obs)
                    _palt = np.degrees(float(_pl.alt))
                    _paz = get_plot_az(np.degrees(float(_pl.az)))
                    _psize = planet_marker_size(_pl)   # apparent angular size
                    # Graded glow strength 0..1 from magnitude (Venus ~1,
                    # Uranus/Neptune ~0) -- feeds the dome's radial bloom.
                    _pshine = _smoothstep(3.0, -2.5, float(_pl.mag))
                    _planets.append((_pn, _paz, _palt, _pc, _psize, _pshine))
                except Exception:
                    pass
            # Starlink: terminals auto-track, so show the clear-sky aim cone
            # (toward the zenith, tilted toward the equator with latitude).
            # Same fade rules as the rectangle: the cone yields entirely to a
            # deep solar eclipse, and its pale fill follows dayness so it
            # can't smudge a night dome (4th tuple element, see the panel).
            _stk_deep_d = (float(eclipse_solar_frac)
                           * _smoothstep(-10.0, -1.0, current_sun_alt))
            _stk_vis_d = 1.0 - _smoothstep(0.55, 0.90, _stk_deep_d)
            _starlink = ((get_plot_az(180.0 if lat >= 0 else 0.0),
                          90.0 - min(abs(lat) * 0.6, 55.0), 0.16,
                          _smoothstep(-8.0, 4.0, current_sun_alt) * _stk_vis_d)
                         if _stk_vis_d > 0.05 else None)
            make_polar_sky_panel(
                _ax, sun_segments=sun_segments, moon_segments=moon_segments,
                sun_alt=current_sun_alt, sun_az=current_sun_az,
                moon_alt=current_moon_alt, moon_az=current_moon_az,
                sun_zoom=sun_zoom, moon_zoom=moon_zoom,
                sun_img=_sun_img, moon_img=_moon_img,
                sun_ghost_img=_sun_ghost, moon_ghost_img=_moon_ghost,
                draw_stars=_draw_stars, satellites=_sats,
                planets=_planets, starlink_zone=_starlink,
                eclipse_callout=((_ecl_glyph_pos[0], _ecl_glyph_pos[1],
                                  _ecl_callout[0], _ecl_callout[1])
                                 if (_ecl_callout and _ecl_glyph_pos is not None)
                                 else None),
                labels=_labels, highs=_highs, extra_markers=_extra,
                moon_labels=_moon_labels,
                moon_alpha=moon_glare_fade,
                legend_loc=legend_loc, legend_bbox=legend_bbox,
                legend_fontsize=legend_fontsize, legend_ncol=legend_ncol,
                legend_labelspacing=legend_labelspacing,
                sky_kwargs=dict(alpha=SKY_TINT_ALPHA,
                                eclipse_frac=eclipse_solar_frac,
                                eclipse_total=bool(eclipse_solar and
                                                   eclipse_solar.get('total'))))

        if POLAR_SKY:
            try:
                ax1.clear()
                # Fill the (tall) top row with a big CENTERED SQUARE so the dome
                # renders large instead of being capped to a thin strip by
                # equal-aspect auto-sizing. Square side = smaller of the row's
                # width/height in inches; centered in the row's cell.
                try:
                    _pos = gs[_R_SKY, :].get_position(fig)
                    _fw, _fh = fig.get_size_inches()
                    _side = min(_pos.width * _fw, _pos.height * _fh)
                    _wf, _hf = _side / _fw, _side / _fh
                    ax1.set_position([_pos.x0 + (_pos.width - _wf) / 2.0,
                                      _pos.y0 + (_pos.height - _hf) / 2.0,
                                      _wf, _hf])
                except Exception:
                    pass
                _render_polar_dome(ax1)
            except Exception:
                logging.error("Polar sky panel failed; rectangular panel kept.",
                              exc_info=True)

        obs.date = ephem.Date(now_utc)
       
        planet_colors = {
            'Mercury': '#B0B0B0', 'Venus': '#EEDD82', 'Earth': '#6BCB77', 'Mars': '#FF6B6B',
            'Ceres': '#A0A0A0',
            'Jupiter': '#FFA500', 'Saturn': '#FFD700', 'Uranus': '#00FFFF', 'Neptune': '#4D96FF', 'Pluto': '#D3D3D3',
            'Haumea': '#D2B48C',
            'Makemake': '#A52A2A',
            'Eris': '#FA8072',
            'Moon': '#FFFFFF',
            'Halley': '#00FFFF',
            'Lemmon': '#FF00FF',
            'Apophis': APOPHIS_COLOR
        }
        
        celestial_bodies = load_celestial_bodies() 

        cmap_gravity = LinearSegmentedColormap.from_list(
            'gravity_gradient', 
            [(0, (*plt.cm.colors.to_rgb(GRIDLINE_COLOR), 0.6)), 
             (1, (*plt.cm.colors.to_rgb(GRIDLINE_COLOR), 0.0))]
        )
        gravity_fade_distance = 5.0 

        sideon_inner_data = {}
        sideon_outer_data = {}
        sideon_probes_data = {}
        
        # --- Inner Solar System (TOP-DOWN) ---
        ax2 = fig.add_subplot(gs[_R_TOP, 0], projection='polar') 
        ax2.set_facecolor(AXES_BG_COLOR)
        
        max_r_ax2 = 3.5
        r_grad_ax2 = np.linspace(0, max_r_ax2, 50)
        theta_grad_ax2 = np.linspace(0, 2 * np.pi, 100)
        r_mesh_ax2, theta_mesh_ax2 = np.meshgrid(r_grad_ax2, theta_grad_ax2)
        norm_data_ax2 = r_mesh_ax2 / gravity_fade_distance
        norm_data_ax2[norm_data_ax2 > 1.0] = 1.0 
        ax2.pcolormesh(theta_mesh_ax2, r_mesh_ax2, norm_data_ax2, cmap=cmap_gravity, shading='gouraud', zorder=1)
        ax2.set_ylim(0, max_r_ax2)
        
        orbit_r_ax2 = 2.0
        orbit_theta_start_ax2 = np.radians(240)
        orbit_theta_end_ax2 = np.radians(210)
        ax2.annotate(
            '', xy=(orbit_theta_end_ax2, orbit_r_ax2), 
            xytext=(orbit_theta_start_ax2, orbit_r_ax2),
            arrowprops=dict(arrowstyle='<-', color='lightgray', lw=2, mutation_scale=20, connectionstyle='arc3,rad=-0.3'),
            zorder=2
        )
        
        ax2.scatter(0, 0, color='#FFD700', s=300, edgecolor='white', label='Sun', zorder=4)
        inner_planets = {
            'Mercury': ephem.Mercury(), 'Venus': ephem.Venus(), 'Earth': 'Earth',
            'Moon': ephem.Moon(), 
            'Mars': ephem.Mars(), 'Ceres': celestial_bodies['Ceres'],
            'Halley': celestial_bodies['Halley'],
            'Lemmon': celestial_bodies['Lemmon']
        }
        
        sun.compute(obs)
        moon.compute(obs)
        earth_hlon_rad = (ephem.Ecliptic(sun).lon + np.pi) % (2 * np.pi)
        earth_r_au = 1.0 
        moon_geocentric_lon_rad = ephem.Ecliptic(moon).lon
        r_orbit_exaggerated_au = 0.08 
        x_earth = earth_r_au * np.cos(earth_hlon_rad)
        y_earth = earth_r_au * np.sin(earth_hlon_rad)
        x_moon_offset = r_orbit_exaggerated_au * np.cos(moon_geocentric_lon_rad)
        y_moon_offset = r_orbit_exaggerated_au * np.sin(moon_geocentric_lon_rad)
        x_moon_total = x_earth + x_moon_offset
        y_moon_total = y_earth + y_moon_offset
        moon_r_plot = np.sqrt(x_moon_total**2 + y_moon_total**2)
        moon_theta_plot = np.arctan2(y_moon_total, x_moon_total)

        _solar2_hover = []
        for name, planet in inner_planets.items():
            s = 50 if name == 'Moon' else 150
            m = 'p' if 'Halley' in name or 'Lemmon' in name else 'o'
            
            if name == 'Earth':
                theta, r = earth_hlon_rad, earth_r_au
                sideon_inner_data[name] = (r * np.cos(theta), 0.0) 
            elif name == 'Moon':
                theta, r = moon_theta_plot, moon_r_plot
                moon.compute(obs) 
                sideon_inner_data[name] = (r * np.cos(theta), r * np.sin(moon.hlat))
            else:
                planet.compute(obs) 
                theta, r = planet.hlon, planet.sun_distance
                sideon_inner_data[name] = (r * np.cos(theta), r * np.sin(planet.hlat))
            
            if r <= max_r_ax2:
                ax2.scatter(theta, r, color=planet_colors[name], s=s, label=name, zorder=3, marker=m, edgecolor='white')
                _solar2_hover.append(dict(x=float(theta), y=float(r), title=name,
                                          color=planet_colors[name],
                                          lines=[f"{float(r):.3f} AU from Sun"]))

        theta_values = np.linspace(0, 2 * np.pi, 500)
        ax2.plot(theta_values, [2.7] * 500, '--', color='#C780FA', alpha=0.5, label='Asteroid Belt', lw=2, zorder=2)
        
        plot_body_orbit_topdown(celestial_bodies['Halley'], obs, ax2, color=planet_colors['Halley'], orbit_points=500)
        plot_body_orbit_topdown(celestial_bodies['Lemmon'], obs, ax2, color=planet_colors['Lemmon'], orbit_points=1000)
        plot_body_orbit_topdown(celestial_bodies['Ceres'], obs, ax2, color=planet_colors['Ceres'], orbit_points=500)

        # Near-Earth object Apophis: a star marker at its current heliocentric
        # position plus its orbit, so you can see it loop in past Earth.
        try:
            apophis = celestial_bodies['Apophis']
            apophis.compute(obs)
            if apophis_hz and ('hlon' in apophis_hz):
                ap_theta, ap_r = apophis_hz['hlon'], apophis_hz['r_sun']
            else:
                ap_theta, ap_r = apophis.hlon, apophis.sun_distance
            if ap_r <= max_r_ax2:
                ax2.scatter(ap_theta, ap_r,
                            color=planet_colors['Apophis'], s=110, marker='*',
                            label='Apophis (NEO)', zorder=4, edgecolor='white')
                _solar2_hover.append(dict(x=float(ap_theta), y=float(ap_r),
                                          title='Apophis (99942)',
                                          color=planet_colors['Apophis'],
                                          lines=[f"{float(ap_r):.3f} AU from Sun"]))
            plot_body_orbit_topdown(apophis, obs, ax2,
                                    color=planet_colors['Apophis'], orbit_points=600)
            # Earth-centred flyby inset (only near the 2029-Apr-13 encounter).
            draw_apophis_flyby_inset(ax2, apophis_hz, now_utc)
        except Exception:
            fb_softfail.note_current('Apophis')
        
        ax2.set_yticks([0.5, 1, 2, 3])
        ax2.set_yticklabels(['0.5 AU', '1 AU', '2 AU', '3 AU'], fontsize=14)
        ax2.tick_params(axis='x', labelsize=14)
        ax2.set_title("Inner Solar System (Top-Down)", fontsize=16, weight='bold', pad=10, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        
        for label in ax2.get_xticklabels() + ax2.get_yticklabels(): 
            label.set_path_effects(TEXT_OUTLINE)

        # --- Outer Solar System (TOP-DOWN) ---
        ax3 = fig.add_subplot(gs[_R_TOP, 1], projection='polar')
        ax3.set_facecolor(AXES_BG_COLOR)

        max_r_ax3 = 50
        r_grad_ax3 = np.linspace(0, max_r_ax3, 50)
        theta_grad_ax3 = np.linspace(0, 2 * np.pi, 100)
        r_mesh_ax3, theta_mesh_ax3 = np.meshgrid(r_grad_ax3, theta_grad_ax3)
        norm_data_ax3 = r_mesh_ax3 / gravity_fade_distance
        norm_data_ax3[norm_data_ax3 > 1.0] = 1.0 
        ax3.pcolormesh(theta_mesh_ax3, r_mesh_ax3, norm_data_ax3, cmap=cmap_gravity, shading='gouraud', zorder=1)
        ax3.set_ylim(0, max_r_ax3)
        
        orbit_r_ax3 = 25
        orbit_theta_start_ax3 = np.radians(240)
        orbit_theta_end_ax3 = np.radians(210)
        ax3.annotate(
            '', xy=(orbit_theta_end_ax3, orbit_r_ax3), 
            xytext=(orbit_theta_start_ax3, orbit_r_ax3),
            arrowprops=dict(arrowstyle='<-', color='lightgray', lw=2, mutation_scale=20, connectionstyle='arc3,rad=-0.3'),
            zorder=2
        )
        
        ax3.scatter(0, 0, color='#FFD700', s=300, edgecolor='white', label='Sun', zorder=4)
        outer_planets = {
            'Jupiter': ephem.Jupiter(), 'Saturn': ephem.Saturn(), 'Uranus': ephem.Uranus(),
            'Neptune': ephem.Neptune(), 'Pluto': celestial_bodies['Pluto'], 
            'Haumea': celestial_bodies['Haumea'],
            'Makemake': celestial_bodies['Makemake']
        }
        
        for name, planet in outer_planets.items():
            planet.compute(obs)
            theta, r = planet.hlon, planet.sun_distance
            sideon_outer_data[name] = (r * np.cos(theta), r * np.sin(planet.hlat))
            ax3.scatter(theta, r, color=planet_colors[name], s=150, label=name, zorder=3, edgecolor='white')
        
        halley = celestial_bodies['Halley']
        halley.compute(obs)
        theta_h, r_h = halley.hlon, halley.sun_distance
        sideon_outer_data['Halley'] = (r_h * np.cos(theta_h), r_h * np.sin(halley.hlat))
        ax3.scatter(theta_h, r_h, color=planet_colors['Halley'], s=150, label='1P/Halley', zorder=3, marker='p', edgecolor='white')
        plot_body_orbit_topdown(halley, obs, ax3, color=planet_colors['Halley'], orbit_points=500)

        lemmon = celestial_bodies['Lemmon']
        lemmon.compute(obs)
        theta_l, r_l = lemmon.hlon, lemmon.sun_distance
        sideon_outer_data['Lemmon'] = (r_l * np.cos(theta_l), r_l * np.sin(lemmon.hlat))
        ax3.scatter(theta_l, r_l, color=planet_colors['Lemmon'], s=150, label='C/2025 A6 (Lemmon)', zorder=3, marker='p', edgecolor='white')
        plot_body_orbit_topdown(lemmon, obs, ax3, color=planet_colors['Lemmon'], orbit_points=1000)
        
        plot_body_orbit_topdown(celestial_bodies['Pluto'], obs, ax3, color=planet_colors['Pluto'], orbit_points=1000)
        plot_body_orbit_topdown(celestial_bodies['Haumea'], obs, ax3, color=planet_colors['Haumea'], orbit_points=1000)
        plot_body_orbit_topdown(celestial_bodies['Makemake'], obs, ax3, color=planet_colors['Makemake'], orbit_points=1000)

        ax3.set_yticks([5, 10, 20, 30, 40, 50])
        ax3.set_yticklabels(['5 AU', '10 AU', '20 AU', '30 AU', '40 AU', '50 AU'], fontsize=14)
        ax3.tick_params(axis='x', labelsize=14)
        ax3.set_title("Outer Solar System (Top-Down)", fontsize=16, weight='bold', pad=10, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        
        for label in ax3.get_xticklabels() + ax3.get_yticklabels(): 
            label.set_path_effects(TEXT_OUTLINE)

        # --- Interstellar Probes (TOP-DOWN) ---
        ax4 = fig.add_subplot(gs[_R_TOP, 2], projection='polar')
        ax4.set_facecolor(AXES_BG_COLOR)

        max_r_ax4 = 200
        ax4.set_ylim(0, max_r_ax4)
        
        orbit_r_ax4 = 125
        orbit_theta_start_ax4 = np.radians(240)
        orbit_theta_end_ax4 = np.radians(210)
        ax4.annotate(
            '', xy=(orbit_theta_end_ax4, orbit_r_ax4), 
            xytext=(orbit_theta_start_ax4, orbit_r_ax4),
            arrowprops=dict(arrowstyle='<-', color='lightgray', lw=2, mutation_scale=20, connectionstyle='arc3,rad=-0.3'),
            zorder=2
        )
        
        ax4.scatter(0, 0, color='#FFD700', s=100, edgecolor='white', label='Sun', zorder=4)
        
        sideon_probes_data['Voyager 1'] = (167.0 * np.cos(np.radians(350)), 0) 
        sideon_probes_data['Voyager 2'] = (139.0 * np.cos(np.radians(320)), 0) 
        
        ax4.scatter(np.radians(350), 167, color='#FFFFFF', s=100, label='Voyager 1 (167 AU)', zorder=4, marker='^', edgecolor='black')
        ax4.scatter(np.radians(320), 139, color='#FFFFFF', s=100, label='Voyager 2 (139 AU)', zorder=4, marker='v', edgecolor='black')
        ax4.plot(theta_values, [50] * 500, '--', color='#00FFFF', alpha=0.5, label='Kuiper Belt (approx. 30-50 AU)', lw=2, zorder=2)

        eris = celestial_bodies['Eris']
        eris.compute(obs)
        theta_e, r_e = eris.hlon, eris.sun_distance
        sideon_probes_data['Eris'] = (r_e * np.cos(theta_e), r_e * np.sin(eris.hlat))
        ax4.scatter(theta_e, r_e, color=planet_colors['Eris'], s=100, label=f'Eris ({r_e:.1f} AU)', zorder=3, edgecolor='white')
        
        plot_body_orbit_topdown(eris, obs, ax4, color=planet_colors['Eris'], orbit_points=2000)

        ax4.set_yticks([50, 100, 150, 200])
        ax4.set_yticklabels(['50 AU', '100 AU', '150 AU', '200 AU'], fontsize=14)
        ax4.tick_params(axis='x', labelsize=14)
        ax4.set_title("Interstellar Probes (Top-Down)", fontsize=16, weight='bold', pad=10, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)

        for label in ax4.get_xticklabels() + ax4.get_yticklabels(): 
            label.set_path_effects(TEXT_OUTLINE)

        # --- Side-On Plots (Row 3) ---
        
        # --- Inner Solar System (SIDE-ON) ---
        ax5 = fig.add_subplot(gs[_R_SIDE, 0])
        ax5.set_facecolor(AXES_BG_COLOR)
        
        x_grad_ax5 = np.linspace(-max_r_ax2, max_r_ax2, 50)
        y_grad_ax5 = np.linspace(-max_r_ax2, max_r_ax2, 50)
        x_mesh_ax5, y_mesh_ax5 = np.meshgrid(x_grad_ax5, y_grad_ax5)
        r_mesh_ax5 = np.sqrt(x_mesh_ax5**2 + y_mesh_ax5**2)
        norm_data_ax5 = r_mesh_ax5 / gravity_fade_distance
        norm_data_ax5[norm_data_ax5 > 1.0] = 1.0
        ax5.pcolormesh(x_mesh_ax5, y_mesh_ax5, norm_data_ax5, cmap=cmap_gravity, shading='gouraud', zorder=1)
        
        ax5.axhline(0, color='white', linestyle='--', lw=1, zorder=2, label='Ecliptic Plane')
        ax5.scatter(0, 0, color='#FFD700', s=300, edgecolor='white', label='Sun', zorder=4)
        for name, (x, y) in sideon_inner_data.items():
            s = 50 if name == 'Moon' else 150 
            m = 'p' if 'Halley' in name or 'Lemmon' in name else 'o'
            if abs(x) <= max_r_ax2 and abs(y) <= max_r_ax2:
                ax5.scatter(x, y, color=planet_colors[name], s=s, label=name, zorder=3, marker=m, edgecolor='white')
        
        plot_body_orbit_sideon(celestial_bodies['Halley'], obs, ax5, color=planet_colors['Halley'], orbit_points=500)
        plot_body_orbit_sideon(celestial_bodies['Lemmon'], obs, ax5, color=planet_colors['Lemmon'], orbit_points=1000)
        plot_body_orbit_sideon(celestial_bodies['Ceres'], obs, ax5, color=planet_colors['Ceres'], orbit_points=500)

        # Apophis side-on: (x = r*cos(hlon), height = r*sin(hlat)).
        try:
            apophis = celestial_bodies['Apophis']
            apophis.compute(obs)
            if apophis_hz and ('hlon' in apophis_hz):
                ap_x = apophis_hz['r_sun'] * np.cos(apophis_hz['hlon'])
                ap_y = apophis_hz['r_sun'] * np.sin(apophis_hz['hlat'])
            else:
                ap_x = apophis.sun_distance * np.cos(apophis.hlon)
                ap_y = apophis.sun_distance * np.sin(apophis.hlat)
            if abs(ap_x) <= max_r_ax2 and abs(ap_y) <= max_r_ax2:
                ax5.scatter(ap_x, ap_y, color=planet_colors['Apophis'], s=110,
                            marker='*', label='Apophis (NEO)', zorder=4,
                            edgecolor='white')
            plot_body_orbit_sideon(apophis, obs, ax5,
                                   color=planet_colors['Apophis'], orbit_points=600)
        except Exception:
            fb_softfail.note_current('Apophis')
        
        ax5.set_xlabel("Distance from Sun (AU)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax5.set_ylabel("Height from Ecliptic (AU)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax5.set_title("Inner Solar System (Side-On)", fontsize=16, weight='bold', pad=20, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax5.set_xlim(-max_r_ax2, max_r_ax2)
        ax5.set_ylim(-max_r_ax2, max_r_ax2)
        ax5.set_aspect('equal') 
        ax5.grid(True, color='#555555', linestyle=':', alpha=0.5, zorder=0)
        
        for label in ax5.get_xticklabels() + ax5.get_yticklabels(): 
            label.set_path_effects(TEXT_OUTLINE)

        # --- Outer Solar System (SIDE-ON) ---
        ax6 = fig.add_subplot(gs[_R_SIDE, 1])
        ax6.set_facecolor(AXES_BG_COLOR)
        
        x_grad_ax6 = np.linspace(-max_r_ax3, max_r_ax3, 50)
        y_grad_ax6 = np.linspace(-max_r_ax3, max_r_ax3, 50)
        x_mesh_ax6, y_mesh_ax6 = np.meshgrid(x_grad_ax6, y_grad_ax6)
        r_mesh_ax6 = np.sqrt(x_mesh_ax6**2 + y_mesh_ax6**2)
        norm_data_ax6 = r_mesh_ax6 / gravity_fade_distance
        norm_data_ax6[norm_data_ax6 > 1.0] = 1.0
        ax6.pcolormesh(x_mesh_ax6, y_mesh_ax6, norm_data_ax6, cmap=cmap_gravity, shading='gouraud', zorder=1)

        ax6.axhline(0, color='white', linestyle='--', lw=1, zorder=2, label='Ecliptic Plane')
        ax6.scatter(0, 0, color='#FFD700', s=300, edgecolor='white', label='Sun', zorder=4)
        for name, (x, y) in sideon_outer_data.items():
            ax6.scatter(x, y, color=planet_colors[name], s=150, label=name, zorder=3, 
                        marker='p' if 'Halley' in name or 'Lemmon' in name else 'o', edgecolor='white')
        
        plot_body_orbit_sideon(celestial_bodies['Halley'], obs, ax6, color=planet_colors['Halley'], orbit_points=500)
        plot_body_orbit_sideon(celestial_bodies['Lemmon'], obs, ax6, color=planet_colors['Lemmon'], orbit_points=1000)
        plot_body_orbit_sideon(celestial_bodies['Pluto'], obs, ax6, color=planet_colors['Pluto'], orbit_points=1000)
        plot_body_orbit_sideon(celestial_bodies['Haumea'], obs, ax6, color=planet_colors['Haumea'], orbit_points=1000)
        plot_body_orbit_sideon(celestial_bodies['Makemake'], obs, ax6, color=planet_colors['Makemake'], orbit_points=1000)
        
        ax6.set_xlabel("Distance from Sun (AU)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax6.set_ylabel("Height from Ecliptic (AU)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax6.set_title("Outer Solar System (Side-On)", fontsize=16, weight='bold', pad=20, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax6.set_xlim(-max_r_ax3, max_r_ax3)
        ax6.set_ylim(-max_r_ax3, max_r_ax3) 
        ax6.set_aspect('equal') 
        ax6.grid(True, color='#555555', linestyle=':', alpha=0.5, zorder=0)
        
        for label in ax6.get_xticklabels() + ax6.get_yticklabels(): 
            label.set_path_effects(TEXT_OUTLINE)

        # --- Interstellar Probes (SIDE-ON) ---
        ax7 = fig.add_subplot(gs[_R_SIDE, 2])
        ax7.set_facecolor(AXES_BG_COLOR)
        
        ax7.axhline(0, color='white', linestyle='--', lw=1, zorder=2, label='Ecliptic Plane')
        ax7.scatter(0, 0, color='#FFD700', s=100, edgecolor='white', label='Sun', zorder=4)
        for name, (x, y) in sideon_probes_data.items():
            if 'Voyager' in name:
                m = '^' if '1' in name else 'v'
                c = '#FFFFFF'
                ec = 'black'
                s = 100
            else: 
                m = 'o'
                c = planet_colors[name]
                ec = 'white'
                s = 150
            ax7.scatter(x, y, color=c, s=s, label=name, zorder=3, marker=m, edgecolor=ec)
            
        plot_body_orbit_sideon(celestial_bodies['Eris'], obs, ax7, color=planet_colors['Eris'], orbit_points=2000)

        ax7.set_xlabel("Distance from Sun (AU)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax7.set_ylabel("Height from Ecliptic (AU)", weight='bold', fontsize=12, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax7.set_title("Interstellar Probes (Side-On)", fontsize=16, weight='bold', pad=20, color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
        ax7.set_xlim(-max_r_ax4, max_r_ax4)
        ax7.set_ylim(-max_r_ax4, max_r_ax4) 
        ax7.set_aspect('equal') 
        ax7.grid(True, color='#555555', linestyle=':', alpha=0.5, zorder=0)
        
        for label in ax7.get_xticklabels() + ax7.get_yticklabels(): 
            label.set_path_effects(TEXT_OUTLINE)

        # --- FrostByte blue-line frames on every chart panel (matches the
        #     weather products). The dome (POLAR_SKY) runs with its axes off,
        #     so ax1 only gets the frame in rectangular mode. ---
        for _pax in (ax2, ax3, ax4, ax5, ax6, ax7):
            _cyan_frame(_pax)
        if not POLAR_SKY:
            _cyan_frame(ax1)

        # --- Legends (Row 3) ---
        leg_ax2 = fig.add_subplot(gs[_R_LEG, 0])
        leg_ax2.set_facecolor(AXES_BG_COLOR)
        handles, labels = ax2.get_legend_handles_labels()
        handles.append(plt.Line2D([0], [0], color=planet_colors['Ceres'], lw=1.5, linestyle='-'))
        labels.append('Ceres Orbit')
        handles.append(plt.Line2D([0], [0], color=planet_colors['Halley'], lw=1.5, linestyle='-'))
        labels.append('Halley Orbit')
        handles.append(plt.Line2D([0], [0], color=planet_colors['Lemmon'], lw=1.5, linestyle='-'))
        labels.append('Lemmon Orbit')
        leg2 = leg_ax2.legend(handles, labels, loc='upper center', frameon=True, fancybox=True, ncol=3)
        _frost_legend(leg2)
        leg_ax2.axis('off')
        
        leg_ax3 = fig.add_subplot(gs[_R_LEG, 1])
        leg_ax3.set_facecolor(AXES_BG_COLOR)
        handles, labels = ax3.get_legend_handles_labels()
        handles.append(plt.Line2D([0], [0], color=planet_colors['Pluto'], lw=1.5, linestyle='-'))
        labels.append('Pluto Orbit')
        handles.append(plt.Line2D([0], [0], color=planet_colors['Haumea'], lw=1.5, linestyle='-'))
        labels.append('Haumea Orbit')
        handles.append(plt.Line2D([0], [0], color=planet_colors['Makemake'], lw=1.5, linestyle='-'))
        labels.append('Makemake Orbit')
        handles.append(plt.Line2D([0], [0], color=planet_colors['Halley'], lw=1.5, linestyle='-'))
        labels.append('Halley Orbit')
        handles.append(plt.Line2D([0], [0], color=planet_colors['Lemmon'], lw=1.5, linestyle='-'))
        labels.append('Lemmon Orbit')
        leg3 = leg_ax3.legend(handles, labels, loc='upper center', frameon=True, fancybox=True, ncol=3)
        _frost_legend(leg3)
        leg_ax3.axis('off')
        
        leg_ax4 = fig.add_subplot(gs[_R_LEG, 2])
        leg_ax4.set_facecolor(AXES_BG_COLOR)
        handles, labels = ax4.get_legend_handles_labels()
        handles.append(plt.Line2D([0], [0], color=planet_colors['Eris'], lw=1.5, linestyle='-'))
        labels.append('Eris Orbit')
        leg4 = leg_ax4.legend(handles, labels, loc='upper center', frameon=True, fancybox=True, ncol=3)
        _frost_legend(leg4)
        leg_ax4.axis('off')

        ax_text = fig.add_subplot(gs[_R_TXT, :])
        ax_text.set_facecolor(AXES_BG_COLOR)
        
        data_text = ax_text.text(0.5, 0.95, textstr, fontsize=12, weight='bold', va='top', ha='center',
                     color='white', bbox=dict(boxstyle='round,pad=0.6', facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT, alpha=0.85, linewidth=1.8),
                     path_effects=TEXT_OUTLINE) 
        # Soft drop shadow on the data box, matching the glass header's depth.
        try:
            fig.draw_without_rendering()
            _bp = data_text.get_bbox_patch()
            if _bp is not None:
                _bp.set_path_effects([_box_shadow(), pe.Normal()])
        except Exception:
            pass
        # Labels in house cyan, readings in white -- the dome's data panel
        # split, re-drawn line by line inside the frame data_text just sized.
        _two_tone_block(ax_text, 0.5, textstr, 12, data_text)
        # --- Moon phase panel (left third): disc, phase name, next new/full ---
        # The data row is sized to hold the (tall) data box, which is far more
        # than the moon panel needs, so the panel keeps its own ~2.3 in height
        # and hangs from the top of the row -- flush with the data box's top
        # edge instead of stretching into a mostly-empty column.
        _mp_h = min(0.90, 2.32 / max(ax_text.get_position().height
                                     * fig.get_size_inches()[1], 0.1))
        _mp_y0 = 0.95 - _mp_h
        try:
            _nn = pytz.utc.localize(ephem.next_new_moon(now_utc).datetime()).astimezone(timezone)
            _nf = pytz.utc.localize(ephem.next_full_moon(now_utc).datetime()).astimezone(timezone)
            _mp_box = FancyBboxPatch((0.035, _mp_y0), 0.175, _mp_h,
                                     boxstyle="round,pad=0.008,rounding_size=0.02",
                                     transform=ax_text.transAxes, facecolor=GLASS_FILL,
                                     edgecolor=GLASS_ACCENT, alpha=0.85,
                                     linewidth=1.8, zorder=2)
            _mp_box.set_path_effects([_box_shadow(), pe.Normal()])
            ax_text.add_patch(_mp_box)
            _disc = make_moon_image(moon_phase / 100.0, moon_waning_view,
                                    px=420, with_glow=False)
            _ab = AnnotationBbox(OffsetImage(_disc, zoom=0.58),
                                 (0.1225, _mp_y0 + 0.659 * _mp_h),
                                 xycoords='axes fraction', frameon=False,
                                 box_alignment=(0.5, 0.5), zorder=5)
            ax_text.add_artist(_ab)
            _two_tone_text(ax_text, 0.1225, _mp_y0 + 0.284 * _mp_h,
                           f"{_moon_phase_name(moon_phase, moon_is_waning)}  —  {moon_phase:.0f}%",
                           13, zorder=6)
            ax_text.text(0.1225, _mp_y0 + 0.125 * _mp_h,
                         f"New: {_nn.strftime('%b %d')}    Full: {_nf.strftime('%b %d')}",
                         ha='center', va='top', fontsize=11, color='#BFEFFF',
                         weight='bold', zorder=6, path_effects=TEXT_OUTLINE)
        except Exception:
            pass
        # --- Upcoming events panel (right third): next rise/set, in order ---
        try:
            _ev_obs = ephem.Observer()
            _ev_obs.lat, _ev_obs.lon = obs.lat, obs.lon
            _ev_obs.elevation = obs.elevation
            _ev_obs.pressure = 0
            _ev_obs.horizon = '0'
            _events = []
            for _nm, _b in [("Moon", ephem.Moon()), ("Mercury", ephem.Mercury()),
                            ("Venus", ephem.Venus()), ("Mars", ephem.Mars()),
                            ("Jupiter", ephem.Jupiter()), ("Saturn", ephem.Saturn())]:
                try:
                    _ev_obs.date = ephem.Date(now_utc)
                    _b.compute(_ev_obs)
                    if _b.alt > 0:
                        _t = _ev_obs.next_setting(_b)
                        _verb = "sets"
                    else:
                        _t = _ev_obs.next_rising(_b)
                        _verb = "rises"
                    _lt = pytz.utc.localize(_t.datetime()).astimezone(timezone)
                    _events.append((float(_t), f"{_nm} {_verb} {_lt.strftime('%I:%M %p %a')}"))
                except Exception:
                    continue   # circumpolar / never-up bodies just drop out
            # Next VISIBLE ISS pass within 48 h: ISS sunlit, observer's sky
            # at least civil-dark, peak altitude >= 10 deg.
            try:
                _tle = get_iss_tle()
                if _tle:
                    _iss_b = ephem.readtle(*_tle)
                    _sun_b = ephem.Sun()
                    _d = ephem.Date(now_utc)
                    _iss_found = False
                    for _k in range(32):
                        _ev_obs.date = _d
                        _tr, _azr, _tt, _alt_max, _ts2, _azs = _ev_obs.next_pass(_iss_b)
                        if _tr is None or _ts2 is None:
                            break
                        if float(_tr) - float(ephem.Date(now_utc)) > 2.0:
                            break
                        _ev_obs.date = _tt
                        _sun_b.compute(_ev_obs)
                        _iss_b.compute(_ev_obs)
                        if (np.degrees(float(_alt_max)) >= 10.0
                                and np.degrees(float(_sun_b.alt)) < -6.0
                                and not _iss_b.eclipsed):
                            _lt = pytz.utc.localize(_tr.datetime()).astimezone(timezone)
                            _events.append((float(_tr),
                                            f"ISS pass {_lt.strftime('%I:%M %p %a')} "
                                            f"(max {np.degrees(float(_alt_max)):.0f}°)"))
                            logging.info(f"Next visible ISS pass: {_lt}")
                            _iss_found = True
                            break
                        _d = ephem.Date(float(_ts2) + 10 * ephem.minute)
                    if not _iss_found:
                        logging.info("No visible ISS pass within 48 h of plot time.")
            except Exception as _iss_e:
                logging.warning(f"ISS pass prediction failed: {_iss_e}")
            _events.sort(key=lambda e: e[0])
            _sel = _events[:6]
            # The ISS pass is the headline act — always shown even when six
            # planet events precede it (it lands last, keeping chronology).
            _iss_extra = [e for e in _events if e[1].startswith("ISS") and e not in _sel]
            if _iss_extra:
                _sel = _sel + _iss_extra[:1]
            _ev_lines = "\n".join(e[1] for e in _sel)
            if _ev_lines:
                # Top-aligned with the data box and the moon panel, so the three
                # bottom cards share one clean top edge in the taller row.
                _ev_text = ax_text.text(0.865, 0.95, "Upcoming Events\n\n" + _ev_lines,
                             fontsize=14, weight='bold', va='top', ha='center',
                             color='white',
                             bbox=dict(boxstyle='round,pad=0.6', facecolor=GLASS_FILL,
                                       edgecolor=GLASS_ACCENT, alpha=0.85, linewidth=1.8),
                             path_effects=TEXT_OUTLINE)
                try:
                    fig.draw_without_rendering()
                    _ev_bp = _ev_text.get_bbox_patch()
                    if _ev_bp is not None:
                        _ev_bp.set_path_effects([_box_shadow(), pe.Normal()])
                except Exception:
                    pass
                # Body and verb in cyan, clock times in white.
                _two_tone_block(ax_text, 0.865,
                                "Upcoming Events\n\n" + _ev_lines, 14, _ev_text)
        except Exception:
            pass
        ax_text.axis('off')
        
        # The main figure positions its dome and legend strips by hand, so
        # tight_layout can't improve them and only emits a noisy (harmless)
        # warning. Run it for the remaining auto axes but silence that warning.
        import warnings as _warnings
        with _warnings.catch_warnings():
            _warnings.simplefilter("ignore")
            plt.tight_layout()

        # --- EXPLICIT DUAL-SAVE LOGIC FOR DYNAMIC TITLING ---
        _od = fb_paths.output_dir()
        date_clean = local_time.strftime('%Y%m%d')
        time_clean = local_time.strftime('%H%M')
        dynamic_filename = os.path.join(_od, f"astro_{loc_file_slug}_{date_clean}_{time_clean}.png")
        static_filename = os.path.join(_od, "astro_plot.png")
        
        # Anti-tamper texture (margins-only), previously hooked in by the
        # removed ghost-logo watermark call.
        if draw_dynamic_background:
            draw_dynamic_background(fig, panels=None)

        # Save exact timestamped file
        plt.savefig(dynamic_filename, bbox_inches='tight', pad_inches=(0 if fb_banner.banner_enabled() else 0.1), dpi=150, facecolor=fig.get_facecolor())
        
        # Overwrite generic static file for GUI compatibility
        plt.savefig(static_filename, bbox_inches='tight', pad_inches=(0 if fb_banner.banner_enabled() else 0.1), dpi=150, facecolor=fig.get_facecolor())

        # --- Standalone full-size polar dome (just the dome, no other panels) -
        # Done BEFORE the interactive window: that window builds and tears down
        # its own Tk root, after which creating another figure can fail, so all
        # file outputs must be flushed first. Same data as the in-figure dome,
        # rendered big on its own square canvas so it never needs zooming.
        dome_fig = dome_ax = None
        if also_polar:
            try:
                dome_fig = plt.figure(figsize=(16, 13.5))
                _dome_bg = twilight_figure_bg(current_sun_alt)
                dome_fig.set_facecolor(_dome_bg)
                dome_fig._fb_page_title = "Sky Dome"
                dome_fig._fb_page_order = 1
                # Wide dome filling the frame; banner on top, data box underneath.
                # Dome rect is an exact 0.64 aspect so it fills width edge-to-edge
                # with no internal dead band.
                dome_ax = dome_fig.add_axes([0.01, 0.19, 0.98, 0.744])
                dome_ax.set_facecolor(AXES_BG_COLOR)
                # Legend in the bottom strip, LEFT of the data box -- entirely
                # below the dome axes, so it can never collide with the dome
                # ellipse (which runs nearly to the bottom of its axes: any
                # in-axes corner box tall enough to hold these entries ends up
                # on the rim). Two columns keep it short; the anchor is the
                # strip's top-left expressed in dome-axes coordinates (dome
                # axes rect x 0.01..0.99, y 0.19..0.934 of the figure), so the
                # frosted frame tops out level with the glass data panel.
                # Bottom-left strip: the legend's lower-left corner pins to
                # the SAME left edge as the moon panel stacked above it
                # (fig x 0.04) and the SAME baseline as the data box beside
                # it (fig y 0.012), so the three glass frames line up on both
                # axes. labelspacing stretches the 9 rows to fill the data
                # box's height, giving the strip one flush top and bottom.
                # The frosted frame's "round,pad=0.55" grows the drawn box
                # 0.55 em OUTSIDE the legend bbox the anchor positions, so
                # inset the anchor by that much (0.55 * 8 pt ~ 8 px at the
                # 130-dpi save) to land the VISIBLE rim on the target edges.
                _render_polar_dome(dome_ax, legend_loc="lower left",
                                   legend_bbox=((0.0439 - 0.01) / 0.98,
                                                (0.0164 - 0.19) / 0.744),
                                   legend_fontsize=8.0, legend_ncol=2,
                                   legend_labelspacing=1.28)
                # Data box: just the text, in a rounded glass panel UNDER the
                # dome, split into two columns. Starts right of the legend
                # strip; same curved dark-glass frame as the legends and moon
                # panel (no sheen).
                try:
                    _lines = textstr.split("\n")
                    _mid = (len(_lines) + 1) // 2
                    _colL = "\n".join(_lines[:_mid])
                    _colR = "\n".join(_lines[_mid:])
                    add_glass_panel(dome_fig, 0.34, 0.012, 0.61, 0.165,
                                    alpha=0.85, radius=0.012)
                    tax = dome_fig.add_axes([0.34, 0.012, 0.61, 0.165], zorder=5)
                    tax.set_xticks([]); tax.set_yticks([])
                    tax.set_facecolor('none')
                    for _sp in tax.spines.values():
                        _sp.set_visible(False)
                    # Column split at 0.465 with fontsize 8.5: the tab has to
                    # clear the LONGEST left-column line (a KDFW-length
                    # "Location: ..." runs ~0.28 of the figure; 0.42 rammed it
                    # into "Civil Twilight End"), while the right column's
                    # twilight/geo-sat lines still finish inside the border.
                    # Labels wear the house cyan-in-black; values stay white-
                    # in-black. One colour per artist, so each column is drawn
                    # twice: the full text in white, then ONLY the "Label:"
                    # prefixes overlaid in cyan -- identical glyphs at the
                    # same anchor overlay exactly, so no measuring needed.
                    def _label_lines(txt):
                        return "\n".join(
                            (l.split(":", 1)[0] + ":") if ":" in l else ""
                            for l in txt.split("\n"))
                    for _cx, _ct in ((0.015, _colL), (0.465, _colR)):
                        tax.text(_cx, 0.93, _ct, fontsize=8.5, weight="bold",
                                 va="top", ha="left", color="white",
                                 transform=tax.transAxes,
                                 path_effects=TEXT_OUTLINE)
                        tax.text(_cx, 0.93, _label_lines(_ct), fontsize=8.5,
                                 weight="bold", va="top", ha="left",
                                 color=GLASS_ACCENT, transform=tax.transAxes,
                                 path_effects=TEXT_OUTLINE)
                except Exception:
                    pass
                # Moon-phase panel in the lower-LEFT corner, stacked above the
                # legend strip. Kept low enough that its top-right corner
                # clears the dome ellipse's lower-left rim (at fig x 0.155 the
                # rim sits near fig y 0.363 -- the mirror of the old right-
                # side spot).
                try:
                    _pnn = pytz.utc.localize(ephem.next_new_moon(now_utc).datetime()).astimezone(timezone)
                    _pnf = pytz.utc.localize(ephem.next_full_moon(now_utc).datetime()).astimezone(timezone)
                    add_glass_panel(dome_fig, 0.04, 0.19, 0.115, 0.165,
                                    alpha=0.85, radius=0.012)
                    _mx = dome_fig.add_axes([0.04, 0.19, 0.115, 0.165], zorder=6)
                    _mx.set_facecolor('none')
                    for _sp in _mx.spines.values():
                        _sp.set_visible(False)
                    _mx.set_xticks([])
                    _mx.set_yticks([])
                    _mdisc = make_moon_image(moon_phase / 100.0, moon_waning_view,
                                             px=300, with_glow=False)
                    _mab = AnnotationBbox(OffsetImage(_mdisc, zoom=0.40), (0.5, 0.63),
                                          xycoords=_mx.transAxes, frameon=False,
                                          box_alignment=(0.5, 0.5), zorder=7)
                    _mx.add_artist(_mab)
                    # Phase name in house cyan, percentage in white: one text
                    # artist is one colour, so anchor the two halves against a
                    # shared split point instead of centring one string.
                    _mx.text(0.53, 0.245,
                             f"{_moon_phase_name(moon_phase, moon_is_waning)} ",
                             ha='right', va='center', fontsize=9, weight='bold',
                             color=GLASS_ACCENT, transform=_mx.transAxes,
                             path_effects=TEXT_OUTLINE)
                    _mx.text(0.53, 0.245, f"— {moon_phase:.0f}%",
                             ha='left', va='center', fontsize=9, weight='bold',
                             color='white', transform=_mx.transAxes,
                             path_effects=TEXT_OUTLINE)
                    _mx.text(0.5, 0.09,
                             f"New {_pnn.strftime('%b %d')}  •  Full {_pnf.strftime('%b %d')}",
                             ha='center', va='center', fontsize=8, weight='bold',
                             color='#BFEFFF', transform=_mx.transAxes,
                             path_effects=TEXT_OUTLINE)
                except Exception:
                    pass
                # Apophis close-approach panel, mirroring the moon panel across
                # the plate: same size, same baseline, right edge at 0.96 to
                # match the moon panel's left edge at 0.04. Only draws inside
                # the flyby window, so the corner is empty on ordinary dates.
                draw_apophis_flyby_panel(dome_fig, (0.845, 0.19, 0.115, 0.165),
                                         apophis_hz, now_utc, fontscale=1.35)
                draw_glass_astro_header(
                    dome_fig,
                    header_title,
                    f"{local_time.strftime('%b %d %Y %H:%M')} Local Time "
                    f"({timezone_str})",
                    badge_text="FROSTBYTE", x0=0.04, width=0.92, by=0.95, bh=0.033,
                    badge_fontsize=13)
                # Anti-tamper texture for the standalone dome too (margins-
                # only), same hook the removed watermark used to provide.
                if draw_dynamic_background:
                    draw_dynamic_background(dome_fig, panels=None)
                dome_dynamic = os.path.join(fb_paths.output_dir(),
                                            f"astro_{loc_file_slug}_{date_clean}_{time_clean}_polar.png")
                dome_fig.savefig(dome_dynamic, dpi=130,
                                 facecolor=dome_fig.get_facecolor())
                dome_fig.savefig(os.path.join(fb_paths.output_dir(), "astro_polar.png"), dpi=130,
                                 facecolor=dome_fig.get_facecolor())
                plt.close(dome_fig)
                if not _INTERACTIVE_CAPTURE:
                    logging.info(f"✅ Generated {dome_dynamic}")
            except Exception:
                logging.error("Standalone polar dome image failed.",
                              exc_info=True)

        # --- Optional read-only interactive window (hover to inspect bodies) ---
        if interactive:
            try:
                _AU_KM = AU_KM
                _phase_names = [(0.04, 'New'), (0.18, 'Waxing crescent'),
                                (0.32, 'First quarter'), (0.68, 'Waxing gibbous'),
                                (0.82, 'Full'), (0.96, 'Waning gibbous'),
                                (1.0, 'Last quarter')]

                def _ud(alt):
                    return 'up' if alt > 0 else 'below horizon'

                def _xy(plot_az, alt):
                    return _dome_xy(plot_az, alt) if POLAR_SKY else (plot_az, alt)

                def _build_hover_panels():
                    panels = []
                    sky = []
                    sky = sky_body_readouts(
                        obs, now_utc, lat, lon, get_plot_az, project=_xy,
                        moon_phase=moon_phase, moon_waning=moon_is_waning,
                        apophis_hz=apophis_hz)
                    if POLAR_SKY:
                        def _cursor(x, y):
                            r = (x * x + y * y) ** 0.5
                            if r > 1.02:
                                return None
                            return f"Alt {90.0 - 180.0 * r:.0f}\u00b0"
                    else:
                        def _cursor(x, y):
                            if x is None or y is None:
                                return None
                            return f"Az {x:.0f}\u00b0  Alt {y:.0f}\u00b0"
                    panels.append(dict(ax=ax1, bodies=sky, cursor=_cursor))
                    try:
                        if _solar2_hover:
                            panels.append(dict(ax=ax2, bodies=_solar2_hover,
                                               cursor=None))
                    except Exception:
                        pass
                    return panels

                if _INTERACTIVE_CAPTURE:
                    # In-process: hand the panels over on the figure and let the
                    # Qt viewer bind them. Same panels, same hit-testing -- only
                    # the window they land in is different.
                    _panels = _build_hover_panels()
                    fig._fb_hover_panels = _panels
                    # The standalone dome is the same projection as ax1 when the
                    # sky panel IS a dome, so the identical body coordinates land
                    # on it: give that page the same readouts rather than a page
                    # you can only look at.
                    if POLAR_SKY and dome_fig is not None and dome_ax is not None and _panels:
                        dome_fig._fb_hover_panels = [dict(_panels[0], ax=dome_ax)]
                else:
                    # Render at native size in a scrollable window so a landscape
                    # screen can't squash the tall portrait layout (which is what
                    # jumbled the titles/labels). Hover binds to the live canvas.
                    logging.info("Interactive window open: hover bodies to inspect "
                                 "(read-only). Scroll to pan; layout matches the "
                                 "saved PNG. Close the window to continue.")
                    show_figure_scrollable(
                        fig, attach=lambda f: attach_hover_tooltips(f, _build_hover_panels()))
            except Exception as e:
                logging.warning(f"Interactive mode failed ({e!r}); the image "
                                f"files were still saved.")

        plt.close(fig)

        if _INTERACTIVE_CAPTURE:
            logging.info("✅ Figures handed to the interactive viewer "
                         "(nothing written — save from the viewer).")
        else:
            logging.info(f"✅ Generated {dynamic_filename}")
        print("\n" + "="*30)
        print("Astronomical Data")
        print("="*30)
        print(textstr)
        print("="*30)

    except (AttributeError, ValueError, TypeError) as e:
        logging.error(f"Error retrieving astronomy information: {e}", exc_info=True)
        print(f"Error: {e}")
    except Exception as e:
        logging.error(f"An unexpected error occurred: {e}", exc_info=True)
        print(f"An unexpected error occurred: {e}")


# ====================================================================
# GLOBAL DAYLIGHT & TWILIGHT MAP  (astro.py sunmap)
# A PlateCarree world map (−180..180) showing where the Sun is up, with
# the SAME twilight tiers this script uses everywhere else -- civil (−6°),
# nautical (−12°) and astronomical (−18°) -- shading the night side, and a
# warm solar-altitude gradient over the daylit hemisphere. The sub-solar
# point is placed with ephem (this script's own engine); the altitude field
# is then vectorised across the grid from that point, so it agrees exactly
# with the sky/dome panels above. Geography, header, glass tray and the
# ghost watermark are borrowed from the shared weather-map house style so
# the frame matches the rest of the FrostByte suite (imported lazily -- the
# other astro products never pay for cartopy/weather_maps).
# ====================================================================

# Twilight tiers, reusing the dome's night palette (_DOME_TW_COLS) so the map
# and the sky dome read as one product. Each entry: (upper_alt, rgb, label);
# the band runs from the NEXT-lower tier's upper edge up to this one. Alpha is
# applied separately (deeper night -> more opaque) when they're drawn.
_SUNMAP_NIGHT_TIERS = [
    # (alt_top, rgb,                      alpha, label)
    (-6.0,  (0.16, 0.24, 0.36), 0.55, "Civil twilight (0° to −6°)"),
    (-12.0, (0.09, 0.15, 0.25), 0.70, "Nautical twilight (−6° to −12°)"),
    (-18.0, (0.04, 0.08, 0.15), 0.82, "Astronomical twilight (−12° to −18°)"),
    (-90.0, (0.02, 0.03, 0.06), 0.92, "Night (Sun below −18°)"),
]


# --- The sun map's daylit ramp ---------------------------------------------
# Solar altitude, 0 deg at the terminator to 90 at the sub-solar point, and it
# has to be READ at a glance. The first version was not: it held red at 1.0 the
# whole way and moved only green and blue, so a third of the colour space did no
# work, and under the map layer the daylit hemisphere came out a flat wash --
# measured, 0.14 of luminance from horizon to zenith with red dead flat at
# 0.569, against a colourbar advertising the full span. You could not see where
# the Sun was high.
#
# A low Sun is genuinely dim and reddened, so the bottom end runs down to a deep
# ember rather than starting at full-brightness amber. That buys back the range
# in every channel at once: 0.54 of luminance now, with red carrying 0.38 of it.
SUNMAP_DAY_CMAP = LinearSegmentedColormap.from_list('fb_sun_day', [
    (0.62, 0.22, 0.05),   #  0deg  low-Sun ember at the terminator
    (0.86, 0.40, 0.10),   # ~12deg sunrise orange
    (0.98, 0.62, 0.22),   # ~30deg amber
    (1.00, 0.80, 0.44),   # ~55deg gold
    (1.00, 0.92, 0.70),   # ~75deg pale gold
    (1.00, 0.99, 0.93),   # ~90deg high-Sun warm white
])

# The other half of the washout. At 0.52 the basemap ate most of what range was
# left; the coastlines and borders are drawn ABOVE this layer (z=3), so opening
# it up costs the land tint under the daylit half and nothing that is actually
# read off the map.
SUNMAP_DAY_ALPHA = 0.88


def night_factor(sun_alt_deg):
    """How dark the sky is for drawing purposes: 0 with the Sun on the horizon,
    1 once astronomical twilight is over.

    Anchored on -18 for the same reason the sky tint is (see make_sky_image):
    that is where the sky stops changing, so it is where the star field should
    have finished coming out. It used to run +6 to -12, which had the stars at
    full strength in the middle of NAUTICAL twilight -- against a sky that is
    still blue there, so the chart drew a full night's worth of stars over a
    daylit-looking dome.

    Note this floors at 0 rather than vanishing: the star field is chart
    furniture as well as a picture, and draw_constellations keeps it faintly
    drawn at 0 so a daytime chart still shows which constellations are up.
    """
    return _smoothstep(0.0, -18.0, float(sun_alt_deg))


def _subsolar_point(dt_utc):
    """Sub-solar (lon_east, lat) for a UTC datetime, via ephem -- the point on
    Earth where the Sun is exactly overhead (local solar noon, altitude 90°).
    lat == the Sun's apparent geocentric declination; lon == −(Greenwich hour
    angle) = −(GAST − RA_sun). Returned in degrees, lon in [−180, 180)."""
    sun = ephem.Sun()
    g = ephem.Observer()
    g.lat, g.lon, g.elevation = '0', '0', 0
    g.pressure = 0                                   # geometric, no refraction
    g.date = ephem.Date(dt_utc)
    sun.compute(g.date)                              # apparent geocentric RA/Dec
    subsolar_lat = np.degrees(float(sun.dec))
    gast = float(g.sidereal_time())                  # Greenwich apparent sidereal time (rad)
    ha = gast - float(sun.ra)                         # Greenwich hour angle of the Sun (rad)
    subsolar_lon = -np.degrees(ha)
    subsolar_lon = ((subsolar_lon + 180.0) % 360.0) - 180.0
    return subsolar_lon, subsolar_lat


def _solar_altitude_grid(dt_utc, step=0.5):
    """Vectorised geometric solar altitude (deg) on a global lon/lat grid at the
    given instant. Exact given the ephem sub-solar point:
        sin(alt) = sin(lat)·sin(dec) + cos(lat)·cos(dec)·cos(H)
    with H the hour angle east of the sub-solar meridian. Refraction is left off
    on purpose -- the −6/−12/−18° twilight tiers are defined at geometric depression.
    Returns (gx, gy, alt, subsolar_lon, subsolar_lat)."""
    slon, slat = _subsolar_point(dt_utc)
    lon = np.arange(-180.0, 180.0 + step, step)
    lat = np.arange(-90.0, 90.0 + step, step)
    gx, gy = np.meshgrid(lon, lat)
    la = np.radians(gy)
    dec = np.radians(slat)
    H = np.radians(gx - slon)
    sinalt = np.sin(la) * np.sin(dec) + np.cos(la) * np.cos(dec) * np.cos(H)
    alt = np.degrees(np.arcsin(np.clip(sinalt, -1.0, 1.0)))
    return gx, gy, alt, slon, slat


def generate_sun_map(date_str: str = None, time_str: str = None):
    """Render the global daylight/twilight map. date_str 'YYYYMMDD' and time_str
    'HH:MM' are interpreted as UTC (a world map has no single local zone); both
    default to now. Saves a timestamped copy under the dated output folder and a static
    astro_sunmap.png for the GUI. Always uses the dark weather-map house style
    (like the other global map products), so there is no light/print variant."""
    try:
        import io
        import cartopy.crs as ccrs
        import weather_maps as wm
        from matplotlib.patches import Patch
    except Exception as e:
        logging.error(f"Sun map needs cartopy + weather_maps in this interpreter: {e}")
        print(f"Error: sun map requires cartopy and weather_maps ({e}).")
        return

    try:
        # ---- Resolve the valid time (UTC) -------------------------------
        now_utc = datetime.now(pytz.utc)
        year, month, day = now_utc.year, now_utc.month, now_utc.day
        hour, minute = now_utc.hour, now_utc.minute
        if date_str:
            ds = date_str.strip()
            ym = re.match(r'^(\d{4})(\d{2})(\d{2})$', ds)
            md = re.match(r'^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$', ds)
            if ym:
                year, month, day = int(ym.group(1)), int(ym.group(2)), int(ym.group(3))
            elif md:
                month, day, year = int(md.group(1)), int(md.group(2)), int(md.group(3))
                if year < 100:
                    year += 2000
            else:
                raise ValueError("Date must be in 'YYYYMMDD' format (e.g., '20260628').")
        if time_str:
            tm = re.match(r'^([01]?[0-9]|2[0-3]):([0-5][0-9])$', time_str.strip())
            if not tm:
                raise ValueError("Time must be in 'HH:MM' format (e.g., '14:30').")
            hour, minute = int(tm.group(1)), int(tm.group(2))
        when = datetime(year, month, day, hour, minute, 0, tzinfo=pytz.utc)

        logging.info(f"\U0001f30d Generating global daylight/twilight map for "
                     f"{when:%Y-%m-%d %H:%M} UTC...")

        gx, gy, alt, slon, slat = _solar_altitude_grid(when, step=0.5)

        # ---- Frost house-style base map ---------------------------------
        WORLD = [-180.0, 180.0, -90.0, 90.0]
        wm.EXTENT[:] = list(WORLD)
        fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
        fig._fb_page_title = "Day/Night World Map"
        fig._fb_page_order = 0
        # Inset a touch from the old full-bleed rect: this opens a clean strip of
        # background beneath the map for the colorbar + twilight key (so they no
        # longer crowd each other) and leaves side margins for the lat labels.
        ax = fig.add_axes([0.06, 0.178, 0.88, 0.725], projection=ccrs.PlateCarree())
        ax.set_extent(WORLD, crs=ccrs.PlateCarree())
        # Ocean/land fill (z=0) + coast/border lines (z=3) come from here; the
        # twilight shading below sits BETWEEN them so geography stays legible.
        wm.draw_geo_cyan(ax)

        # ---- Graticule: 30° lat/lon lines, labelled on the sides (lat) and the
        #      bottom (lon). Top labels are off (they'd run into the header); the
        #      colorbar sits in the gap below the bottom lon labels. ------------
        import matplotlib.ticker as _mticker
        gl = ax.gridlines(draw_labels=True, linewidth=0.9, color=wm.GRIDLINE_COLOR,
                          alpha=0.45, linestyle='--', zorder=2.5)
        gl.top_labels = False
        gl.xlocator = _mticker.FixedLocator(list(range(-180, 181, 30)))
        gl.ylocator = _mticker.FixedLocator(list(range(-90, 91, 30)))
        gl.xlabel_style = wm.LABEL_STYLE
        gl.ylabel_style = wm.LABEL_STYLE

        # ---- Night side: stacked twilight tiers (astro palette) ----------
        # Bands run bottom level up (night, astro, naut, civil); derive the
        # rgba fill straight from the tier table so it can never drift from the
        # legend. _SUNMAP_NIGHT_TIERS is ordered civil->night, so reverse it.
        night_levels = [-90.0, -18.0, -12.0, -6.0, 0.0]
        night_rgba = [tuple(_rgb) + (_a,)
                      for (_top, _rgb, _a, _lbl) in reversed(_SUNMAP_NIGHT_TIERS)]
        ax.contourf(gx, gy, alt, levels=night_levels, colors=night_rgba,
                    transform=ccrs.PlateCarree(), zorder=1.5)

        # ---- Day side: warm solar-altitude gradient (where the Sun is up) -
        day_cmap = SUNMAP_DAY_CMAP
        # Smooth continuous glow (pcolormesh, night side masked out) so the
        # daylit hemisphere reads as sunlight rather than a stack of hard
        # contour "bullseye" rings. The mappable still feeds the colorbar.
        day_field = np.ma.masked_less(alt, 0.0)
        day_cf = ax.pcolormesh(gx, gy, day_field, cmap=day_cmap,
                              vmin=0.0, vmax=90.0, shading='auto',
                              alpha=SUNMAP_DAY_ALPHA,
                              transform=ccrs.PlateCarree(), zorder=1.45)

        # ---- Twilight tier lines + the terminator ------------------------
        tier_ls = ax.contour(gx, gy, alt, levels=[-18.0, -12.0, -6.0],
                             colors=['#3a4a63', '#4a6a8f', '#7aa7d0'],
                             linewidths=0.8, linestyles=':', alpha=0.75,
                             transform=ccrs.PlateCarree(), zorder=3.3)
        term = ax.contour(gx, gy, alt, levels=[0.0], colors='#ffd27f',
                          linewidths=1.9, linestyles='--',
                          transform=ccrs.PlateCarree(), zorder=3.5)
        try:
            term.set(path_effects=[pe.Stroke(linewidth=3.2, foreground='black'),
                                   pe.Normal()])
        except Exception:
            pass

        # ---- Sub-solar Sun glyph + antisolar (solar-midnight) mark -------
        try:
            sun_img = make_sun_image(px=160, with_glow=True)
            ab = AnnotationBbox(OffsetImage(sun_img, zoom=0.30), (slon, slat),
                                frameon=False, xycoords=ax.transData, pad=0.0,
                                zorder=4.2)
            ax.add_artist(ab)
        except Exception as _e:
            logging.debug(f"sun glyph placement failed ({_e}); using a marker.")
            ax.plot(slon, slat, marker='o', ms=13, mfc='#fff2b0', mec='black',
                    mew=1.5, transform=ccrs.PlateCarree(), zorder=4.2)
        ax.plot(slon, slat, marker='+', ms=9, mec='#7a3d00', mew=1.2,
                transform=ccrs.PlateCarree(), zorder=4.3)

        # ---- Lat/lon glass tray, header, colorbar ------------------------
        tray = wm.add_map_glass_tray(fig, ax)
        title = "Global Daylight & Twilight"
        subtitle = (f"Where the Sun is up · civil / nautical / astronomical "
                    f"twilight  ·  valid {when:%a %d %b %Y  %H:%M} UTC")
        wm.draw_glass_map_header(fig, title, subtitle, x0=0.06, width=0.88,
                                 tray=tray, badge_text="FROSTBYTE", ax=ax)
        _pre_cb_axes = list(fig.axes)
        wm.add_clean_colorbar(fig, ax, day_cf, "Solar altitude on the daylit side (°)")
        # Lift the colorbar so it sits snug under the map, opening a clean strip
        # of dark background beneath it for the twilight key (below).
        for _cba in fig.axes:
            if _cba not in _pre_cb_axes:
                _cbp = _cba.get_position()
                _cba.set_position([_cbp.x0, 0.123, _cbp.width, _cbp.height])
                break

        # ---- Twilight key -------------------------------------------------
        # A centered horizontal strip on the dark background beneath the
        # colorbar, rather than a corner box on the map. This keeps the key off
        # the Arctic landmass (it used to cover Alaska) and mirrors the centered
        # header + colorbar, so the layout stays symmetric.
        handles = [Patch(facecolor=(1.00, 0.86, 0.55), edgecolor='#ffd27f',
                         linewidth=1.2, label="Daylight — Sun above horizon")]
        for _top, _rgb, _a, _lbl in _SUNMAP_NIGHT_TIERS:
            handles.append(Patch(facecolor=_rgb, edgecolor='#33465e',
                                 linewidth=0.8, label=_lbl))
        leg = fig.legend(handles=handles, loc='lower center',
                         bbox_to_anchor=(0.5, 0.004), ncol=len(handles),
                         fontsize=9.0, title="Solar illumination", framealpha=0.9,
                         borderpad=0.6, labelspacing=0.5, handlelength=1.5,
                         handletextpad=0.5, columnspacing=1.5)
        try:
            leg.set_zorder(12)
            leg.get_title().set_color('white')
            leg.get_title().set_fontweight('bold')
            for _t in leg.get_texts():
                _t.set_color('white')
            _frost_legend(leg)
        except Exception:
            pass

        # Sub-solar readout, bottom-right (mirrors radio_hf's legend box).
        ax.text(0.992, 0.014,
                f"Sub-solar point  {abs(slat):.1f}°{'N' if slat >= 0 else 'S'}, "
                f"{abs(slon):.1f}°{'E' if slon >= 0 else 'W'}  (local solar noon)",
                transform=ax.transAxes, fontsize=9, color='white',
                fontweight='bold', va='bottom', ha='right', zorder=10,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()],
                bbox=dict(facecolor=wm.LAND_COLOR, edgecolor='black',
                          boxstyle='round,pad=0.3', alpha=0.85))

        # ---- Save (timestamped + static) through the shared choke point --
        buf = io.BytesIO()
        plt.savefig(buf, format='png', facecolor=fig.get_facecolor())
        plt.close(fig)
        _od = fb_paths.output_dir()
        dyn = os.path.join(_od, f"astro_sunmap_{when:%Y%m%d_%H%M}Z.png")
        buf.seek(0)
        wm.save_map_buf(buf, dyn)
        buf.seek(0)
        wm.save_map_buf(buf, os.path.join(_od, "astro_sunmap.png"))

    except (AttributeError, ValueError, TypeError) as e:
        logging.error(f"Error building the sun map: {e}", exc_info=True)
        print(f"Error: {e}")
    except Exception as e:
        logging.error(f"An unexpected error occurred: {e}", exc_info=True)
        print(f"An unexpected error occurred: {e}")


def print_help():
    help_text = """
**Astro Script Help**
Provides sunrise, sunset, moon phase, twilight info, and solar system overview.

**Usage:**
Run the script and follow the prompts.

**Arguments:**
1. `location`: (Required) An ICAO airport code or a lat/lon pair.
   - *Examples:* `kmge`, `egll`, `34.0522/-118.2437`
2. `date`: (Optional) Date in 'YYYYMMDD' format.
   - *Example:* `20260628`
   - *Default:* Defaults to today's date at the specified location.
3. `time`: (Optional) Time in 'HH:MM' format (24-hour local time).
   - *Example:* `14:30`
   - *Default:* Defaults to the current local time at the specified location.

The optional date and time can be given in either order; they are
recognized by their format (a `:` means time, 8 digits = YYYYMMDD date).

**Global daylight / twilight world map:**
Use the keyword `sunmap` in place of a location to render a PlateCarree
world map (−180..180) showing where the Sun is up, shaded with the civil /
nautical / astronomical twilight tiers on the night side.
   - *Examples:* `sunmap`, `sunmap 20260628 18:30`, `sunmap 18:30`
   - The optional date and time are interpreted as **UTC** (a world map has
     no single local zone); both default to now. Saves `astro_sunmap.png`.
"""
    print(help_text)

_SUNMAP_KEYWORDS = ('sunmap', 'sun-map', 'daynight', 'day-night', 'worldsun',
                    'twilightmap', 'terminator')

def main(argv=None):
    """The command line, as a function. `__main__` and the interactive hook both
    come through here, so an in-process render dispatches on exactly the same
    argv the CLI does and there is no second entry point to keep in step."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        location_arg = argv[0]
        # Extra args may be a date and/or a time, in any order -- classify by
        # format so old "astro.py LOC HH:MM" calls keep working unchanged.
        date_arg = None
        time_arg = None
        also_polar_arg = None
        interactive_arg = False
        light_arg = False
        # Global daylight/twilight world map -- no location; date/time are UTC.
        if location_arg.lower() in _SUNMAP_KEYWORDS:
            for extra in argv[1:]:
                extra = extra.strip()
                if re.match(r'^([01]?[0-9]|2[0-3]):[0-5][0-9]$', extra):
                    time_arg = extra
                elif (re.match(r'^\d{8}$', extra)
                      or re.match(r'^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$', extra)):
                    date_arg = extra
            generate_sun_map(date_arg, time_arg)
            return
        for extra in argv[1:]:
            extra = extra.strip()
            if re.match(r'^([01]?[0-9]|2[0-3]):[0-5][0-9]$', extra):
                time_arg = extra
            elif re.match(r'^\d{8}$', extra) or re.match(r'^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$', extra):
                date_arg = extra
            elif extra.lower() in ('polar', '--polar'):
                also_polar_arg = True
            elif extra.lower() in ('nopolar', 'no-polar', '--nopolar'):
                also_polar_arg = False
            elif extra.lower() in ('-i', '--interactive', 'interactive'):
                interactive_arg = True
            elif extra.lower() in ('-l', '--light', 'light', 'print'):
                light_arg = True
        generate_astro_plot(location_arg, time_arg, date_arg,
                            also_polar=also_polar_arg,
                            interactive=interactive_arg or _INTERACTIVE_CAPTURE,
                            light=light_arg)
        return

    print("--- Standalone Astronomical Plot Generator ---")
    print("Type 'help' for instructions or 'quit' to exit.")

    try:
        while True:
            location = input("\nEnter location (ICAO or lat/lon): ").strip()

            if not location: continue
            if location.lower() == 'help':
                print_help()
                continue
            if location.lower() == 'quit': break

            if location.lower() in _SUNMAP_KEYWORDS:
                date_str = input("Enter UTC date (YYYYMMDD, press Enter for today): ").strip()
                time_str = input("Enter UTC time (HH:MM, press Enter for now): ").strip()
                generate_sun_map(date_str or None, time_str or None)
                continue

            date_str = input("Enter date (YYYYMMDD, press Enter for today): ").strip()
            time_str = input("Enter time (HH:MM, press Enter for now): ").strip()
            generate_astro_plot(location, time_str or None, date_str or None)

    except KeyboardInterrupt:
        print("\nExiting script.")
    except Exception as e:
        logging.error(f"A critical error occurred: {e}", exc_info=True)
        print(f"A critical error occurred: {e}")


def render_interactive(argv):
    """FrostByte interactive hook: run the SAME pipeline the command line runs
    and hand the GUI the live figures instead of writing PNGs.

    The capture rides on the `plt.close()` every figure here already ends with
    (see fb_figcapture), so there is no second rendering path to keep in step.
    On top of the generic capture this does two astro-specific things: it forces
    the interactive path on -- which is what builds the hover bodies -- and it
    carries each figure's own page label and running order across, so the viewer
    opens on the poster rather than on whichever figure happened to close first.
    """
    global _INTERACTIVE_CAPTURE
    import fb_figcapture
    _INTERACTIVE_CAPTURE = True
    try:
        pages = fb_figcapture.run(main, argv)
    finally:
        _INTERACTIVE_CAPTURE = False
    for page in pages:
        title = getattr(page.fig, "_fb_page_title", None)
        if title:
            page.title = title
        panels = getattr(page.fig, "_fb_hover_panels", None)
        if panels:
            page.panels = panels
    # Capture order is close order, and the standalone dome is flushed to disk
    # before the poster it was cut from. Sort back into reading order, leaving
    # anything unlabeled at the end in the order it was drawn.
    pages.sort(key=lambda pg: getattr(pg.fig, "_fb_page_order", 99))
    return pages


if __name__ == "__main__":
    main()
