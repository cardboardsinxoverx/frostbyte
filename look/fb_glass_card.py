"""FrostByte — "FrostByte Glass" card primitives (the written-product look).

The map suite has one house style; the WRITTEN products (forecast discussions,
briefings) now have another, and this is it. Same brand tokens as the GUI — they
are read straight out of frostbyte_theme.json, so retheming the app rethemes the
cards — but laid out like a document rather than a chart: glass panels, inset
stat tiles, mono chips, meters.

WHY THIS IS NOT MATPLOTLIB-AS-USUAL. Everything here is drawn in a single
full-figure axes whose data coordinates ARE pixels, with y increasing DOWNWARD:

    fig 13.0 in x DPI 150  ->  1950 px wide, and 1 data unit == 1 px

so a layout written against the design spec ("58 px margin, 44 px title, 16 px
radius") transfers literally, corners stay round because the aspect is 1:1 by
construction, and nothing has to be re-derived in figure fractions.

TWO PASSES, AND THAT IS THE POINT. A card's height is not known until its text
has been wrapped, and text cannot be wrapped after the figure exists without
guessing. So every method here works in DRY mode as well: `Card(width, None)`
builds no figure, draws nothing, and returns exactly the geometry the real pass
will produce. Measure with a dry card, create the real one at the height it
reported, run the identical layout code. Measurement is done with
`TextToPath.get_text_width_height_descent`, which needs no canvas — that is what
makes the dry pass possible at all.

FONTS SHIP WITH THE APP. Exo 2 / Inter / JetBrains Mono live in fonts/ and are
handed to matplotlib at import — no system install, no fc-cache, no sudo, and
every interpreter and packaged build sees the same faces. Each is still a STACK
ending in a font matplotlib always bundles, so a checkout missing fonts/ renders
in DejaVu rather than failing. See fonts/README.md before adding a face: static
instances only, and check glyph coverage.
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
import os
import re
import json
import logging
from functools import lru_cache

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib.patches import FancyBboxPatch, Circle, Polygon
from matplotlib.path import Path
from matplotlib.patches import PathPatch
from matplotlib.lines import Line2D
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.textpath import TextToPath

log = logging.getLogger("fb_glass_card")

DPI = 150
PT = 72.0 / DPI                 # points per pixel: multiply px by this for a size


# ===========================================================================
# TOKENS
# ===========================================================================
# Defaults mirror the "FrostByte" block of frostbyte_theme.json. The file is the
# source of truth; these exist so an install missing it still renders on-brand.
_DEFAULTS = {
    "bg": "#14161C", "surface": "#1C1F28", "surface_high": "#242835",
    "inset": "#0F1116", "border": "#2C3242", "border_muted": "#20242F",
    "accent": "#3E37B3", "cyan": "#1FC4E8", "cyan_bright": "#41E4FF",
    "text": "#E6E9F0", "text_muted": "#9AA3B4", "text_faint": "#6B7385",
    "success": "#5FD08A", "warning": "#E7B34D", "danger": "#E0685F",
}


def _load_tokens():
    path = os.path.join(_fb_sources.ROOT,
                        "frostbyte_theme.json")
    tok = dict(_DEFAULTS)
    try:
        with open(path, encoding="utf-8") as f:
            tok.update({k: v for k, v in (json.load(f).get("FrostByte") or {}).items()
                        if isinstance(v, str) and v.startswith("#")})
    except Exception as e:                                # noqa: BLE001
        log.info("theme tokens unavailable (%s) — using built-in defaults", e)
    return tok


T = _load_tokens()
BG = T["bg"]
SURFACE = T["surface"]
SURFACE_HI = T["surface_high"]
INSET = T["inset"]
BORDER = T["border"]
BORDER_MUTED = T["border_muted"]
ACCENT = T["accent"]
CYAN = T["cyan"]
CYAN_BRIGHT = T["cyan_bright"]
TEXT = T["text"]
MUTED = T["text_muted"]
FAINT = T["text_faint"]
SUCCESS = T["success"]
WARNING = T["warning"]
DANGER = T["danger"]

# Card body is a barely-there vertical gradient; the second stop is the first
# nudged darker, which is what reads as "glass" rather than "flat rectangle".
SURFACE_2 = "#191C24"


def alpha(color, a):
    """`color` at opacity `a`, as an RGBA tuple."""
    r, g, b = mcolors.to_rgb(color)
    return (r, g, b, a)


def mix(c1, c2, f):
    """`c1` blended `f` of the way toward `c2`."""
    a, b = np.array(mcolors.to_rgb(c1)), np.array(mcolors.to_rgb(c2))
    return mcolors.to_hex(np.clip(a + (b - a) * f, 0, 1))


# ===========================================================================
# FONTS
# ===========================================================================
_STACKS = {
    "title": ("Exo 2", "Exo2", "Titillium Web", "DejaVu Sans"),
    "body": ("Inter", "Inter Tight", "Roboto", "DejaVu Sans"),
    "mono": ("JetBrains Mono", "Roboto Mono", "DejaVu Sans Mono"),
}

# The design faces ship WITH the app, in fonts/, and are handed to matplotlib
# directly rather than installed on the machine. Three reasons, all of them
# things that bit this suite already:
#
#   * A system install is per-machine and per-environment. This repo runs under
#     two interpreters with two matplotlib font caches, and they disagreed —
#     one rendered body copy in DejaVu, the other in Roboto. Registering here
#     means every environment, and the packaged Windows/Linux build, sees the
#     same faces.
#   * STATIC INSTANCES ONLY, NEVER A VARIABLE FONT. matplotlib reads a variable
#     font's default instance and nothing else, so a `Family[wght].ttf` gives
#     you Regular and silently substitutes for bold. That is exactly what the
#     machine's Roboto does — it registers 400 and 500 and no bold face, and
#     matplotlib says so ("Failed to find font weight bold, now using 500") in a
#     warning easy to scroll past. One file per weight, always.
#   * No fc-cache, no sudo, no install step in the beta packaging.
#
# Drop more weights in fonts/ and they are picked up automatically; nothing
# here needs a list of filenames.
FONT_DIR = os.path.join(_fb_sources.ROOT, "fonts")


def _register_bundled_fonts():
    """Add fonts/*.ttf|otf to matplotlib's font manager. Never fatal: a missing
    face just falls through to the next name in its stack."""
    added = 0
    try:
        from matplotlib import font_manager as _fm
        known = {os.path.basename(f.fname) for f in _fm.fontManager.ttflist}
        for name in sorted(os.listdir(FONT_DIR)):
            if name.lower().endswith((".ttf", ".otf")) and name not in known:
                _fm.fontManager.addfont(os.path.join(FONT_DIR, name))
                added += 1
    except Exception as e:                                # noqa: BLE001
        log.info("bundled fonts unavailable (%s: %s)", type(e).__name__, e)
    return added


_register_bundled_fonts()


@lru_cache(maxsize=8)
def family(kind):
    """First installed family of the stack. Falls back to DejaVu, which
    matplotlib bundles, so this can never fail."""
    for fam in _STACKS[kind]:
        try:
            if findfont(FontProperties(family=fam), fallback_to_default=False):
                return fam
        except Exception:                                 # noqa: BLE001
            continue
    return _STACKS[kind][-1]


@lru_cache(maxsize=256)
def _fp(kind, size_px, weight):
    return FontProperties(family=family(kind), size=size_px * PT, weight=weight)


_T2P = TextToPath()


def _esc(s):
    # A bare '$' would be read as mathtext by both the measurer and the drawer.
    return str(s).replace('$', r'\$')


@lru_cache(maxsize=16384)
def text_width(s, kind="body", size_px=21.0, weight="normal"):
    """Advance width of `s` in PIXELS. Advance, not ink extent — so a trailing
    space measures, which is what greedy wrapping needs."""
    if not s:
        return 0.0
    w, _h, _d = _T2P.get_text_width_height_descent(
        _esc(s), _fp(kind, float(size_px), weight), False)
    return w / PT


def tracked_width(s, kind="mono", size=12.5, weight="bold", em=0.0):
    """Width of `s` set with `em` of letter-spacing, in pixels.

    TRACKING IS REAL HERE, NOT FAKED WITH FILLER GLYPHS. The first version of
    this module interleaved thin spaces, which is the usual matplotlib trick and
    which broke the moment the design fonts arrived: JetBrains Mono has no
    U+2009, so every chip, every stat caption and both footers came out as rows
    of tofu boxes. Spacing a string is a LAYOUT problem, so `Card.text` walks the
    characters and this measures the same walk. No glyph has to exist for it to
    work, and the amount is exact rather than whatever a filler happens to be.

    `em` is a fraction of the point size: ~0.2 is normal tracking, ~0.38 wide.
    """
    s = str(s)
    if not em or len(s) < 2:
        return text_width(s, kind, size, weight)
    return (sum(text_width(ch, kind, size, weight) for ch in s)
            + em * size * (len(s) - 1))


def chip_width(s, h=30, size=12.5, glyph=None, spacing=0.2, weight="bold"):
    """Width `Card.chip` will occupy — so a row of them can be fitted to the
    space available BEFORE any of them is drawn."""
    return (tracked_width(s, "mono", size, weight, spacing) + 26.0
            + ((h * 0.42 + 12) if glyph else 0.0))


def fit_size(s, max_w, kind="mono", size=11.5, weight="bold", spacing=0,
             min_size=8.5, step=0.5):
    """Largest size at or below `size` at which `s` fits in `max_w` px.

    Tracked uppercase captions are the widest thing on a card relative to the
    box holding them, and a stat tile whose label spills into its neighbour
    looks broken in a way a slightly smaller label never does.
    """
    while size > min_size and tracked_width(s, kind, size, weight, spacing) > max_w:
        size -= step
    return size


# ===========================================================================
# GLYPHS
# ===========================================================================
# Vector, not font glyphs and never emoji: the house rule for written products
# is no emoji, and a Unicode weather symbol is a coverage lottery across
# machines. Each is drawn in a unit box centred on (0, 0) with y DOWN, then
# scaled — so they stay crisp at any badge size.
def _bolt(ax, cx, cy, s, color, z):
    pts = [(0.10, -0.50), (-0.30, 0.08), (-0.03, 0.08), (-0.12, 0.50),
           (0.30, -0.10), (0.03, -0.10)]
    ax.add_patch(Polygon([(cx + x * s, cy + y * s) for x, y in pts],
                         closed=True, facecolor=color, edgecolor='none', zorder=z))


def _thermo(ax, cx, cy, s, color, z):
    ax.add_patch(FancyBboxPatch((cx - 0.11 * s, cy - 0.46 * s), 0.22 * s, 0.62 * s,
                                boxstyle="round,pad=0,rounding_size={}".format(0.11 * s),
                                facecolor=color, edgecolor='none', zorder=z))
    ax.add_patch(Circle((cx, cy + 0.26 * s), 0.25 * s, facecolor=color,
                        edgecolor='none', zorder=z))


def _wind(ax, cx, cy, s, color, z):
    # Straight bars read as a hamburger menu; each stroke gets a hooked end so
    # it reads as moving air.
    lw = max(1.2, 0.11 * s)
    for dy, right, hook in ((-0.28, 0.30, 1), (0.00, 0.42, -1), (0.28, 0.16, 1)):
        v = [(-0.44, dy), (right, dy), (right + 0.13, dy + 0.13 * hook),
             (right + 0.02, dy + 0.24 * hook)]
        codes = [Path.MOVETO, Path.LINETO, Path.CURVE3, Path.CURVE3]
        ax.add_patch(PathPatch(Path([(cx + px * s, cy + py * s) for px, py in v],
                                    codes), facecolor='none', edgecolor=color,
                               lw=lw, capstyle='round', joinstyle='round',
                               zorder=z))


def _check(ax, cx, cy, s, color, z):
    ax.add_line(Line2D([cx - 0.36 * s, cx - 0.08 * s, cx + 0.38 * s],
                       [cy + 0.02 * s, cy + 0.30 * s, cy - 0.30 * s],
                       color=color, lw=max(1.6, 0.15 * s), solid_capstyle='round',
                       solid_joinstyle='round', zorder=z))


def _drop(ax, cx, cy, s, color, z):
    v = [(0, -0.50), (0.34, 0.02), (0.34, 0.20), (0, 0.50),
         (-0.34, 0.20), (-0.34, 0.02), (0, -0.50)]
    codes = [Path.MOVETO, Path.CURVE3, Path.CURVE3, Path.CURVE3,
             Path.CURVE3, Path.CURVE3, Path.CURVE3]
    ax.add_patch(PathPatch(Path([(cx + x * s, cy + y * s) for x, y in v], codes),
                           facecolor=color, edgecolor='none', zorder=z))


def _snow(ax, cx, cy, s, color, z):
    for ang in (90, 30, 150):
        a = np.radians(ang)
        dx, dy = np.cos(a) * 0.46 * s, np.sin(a) * 0.46 * s
        ax.add_line(Line2D([cx - dx, cx + dx], [cy - dy, cy + dy], color=color,
                           lw=max(1.2, 0.10 * s), solid_capstyle='round', zorder=z))


def _sun(ax, cx, cy, s, color, z):
    ax.add_patch(Circle((cx, cy), 0.22 * s, facecolor=color, edgecolor='none',
                        zorder=z))
    for ang in range(0, 360, 45):
        a = np.radians(ang)
        ax.add_line(Line2D([cx + np.cos(a) * 0.33 * s, cx + np.cos(a) * 0.48 * s],
                           [cy + np.sin(a) * 0.33 * s, cy + np.sin(a) * 0.48 * s],
                           color=color, lw=max(1.1, 0.09 * s),
                           solid_capstyle='round', zorder=z))


def _warn(ax, cx, cy, s, color, z):
    ax.add_patch(Polygon([(cx, cy - 0.46 * s), (cx + 0.50 * s, cy + 0.40 * s),
                          (cx - 0.50 * s, cy + 0.40 * s)], closed=True,
                         facecolor='none', edgecolor=color,
                         lw=max(1.3, 0.11 * s), joinstyle='round', zorder=z))
    ax.add_line(Line2D([cx, cx], [cy - 0.16 * s, cy + 0.12 * s], color=color,
                       lw=max(1.3, 0.11 * s), solid_capstyle='round', zorder=z))
    ax.add_patch(Circle((cx, cy + 0.26 * s), 0.055 * s, facecolor=color,
                        edgecolor='none', zorder=z))


GLYPHS = {"storm": _bolt, "heat": _thermo, "wind": _wind, "calm": _check,
          "rain": _drop, "winter": _snow, "cold": _snow, "sun": _sun,
          "air": _wind, "alert": _warn, "warn": _warn}

# Every hazard kind the writer may emit, and the accent it draws in. `calm` is
# green on purpose: "no severe weather expected" is good news and should not
# wear the same colour as a threat.
KIND_COLOR = {"storm": CYAN, "heat": WARNING, "cold": CYAN_BRIGHT,
              "winter": CYAN_BRIGHT, "wind": CYAN, "rain": CYAN,
              "air": WARNING, "sun": WARNING, "calm": SUCCESS,
              "alert": WARNING}


def kind_of(k):
    k = (k or "").strip().lower()
    return k if k in GLYPHS else "storm"


# ===========================================================================
# CARD
# ===========================================================================
class Card:
    """A page in pixel space. `height=None` builds nothing and only measures."""

    def __init__(self, width=1950, height=None):
        self.W = float(width)
        self.H = float(height) if height else 0.0
        self.dry = height is None
        self.fig = self.ax = None
        if self.dry:
            return
        self.fig = plt.figure(figsize=(self.W / DPI, self.H / DPI), dpi=DPI,
                              facecolor=BG)
        ax = self.fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.set_xlim(0, self.W)
        ax.set_ylim(self.H, 0)              # y DOWN, like the design spec
        ax.set_autoscale_on(False)
        ax.axis('off')
        ax.patch.set_alpha(0.0)
        self.ax = ax
        self._background()

    # --- background --------------------------------------------------------
    def _background(self):
        """Flat brand background plus the two off-canvas glows. Computed at low
        resolution and interpolated: the gradient is smooth by nature, and a
        full-size array here costs more than the whole rest of the render."""
        h, w = 220, int(220 * self.W / self.H)
        yy, xx = np.mgrid[0:h, 0:w]
        img = np.tile(np.array(mcolors.to_rgb(BG)), (h, w, 1))
        for cx, cy, rad, col, a in ((0.0, 0.0, 0.95, CYAN, 0.075),
                                    (1.0, 1.0, 1.05, ACCENT, 0.14)):
            d = np.hypot((xx / w - cx), (yy / h - cy) * (self.H / self.W))
            f = np.clip(1.0 - d / rad, 0, 1) ** 2
            img += (np.array(mcolors.to_rgb(col)) - img) * (f * a)[..., None]
        self.ax.imshow(np.clip(img, 0, 1), extent=[0, self.W, self.H, 0],
                       origin='upper', aspect='auto', interpolation='bilinear',
                       zorder=0)

    # --- panels ------------------------------------------------------------
    def panel(self, x, y, w, h, radius=16, fill=SURFACE, fill2=None,
              border=BORDER, lw=1.0, highlight=0.045, z=2, left_bar=None,
              left_bar_w=5.0):
        """A glass panel: gradient body, hairline border, inset top highlight.

        `left_bar` draws the accent stripe the alert ribbon uses — clipped to the
        panel so it inherits the rounded corners instead of poking out of them.
        """
        if self.dry:
            return h
        box = FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0,rounding_size={}".format(radius),
            facecolor='none' if fill2 else fill, edgecolor=border, lw=lw, zorder=z)
        self.ax.add_patch(box)
        if fill2:
            n = 64
            grad = np.zeros((n, 1, 3))
            c1, c2 = np.array(mcolors.to_rgb(fill)), np.array(mcolors.to_rgb(fill2))
            for i in range(n):
                grad[i, 0] = c1 + (c2 - c1) * (i / (n - 1.0))
            if highlight:
                hl = np.array(mcolors.to_rgb("#E6E9F0"))
                grad[0, 0] += (hl - grad[0, 0]) * highlight
            im = self.ax.imshow(grad, extent=[x, x + w, y + h, y], origin='upper',
                                aspect='auto', interpolation='bilinear', zorder=z - 0.1)
            im.set_clip_path(box)
        if left_bar:
            # A plain rectangle CLIPPED to the panel: its outer corners inherit
            # the panel's radius and its inner edge stays square, which is what
            # a CSS left-border does and what drawing a rounded stripe does not.
            from matplotlib.patches import Rectangle
            bar = Rectangle((x, y), left_bar_w, h, facecolor=left_bar,
                            edgecolor='none', zorder=z + 0.2)
            self.ax.add_patch(bar)
            bar.set_clip_path(box)
        return h

    def inset(self, x, y, w, h, radius=11, fill=INSET, border=BORDER_MUTED, z=3):
        return self.panel(x, y, w, h, radius=radius, fill=fill, fill2=None,
                          border=border, lw=1.0, highlight=0, z=z)

    def rule(self, x0, y, x1, color=BORDER, lw=1.0, z=3):
        if not self.dry:
            self.ax.add_line(Line2D([x0, x1], [y, y], color=color, lw=lw, zorder=z))

    def accent_rule(self, x, y, w=190, h=3, z=3):
        """The short cyan-to-indigo underline that closes the headline block."""
        if self.dry:
            return
        n = 48
        grad = np.zeros((1, n, 3))
        c1, c2 = np.array(mcolors.to_rgb(CYAN)), np.array(mcolors.to_rgb(ACCENT))
        for i in range(n):
            grad[0, i] = c1 + (c2 - c1) * (i / (n - 1.0))
        self.ax.imshow(grad, extent=[x, x + w, y + h, y], origin='upper',
                       aspect='auto', interpolation='bilinear', zorder=z)

    # --- text --------------------------------------------------------------
    def text(self, x, y, s, size=21, kind="body", weight="normal", color=TEXT,
             va="top", ha="left", z=5, spacing=0):
        """One run of text. Returns its width.

        `spacing` is letter-spacing as a fraction of the point size (0.2 normal,
        0.38 wide). Tracked text is drawn CHARACTER BY CHARACTER at computed
        offsets — see tracked_width for why it is not done with filler glyphs.
        Safe to do because hinting is off at save time, so a walked position and
        a measured one are the same number.
        """
        s = "" if s is None else str(s)
        if not s:
            return 0.0
        if not spacing:
            if not self.dry:
                self.ax.text(x, y, _esc(s), fontsize=size * PT, color=color,
                             fontfamily=family(kind), fontweight=weight,
                             va=va, ha=ha, zorder=z)
            return text_width(s, kind, size, weight)

        w = tracked_width(s, kind, size, weight, spacing)
        if not self.dry:
            cx = x - (w if ha == "right" else w / 2.0 if ha == "center" else 0.0)
            gap = spacing * size
            for ch in s:
                if not ch.isspace():
                    self.ax.text(cx, y, _esc(ch), fontsize=size * PT, color=color,
                                 fontfamily=family(kind), fontweight=weight,
                                 va=va, ha="left", zorder=z)
                cx += text_width(ch, kind, size, weight) + gap
        return w

    def rich(self, x, y, w, spans, size=21, line_h=None, kind="body", z=5):
        """Wrap and draw styled spans. Returns the height used.

        Everything needing more than one look inside a paragraph comes through
        here: bolded key phrases, the cyan headline focus, a green "no severe
        expected" tail on an otherwise white sentence.
        """
        line_h = line_h or round(size * 1.66)
        lines = _wrap_words(spans, w, size, kind)
        if not self.dry:
            for i, line in enumerate(lines):
                cx = x
                # ONE text call per style RUN, not per word. Matplotlib hints
                # glyph advances at draw time and my measurements are unhinted,
                # so a per-word walk accumulates sub-pixel drift and eats the
                # space after a long word ("transitioningto isolated" — seen on
                # a live run). Handing whole runs to matplotlib makes the
                # spacing inside a run its problem, and it gets it exactly
                # right; only the few style boundaries rely on my numbers.
                for text, weight, color in _runs_of(line):
                    self.ax.text(cx, y + i * line_h, _esc(text),
                                 fontsize=size * PT, color=color,
                                 fontfamily=family(kind), fontweight=weight,
                                 va="top", ha="left", zorder=z)
                    cx += text_width(text, kind, size, weight)
        return line_h * len(lines)

    def paragraph(self, x, y, w, s, size=21, line_h=None, color=TEXT,
                  kind="body", weight="normal", bold_color=None, z=5):
        """Wrapped body copy with inline **bold**. Returns the height used.

        Bold is a real part of this design — the reader's eye lands on the two
        or three phrases that carry the forecast — so the writer marks them and
        this lays them out run by run. Malformed markers degrade to plain text
        rather than printing asterisks.
        """
        line_h = line_h or round(size * 1.66)
        used = 0
        for para in str(s or "").split("\n"):
            spans = styled(para, color, weight=weight, bold_color=bold_color)
            if spans:
                used += self.rich(x, y + used, w, spans, size=size,
                                  line_h=line_h, kind=kind, z=z)
        return used

    def wrapped_height(self, w, s, size=21, line_h=None, kind="body",
                       weight="normal"):
        """Height `paragraph` would take, without drawing — for sizing a panel
        before its contents are placed."""
        line_h = line_h or round(size * 1.66)
        total = 0
        for para in str(s or "").split("\n"):
            spans = styled(para, TEXT, weight=weight)
            if spans:
                total += line_h * len(_wrap_words(spans, w, size, kind))
        return total

    # --- components --------------------------------------------------------
    def chip(self, x, y, s, h=30, size=12.5, color=MUTED, border=BORDER,
             fill=SURFACE, glyph=None, spacing=0.2, weight="bold", z=4):
        """A mono metadata pill. Returns its width so chips can be laid in a row."""
        w = chip_width(s, h=h, size=size, glyph=glyph, spacing=spacing,
                       weight=weight)
        pad = 13.0
        gw = (h * 0.42 + 12) if glyph else 0.0
        if not self.dry:
            self.panel(x, y, w, h, radius=h / 3.4, fill=fill, border=border,
                       highlight=0, z=z)
            if glyph:
                GLYPHS[kind_of(glyph)](self.ax, x + pad + h * 0.21, y + h / 2,
                                       h * 0.42, color, z + 1)
            self.text(x + pad + gw, y + h / 2 + 0.5, s, size=size, kind="mono",
                      weight=weight, color=color, va="center", spacing=spacing,
                      z=z + 1)
        return w

    def icon_badge(self, x, y, s=44, glyph="storm", color=CYAN, z=4):
        self.inset(x, y, s, s, radius=s / 4.0, z=z)
        if not self.dry:
            GLYPHS[kind_of(glyph)](self.ax, x + s / 2, y + s / 2, s * 0.44,
                                   color, z + 1)
        return s

    def section_head(self, x, y, w, s, size=15.5, color=CYAN, z=5):
        """Cyan tracked label with a hairline running out to the column edge."""
        tw = self.text(x, y, s.upper(), size=size, kind="title", weight="bold",
                       color=color, spacing=0.32, z=z)
        self.rule(x + tw + 18, y + size * 0.55, x + w, color=BORDER, lw=1.0, z=z)
        return size * 1.5

    def stat_tile(self, x, y, w, h, label, value, unit=None, z=3):
        """One cell of the storm-ingredients grid: faint caption, big number.

        The unit rides beside the value at a smaller size rather than inside it,
        so a column of numbers still lines up as numbers.
        """
        self.inset(x, y, w, h, z=z)
        cap, room = str(label).upper(), w - 28
        # Give up the tracking before the point size: a caption that has shrunk
        # to fit reads as an error, a caption set tight does not.
        for sp in (0.2, 0.1, 0):
            ls = fit_size(cap, room, "mono", 11.5, "bold", spacing=sp, min_size=9.0)
            if tracked_width(cap, "mono", ls, "bold", sp) <= room:
                break
        self.text(x + 15, y + 13, cap, kind="mono", weight="bold", color=FAINT,
                  spacing=sp, size=ls, z=z + 1)
        vw = self.text(x + 15, y + h - 16, str(value), size=22, kind="title",
                       weight="bold", color=TEXT, va="baseline", z=z + 1)
        if unit:
            self.text(x + 15 + vw + 6, y + h - 16, str(unit), size=12.5,
                      kind="body", color=MUTED, va="baseline", z=z + 1)
        return h

    def meter(self, x, y, w, frac, color=CYAN, h=6, z=4):
        """Confidence bar: dim track in the same hue, solid fill over it."""
        if self.dry:
            return h
        self.ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size={}".format(h / 2),
            facecolor=alpha(color, 0.20), edgecolor='none', zorder=z))
        f = max(0.04, min(1.0, float(frac)))
        self.ax.add_patch(FancyBboxPatch(
            (x, y), w * f, h, boxstyle="round,pad=0,rounding_size={}".format(h / 2),
            facecolor=color, edgecolor='none', zorder=z + 1))
        return h

    def emblem(self, x_right, y_top, size=118, credit="created by: Evan J. Lane"):
        """The FrostByte badge with its cyan bloom and byline, top-right.

        Drawn in its own axes (an image needs one) but positioned from the same
        pixel grid as everything else, so it lands where the layout says.
        """
        if self.dry:
            return size
        try:
            from forecast_meteogram import resolve_badge_icon
            icon = resolve_badge_icon()
        except Exception:                                 # noqa: BLE001
            icon = None
        if icon is None:
            return size
        # Soft cyan bloom behind the emblem — the design's drop-shadow, which
        # matplotlib has no equivalent for.
        n, rad = 72, size * 0.95
        yy, xx = np.mgrid[0:n, 0:n]
        d = np.hypot(xx / (n - 1.0) - 0.5, yy / (n - 1.0) - 0.5) * 2
        glow = np.zeros((n, n, 4))
        glow[..., :3] = mcolors.to_rgb(CYAN)
        glow[..., 3] = np.clip(1 - d, 0, 1) ** 2.2 * 0.30
        cx, cy = x_right - size / 2, y_top + size / 2
        self.ax.imshow(glow, extent=[cx - rad, cx + rad, cy + rad, cy - rad],
                       origin='upper', aspect='auto', interpolation='bilinear',
                       zorder=6)
        fw, fh = size / self.W, size / self.H
        iax = self.fig.add_axes([(x_right - size) / self.W,
                                 1.0 - (y_top + size) / self.H, fw, fh], zorder=8)
        iax.imshow(icon, interpolation='antialiased')
        iax.axis('off')
        iax.patch.set_alpha(0.0)
        if credit:
            self.text(x_right - size / 2, y_top + size + 8, credit, size=11.5,
                      color=MUTED, ha="center", z=7)
        return size

    # --- output ------------------------------------------------------------
    def save(self, path):
        """Write the PNG. HINTING OFF, and that is not cosmetic.

        Every position on this card is computed from unhinted metrics, while
        matplotlib by default hints glyph advances to the pixel grid at DRAW
        time. The two disagree by a fraction of a pixel per glyph, which is
        invisible in a chart label and ruinous here: over a 26-character run the
        drift swallows the space that follows it ("and LightningScattered"), and
        over a tracked metadata chip it pushes the text out through its own
        border and into the next pill. Both were live-run failures. With hinting
        off, measured and drawn advances are the same number.
        """
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with matplotlib.rc_context({"text.hinting": "none"}):
            self.fig.savefig(path, dpi=DPI, facecolor=BG)
        plt.close(self.fig)
        return path


def styled(text, color=TEXT, weight="normal", bold_color=None,
           bold_weight="bold"):
    """`**marked up**` text -> SPANS: [(text, weight, color)].

    Spans keep their whitespace. That matters: the tokenizer below splits words
    only where the SOURCE had a space, so the period after a bolded phrase stays
    welded to it. Splitting on style boundaries instead is how you get
    "frequent lightning ." in a published forecast.

    Unpaired markers are dropped rather than printed — a stray asterisk is worse
    than a phrase that failed to bold.
    """
    bc = bold_color or color
    spans, bold = [], False
    for chunk in str(text or "").split("**"):
        if chunk:
            spans.append((chunk, bold_weight if bold else weight,
                          bc if bold else color))
        bold = not bold
    return spans


def accented(text, focus, color=TEXT, focus_color=CYAN_BRIGHT, weight="normal"):
    """Same, but colouring one verbatim substring — the headline treatment.

    `focus` must occur in `text`; a phrase the writer paraphrased instead of
    copying simply accents nothing, which is the right failure.
    """
    text = str(text or "")
    if not focus or focus not in text:
        return styled(text, color, weight=weight)
    head, _, tail = text.partition(focus)
    return (styled(head, color, weight=weight)
            + styled(focus, focus_color, weight=weight)
            + styled(tail, color, weight=weight))


def line_count(spans, w, size, kind="body"):
    """How many lines `rich` will use — for sizing a panel around styled text
    before anything is drawn."""
    return len(_wrap_words(spans, w, size, kind))


def _tokens(spans, size, kind):
    """Spans -> words. A word is [(text, weight, color, px)] and may carry more
    than one style, because a style boundary is not a word boundary."""
    words, open_word = [], False
    for text, weight, color in spans:
        for part in re.split(r"(\s+)", text):
            if not part:
                continue
            if part.isspace():
                open_word = False
                continue
            frag = (part, weight, color, text_width(part, kind, size, weight))
            if open_word:
                words[-1].append(frag)
            else:
                words.append([frag])
                open_word = True
    return words


def _runs_of(line):
    """A wrapped line -> [(text, weight, color)], merging neighbouring
    fragments that share a style and folding the inter-word spaces in."""
    runs = []
    for i, (word, _ww, _sp) in enumerate(line):
        for text, weight, color, _fw in word:
            if runs and runs[-1][1] == weight and runs[-1][2] == color:
                runs[-1][0] += text
            else:
                runs.append([text, weight, color])
        if i < len(line) - 1:
            runs[-1][0] += " "
    return [tuple(r) for r in runs]


def _wrap_words(spans, w, size, kind):
    """Greedy wrap into lines of words.

    Widths are ADVANCE widths and the inter-word space is measured rather than
    assumed — the difference shows up as a ragged right edge otherwise.
    """
    limit = w * 0.995
    lines, cur_w = [[]], 0.0
    for word in _tokens(spans, size, kind):
        ww = sum(f[3] for f in word)
        sp = text_width(" ", kind, size, word[0][1])
        adv = ww + (sp if lines[-1] else 0.0)
        if lines[-1] and cur_w + adv > limit:
            lines.append([])
            cur_w, adv = 0.0, ww
        lines[-1].append((word, ww, sp))
        cur_w += adv
    return [ln for ln in lines if ln]
