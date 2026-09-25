#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
make_rgb_guides.py — build the reading guides for the RGB satellite products.

Companion to make_ntmicro_guide.py.  That script hand-builds the Nighttime
Microphysics (202) guide; this one builds the SAME four-page, source-faithful
guide for the other RGB composites in sat.py:

    201  Day Cloud Phase RGB
    203  Fire RGB (Day Land Cloud Fire)
    204  Sandwich (Vis + IR)          -- special-cased blend, not a linear recipe
    205  Airmass RGB
    206  Dust RGB
    207  Day Convection RGB

Everything color-related is computed THROUGH the live recipe imported from
sat.py, so every swatch and every annotated example scene is the product's real
output for physically-plausible brightness temperatures / reflectances.  If a
stretch in sat.py ever changes, re-running this script keeps the guides honest.

For each product it writes GUIDES/<slug>_guide.pdf plus one PNG per page
(GUIDES/<slug>_guide_p1.png ...) so the GUI's in-app guide dialog can show them.

Run:  .venv-1/bin/python make_rgb_guides.py            # all products
      .venv-1/bin/python make_rgb_guides.py 206 207    # just these codes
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

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
import textwrap
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Rectangle, FancyBboxPatch

sys.path.insert(0, _fb_sources.ROOT)
from sat import ABI_RGB_RECIPES, _sandwich_rgb   # live recipe + sandwich blend

# ---------------------------------------------------------------------------
# FrostByte dark theme (identical to make_ntmicro_guide.py so the set matches)
# ---------------------------------------------------------------------------
BG      = "#0d1117"
PANEL   = "#151c24"
ACCENT  = "#37c8dd"
TEXT    = "#e8eef4"
MUTED   = "#9db2c4"
OUTLINE = [pe.withStroke(linewidth=2.2, foreground="#000000")]

GUIDE_DIR = os.path.join(_fb_sources.ROOT, "GUIDES")


# ---------------------------------------------------------------------------
# Recipe application — the exact math sat.py uses (_stretch_rgb_component)
# ---------------------------------------------------------------------------
def rgb_from_recipe(recipe, vals):
    """Apply a linear ABI RGB recipe to a dict of channel values.

    vals maps each base channel token used by the recipe to a scalar or array
    (brightness temperature in KELVIN for emissive bands, 0-1 reflectance for
    reflective bands).  Returns an RGB array with a trailing length-3 axis.
    """
    comps = []
    for expr, lo, hi, gamma in recipe["comps"]:
        if "-" in expr:
            a, b = expr.split("-")
            v = np.asarray(vals[a], float) - np.asarray(vals[b], float)
        else:
            v = np.asarray(vals[expr], float)
        c = np.clip((v - lo) / (hi - lo), 0.0, 1.0)   # hi<lo inverts, like sat.py
        if gamma and gamma != 1.0:
            c = c ** (1.0 / gamma)
        comps.append(c)
    return np.stack(np.broadcast_arrays(*comps), axis=-1)


def scene_color(recipe, vals):
    """Single representative RGB tuple for a scalar-valued scene."""
    return tuple(float(x) for x in rgb_from_recipe(recipe, vals).reshape(-1)[:3])


def blob(xn, yn, cx, cy, rx, ry):
    """Unit-height Gaussian blob on a normalized (0-1) grid — scene primitive."""
    return np.exp(-(((xn - cx) / rx) ** 2 + ((yn - cy) / ry) ** 2))


# ---------------------------------------------------------------------------
# Page scaffolding (shared look with the NT-Micro guide)
# ---------------------------------------------------------------------------
def new_page():
    return plt.figure(figsize=(11.0, 8.5), facecolor=BG)


def header(fig, title, page_no, running, total=4, subtitle=None):
    fig.text(0.045, 0.955, "FROSTBYTE", color=ACCENT, fontsize=11,
             weight="bold", va="top", family="monospace")
    fig.text(0.045, 0.925, title, color=TEXT, fontsize=21, weight="bold", va="top")
    if subtitle:
        fig.text(0.045, 0.878, subtitle, color=MUTED, fontsize=11, va="top")
    fig.text(0.965, 0.955, f"{running} — reading guide · page {page_no}/{total}",
             color=MUTED, fontsize=9, ha="right", va="top")
    fig.add_artist(plt.Line2D([0.045, 0.955], [0.845, 0.845],
                              color=ACCENT, linewidth=1.2, alpha=0.65,
                              transform=fig.transFigure))


def body(fig, x, y, text, size=10.5, color=TEXT, weight="normal", wchars=None):
    """fig.text with DETERMINISTIC wrapping. Returns the y below the block."""
    if wchars:
        text = "\n".join(textwrap.fill(p, wchars) for p in text.split("\n"))
    fig.text(x, y, text, color=color, fontsize=size, va="top",
             weight=weight, linespacing=1.45)
    n_lines = text.count("\n") + 1
    return y - n_lines * (size * 1.45) / (8.5 * 72.0)


def panel(fig, x0, y0, w, h):
    fig.add_artist(FancyBboxPatch((x0, y0), w, h,
                                  boxstyle="round,pad=0.008,rounding_size=0.012",
                                  transform=fig.transFigure, facecolor=PANEL,
                                  edgecolor=ACCENT, linewidth=1.0, alpha=0.92))


def chip(fig, x, y, w, h, col, label, fs=10):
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
# Generic four-page builder for the linear-recipe RGBs (201/203/205/206/207)
# ---------------------------------------------------------------------------
def page1(pdf, cfg, recipe, save_png):
    fig = new_page()
    header(fig, cfg["p1_title"], 1, cfg["running"], subtitle=cfg["p1_sub"])
    body(fig, 0.045, 0.805, cfg["intro"], size=11, wchars=108)

    panel(fig, 0.045, 0.335, 0.91, 0.32)
    body(fig, 0.06, 0.635, "The recipe — three statements mixed as light",
         size=13, color=ACCENT, weight="bold")
    ry = 0.592
    for name, col, chans, rng, meaning in cfg["channel_rows"]:
        fig.add_artist(Rectangle((0.06, ry - 0.054), 0.011, 0.058,
                                 transform=fig.transFigure, facecolor=col,
                                 edgecolor="none"))
        body(fig, 0.082, ry, f"{name}   {chans}     stretch {rng}",
             size=11, color=TEXT, weight="bold")
        body(fig, 0.082, ry - 0.031, meaning, size=9.8, color=MUTED, wchars=112)
        ry -= 0.086

    body(fig, 0.045, 0.275, "How to read any pixel", size=13, color=ACCENT, weight="bold")
    y = body(fig, 0.045, 0.238, cfg["how_to_read"], size=10.5, wchars=112)
    body(fig, 0.045, y - 0.026, cfg["when_to_use"], size=10, color=MUTED, wchars=118)
    save_png(fig, 1)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


def page2(pdf, cfg, recipe, save_png):
    fig = new_page()
    header(fig, "The color key", 2, cfg["running"],
           subtitle="Every swatch below is the recipe's real output for that scene's channel values")
    y = 0.795
    for name, vals, why, readout in cfg["scenes"]:
        col = scene_color(recipe, vals)
        fs = 10 if len(name) <= 15 else 8.6
        chip(fig, 0.045, y - 0.052, 0.155, 0.054, col, name, fs=fs)
        body(fig, 0.225, y - 0.004, why, size=9.8, color=TEXT, wchars=86)
        body(fig, 0.845, y - 0.004, readout, size=8.2, color=MUTED)
        y -= 0.076
    body(fig, 0.045, y - 0.006, cfg["rule_of_thumb"], size=10.5, color=ACCENT,
         weight="bold", wchars=112)
    save_png(fig, 2)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


def page3(pdf, cfg, recipe, save_png):
    fig = new_page()
    header(fig, cfg["p3_title"], 3, cfg["running"],
           subtitle="Synthetic scene rendered through the live recipe — exactly the colors the product produces")
    vals, notes, right_title, right_text, tip = cfg["scene_builder"]()

    ax = fig.add_axes([0.045, 0.275, 0.55, 0.53])
    ax.imshow(rgb_from_recipe(recipe, vals), origin="upper", interpolation="bilinear")
    ax.set_xticks([]), ax.set_yticks([])
    for s in ax.spines.values():
        s.set_edgecolor(ACCENT), s.set_linewidth(1.4)

    for x, y, tx, ty, txt in notes:
        ax.annotate(txt, xy=(x, y), xytext=(tx, ty), xycoords="axes fraction",
                    textcoords="axes fraction", color="white", fontsize=9.3,
                    weight="bold", path_effects=OUTLINE, ha="center",
                    arrowprops=dict(arrowstyle="->", color="white", lw=1.4))

    body(fig, 0.635, 0.815, right_title, size=13, color=ACCENT, weight="bold")
    body(fig, 0.635, 0.775, right_text, size=9.6, wchars=46)
    body(fig, 0.045, 0.185, tip, size=10, color=MUTED, wchars=118)
    save_png(fig, 3)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


def page4(pdf, cfg, recipe, save_png):
    fig = new_page()
    header(fig, cfg["p4_title"], 4, cfg["running"])
    body(fig, 0.045, 0.805, cfg["mission_title"], size=13, color=ACCENT, weight="bold")
    body(fig, 0.045, 0.768, cfg["mission_text"], size=10.2, wchars=115)

    body(fig, 0.045, 0.615, "Limitations — know before trusting", size=13,
         color=ACCENT, weight="bold")
    y = 0.578
    for L in cfg["limitations"]:
        body(fig, 0.055, y, "•", size=11, color=ACCENT, weight="bold")
        y = body(fig, 0.075, y, L, size=9.6, color=TEXT, wchars=112) - 0.016

    body(fig, 0.045, 0.225, "Quick reference", size=13, color=ACCENT, weight="bold")
    cells = cfg["quickref"]
    n = len(cells)
    w = min(0.104, 0.91 / n)
    x0 = 0.045 + (0.91 - w * n) / 2.0
    x = x0
    for (name, mean), (_lbl, vals, _why, _ro) in zip(cells, cfg["scenes"]):
        col = scene_color(recipe, vals)
        chip(fig, x, 0.135, w - 0.006, 0.05, col, name, fs=7.5)
        fig.text(x + (w - 0.006) / 2, 0.115, mean, fontsize=8, color=MUTED,
                 ha="center", va="top")
        x += w
    fig.text(0.045, 0.055,
             "Generated by make_rgb_guides.py from the live sat.py recipe · Evan J. Lane · 2026",
             color=MUTED, fontsize=8.5)
    save_png(fig, 4)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


def build_linear_guide(code, cfg):
    recipe = ABI_RGB_RECIPES[code]
    slug = cfg["slug"]
    pdf_path = os.path.join(GUIDE_DIR, f"{slug}_guide.pdf")
    png_tmpl = os.path.join(GUIDE_DIR, slug + "_guide_p{n}.png")

    def save_png(fig, n):
        fig.savefig(png_tmpl.format(n=n), dpi=150, facecolor=BG)

    with PdfPages(pdf_path) as pdf:
        page1(pdf, cfg, recipe, save_png)
        page2(pdf, cfg, recipe, save_png)
        page3(pdf, cfg, recipe, save_png)
        page4(pdf, cfg, recipe, save_png)
        meta = pdf.infodict()
        meta["Title"] = f"{recipe['label']} — reading guide"
        meta["Author"] = "Evan J. Lane"
        meta["Subject"] = f"How to interpret the {recipe['label']} satellite product"
    print(f"Guide written: {pdf_path}")


# ===========================================================================
# Synthetic scenes (one per product) — return
#   (vals_dict_of_arrays, annotations, right_title, right_text, bottom_tip)
# ===========================================================================
def _grid(ny=340, nx=520):
    yy, xx = np.mgrid[0:ny, 0:nx]
    return xx / nx, yy / ny


def scene_daycloudphase():
    xn, yn = _grid()
    # base: warm ocean everywhere, cool northward a touch
    t13 = 289.0 - 3.0 * yn                     # 10.3 BT surface
    v02 = np.full_like(xn, 0.04)               # 0.64 reflectance (dark ocean)
    r05 = np.full_like(xn, 0.06)               # 1.6 reflectance
    # clear land wedge (south)
    land = blob(xn, yn, 0.30, 0.82, 0.40, 0.16) > 0.4
    v02 = np.where(land, 0.12, v02); r05 = np.where(land, 0.21, r05)
    # water-cloud deck (west): bright, warm, water reflects 1.6
    wc = blob(xn, yn, 0.22, 0.45, 0.16, 0.20)
    m = wc > 0.3
    t13 = np.where(m, 274.0, t13); v02 = np.where(m, 0.70, v02); r05 = np.where(m, 0.50, r05)
    # fog bank in a valley (south-central): warm, small drops -> teal
    fog = blob(xn, yn, 0.45, 0.80, 0.10, 0.07) > 0.4
    t13 = np.where(fog, 281.0, t13); v02 = np.where(fog, 0.60, v02); r05 = np.where(fog, 0.40, r05)
    # snow-capped ridge (north-west): bright vis, 1.6 dark -> green
    snow = blob(xn, yn, 0.30, 0.20, 0.13, 0.06) > 0.4
    t13 = np.where(snow, 267.0, t13); v02 = np.where(snow, 0.58, v02); r05 = np.where(snow, 0.16, r05)
    # ice-cloud anvil + cirrus (east): cold throughout, coldest+brightest core,
    # thin dim edge.  Keep the visible (green) off saturation so RED (cold) leads
    # -> thick core orange, thin edge dark red, both distinctly ICE (blue off).
    anv = blob(xn, yn, 0.72, 0.45, 0.22, 0.26)
    ice = anv > 0.28
    t13 = np.where(ice, 258.0 - 34.0 * anv, t13)               # coldest at core
    v02 = np.where(ice, np.clip(0.08 + 0.50 * anv, 0, 0.56), v02)
    r05 = np.where(ice, 0.05, r05)             # ice absorbs 1.6 -> low blue
    notes = [
        (0.72, 0.55, 0.86, 0.90, "ice cloud /\ncirrus — orange-red"),
        (0.22, 0.55, 0.10, 0.86, "water cloud — cyan"),
        (0.45, 0.22, 0.70, 0.06, "fog — teal"),
        (0.30, 0.80, 0.12, 0.62, "snow — green"),
        (0.24, 0.16, 0.26, 0.06, "clear land — dark blue"),
    ]
    right = ("1.  ICE clouds (cold, high) glow orange → red — the colder the "
             "top, the brighter the red.  Deep convective anvils are the reddest.\n"
             "2.  WATER clouds are cyan / white — they reflect 1.6 µm strongly "
             "(blue high) and are warmer (red low).\n"
             "3.  FOG / low stratus reads teal: like water cloud but warmer and "
             "smoother, hugging terrain.\n"
             "4.  SNOW on the ground is green — bright in the visible but, like "
             "ice, dark at 1.6 µm.  It stays put frame to frame; cloud moves.\n"
             "5.  Clear land is dark blue; ocean is near-black.")
    tip = ("The single most useful call is cloud PHASE: orange/red = ice (glaciated), "
           "cyan/teal = liquid water.  A cumulus turning from cyan to orange is "
           "glaciating — often the first sign it is becoming a thunderstorm. After "
           "dark switch to Nighttime Microphysics (202).")
    return {"13": t13, "02": v02, "05": r05}, notes, "What each cloud looks like", right, tip


def scene_fire():
    xn, yn = _grid()
    # base landscape: bare/dry ground
    v06 = np.full_like(xn, 0.50); v03 = np.full_like(xn, 0.42); v02 = np.full_like(xn, 0.34)
    # vegetation swath (south + west): high 0.86 NIR
    veg = blob(xn, yn, 0.35, 0.70, 0.42, 0.26) > 0.35
    v06 = np.where(veg, 0.24, v06); v03 = np.where(veg, 0.55, v03); v02 = np.where(veg, 0.20, v02)
    # water body (SE)
    wat = blob(xn, yn, 0.82, 0.82, 0.12, 0.10) > 0.4
    v06 = np.where(wat, 0.04, v06); v03 = np.where(wat, 0.07, v03); v02 = np.where(wat, 0.13, v02)
    # burn scar (center)
    scar = blob(xn, yn, 0.50, 0.55, 0.10, 0.09) > 0.4
    v06 = np.where(scar, 0.42, v06); v03 = np.where(scar, 0.16, v03); v02 = np.where(scar, 0.10, v02)
    # active fire line (leading edge of the scar) -> huge 2.2 um
    fire = blob(xn, yn, 0.44, 0.50, 0.045, 0.02) > 0.45
    v06 = np.where(fire, 1.0, v06); v03 = np.where(fire, 0.30, v03); v02 = np.where(fire, 0.12, v02)
    # smoke plume drifting NE off the fire -> hazy blue-gray, scatters short wl
    smk = blob(xn, yn, 0.60, 0.30, 0.22, 0.12)
    sm = smk > 0.25
    v06 = np.where(sm, 0.66, v06); v03 = np.where(sm, 0.70, v03); v02 = np.where(sm, 0.80, v02)
    notes = [
        (0.44, 0.50, 0.20, 0.30, "active fire —\nglowing red"),
        (0.60, 0.70, 0.82, 0.90, "smoke — blue-gray"),
        (0.30, 0.30, 0.12, 0.10, "vegetation — green"),
        (0.50, 0.45, 0.66, 0.20, "burn scar — maroon"),
        (0.82, 0.18, 0.94, 0.10, "water — black"),
    ]
    right = ("1.  ACTIVE FIRE fronts glow red / orange — the 2.2 µm band sees the "
             "heat of the flames, so even a small hot pixel stands out.\n"
             "2.  SMOKE is a translucent blue-gray veil streaming downwind; 2.2 µm "
             "sees THROUGH it, so the fire stays visible under its own plume.\n"
             "3.  Healthy VEGETATION is green (bright 0.86 µm NIR).\n"
             "4.  Fresh BURN SCARS are dark maroon — charred ground drops the NIR "
             "but keeps some 2.2 µm.  They map the fire's footprint.\n"
             "5.  Water clouds are white/cyan; open water is near-black.")
    tip = ("Because 2.2 µm pierces smoke, this RGB pinpoints the fire LINE when plain "
           "visible imagery just shows a gray blanket — track the leading red edge to "
           "see spread direction and rate.  SEVIRI has no 2.2 µm band, so on Meteosat "
           "code 203 is Natural Color (a vegetation / burn-scar product, not live fire).")
    return {"06": v06, "03": v03, "02": v02}, notes, "What a fire scene looks like", right, tip


def scene_airmass():
    xn, yn = _grid()
    # A mid-latitude cyclone: moist warm conveyor (S/E), dry stratospheric
    # intrusion wrapping in from the W, cold polar air (N), cold comma-head cloud.
    t08 = np.full_like(xn, 232.0)   # 6.2 WV BT
    t10 = np.full_like(xn, 250.0)   # 7.3 WV BT
    t12 = np.full_like(xn, 278.0)   # 9.6 O3 BT
    t13 = np.full_like(xn, 289.0)   # 10.3 IR BT
    # moist tropical conveyor (south-east)
    moist = blob(xn, yn, 0.72, 0.78, 0.34, 0.22) > 0.3
    t08 = np.where(moist, 232.0, t08); t10 = np.where(moist, 250.7, t10)
    t12 = np.where(moist, 277.2, t12); t13 = np.where(moist, 288.0, t13)
    # cold polar air (north)
    polar = yn < 0.32
    t08 = np.where(polar, 217.0, t08); t10 = np.where(polar, 234.6, t10)
    t12 = np.where(polar, 237.8, t12); t13 = np.where(polar, 265.0, t13)
    # dry stratospheric intrusion (dry slot, curving in from W center)
    dx = xn - 0.42 + 0.18 * np.sin((yn - 0.2) * 3.14159)
    dry = (np.abs(dx) < 0.10) & (yn > 0.30) & (yn < 0.85)
    t08 = np.where(dry, 245.0, t08); t10 = np.where(dry, 249.0, t10)
    t12 = np.where(dry, 257.8, t12); t13 = np.where(dry, 280.0, t13)
    # cold comma-head cloud (NW curl)
    comma = blob(xn, yn, 0.34, 0.40, 0.16, 0.20) > 0.35
    t08 = np.where(comma, 210.0, t08); t10 = np.where(comma, 210.5, t10)
    t12 = np.where(comma, 216.0, t12); t13 = np.where(comma, 212.0, t13)
    notes = [
        (0.42, 0.55, 0.10, 0.30, "dry stratospheric\nintrusion — red"),
        (0.75, 0.75, 0.90, 0.92, "moist tropical\nair — green"),
        (0.30, 0.85, 0.12, 0.95, "cold polar air — blue"),
        (0.34, 0.40, 0.14, 0.62, "cold cloud tops — white"),
    ]
    right = ("1.  RED / ORANGE is dry, ozone-rich air descending from the "
             "stratosphere — the dry slot.  Where it wraps into a low, watch for "
             "rapid deepening.\n"
             "2.  GREEN is warm, moist tropical air — the warm conveyor feeding the "
             "storm.\n"
             "3.  BLUE is cold polar air behind the front.\n"
             "4.  WHITE is cold, high cloud (the comma head).\n"
             "5.  The BOUNDARY between red and green marks the jet / upper front — "
             "a red streak sharpening along it flags a jet streak and PV anomaly.")
    tip = ("Airmass is a synoptic tool, not a cloud product: read the AIR MASSES and "
           "their boundaries.  A red stratospheric intrusion curling into a green "
           "conveyor is the classic rapid-cyclogenesis signature.  All-IR, so it "
           "works day AND night; least useful in the uniform deep tropics.")
    return {"08": t08, "10": t10, "12": t12, "13": t13}, notes, "What the air masses look like", right, tip


def scene_dust():
    xn, yn = _grid()
    # Hot desert (S), ocean (N), a dust plume blowing offshore, ice cloud + cirrus.
    t11 = np.full_like(xn, 280.0)   # 8.4 BT
    t13 = np.full_like(xn, 283.4)   # 10.3 BT
    t15 = np.full_like(xn, 281.9)   # 12.3 BT
    # ocean north (cooler, moist) -> bluish
    ocean = yn < 0.42
    t11 = np.where(ocean, 274.0, t11); t13 = np.where(ocean, 277.0, t13); t15 = np.where(ocean, 275.8, t15)
    # dust / SAL plume: elevated warm dry dust streaming NW off the coast
    d = blob(xn, yn, 0.52, 0.46, 0.30, 0.12)
    dust = d > 0.28
    t11 = np.where(dust, 281.7, t11); t13 = np.where(dust, 283.4, t13); t15 = np.where(dust, 284.7, t15)
    # thick ice cloud (NE)
    ice = blob(xn, yn, 0.80, 0.24, 0.14, 0.12) > 0.4
    t11 = np.where(ice, 266.3, t11); t13 = np.where(ice, 266.6, t13); t15 = np.where(ice, 266.1, t15)
    # thin cirrus streak (N)
    cir = blob(xn, yn, 0.45, 0.16, 0.24, 0.05) > 0.4
    t11 = np.where(cir, 266.6, t11); t13 = np.where(cir, 266.6, t13); t15 = np.where(cir, 263.2, t15)
    notes = [
        (0.52, 0.50, 0.20, 0.28, "dust / SAL —\nmagenta-pink"),
        (0.80, 0.76, 0.92, 0.90, "thick ice cloud —\nred-brown"),
        (0.45, 0.84, 0.16, 0.95, "thin cirrus — black"),
        (0.30, 0.20, 0.12, 0.08, "hot desert — blue"),
    ]
    right = ("1.  DUST / Saharan Air Layer reads MAGENTA-PINK — the signature "
             "color.  Denser plumes are brighter pink.\n"
             "2.  THICK ICE CLOUD is red-brown; do not mistake it for dust.\n"
             "3.  THIN CIRRUS is near-black — the split window goes strongly "
             "negative over cold thin ice.\n"
             "4.  LOW WATER CLOUD is ochre / tan.\n"
             "5.  Clear hot desert is pale blue.  Dust shows best with strong "
             "thermal contrast — vivid over hot ground by day.")
    tip = ("The whole point of Dust is that it is ALL infrared — it works day AND "
           "night, so it is the way to follow a dust outbreak or the Saharan Air "
           "Layer after dark, when reflective dust products go blind.  At night the "
           "magenta mutes as the surface-to-dust temperature contrast collapses.")
    return {"11": t11, "13": t13, "15": t15}, notes, "What a dust outbreak looks like", right, tip


def scene_dayconvection():
    xn, yn = _grid()
    # A line of daytime storms: thick cold cloud shield with embedded strong
    # updraft cores (yellow) and overshooting tops (orange), cirrus blowoff (blue).
    v02 = np.full_like(xn, 0.30); v05 = np.full_like(xn, 0.10)      # 0.64, 1.6 refl
    t07 = np.full_like(xn, 300.0)                                    # 3.9 (day: warm)
    t08 = np.full_like(xn, 228.0); t10 = np.full_like(xn, 250.0)     # 6.2, 7.3
    t13 = np.full_like(xn, 288.0)                                    # 10.3
    # cirrus blowoff downwind (east)
    cir = blob(xn, yn, 0.74, 0.34, 0.26, 0.14) > 0.28
    v02 = np.where(cir, 0.60, v02); v05 = np.where(cir, 0.45, v05)
    t07 = np.where(cir, 263.2, t07); t08 = np.where(cir, 224.0, t08)
    t10 = np.where(cir, 250.2, t10); t13 = np.where(cir, 250.0, t13)
    # main thick cold cloud shield (center)
    shield = blob(xn, yn, 0.45, 0.55, 0.26, 0.28)
    sh = shield > 0.30
    v02 = np.where(sh, 0.54, v02); v05 = np.where(sh, 0.75, v05)
    t07 = np.where(sh, 269.8, t07); t08 = np.where(sh, 250.0, t08)
    t10 = np.where(sh, 249.0, t10); t13 = np.where(sh, 215.0, t13)
    # strong updraft cores (yellow)
    for cx, cy in ((0.40, 0.58), (0.52, 0.52)):
        core = blob(xn, yn, cx, cy, 0.05, 0.06) > 0.4
        v02 = np.where(core, 0.83, v02); v05 = np.where(core, 0.30, v05)
        t07 = np.where(core, 264.8, t07); t08 = np.where(core, 253.0, t08)
        t10 = np.where(core, 249.6, t10); t13 = np.where(core, 210.0, t13)
    # overshooting top (orange) at the most vigorous core
    ot = blob(xn, yn, 0.40, 0.58, 0.022, 0.026) > 0.45
    v02 = np.where(ot, 0.85, v02); v05 = np.where(ot, 0.24, v05)
    t07 = np.where(ot, 246.8, t07); t08 = np.where(ot, 253.2, t08)
    t10 = np.where(ot, 249.0, t10); t13 = np.where(ot, 205.0, t13)
    notes = [
        (0.40, 0.58, 0.16, 0.30, "updraft core —\nyellow"),
        (0.40, 0.55, 0.54, 0.05, "overshooting\ntop — orange"),
        (0.48, 0.72, 0.16, 0.88, "thick cold cloud — white"),
        (0.76, 0.66, 0.92, 0.90, "cirrus blowoff — blue"),
    ]
    right = ("1.  YELLOW cores mark the strongest updrafts — severe-storm "
             "candidates.  White cloud brightening to yellow = a strengthening "
             "updraft glaciating.\n"
             "2.  The yellow deepening toward ORANGE is an overshooting top "
             "punching the tropopause — a strong-updraft / severe cue.\n"
             "3.  WHITE is thick, cold, but non-convective cloud.\n"
             "4.  BLUE is thin cirrus — the anvil blowoff downwind.\n"
             "5.  New yellow appearing where there was none = fresh deep "
             "convection initiating.")
    tip = ("Day Convection folds updraft strength, cloud-top glaciation and small-ice "
           "particle size into one color, so a severe updraft pops YELLOW minutes "
           "before reflectivity or plain IR catch up.  Daytime only (the blue "
           "statement is reflective) — after dark use Nighttime Microphysics (202).")
    return ({"02": v02, "05": v05, "07": t07, "08": t08, "10": t10, "13": t13},
            notes, "What convection looks like", right, tip)


# ===========================================================================
# Product content — authored per product, colors fall out of the live recipe
# ===========================================================================
PRODUCTS = {
    201: dict(
        slug="daycloudphase", running="Day Cloud Phase RGB",
        p1_title="Day Cloud Phase RGB — what it is",
        p1_sub="GOES ABI recipe (AHI identical at 10.4 µm; SEVIRI at 10.8 µm)",
        intro=(
            "The Day Cloud Phase RGB is the daytime workhorse for telling cloud TYPE apart at "
            "a glance. It mixes a cold-cloud infrared channel with two reflective channels so "
            "that cloud-top temperature, optical thickness, and cloud phase (ice vs. water) "
            "each drive a different color. One image answers: is this ice or water cloud, how "
            "thick, and how cold on top — the daylight companion to Nighttime Microphysics."),
        channel_rows=[
            ("RED", (0.9, 0.25, 0.2), "10.3 µm brightness temp (inverted)", "280.6 → 219.6 K",
             "CLOUD-TOP TEMPERATURE. Cold high tops drive red bright; warm surfaces keep it dark."),
            ("GREEN", (0.3, 0.85, 0.35), "0.64 µm visible reflectance", "0.0 → 0.78",
             "BRIGHTNESS / OPTICAL THICKNESS. Thick bright clouds push green up; dark surfaces keep it low."),
            ("BLUE", (0.35, 0.55, 1.0), "1.6 µm near-IR reflectance", "0.01 → 0.59",
             "CLOUD PHASE. Water droplets reflect 1.6 µm (blue high); ice and snow absorb it (blue low)."),
        ],
        how_to_read=(
            "Ask: (1) Is RED strong? — cold, high cloud top. (2) Is BLUE strong? — liquid "
            "water; missing blue with strong red = ice. (3) Is GREEN strong? — thick, bright "
            "cloud. Ice clouds glow orange/red, water clouds are cyan/white, fog & stratus teal, "
            "snow bright green, clear land dark blue, ocean near-black."),
        when_to_use=(
            "When to use it:  daytime only — the green and blue statements are reflected "
            "sunlight. Best from mid-morning to mid-afternoon; near the terminator the low sun "
            "darkens the reflective channels. After dark switch to Nighttime Microphysics (202)."),
        scenes=[
            ("Thick ice cloud", {"13": 222.0, "02": 0.56, "05": 0.04},
             "Cold high top (red high), bright and thick (green high), ice absorbs 1.6 µm (blue off) → orange.",
             "10.3: −51 °C"),
            ("Thin cirrus", {"13": 235.0, "02": 0.12, "05": 0.02},
             "Cold (red high) but thin, so dim in the visible (green low) and ice (blue off) → dark red.",
             "10.3: −38 °C"),
            ("Water cloud", {"13": 273.0, "02": 0.70, "05": 0.50},
             "Warm top (red low), bright (green high), liquid drops reflect 1.6 µm (blue high) → cyan/white.",
             "10.3: 0 °C"),
            ("Fog / low stratus", {"13": 280.0, "02": 0.61, "05": 0.40},
             "Like water cloud but warmer and terrain-hugging → teal. Confirm with the valley-locked shape.",
             "10.3: +7 °C"),
            ("Snow on surface", {"13": 267.0, "02": 0.585, "05": 0.17},
             "Bright in the visible (green) but, like ice, dark at 1.6 µm → green. Stays put frame to frame.",
             "10.3: −6 °C"),
            ("Clear land", {"13": 286.0, "02": 0.125, "05": 0.21},
             "Warm (red off), dark vegetation in the visible (green low), some 1.6 µm → dark blue.",
             "10.3: +13 °C"),
            ("Ocean", {"13": 288.0, "02": 0.04, "05": 0.07},
             "Warm and dark at every reflective band → near-black.",
             "10.3: +15 °C"),
        ],
        rule_of_thumb=(
            "Rule of thumb:  ORANGE/RED = ice cloud (redder = colder) · CYAN/TEAL = water "
            "cloud & fog · GREEN = snow · DARK BLUE = clear land · BLACK = ocean."),
        p3_title="Reading cloud phase by day",
        scene_builder=scene_daycloudphase,
        p4_title="Best use, gotchas, and the quick reference",
        mission_title="The phase mission",
        mission_text=(
            "The product exists to separate ICE from WATER cloud instantly: ice glows orange-red, "
            "water is cyan. That single distinction drives nowcasting — a cumulus turning from "
            "cyan to orange is glaciating, the classic first sign of a developing thunderstorm. It "
            "also flags snow on the ground (green, and stationary) versus cloud, and picks fog/low "
            "stratus (teal) out from higher cloud."),
        limitations=[
            "Daytime only: the green (0.64 µm) and blue (1.6 µm) inputs are reflected "
            "sunlight, so the colors fade and fail near the terminator and vanish at night.",
            "Snow vs. ice cloud: both are dark at 1.6 µm; snow reads green (warmer, textured, "
            "terrain-locked, stationary) while ice cloud reads orange-red (cold, moving).",
            "Sun-glint over water can brighten the reflective channels and tint clear ocean — "
            "worst near the sub-solar point.",
            "Thin cirrus over water cloud mixes toward dull red-cyan; the phase call gets ambiguous "
            "in multi-layer scenes.",
            "Low sun angle at high latitudes / early-late in the day mutes and shifts every color; "
            "trust the pattern, not the exact hue.",
            "Basin note: AHI is identical at 10.4 µm; SEVIRI uses 10.8 µm and the standard "
            "EUMETSAT stretch. Scene logic is the same.",
        ],
        quickref=[("orange", "thick ice"), ("dark red", "thin cirrus"), ("cyan", "water cloud"),
                  ("teal", "fog / stratus"), ("green", "snow"), ("blue", "clear land"),
                  ("black", "ocean")],
    ),

    203: dict(
        slug="fire", running="Fire RGB (Day Land Cloud Fire)",
        p1_title="Fire RGB — what it is",
        p1_sub="GOES ABI \"Day Land Cloud Fire\" (AHI identical at 2.3 µm; SEVIRI → Natural Color)",
        intro=(
            "The Fire RGB (Day Land Cloud Fire) is a daytime land-and-fire product. Its red "
            "statement is the 2.2 µm shortwave-IR band, which sees the HEAT of flames and "
            "sees THROUGH smoke, so active fire fronts glow even under their own plume. The green "
            "and blue are vegetation-NIR and visible, so the same image maps healthy vegetation, "
            "smoke, burn scars, and cloud around the fire."),
        channel_rows=[
            ("RED", (0.9, 0.25, 0.2), "2.2 µm shortwave-IR reflectance", "0.0 → 1.0",
             "FIRE / HOT SURFACES. Flames emit strongly at 2.2 µm and it penetrates smoke → fires glow red."),
            ("GREEN", (0.3, 0.85, 0.35), "0.86 µm near-IR reflectance", "0.0 → 1.0",
             "VEGETATION. Healthy plants are bright in the near-IR → green; bare and burnt ground stay dim."),
            ("BLUE", (0.35, 0.55, 1.0), "0.64 µm visible reflectance", "0.0 → 1.0",
             "VISIBLE BRIGHTNESS. Smoke and cloud scatter visible light → blue up; dark ground/water low."),
        ],
        how_to_read=(
            "Ask: (1) Any glowing red/orange points? — active fire hot spots. (2) Is GREEN "
            "strong? — healthy vegetation. (3) Blue-gray hazy sheets drifting downwind? — "
            "smoke. Dark maroon patches are fresh burn scars; white/cyan is cloud; near-black is "
            "open water."),
        when_to_use=(
            "When to use it:  daytime — all three inputs are reflective. On Meteosat (SEVIRI) "
            "there is no 2.2 µm band, so code 203 is the Natural Color RGB instead: a "
            "vegetation / snow / burn-scar product, NOT a live-fire detector."),
        scenes=[
            ("Active fire", {"06": 1.0, "03": 0.30, "02": 0.12},
             "Flames flood the 2.2 µm band (red saturates) with little visible/NIR → vivid red-orange.",
             "2.2: 1.00"),
            ("Smoke", {"06": 0.66, "03": 0.70, "02": 0.80},
             "A plume scatters short wavelengths most (blue high) and is thin at 2.2 µm → hazy blue-gray.",
             "0.64: 0.80"),
            ("Vegetation", {"06": 0.24, "03": 0.55, "02": 0.20},
             "Healthy canopy is bright in the 0.86 µm NIR (green high), dark elsewhere → green.",
             "0.86: 0.55"),
            ("Burn scar", {"06": 0.42, "03": 0.16, "02": 0.10},
             "Char kills the NIR (green low) but keeps some 2.2 µm (red mid) → dark maroon.",
             "0.86: 0.16"),
            ("Bare ground / desert", {"06": 0.56, "03": 0.46, "02": 0.32},
             "Moderate reflectance across all three → tan / khaki.",
             "2.2: 0.56"),
            ("Water / ice cloud", {"06": 0.60, "03": 0.95, "02": 0.95},
             "Cloud is bright at every reflective band → white / cyan.",
             "0.64: 0.95"),
            ("Open water", {"06": 0.04, "03": 0.07, "02": 0.13},
             "Dark at all three bands → near-black, faint blue.",
             "0.64: 0.13"),
        ],
        rule_of_thumb=(
            "Rule of thumb:  RED point = active fire · BLUE-GRAY veil = smoke · GREEN = "
            "vegetation · MAROON = burn scar · TAN = bare ground · WHITE = cloud."),
        p3_title="Reading a wildfire scene",
        scene_builder=scene_fire,
        p4_title="Best use, gotchas, and the quick reference",
        mission_title="The fire mission",
        mission_text=(
            "The reason to reach for this RGB is that 2.2 µm sees through smoke: when plain "
            "visible imagery shows only a gray blanket, the Fire RGB still pins the glowing fire "
            "LINE underneath. Track the red leading edge for spread direction and rate, the "
            "blue-gray plume for smoke transport and air-quality impact, and the growing maroon "
            "scar for total area burned."),
        limitations=[
            "Daytime only: all three bands are reflective, so it goes dark at night. For nighttime "
            "hot-spot detection use the 3.9 µm shortwave-IR fire channel instead.",
            "Not a fire-radiative-power retrieval: red shows a fire is THERE, not precisely how "
            "hot; tiny sub-pixel fires can still trigger it, and it can saturate on big ones.",
            "Sun-glint and bright bare soil can mimic a reddish tint — confirm a fire with "
            "persistence and an attached smoke plume.",
            "Thick smoke or overlying cloud can finally hide the fire once the plume is optically "
            "deep even at 2.2 µm.",
            "Basin note: AHI uses 2.3 µm (near-identical). SEVIRI has no 2.2/2.3 µm band, "
            "so its code 203 is Natural Color — read burn scars and vegetation there, not live fire.",
        ],
        quickref=[("red", "active fire"), ("blue-gray", "smoke"), ("green", "vegetation"),
                  ("maroon", "burn scar"), ("tan", "bare ground"), ("white", "cloud"),
                  ("black", "water")],
    ),

    205: dict(
        slug="airmass", running="Airmass RGB",
        p1_title="Airmass RGB — what it is",
        p1_sub="GOES ABI recipe (AHI identical; SEVIRI uses the EUMETSAT stretch)",
        intro=(
            "The Airmass RGB is a synoptic-scale analysis tool, not a cloud product. Built from "
            "water-vapor, ozone, and infrared channels, it paints whole AIR MASSES and the "
            "boundaries between them: warm moist tropical air, cold polar air, and — most "
            "usefully — dry, ozone-rich air descending from the stratosphere. It is the "
            "forecaster's picture of jets, dry intrusions, and rapid cyclogenesis."),
        channel_rows=[
            ("RED", (0.9, 0.25, 0.2), "6.2 µm − 7.3 µm (water-vapor pair)", "−26.2 → 0.6 K",
             "UPPER-LEVEL MOISTURE / DRY AIR. Dry descending stratospheric air pushes red up (red-orange)."),
            ("GREEN", (0.3, 0.85, 0.35), "9.6 µm − 10.3 µm (ozone − IR)", "−43.2 → 6.7 K",
             "OZONE / AIR-MASS DEPTH. Warm, low-ozone tropical air drives green; high-ozone strat air lowers it."),
            ("BLUE", (0.35, 0.55, 1.0), "6.2 µm brightness temp (inverted)", "243.9 → 208.5 K",
             "UPPER-LEVEL TEMPERATURE. Cold upper WV / high cloud tops turn blue up."),
        ],
        how_to_read=(
            "Ask: (1) Is RED strong? — dry, ozone-rich stratospheric air (the dry slot / "
            "tropopause fold). (2) Is GREEN strong? — warm moist tropical air. (3) Is BLUE "
            "strong? — cold polar air, or cold high cloud where it whitens. Read the BORDERS: "
            "the red/green line is the jet and upper front."),
        when_to_use=(
            "When to use it:  day AND night — every input is emissive (WV / ozone / IR). Built "
            "for mid-latitude synoptic analysis; least informative in the uniform deep tropics. "
            "Pair it with the shortwave-axis and jet overlays for cyclogenesis nowcasting."),
        scenes=[
            ("Moist tropical air", {"08": 232.0, "10": 250.7, "12": 277.2, "13": 288.0},
             "Deep moist column (red low), warm low-ozone air (green high) → green.",
             "6.2−7.3: −19 K"),
            ("Dry stratospheric", {"08": 245.0, "10": 249.0, "12": 257.8, "13": 280.0},
             "Dry descending air (red high) rich in ozone (green low) → red-orange. The dry slot.",
             "6.2−7.3: −4 K"),
            ("Cold polar air", {"08": 217.0, "10": 234.6, "12": 237.8, "13": 265.0},
             "Cold, fairly dry, cold upper WV (blue high) → deep blue.",
             "6.2 BT: −56 °C"),
            ("Cold cloud tops", {"08": 210.0, "10": 210.5, "12": 216.0, "13": 212.0},
             "High cold cloud: all statements high → white (the comma head / deep cloud).",
             "6.2 BT: −63 °C"),
        ],
        rule_of_thumb=(
            "Rule of thumb:  RED-ORANGE = dry stratospheric intrusion · GREEN = moist tropical "
            "air · BLUE = cold polar air · WHITE = cold high cloud. Watch the red/green edge."),
        p3_title="Reading a cyclone's air masses",
        scene_builder=scene_airmass,
        p4_title="Best use, gotchas, and the quick reference",
        mission_title="The cyclogenesis mission",
        mission_text=(
            "Airmass earns its keep at the synoptic scale: a tongue of RED stratospheric air "
            "wrapping cyclonically into a GREEN moist conveyor is the textbook signature of rapid "
            "cyclone deepening — the dry intrusion marks descending high-PV air. Sharpening red "
            "streaks trace jet streaks and tropopause folds (turbulence and PV anomalies); the "
            "red/green boundary is the upper front."),
        limitations=[
            "Not a cloud-type product: colors encode AIR MASS, not cloud. Don't read it like a "
            "visible or IR image — read the masses and their boundaries.",
            "Deep tropics: air masses are uniform there, so the product is nearly featureless and "
            "of little use away from the mid-latitude storm track.",
            "Limb / high viewing angle: long slant paths through water vapor shift the reds and "
            "greens near the disk edge; trust the pattern, not the exact hue.",
            "Surface features are largely invisible — the channels are upper-tropospheric, so "
            "low cloud and terrain barely register.",
            "A red intrusion aloft is a signal, not a guarantee: confirm deepening with surface "
            "pressure and the wind analyses before committing.",
            "Basin note: SEVIRI uses the EUMETSAT stretch (slightly different ranges); the same "
            "red = dry/strat, green = moist, blue = cold logic holds.",
        ],
        quickref=[("green", "moist tropical"), ("orange", "dry / strat"),
                  ("blue", "cold polar"), ("white", "cold tops")],
    ),

    206: dict(
        slug="dust", running="Dust RGB",
        p1_title="Dust RGB — what it is",
        p1_sub="GOES ABI recipe (AHI at 8.6 µm; SEVIRI at 8.7/10.8/12.0 µm) — works day & night",
        intro=(
            "The Dust RGB is an all-infrared composite, so — unlike the reflective RGBs — it "
            "works day AND night. It was built to track airborne DUST and the Saharan Air Layer, "
            "which read a distinctive magenta-pink. Because its ingredients respond to the split "
            "window, the 8.4 µm dust band, and temperature, it also separates thick ice cloud, "
            "thin cirrus, and low cloud into their own colors."),
        channel_rows=[
            ("RED", (0.9, 0.25, 0.2), "12.3 µm − 10.3 µm (split window)", "−4.0 → 2.0 K",
             "COARSE PARTICLES. Dust and thick cloud push the split window positive → red up."),
            ("GREEN", (0.3, 0.85, 0.35), "10.3 µm − 8.4 µm (gamma 2.5)", "0.0 → 15.0 K",
             "DUST vs. CLOUD. The 8.4 µm difference (steep gamma) is what pulls dust apart from thin cloud."),
            ("BLUE", (0.35, 0.55, 1.0), "10.3 µm brightness temp", "261.0 → 289.0 K",
             "TEMPERATURE. Warm surfaces glow blue; cold cloud tops switch blue off."),
        ],
        how_to_read=(
            "Ask: (1) Magenta / pink plume over warm ground? — airborne dust / Saharan Air "
            "Layer. (2) Red-brown? — thick high ice cloud (not dust). (3) Near-black? — thin "
            "cirrus. Ochre/tan is low water cloud; pale blue is clear hot surface."),
        when_to_use=(
            "When to use it:  day AND night — all-infrared. It is the primary way to follow a "
            "dust outbreak after dark. Dust shows best with strong surface-to-plume thermal "
            "contrast, so it is most vivid over hot desert by day and mutes overnight."),
        scenes=[
            ("Dust / SAL", {"11": 281.68, "13": 283.4, "15": 284.68},
             "Coarse dust over warm ground: split window positive (red high), 8.4 µm signal (green low), warm (blue up) → magenta-pink.",
             "10.3: +10 °C"),
            ("Thick ice cloud", {"11": 266.26, "13": 266.6, "15": 266.08},
             "Cold opaque ice: red mid, green low, cold (blue off) → red-brown. Don't call it dust.",
             "10.3: −7 °C"),
            ("Thin cirrus", {"11": 266.6, "13": 266.6, "15": 263.2},
             "Cold thin ice: split window strongly negative (red off), all low → near-black.",
             "10.3: −7 °C"),
            ("Low water cloud", {"11": 265.36, "13": 271.08, "15": 271.52},
             "Warmish liquid top: red mid, green mid, blue mid → ochre / tan.",
             "10.3: −2 °C"),
            ("Clear / hot desert", {"11": 280.04, "13": 283.4, "15": 281.92},
             "Hot dry surface: split window slightly negative (red low), warm (blue high) → pale blue.",
             "10.3: +10 °C"),
        ],
        rule_of_thumb=(
            "Rule of thumb:  MAGENTA-PINK = dust / SAL · RED-BROWN = thick ice cloud · "
            "BLACK = thin cirrus · OCHRE = low cloud · PALE BLUE = clear hot ground."),
        p3_title="Reading a dust outbreak",
        scene_builder=scene_dust,
        p4_title="Best use, gotchas, and the quick reference",
        mission_title="The dust mission",
        mission_text=(
            "Dust plumes and the Saharan Air Layer are the product's reason to exist: MAGENTA-PINK "
            "sheets streaming off arid source regions, following the low-level flow. Because it is "
            "all-infrared it keeps tracking the plume through the night, when reflective dust "
            "products go blind — essential for aviation, air-quality, and tropical-cyclone "
            "forecasting (the SAL's dry, dusty air suppresses Atlantic storms)."),
        limitations=[
            "Needs thermal contrast: dust is vivid over hot ground by day and fades overnight and "
            "over cool/ocean surfaces as the plume-to-surface temperature difference collapses.",
            "Moisture masquerade: a very moist low-level layer can tint toward the dust color — "
            "cross-check with the flow and source region.",
            "Thin dust over cold surfaces (or under cirrus) loses its signal and can hide entirely.",
            "Low dust near the ground with little lofting is hard to see — the product favors "
            "elevated, well-mixed plumes like the SAL.",
            "Limb / viewing angle: colors drift near the disk edge on long slant paths.",
            "Basin note: AHI uses 8.6 µm and SEVIRI the original 8.7/10.8/12.0 µm EUMETSAT "
            "Dust RGB these all descend from; scene logic is identical.",
        ],
        quickref=[("magenta", "dust / SAL"), ("red-brown", "thick ice"),
                  ("black", "thin cirrus"), ("ochre", "low cloud"), ("blue", "clear hot")],
    ),

    207: dict(
        slug="dayconvection", running="Day Convection RGB",
        p1_title="Day Convection RGB — what it is",
        p1_sub="GOES ABI \"Severe Storms\" recipe (AHI identical at 10.4 µm; SEVIRI uses the EUMETSAT stretch)",
        intro=(
            "The Day Convection RGB (a.k.a. Severe Storms RGB) is a daytime nowcasting product "
            "tuned to make STRONG UPDRAFTS jump out. It combines an upper-level water-vapor pair, "
            "the 3.9 µm small-ice-particle signal, and a visible/near-IR pair, so vigorous "
            "convection, cloud-top glaciation, and overshooting tops light up yellow while ordinary "
            "cloud stays white or blue."),
        channel_rows=[
            ("RED", (0.9, 0.25, 0.2), "6.2 µm − 7.3 µm (water-vapor pair)", "−35.0 → 5.0 K",
             "UPDRAFT DEPTH. A deep updraft warms the upper WV difference toward zero → red up."),
            ("GREEN", (0.3, 0.85, 0.35), "3.9 µm − 10.3 µm", "−5.0 → 60.0 K",
             "SMALL ICE / GLACIATION. Tiny fresh ice atop a strong updraft spikes this difference → green up."),
            ("BLUE", (0.35, 0.55, 1.0), "1.6 µm − 0.64 µm (reflective)", "−0.75 → 0.25",
             "PARTICLE SIZE / PHASE. Separates thin cirrus and small-particle cloud tops → blue."),
        ],
        how_to_read=(
            "Ask: (1) Yellow cores? — strong updrafts, severe candidates. (2) Yellow going "
            "orange? — an overshooting top. (3) White? — thick, cold, non-convective cloud. "
            "(4) Blue? — thin cirrus (anvil blowoff). New yellow where there was none = fresh "
            "deep convection."),
        when_to_use=(
            "When to use it:  daytime — the blue statement needs reflected sunlight. Best mid-"
            "morning through afternoon for convective initiation and severe watch. After dark switch "
            "to Nighttime Microphysics (202) or Airmass (205)."),
        scenes=[
            ("Strong updraft", {"08": 253.0, "10": 249.6, "07": 264.8, "13": 210.0, "05": 0.30, "02": 0.83},
             "Deep updraft (red high) with fresh small ice on top (green high) → vivid yellow. Severe candidate.",
             "10.3: −63 °C"),
            ("Overshooting top", {"08": 253.2, "10": 249.0, "07": 246.8, "13": 205.0, "05": 0.24, "02": 0.85},
             "Coldest tops punching the tropopause: red saturates, green strong, blue off → orange knot.",
             "10.3: −68 °C"),
            ("Thick cold cloud", {"08": 250.0, "10": 249.0, "07": 269.8, "13": 215.0, "05": 0.75, "02": 0.54},
             "Cold, thick, but not a vigorous updraft: all statements high → white.",
             "10.3: −58 °C"),
            ("Thin cirrus", {"08": 224.0, "10": 250.2, "07": 263.2, "13": 250.0, "05": 0.45, "02": 0.60},
             "Cold thin ice: red low, green low, blue high → blue. Anvil blowoff downwind.",
             "10.3: −23 °C"),
            ("Warm low cloud", {"08": 228.0, "10": 250.2, "07": 308.0, "13": 283.0, "05": 0.50, "02": 0.65},
             "Sunlit low water cloud: red low, some 3.9 µm reflection, blue mid → blue-teal.",
             "10.3: +10 °C"),
        ],
        rule_of_thumb=(
            "Rule of thumb:  YELLOW = strong updraft (severe) · ORANGE = overshooting top · "
            "WHITE = thick cold cloud · BLUE = thin cirrus. Brightening toward yellow = intensifying."),
        p3_title="Reading convection by day",
        scene_builder=scene_dayconvection,
        p4_title="Best use, gotchas, and the quick reference",
        mission_title="The severe-storm mission",
        mission_text=(
            "Day Convection folds updraft depth, cloud-top glaciation, and small-ice particle size "
            "into one color, so a severe updraft flashes YELLOW minutes before radar reflectivity "
            "or plain IR catch up — a genuine lead-time edge for convective watches. Track a cell "
            "brightening white → yellow (strengthening, glaciating) and yellow → orange "
            "overshoots (the strongest, tropopause-punching cores)."),
        limitations=[
            "Daytime only: the blue (1.6 − 0.64 µm) statement is reflective, so it fails at "
            "night. After dark use Nighttime Microphysics (202) for convection.",
            "It flags updraft ENVIRONMENT and glaciation, not a warning: yellow means a strong, "
            "small-ice-topped updraft, not a confirmed severe report — pair with radar and obs.",
            "Terminator effect: at low sun angles the reflective blue statement weakens and the "
            "colors shift; distrust hues near sunrise/sunset.",
            "Very high thin cirrus can tint areas blue over otherwise clear regions — read "
            "texture and continuity, not single pixels.",
            "Small or shallow convection under cirrus can be masked; the product favors deep, "
            "vigorous, glaciating updrafts.",
            "Basin note: AHI is identical at 10.4 µm; SEVIRI uses the EUMETSAT stretch (and six "
            "channels, so it is expensive per frame). Scene logic is the same.",
        ],
        quickref=[("yellow", "strong updraft"), ("orange", "overshoot"),
                  ("white", "thick cold"), ("blue", "thin cirrus"), ("teal", "warm low cloud")],
    ),
}


# ===========================================================================
# 204 Sandwich — special-cased (visible luminance x IR enhancement), bespoke
# ===========================================================================
def _sandwich_scene():
    xn, yn = _grid()
    # Visible: textured cumulonimbus cluster over a darker background.
    base = 0.10 + 0.05 * np.sin(xn * 20) * np.sin(yn * 16)
    cluster = blob(xn, yn, 0.50, 0.52, 0.30, 0.30)
    lumps = (0.5 + 0.5 * np.sin(xn * 55) * np.cos(yn * 48)) * (cluster > 0.4)
    vis = np.clip(base + 0.9 * cluster + 0.18 * lumps, 0, 1) ** 0.9
    # IR brightness temperature: cold anvil down to a very cold core.
    bt = 291.0 - 4.0 * yn - 82.0 * (cluster ** 1.6)
    for cx, cy in ((0.46, 0.50), (0.56, 0.55)):
        bt = np.where(blob(xn, yn, cx, cy, 0.05, 0.06) > 0.4, 200.0, bt)
    return vis, bt


def build_sandwich():
    code = 204
    recipe = ABI_RGB_RECIPES[code]
    slug = "sandwich"
    pdf_path = os.path.join(GUIDE_DIR, f"{slug}_guide.pdf")
    png_tmpl = os.path.join(GUIDE_DIR, slug + "_guide_p{n}.png")
    running = "Sandwich (Vis + IR)"

    def save_png(fig, n):
        fig.savefig(png_tmpl.format(n=n), dpi=150, facecolor=BG)

    with PdfPages(pdf_path) as pdf:
        # ---- Page 1 ----
        fig = new_page()
        header(fig, "Sandwich (Vis + IR) — what it is", 1, running,
               subtitle="Visible detail × an infrared color enhancement on cold cloud tops")
        body(fig, 0.045, 0.805,
             "The Sandwich is not a three-channel recipe — it is a BLEND. It multiplies the "
             "high-resolution visible image (all the texture: lumps, overshoots, shadows) by a "
             "color enhancement of the infrared cloud-top temperature. You get the sharp structure "
             "of visible imagery AND a quantitative read on how cold — how tall — the tops "
             "are, in one picture.", size=11, wchars=108)

        panel(fig, 0.045, 0.40, 0.91, 0.255)
        body(fig, 0.06, 0.625, "The blend — two layers multiplied", size=13,
             color=ACCENT, weight="bold")
        rows = [
            ("VISIBLE", (0.85, 0.85, 0.9), "0.64 µm reflectance (grayscale luminance)",
             "STRUCTURE. Adaptive white point + gamma, exactly like the single-band visible product. "
             "This carries every lump, shadow, and overshoot texture."),
            ("IR TINT", (0.95, 0.55, 0.2), "10.3 µm brightness temperature (color enhancement)",
             "HEIGHT / TEMPERATURE. The house IR palette tints only cold tops; it feathers in from "
             "−20 °C down over 15 °C so there is no hard seam."),
        ]
        ry = 0.585
        for name, col, chans, meaning in rows:
            fig.add_artist(Rectangle((0.06, ry - 0.06), 0.011, 0.062,
                                     transform=fig.transFigure, facecolor=col, edgecolor="none"))
            body(fig, 0.082, ry, f"{name}    {chans}", size=11, color=TEXT, weight="bold")
            body(fig, 0.082, ry - 0.030, meaning, size=9.8, color=MUTED, wchars=112)
            ry -= 0.096

        body(fig, 0.045, 0.345, "How it combines", size=13, color=ACCENT, weight="bold")
        y = body(fig, 0.045, 0.308,
                 "Warm and clear scenes stay pure grayscale visible — no tint at all. Only where "
                 "cloud tops are colder than about −20 °C does the IR color wash in, deepening "
                 "as the tops get colder. So the COLOR tells you a top is high and cold; the "
                 "TEXTURE under the color tells you whether it is a hard, lumpy updraft or a smooth, "
                 "spreading anvil.", size=10.5, wchars=112)
        body(fig, 0.045, y - 0.026,
             "When to use it:  daytime — it needs the visible channel. It is the best single view "
             "of convective structure while the sun is up; at night use Nighttime Microphysics (202) "
             "or plain enhanced IR.", size=10, color=MUTED, wchars=118)
        save_png(fig, 1)
        pdf.savefig(fig, facecolor=BG)
        plt.close(fig)

        # ---- Page 2: the IR enhancement scale ----
        fig = new_page()
        header(fig, "The color scale", 2, running,
               subtitle="The IR tint is a temperature scale — colder tops, deeper color")
        body(fig, 0.045, 0.805,
             "Because the Sandwich's color is just the infrared cloud-top temperature, the color "
             "IS a scale. The strip below is the house IR enhancement the blend applies; read a "
             "colored top straight off it. Everything warmer than about −20 °C carries no "
             "tint and stays grayscale visible.", size=11, wchars=108)

        # Render the real IR tint by sandwiching a mid-gray visible against a BT ramp.
        cols = 512
        bt_c = np.linspace(-5.0, -95.0, cols)                 # deg C along the strip
        vis_row = np.full((40, cols), 0.75)                   # mid-bright visible
        strip = _sandwich_rgb(vis_row, np.broadcast_to(bt_c + 273.15, (40, cols)))
        ax = fig.add_axes([0.06, 0.50, 0.88, 0.14])
        ax.imshow(np.nan_to_num(strip), aspect="auto", origin="upper",
                  extent=[-5, -95, 0, 1])
        ax.set_yticks([])
        ax.set_xlabel("cloud-top temperature (°C)", color=TEXT, fontsize=10)
        ax.tick_params(colors=MUTED)
        for s in ax.spines.values():
            s.set_edgecolor(ACCENT), s.set_linewidth(1.2)

        body(fig, 0.045, 0.44,
             "•  Grayscale (no tint):  tops warmer than −20 °C — low and mid cloud, "
             "clear ground.  Read them as an ordinary visible image.", size=10.4, color=TEXT, wchars=118)
        body(fig, 0.045, 0.395,
             "•  Tint feathers in below −20 °C:  the anvil edge.  Cooler colors mark "
             "colder, higher tops.", size=10.4, color=TEXT, wchars=118)
        body(fig, 0.045, 0.35,
             "•  Deepest, coldest colors:  overshooting tops and the coldest cores — the most "
             "vigorous updrafts.  A small deep-color knot sitting on lumpy visible texture is an "
             "overshoot.", size=10.4, color=TEXT, wchars=118)
        body(fig, 0.045, 0.265,
             "Rule of thumb:  gray = warm/low · tint appears at the anvil edge · the deeper the "
             "color, the colder and taller the top — and the harder the visible texture under it, "
             "the more vigorous the updraft.", size=10.5, color=ACCENT, weight="bold", wchars=112)
        save_png(fig, 2)
        pdf.savefig(fig, facecolor=BG)
        plt.close(fig)

        # ---- Page 3: annotated synthetic scene ----
        fig = new_page()
        header(fig, "Reading convective structure", 3, running,
               subtitle="Synthetic scene rendered through the live sandwich blend")
        vis, bt = _sandwich_scene()
        ax = fig.add_axes([0.045, 0.275, 0.55, 0.53])
        ax.imshow(np.nan_to_num(_sandwich_rgb(vis, bt)), origin="upper", interpolation="bilinear")
        ax.set_xticks([]), ax.set_yticks([])
        for s in ax.spines.values():
            s.set_edgecolor(ACCENT), s.set_linewidth(1.4)
        for x, y, tx, ty, txt in [
            (0.50, 0.52, 0.20, 0.30, "cold core —\ndeepest color"),
            (0.46, 0.50, 0.52, 0.05, "overshooting\ntop"),
            (0.62, 0.70, 0.90, 0.90, "anvil — tint\nover smooth vis"),
            (0.30, 0.30, 0.10, 0.12, "warm/low —\ngrayscale"),
        ]:
            ax.annotate(txt, xy=(x, y), xytext=(tx, ty), xycoords="axes fraction",
                        textcoords="axes fraction", color="white", fontsize=9.3,
                        weight="bold", path_effects=OUTLINE, ha="center",
                        arrowprops=dict(arrowstyle="->", color="white", lw=1.4))
        body(fig, 0.635, 0.815, "What convection looks like", size=13, color=ACCENT, weight="bold")
        body(fig, 0.635, 0.775,
             "1.  The COLOR is cloud-top height: the deeper the tint, the colder and taller "
             "the top.\n"
             "2.  The TEXTURE under the color is the updraft: hard, lumpy, sharp-edged = "
             "vigorous; smooth = a spreading, decaying anvil.\n"
             "3.  A small DEEP-COLOR knot on lumpy texture is an overshooting top — a "
             "strong-updraft cue.\n"
             "4.  Grayscale areas are warm/low cloud or clear ground — no cold tops there.\n"
             "5.  Watch the colored area grow and the texture harden: that is a storm "
             "intensifying in real time.", size=9.6, wchars=46)
        body(fig, 0.045, 0.185,
             "The Sandwich's edge over plain enhanced IR is spatial detail: you see the individual "
             "updraft turrets and overshoots inside the cold shield, not just a smooth blob. Over "
             "plain visible, its edge is the quantitative height scale. After dark the luminance "
             "hands over to an IR-derived gray, so the tint and structure survive the night — but "
             "the fine visible texture is a daytime privilege.", size=10, color=MUTED, wchars=118)
        save_png(fig, 3)
        pdf.savefig(fig, facecolor=BG)
        plt.close(fig)

        # ---- Page 4: best use + limitations ----
        fig = new_page()
        header(fig, "Best use, gotchas, and the quick reference", 4, running)
        body(fig, 0.045, 0.805, "The structure mission", size=13, color=ACCENT, weight="bold")
        body(fig, 0.045, 0.768,
             "The Sandwich exists to show convective STRUCTURE with a height scale on it: sharp "
             "visible turrets, overshoots, and above-anvil plumes, colored by how cold the tops "
             "are. It is the go-to daytime view for watching a storm's updraft organize, for "
             "spotting overshooting tops, and for judging whether an anvil is a hard growing tower "
             "or a soft decaying spread.", size=10.2, wchars=115)
        body(fig, 0.045, 0.615, "Limitations — know before trusting", size=13,
             color=ACCENT, weight="bold")
        lims = [
            "Night mode is IR-only: past the terminator the luminance crossfades from visible "
            "reflectance to an IR-derived gray, so tops keep their color all night — but the "
            "sub-IR-pixel turret texture, the product's daytime edge, is gone after dark.",
            "The color is 10.3 µm cloud-top temperature only — it does not distinguish ice "
            "from water or read moisture; it is a HEIGHT scale, not a phase product.",
            "Thin cirrus over a warm scene can pick up a faint tint even without deep convection — "
            "read the visible texture to tell a real tower from a cirrus veil.",
            "Parallax and shadow at high viewing/sun angles displace tall tops from their ground "
            "position; the coldest color may sit downstream of the true updraft.",
            "It is a display blend, not a retrieval: use the color qualitatively (colder = higher), "
            "not as a calibrated cloud-top-height product.",
            "Basin note: AHI and SEVIRI build the same blend from their own 0.6/0.64 µm visible "
            "and 10.4/10.8 µm IR; the house tint and −20 °C feather are identical.",
        ]
        y = 0.578
        for L in lims:
            body(fig, 0.055, y, "•", size=11, color=ACCENT, weight="bold")
            y = body(fig, 0.075, y, L, size=9.6, color=TEXT, wchars=112) - 0.016
        body(fig, 0.045, 0.185,
             "Quick reference:  grayscale = warm/low cloud or clear · tint begins at the anvil "
             "edge (−20 °C) · deeper color = colder, taller top · hard lumpy texture "
             "under color = vigorous updraft · small deepest-color knot = overshooting top.",
             size=10.5, color=ACCENT, weight="bold", wchars=112)
        fig.text(0.045, 0.055,
                 "Generated by make_rgb_guides.py from the live sat.py sandwich blend · Evan J. Lane · 2026",
                 color=MUTED, fontsize=8.5)
        save_png(fig, 4)
        pdf.savefig(fig, facecolor=BG)
        plt.close(fig)

        meta = pdf.infodict()
        meta["Title"] = "Sandwich (Vis + IR) — reading guide"
        meta["Author"] = "Evan J. Lane"
        meta["Subject"] = "How to interpret the Vis/IR Sandwich satellite product"
    print(f"Guide written: {pdf_path}")


# ===========================================================================
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    codes = [int(a) for a in argv if a.isdigit()]
    if not codes:
        codes = [201, 203, 204, 205, 206, 207]
    os.makedirs(GUIDE_DIR, exist_ok=True)
    for code in codes:
        if code == 204:
            build_sandwich()
        elif code in PRODUCTS:
            build_linear_guide(code, PRODUCTS[code])
        else:
            print(f"[skip] no guide config for product {code}")


if __name__ == "__main__":
    main()
