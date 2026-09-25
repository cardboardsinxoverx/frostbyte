#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
make_ntmicro_guide.py — build the Nighttime Microphysics RGB reference guide.

Writes GUIDES/ntmicro_guide.pdf (4 landscape pages) plus one PNG per page
(GUIDES/ntmicro_guide_p1.png …) that the GUI's in-app guide dialog displays.

Everything color-related is computed THROUGH the live ABI recipe imported from
sat.py — the swatches and the annotated example scene are the product's real
output for synthetic brightness temperatures, so if the recipe stretch ever
changes, re-running this script keeps the guide honest.

Run:  .venv-1/bin/python make_ntmicro_guide.py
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
import sys
import textwrap

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Rectangle, FancyBboxPatch

sys.path.insert(0, _fb_sources.ROOT)
from sat import ABI_RGB_RECIPES

# ---------------------------------------------------------------------------
# FrostByte-ish dark theme
# ---------------------------------------------------------------------------
BG      = "#0d1117"
PANEL   = "#151c24"
ACCENT  = "#37c8dd"
TEXT    = "#e8eef4"
MUTED   = "#9db2c4"
OUTLINE = [pe.withStroke(linewidth=2.2, foreground="#000000")]

GUIDE_DIR = os.path.join(_fb_sources.ROOT, "GUIDES")
PDF_PATH = os.path.join(GUIDE_DIR, "ntmicro_guide.pdf")
PAGE_PNG = os.path.join(GUIDE_DIR, "ntmicro_guide_p{n}.png")

RECIPE = ABI_RGB_RECIPES[202]


# ---------------------------------------------------------------------------
# The recipe, applied exactly as sat.py defines it
# ---------------------------------------------------------------------------
def _scale(v, lo, hi):
    return np.clip((v - lo) / (hi - lo), 0.0, 1.0)


def ntm_rgb(t07, t13, t15):
    """(T3.9, T10.3, T12.3) [K, scalars or arrays] -> RGB via the ABI recipe."""
    vals = {"07": np.asarray(t07, float), "13": np.asarray(t13, float),
            "15": np.asarray(t15, float)}
    out = []
    for expr, lo, hi, gamma in RECIPE["comps"]:
        if "-" in expr:
            a, b = expr.split("-")
            v = vals[a] - vals[b]
        else:
            v = vals[expr]
        comp = _scale(v, lo, hi)
        if gamma != 1.0:
            comp = comp ** (1.0 / gamma)
        out.append(comp)
    return np.stack(np.broadcast_arrays(*out), axis=-1)


# Canonical scenes: short chip label, (T3.9, T10.3, T12.3), physics one-liner.
# Overshoot note: fresh, tiny ice flips the split window slightly NEGATIVE,
# which is what darkens the coldest knots to maroon in real imagery.
SCENES = [
    ("Fog / low stratus", (279.0, 284.0, 284.8),
     "Small water droplets emit poorly at 3.9 µm → big 10.3−3.9 (green HIGH); "
     "warm tops keep blue up → pale mint sheets hugging terrain."),
    ("Clear · moist", (293.5, 295.0, 293.6),
     "Warm ground (blue high); water vapor pulls the split window negative "
     "(red LOW) → light blue-lavender."),
    ("Clear · dry", (285.5, 287.0, 284.2),
     "Like moist-clear but the drier column darkens red further and cools "
     "blue slightly → steel blue-violet."),
    ("Cold sfc / snow", (263.0, 265.0, 263.2),
     "Cold surface knocks blue down while red/green stay mid → muted "
     "olive-gray. Don't confuse with the much brighter mint of fog."),
    ("Thin cirrus", (271.0, 265.0, 261.5),
     "Semi-transparent ice: split window strongly negative (red LOW), 3.9 µm "
     "sees warm ground through it (green ~0) → dark purple, near-black."),
    ("Thick mid cloud", (248.0, 250.0, 250.8),
     "Opaque but not that cold: red high, green modest, blue dim → tan / "
     "ochre. Watch it: a tan cell cooling toward red means growth."),
    ("Developing Cb", (228.0, 228.0, 229.2),
     "Tops crossing ~−45 °C: blue is gone, red high, green mid → bright "
     "orange-red cells, usually small and lumpy."),
    ("Deep Cb core", (214.5, 212.0, 213.4),
     "Opaque anvil, very cold: saturated red. The bigger and faster-growing "
     "the red shield, the stronger the storm."),
    ("Overshooting top", (208.0, 202.0, 201.0),
     "Coldest knots punching the anvil: tiny fresh ice kills green AND dents "
     "red → near-black maroon specks inside the shield. A severe cue."),
]


def scene_color(bts):
    return tuple(ntm_rgb(*bts)[()])


# ---------------------------------------------------------------------------
# Page scaffolding
# ---------------------------------------------------------------------------
def new_page():
    return plt.figure(figsize=(11.0, 8.5), facecolor=BG)


def header(fig, title, page_no, subtitle=None):
    fig.text(0.045, 0.955, "FROSTBYTE", color=ACCENT, fontsize=11,
             weight="bold", va="top", family="monospace")
    fig.text(0.045, 0.925, title, color=TEXT, fontsize=21, weight="bold", va="top")
    if subtitle:
        fig.text(0.045, 0.878, subtitle, color=MUTED, fontsize=11, va="top")
    fig.text(0.965, 0.955, f"Nighttime Microphysics RGB — reading guide · page {page_no}/4",
             color=MUTED, fontsize=9, ha="right", va="top")
    fig.add_artist(plt.Line2D([0.045, 0.955], [0.845, 0.845],
                              color=ACCENT, linewidth=1.2, alpha=0.65,
                              transform=fig.transFigure))


def body(fig, x, y, text, size=10.5, color=TEXT, weight="normal", wchars=None):
    """fig.text with DETERMINISTIC wrapping (textwrap, not matplotlib's).
    Returns the y just below the rendered block (for stacking)."""
    if wchars:
        paras = [textwrap.fill(p, wchars) for p in text.split("\n")]
        text = "\n".join(paras)
    fig.text(x, y, text, color=color, fontsize=size, va="top",
             weight=weight, linespacing=1.45)
    n_lines = text.count("\n") + 1
    # 1.45 linespacing at `size` pt on an 8.5 in page.
    return y - n_lines * (size * 1.45) / (8.5 * 72.0)


def panel(fig, x0, y0, w, h):
    fig.add_artist(FancyBboxPatch((x0, y0), w, h,
                                  boxstyle="round,pad=0.008,rounding_size=0.012",
                                  transform=fig.transFigure, facecolor=PANEL,
                                  edgecolor=ACCENT, linewidth=1.0, alpha=0.92))


def _chip(fig, x, y, w, h, col, label, fs=10):
    fig.add_artist(FancyBboxPatch((x, y), w, h,
                                  boxstyle="round,pad=0.004,rounding_size=0.008",
                                  transform=fig.transFigure, facecolor=col,
                                  edgecolor=ACCENT, linewidth=1.2))
    lum = 0.299 * col[0] + 0.587 * col[1] + 0.114 * col[2]
    fig.text(x + w / 2, y + h / 2, label,
             color=("black" if lum > 0.55 else "white"), fontsize=fs,
             weight="bold", ha="center", va="center",
             path_effects=(None if lum > 0.55 else OUTLINE))


# ---------------------------------------------------------------------------
# Page 1 — what it is, how it's built
# ---------------------------------------------------------------------------
def page1(pdf):
    fig = new_page()
    header(fig, "Nighttime Microphysics RGB — what it is",
           1, "GOES ABI recipe (AHI identical at 10.4 µm; SEVIRI uses slightly different stretches)")

    body(fig, 0.045, 0.805,
         "The Nighttime Microphysics RGB is an all-infrared composite, so it works in total darkness — "
         "it is the night-shift replacement for visible imagery. It was designed to find FOG AND LOW "
         "STRATUS after sunset, but because its three ingredients respond to cloud thickness, cloud "
         "phase/particle size, and temperature, it also separates cirrus, mid-level cloud, and deep "
         "convection into distinct colors. One image answers: what kind of cloud, roughly how high, "
         "and how thick.",
         size=11, wchars=108)

    panel(fig, 0.045, 0.335, 0.91, 0.32)
    body(fig, 0.06, 0.635, "The recipe — three statements mixed as light",
         size=13, color=ACCENT, weight="bold")
    rows = [
        ("RED", (0.9, 0.25, 0.2), "12.3 µm − 10.3 µm  (split window)", "−6.7 → +2.6 K",
         "OPTICAL THICKNESS. Opaque cloud (and small droplets) push it positive → red bright. "
         "Thin cirrus pulls it strongly negative → red dark."),
        ("GREEN", (0.3, 0.85, 0.35), "10.3 µm − 3.9 µm", "−3.1 → +5.2 K",
         "PHASE / DROPLET SIZE at night. Small liquid droplets look cold at 3.9 µm → big "
         "difference → green bright. Ice and clear sky keep it low."),
        ("BLUE", (0.35, 0.55, 1.0), "10.3 µm brightness temperature", "243.6 → 292.7 K",
         "TEMPERATURE. Warm scenes glow blue; cold cloud tops switch blue off entirely."),
    ]
    ry = 0.592
    for name, col, chans, rng, meaning in rows:
        fig.add_artist(Rectangle((0.06, ry - 0.054), 0.011, 0.058,
                                 transform=fig.transFigure, facecolor=col, edgecolor="none"))
        body(fig, 0.082, ry, f"{name}   {chans}     stretch {rng}",
             size=11, color=TEXT, weight="bold")
        body(fig, 0.082, ry - 0.031, meaning, size=9.8, color=MUTED, wchars=112)
        ry -= 0.086

    body(fig, 0.045, 0.275, "How to read any pixel", size=13, color=ACCENT, weight="bold")
    y = body(fig, 0.045, 0.238,
             "Ask three questions, in order:  (1) Is BLUE on? — warm scene: surface or low cloud.  "
             "(2) Is GREEN strong? — liquid water with small drops: fog / stratus.  (3) Is RED strong "
             "or missing? — strong red = thick opaque cloud; missing red with dark colors = thin cirrus. "
             "Every color in the product is a mixture of those three answers.",
             size=10.5, wchars=112)
    body(fig, 0.045, y - 0.028,
         "When to use it:  from about an hour after sunset to an hour before sunrise. In daylight the "
         "3.9 µm channel picks up reflected sunlight and the green statement breaks — expect a color "
         "shift ring marching across the image at the terminator (page 4). Daytime equivalents: Day "
         "Cloud Phase (201), Day Convection (207), Sandwich (204).",
         size=10, color=MUTED, wchars=118)
    pdf.savefig(fig, facecolor=BG)
    fig.savefig(PAGE_PNG.format(n=1), dpi=150, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 2 — the color key
# ---------------------------------------------------------------------------
def page2(pdf):
    fig = new_page()
    header(fig, "The color key", 2,
           "Every swatch below is the recipe's real output for that scene's brightness temperatures")

    y = 0.795
    for name, bts, why in SCENES:
        col = scene_color(bts)
        fs = 10 if len(name) <= 15 else 8.6
        _chip(fig, 0.045, y - 0.052, 0.155, 0.054, col, name, fs=fs)
        body(fig, 0.225, y - 0.004, why, size=9.8, color=TEXT, wchars=88)
        t07, t13, _ = bts
        body(fig, 0.845, y - 0.004,
             f"3.9: {t07 - 273.15:+.0f} °C · 10.3: {t13 - 273.15:+.0f} °C",
             size=8.2, color=MUTED)
        y -= 0.076

    body(fig, 0.045, y - 0.006,
         "Rule of thumb:  MINT = fog · BLUES/VIOLETS = clear sky · DARK PURPLE = thin cirrus · TAN = "
         "mid cloud · RED = convection — and the darker the red, the colder and deeper it is.",
         size=10.5, color=ACCENT, weight="bold", wchars=112)
    pdf.savefig(fig, facecolor=BG)
    fig.savefig(PAGE_PNG.format(n=2), dpi=150, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 3 — convection deep dive, with an annotated synthetic scene
# ---------------------------------------------------------------------------
def _synthetic_scene():
    """Build (T07, T13, T15) fields for a cartoon nocturnal scene: warm ground,
    a fog bank, a cirrus veil, a developing cell, and a mature MCS with anvil,
    cold core, overshooting knots and gravity-wave ripples on the anvil."""
    ny, nx = 340, 520
    yy, xx = np.mgrid[0:ny, 0:nx]
    xn, yn = xx / nx, yy / ny

    t13 = 291.5 - 6.0 * yn                      # warm surface, cooler northward
    t15 = t13 - 1.3                             # moist boundary layer
    t07 = t13 - 1.4

    def blob(cx, cy, rx, ry):
        return np.exp(-(((xn - cx) / rx) ** 2 + ((yn - cy) / ry) ** 2))

    # Fog bank (southwest): warm tops, small droplets.
    fog = np.clip(blob(0.16, 0.76, 0.13, 0.16) * 1.5, 0, 1) ** 1.6
    t13 = t13 * (1 - fog) + 284.5 * fog
    t15 = np.where(fog > 0.25, t13 + 1.1, t15)
    t07 = np.where(fog > 0.25, t13 - 4.8, t07)

    # Thin cirrus veil (north band).
    cir = np.clip(blob(0.72, 0.16, 0.30, 0.10) * 1.3, 0, 1) ** 1.2
    t13 = t13 * (1 - 0.55 * cir) + 262.0 * (0.55 * cir)
    t15 = np.where(cir > 0.30, t13 - 3.6, t15)
    t07 = np.where(cir > 0.30, t13 + 5.0, t07)

    # Mature convective complex (center-east): anvil down to a cold core.
    anv = np.clip(blob(0.60, 0.55, 0.20, 0.22) * 1.25, 0, 1)
    anvil_t = 244.0 - 32.0 * (anv ** 1.7)       # 244 K edge -> ~212 K core
    m = anv > 0.28
    t13 = np.where(m, anvil_t, t13)
    t15 = np.where(m, t13 + 1.2, t15)
    t07 = np.where(m, t13 + 1.0, t07)
    # Gravity-wave ripples radiating across the anvil (gentle).
    rr = np.sqrt(((xn - 0.60) / 0.20) ** 2 + ((yn - 0.55) / 0.22) ** 2)
    t13 = t13 + np.sin(rr * 28.0) * 1.0 * ((anv > 0.32) & (anv < 0.75))
    # Overshooting knots: coldest + tiny fresh ice -> green dead, red dented.
    for kx, ky in ((0.585, 0.52), (0.63, 0.575), (0.60, 0.60)):
        k = blob(kx, ky, 0.018, 0.022) > 0.45
        t13 = np.where(k, 202.5, t13)
        t15 = np.where(k, t13 - 1.0, t15)
        t07 = np.where(k, t13 + 6.0, t07)

    # Developing cell southwest of the MCS.
    d = blob(0.40, 0.72, 0.030, 0.038) > 0.40
    t13 = np.where(d, 228.5, t13)
    t15 = np.where(d, t13 + 1.0, t15)
    t07 = np.where(d, t13 + 0.6, t07)
    return t07, t13, t15


def page3(pdf):
    fig = new_page()
    header(fig, "Reading convection at night", 3,
           "Synthetic scene rendered through the live recipe — these are exactly the colors the product produces")

    ax = fig.add_axes([0.045, 0.275, 0.55, 0.53])
    ax.imshow(ntm_rgb(*_synthetic_scene()), origin="upper", interpolation="bilinear")
    ax.set_xticks([]), ax.set_yticks([])
    for s in ax.spines.values():
        s.set_edgecolor(ACCENT), s.set_linewidth(1.4)

    def note(x, y, tx, ty, text):
        ax.annotate(text, xy=(x, y), xytext=(tx, ty),
                    xycoords="axes fraction", textcoords="axes fraction",
                    color="white", fontsize=9.5, weight="bold",
                    path_effects=OUTLINE, ha="center",
                    arrowprops=dict(arrowstyle="->", color="white", lw=1.4))
    note(0.16, 0.24, 0.13, 0.05, "fog bank — mint")
    note(0.72, 0.86, 0.80, 0.965, "thin cirrus veil — dark purple")
    note(0.44, 0.62, 0.16, 0.52, "anvil edge —\ntan → orange")
    note(0.66, 0.42, 0.88, 0.24, "cold core —\nsaturated red")
    note(0.60, 0.55, 0.36, 0.18, "overshooting knots —\nnear-black maroon")
    note(0.40, 0.28, 0.54, 0.06, "developing cell")
    note(0.74, 0.52, 0.94, 0.66, "gravity-wave\nripples")

    x = 0.635
    body(fig, x, 0.815, "What convection looks like", size=13, color=ACCENT, weight="bold")
    body(fig, x, 0.775,
         "1.  A TAN cell turning ORANGE, then RED, is a growing updraft — the "
         "sequence is the cloud top cooling through the blue and green stretches.\n"
         "2.  Mature storms are a RED SHIELD (the anvil). Watch the area: a shield "
         "that doubles in an hour is intensifying; a static, smoothing one is dying.\n"
         "3.  NEAR-BLACK MAROON KNOTS inside the shield are overshooting tops — "
         "fresh, tiny ice kills green and dents red. Repeated overshoots mark the "
         "strongest updraft cores.\n"
         "4.  RIPPLES on the anvil are gravity waves — strong updraft / turbulence.\n"
         "5.  Lumpy, sharp-edged red = active. Smooth red feathering into purple = "
         "the anvil thinning to cirrus as the storm decays.",
         size=9.6, wchars=46)
    body(fig, 0.045, 0.185,
         "Timing tip:  at night the first sign of new convection is usually a small tan/orange dot popping "
         "out of the warm blues — often 15–30 minutes before it is obvious in plain IR. Track dots that "
         "persist 2–3 frames; one-frame speckle is noise. For daytime storms switch to Day Convection (207) "
         "or the Sandwich (204) — their visible ingredients resolve updraft texture much better.",
         size=10, color=MUTED, wchars=118)
    pdf.savefig(fig, facecolor=BG)
    fig.savefig(PAGE_PNG.format(n=3), dpi=150, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 4 — fog mission, limitations, quick reference
# ---------------------------------------------------------------------------
def page4(pdf):
    fig = new_page()
    header(fig, "Fog, gotchas, and the quick reference", 4)

    body(fig, 0.045, 0.805, "The fog mission", size=13, color=ACCENT, weight="bold")
    body(fig, 0.045, 0.768,
         "Fog and low stratus are the product's reason to exist: MINT / PALE AQUA-GREEN sheets, brightest "
         "where droplets are smallest (fresh fog). Edges follow valleys and coastlines exactly — that "
         "terrain-locked shape is the confirmation. Expanding mint through the night = fog formation in "
         "progress; mint eroding after sunrise = burn-off. Cross-check surface obs: stratus a few hundred "
         "feet up looks identical to fog on the ground from space.",
         size=10.2, wchars=115)

    body(fig, 0.045, 0.615, "Limitations — know before trusting", size=13,
         color=ACCENT, weight="bold")
    lims = [
        "Terminator ring: near sunrise/sunset, reflected sunlight contaminates 3.9 µm and colors shift "
        "for ~1 h — a false 'fog-like' rim can march across the image. Distrust colors within it.",
        "Very cold scenes: 3.9 µm gets noisy below ~220 K, so speckle inside deep-red anvils is sensor "
        "noise, not structure. Overshoot knots persist frame-to-frame; noise doesn't.",
        "Cirrus over fog: a thin ice veil hides the mint signal — fog can exist under dark-purple areas.",
        "Snow vs fog: cold clear snowfields are muted olive-gray, not mint, but marginal cases exist — "
        "confirm with obs or the Day Cloud Phase RGB after sunrise.",
        "Limb / viewing angle: colors drift near the disk edge (long slant paths); trust the pattern, "
        "not the exact hue.",
        "Basin note: GOES/Himawari use the stretches on page 1; Meteosat (SEVIRI) uses the EUMETSAT "
        "stretch, so its greens run stronger. The scene logic is identical.",
    ]
    y = 0.578
    for L in lims:
        body(fig, 0.055, y, "•", size=11, color=ACCENT, weight="bold")
        y = body(fig, 0.075, y, L, size=9.6, color=TEXT, wchars=112) - 0.016

    body(fig, 0.045, 0.225, "Quick reference", size=13, color=ACCENT, weight="bold")
    cells = [("mint", "fog / stratus"), ("lavender", "clear · moist"),
             ("steel blue", "clear · dry"), ("olive-gray", "cold sfc / snow"),
             ("dark purple", "thin cirrus"), ("tan", "mid cloud"),
             ("orange-red", "developing"), ("red", "deep Cb"),
             ("black-red", "overshoot")]
    x = 0.045
    w = 0.096
    for (name, mean), (_, bts, _w) in zip(cells, SCENES):
        col = scene_color(bts)
        _chip(fig, x, 0.135, w - 0.006, 0.05, col, name, fs=7.5)
        fig.text(x + (w - 0.006) / 2, 0.115, mean, fontsize=8, color=MUTED,
                 ha="center", va="top")
        x += w
    fig.text(0.045, 0.055, "Generated by make_ntmicro_guide.py from the live sat.py recipe · Evan J. Lane · 2026",
             color=MUTED, fontsize=8.5)
    pdf.savefig(fig, facecolor=BG)
    fig.savefig(PAGE_PNG.format(n=4), dpi=150, facecolor=BG)
    plt.close(fig)


def main():
    os.makedirs(GUIDE_DIR, exist_ok=True)
    with PdfPages(PDF_PATH) as pdf:
        page1(pdf)
        page2(pdf)
        page3(pdf)
        page4(pdf)
        meta = pdf.infodict()
        meta["Title"] = "Nighttime Microphysics RGB — reading guide"
        meta["Author"] = "Evan J. Lane"
        meta["Subject"] = "How to interpret the Nighttime Microphysics satellite RGB"
    print(f"Guide written: {PDF_PATH}")
    for n in range(1, 5):
        print(f"  page image: {PAGE_PNG.format(n=n)}")


if __name__ == "__main__":
    main()
