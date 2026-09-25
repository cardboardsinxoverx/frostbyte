#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
make_radio_guide.py — build the reading guide for the Radio Wx charts.

Companion to make_rgb_guides.py / make_ntmicro_guide.py: the same four-page,
dark-theme, source-faithful guide format, but for the radio-weather suite —

    radio_hf.py      muf · fof2 · drap · grayline   (global HF nowcast maps)
    space_wx.py      swx dashboard · bands · aurora (SWPC / N0NBH products)
    weather_maps.py  tropo                          (VHF/UHF ducting index)

Everything color-related is drawn THROUGH the live product code (the HF /
D-RAP / tropo colormaps, contour levels, band-condition rating colors and the
Kp -> G-scale ladder are imported, not copied), so if a ramp or threshold ever
changes in the products, re-running this script keeps the guide honest.

This is the CONTENT DRAFT, not the shipped guide. The shipped copy in
GUIDES/ is typeset in the user-guide style from docs/guides/radiowx_guide.tex
by make_styled_guides.py. Draft wording changes here first if that helps, but
they only ship once carried into the .tex — and this script writes to
GUIDES/drafts/ precisely so a re-run can never overwrite the styled build
again (that is how restyled v2 was lost; see commit c2fbce3 and
GUIDES/.restyled-v2-backup).

Run:  .venv-1/bin/python make_radio_guide.py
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
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

sys.path.insert(0, _fb_sources.ROOT)
# Live product code — colors and thresholds come from the real renderers.
from radio_hf import get_hf_cmap, get_drap_cmap, KC2G_SPEC
from weather_maps import get_tropo_cmap, TROPO_SPEC
from space_wx import _RATING_COLOR, _kp_color

# ---------------------------------------------------------------------------
# FrostByte dark theme (identical to make_rgb_guides.py so the set matches)
# ---------------------------------------------------------------------------
BG      = "#0d1117"
PANEL   = "#151c24"
ACCENT  = "#37c8dd"
TEXT    = "#e8eef4"
MUTED   = "#9db2c4"
AMBER   = "#ffc233"
OUTLINE = [pe.withStroke(linewidth=2.2, foreground="#000000")]

# Drafts only — the shipped GUIDES/ copy belongs to make_styled_guides.py.
GUIDE_DIR = os.path.join(_fb_sources.ROOT,
                         "GUIDES", "drafts")


# ---------------------------------------------------------------------------
# Page scaffolding (shared look with the RGB guides)
# ---------------------------------------------------------------------------
def new_page():
    return plt.figure(figsize=(11.0, 8.5), facecolor=BG)


def header(fig, title, page_no, total=4, subtitle=None):
    fig.text(0.045, 0.955, "FROSTBYTE", color=ACCENT, fontsize=11,
             weight="bold", va="top", family="monospace")
    fig.text(0.045, 0.925, title, color=TEXT, fontsize=21, weight="bold", va="top")
    if subtitle:
        fig.text(0.045, 0.878, subtitle, color=MUTED, fontsize=11, va="top")
    fig.text(0.965, 0.955, f"Radio Wx — reading guide · page {page_no}/{total}",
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


def heading(fig, x, y, text, size=13):
    fig.text(x, y, text, color=ACCENT, fontsize=size, weight="bold", va="top")
    return y - (size * 1.6) / (8.5 * 72.0)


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
    try:
        r, g, b = matplotlib.colors.to_rgb(col)
    except Exception:
        r = g = b = 0.5
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    fig.text(x + w / 2, y + h / 2, label,
             color=("black" if lum > 0.55 else "white"), fontsize=fs,
             weight="bold", ha="center", va="center",
             path_effects=(None if lum > 0.55 else OUTLINE))


def node(fig, x, y, w, h, title, sub=None, edge=ACCENT, fs=10):
    fig.add_artist(FancyBboxPatch((x, y), w, h,
                                  boxstyle="round,pad=0.004,rounding_size=0.010",
                                  transform=fig.transFigure, facecolor=PANEL,
                                  edgecolor=edge, linewidth=1.4))
    cy = y + h / 2 + (0.011 if sub else 0.0)
    fig.text(x + w / 2, cy, title, color=TEXT, fontsize=fs, weight="bold",
             ha="center", va="center")
    if sub:
        fig.text(x + w / 2, y + h / 2 - 0.016, sub, color=MUTED, fontsize=fs - 2,
                 ha="center", va="center")


def arrow(fig, x0, y0, x1, y1, color=ACCENT):
    fig.add_artist(FancyArrowPatch((x0, y0), (x1, y1),
                                   transform=fig.transFigure, arrowstyle="-|>",
                                   mutation_scale=13, color=color,
                                   linewidth=1.4, shrinkA=2, shrinkB=2))


def cmap_strip(fig, x0, y0, w, h, cmap, levels, ticks=None, unit="",
               edges=None, edge_labels=None, edge_color="#ffffff"):
    """Horizontal colormap band with the product's real levels as ticks and
    optional annotated threshold markers above it (band edges, duct line)."""
    ax = fig.add_axes([x0, y0, w, h])
    grad = np.linspace(0, 1, 512)[None, :]
    ax.imshow(grad, aspect="auto", cmap=cmap, extent=[levels[0], levels[-1], 0, 1])
    ax.set_yticks([])
    ax.set_xticks(ticks if ticks is not None else levels)
    ax.set_xlim(levels[0], levels[-1])
    ax.tick_params(colors=MUTED, labelsize=8.5, length=3)
    for s in ax.spines.values():
        s.set_color(MUTED); s.set_linewidth(0.8)
    if unit:
        fig.text(x0 + w + 0.008, y0 + h / 2, unit, color=MUTED, fontsize=9,
                 va="center")
    if edges:
        span = levels[-1] - levels[0]
        for i, ev in enumerate(edges):
            xf = x0 + w * (ev - levels[0]) / span
            fig.add_artist(plt.Line2D([xf, xf], [y0, y0 + h + 0.012],
                                      color=edge_color, linewidth=1.6,
                                      linestyle="--", transform=fig.transFigure))
            if edge_labels:
                fig.text(xf, y0 + h + 0.017, edge_labels[i], color=edge_color,
                         fontsize=8.5, weight="bold", ha="center", va="bottom",
                         path_effects=OUTLINE)


# ---------------------------------------------------------------------------
# Page 1 — the big picture: sun -> ionosphere -> your signal, chart chooser
# ---------------------------------------------------------------------------
def page1(pdf, save_png):
    fig = new_page()
    header(fig, "Radio Wx Charts", 1,
           subtitle="How space weather and the lower atmosphere set radio "
                    "propagation — and which chart answers which question.")

    body(fig, 0.045, 0.826,
         "Radio propagation is weather twice over. HF (shortwave, 3-30 MHz) rides the "
         "ionosphere — layers of the upper atmosphere ionized by the Sun, so solar activity "
         "sets which frequencies refract back to Earth and which are absorbed or punch through "
         "to space. VHF/UHF normally stops at the horizon, but ordinary tropospheric weather "
         "(temperature inversions) can bend it hundreds of km farther. The Radio Wx suite maps "
         "both chains end to end:", size=10.5, wchars=118)

    # --- causal-chain diagram -------------------------------------------------
    panel(fig, 0.045, 0.325, 0.910, 0.375)
    nx, nw, nh = 0.065, 0.105, 0.062
    node(fig, nx, 0.505, nw, nh, "SUN", "flares · wind · EUV", fs=11)
    node(fig, nx, 0.352, nw, nh, "WEATHER", "inversions", fs=11)

    mx, mw = 0.285, 0.190
    node(fig, mx, 0.612, mw, nh, "X-ray flares", "ionize the D layer")
    node(fig, mx, 0.525, mw, nh, "Solar wind / CME", "geomagnetic storms (Kp)")
    node(fig, mx, 0.438, mw, nh, "EUV / solar flux", "builds the F2 layer")
    node(fig, mx, 0.352, mw, nh, "Sharp inversion", "refractivity lapse")

    px, pw = 0.600, 0.300
    node(fig, px, 0.612, pw, nh, "drap — HF blackout", "D-layer absorption, sunlit side")
    node(fig, px, 0.525, pw, nh, "aurora + swx dashboard", "storms, aurora, polar HF flutter")
    node(fig, px, 0.438, pw, nh, "fof2 + muf maps", "the HF ceiling: NVIS and DX")
    node(fig, px, 0.352, pw, nh, "tropo — VHF/UHF ducting", "beyond-horizon corridors")

    for yy in (0.643, 0.556, 0.469):
        arrow(fig, nx + nw, 0.536, mx - 0.006, yy)
    arrow(fig, nx + nw, 0.383, mx - 0.006, 0.383)
    for yy in (0.643, 0.556, 0.469, 0.383):
        arrow(fig, mx + mw + 0.006, yy, px - 0.006, yy)
    fig.text(0.045 + 0.455, 0.688, "the propagation chain — every chart sits at the end of one arrow",
             color=MUTED, fontsize=9.5, style="italic", ha="center", va="center")

    # --- chart chooser --------------------------------------------------------
    heading(fig, 0.045, 0.296, "Which chart do I open?", size=12.5)
    rows_l = [
        ("muf",      "Which HF band will span a long DX path right now?"),
        ("fof2",     "Will 80/60/40 m cover my region (NVIS, 0-650 km)?"),
        ("drap",     "A flare just fired — what is blacked out, and where?"),
        ("grayline", "When do 160/80/40 m peak toward dawn/dusk DX?"),
    ]
    rows_r = [
        ("swx",    "What are the Sun and geomagnetic field doing overall?"),
        ("bands",  "One-glance go/no-go per HF band, day vs night?"),
        ("aurora", "Can I see — or work VHF scatter off — the aurora?"),
        ("tropo",  "Any VHF/UHF ducting for the grid chase tonight?"),
    ]
    for col_x, rows in ((0.045, rows_l), (0.520, rows_r)):
        y = 0.252
        for tag, q in rows:
            fig.text(col_x, y, tag, color=ACCENT, fontsize=10, weight="bold",
                     va="top", family="monospace")
            fig.text(col_x + 0.082, y, q, color=TEXT, fontsize=9.8, va="top")
            y -= 0.047
    fig.text(0.045, 0.052, "All products are keyless live nowcasts (kc2g / NOAA SWPC / "
             "N0NBH) except tropo, which is model-derived and also has forecast hours.",
             color=MUTED, fontsize=9, va="top", style="italic")
    fig.text(0.045, 0.022, "FrostByte Radio Wx reading guide  ·  © 2026 Evan J. Lane",
             color=MUTED, fontsize=8.5, va="top")

    save_png(fig, 1)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 2 — MUF and foF2: the HF ceiling maps
# ---------------------------------------------------------------------------
def page2(pdf, save_png):
    fig = new_page()
    header(fig, "MUF & foF2 — the HF Ceilings", 2,
           subtitle="radio_hf muf / fof2 — GIRO ionosondes assimilated into "
                    "IRI-2020 (prop.kc2g.com), global nowcast.")

    y = heading(fig, 0.045, 0.822, "MUF(3000 km) — the DX ceiling")
    y = body(fig, 0.045, y - 0.006,
             "The Maximum Usable Frequency is the highest frequency the F2 layer will refract "
             "back to Earth on a single ~3000 km hop. Above it your signal escapes to space; "
             "below it (down to the absorption floor) the band is open. The map is contoured "
             "in MHz with the ham band edges emphasized, so you read it as \"which bands are "
             "open where\":", wchars=118)

    spec = KC2G_SPEC["muf"]
    cmap_strip(fig, 0.075, 0.585, 0.80, 0.040, get_hf_cmap(), spec["levels"],
               ticks=[2, 4, 7, 9, 11, 14, 17, 21, 25, 28, 32, 40],
               unit="MHz", edges=spec["band_edges"],
               edge_labels=["40 m", "20 m", "15 m", "10 m"])
    body(fig, 0.075, 0.540,
         "the live MUF ramp and contour levels — cool colors: only low bands open · "
         "warm colors: high bands open", size=9, color=MUTED)

    body(fig, 0.045, 0.508,
         "How to apply it:\n"
         "READ AT THE PATH MIDPOINT, not at your station — the refraction happens where the "
         "hop tops out. For multi-hop paths check ~1500 km in from each end (the control points).\n"
         "WORK BELOW THE CEILING — the band nearest ~85% of the midpoint MUF is usually the "
         "most reliable (classic FOT rule); right at the MUF, signals fade in and out.\n"
         "FOLLOW THE SUN — the MUF crests on the sunlit side (peaking after local noon) and "
         "collapses at night: 10/15 m are day bands, 40/80 m carry the night.",
         size=9.8, wchars=124)

    y = heading(fig, 0.045, 0.328, "foF2 — the NVIS ceiling")
    y = body(fig, 0.045, y - 0.006,
             "foF2 is the F2-layer critical frequency: fired straight up, anything below foF2 "
             "comes straight back down. That is NVIS — blanket coverage from 0 to ~650 km with "
             "no skip zone, the regional-net and emergency-comms mode. Pick the band just below "
             "the foF2 contour over your area (edges marked 80/60/40/30 m); above it your "
             "vertical signal pierces the layer and the region goes silent.", wchars=118)

    panel(fig, 0.045, 0.025, 0.910, 0.135)
    body(fig, 0.062, 0.146,
         "Gotchas\n"
         "It is a NOWCAST, not a forecast — conditions at render time; a (CACHED) tag in the "
         "subtitle means the feed was stale.  Ionosondes are land-based, so mid-ocean values "
         "are interpolated.  Sporadic-E openings do NOT appear here — check the E-skip row on "
         "the bands panel instead.  The gold dashed line is the day/night terminator.",
         size=9.8, wchars=124)

    save_png(fig, 2)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 3 — D-RAP, gray line, dashboard + band conditions
# ---------------------------------------------------------------------------
def page3(pdf, save_png):
    fig = new_page()
    header(fig, "Blackouts, Gray Line & Band Status", 3,
           subtitle="radio_hf drap / grayline — space_wx swx / bands "
                    "(NOAA SWPC · N0NBH).")

    y = heading(fig, 0.045, 0.822, "drap — HF radio blackout (D-RAP)")
    y = body(fig, 0.045, y - 0.006,
             "Flares and proton events over-ionize the D layer, which absorbs HF instead of "
             "refracting it — lowest frequencies hit hardest, sunlit side only. The shading is "
             "the Highest Affected Frequency: if your band is at or below the shaded HAF "
             "anywhere along the sunlit part of the path, expect it gone. Escape upward in "
             "frequency, wait it out (flares: minutes-hours; polar-cap proton events: days), "
             "or route the path away from the sub-solar bullseye and the poles.", wchars=118)

    cmap_strip(fig, 0.075, 0.560, 0.80, 0.038, get_drap_cmap(),
               [1, 1.5, 2, 3, 4, 5, 7, 10, 15, 20, 25, 30],
               ticks=[1, 2, 3, 5, 7, 10, 15, 20, 25, 30], unit="MHz",
               edges=[5, 15], edge_labels=["80-40 m gone", "into 20 m"])
    body(fig, 0.075, 0.518, "Highest Affected Frequency — the note chip says "
         "\"quiet baseline\" or \"ELEVATED — flare/proton absorption in progress\"",
         size=9, color=MUTED)

    y = heading(fig, 0.045, 0.482, "grayline — the twilight DX window")
    y = body(fig, 0.045, y - 0.006,
             "At dawn and dusk the D layer (which needs direct sunlight) evaporates minutes "
             "ahead of the F layer's decay: absorption drops while refraction persists. The "
             "amber civil-twilight band is where 160/80/40 m long-path DX peaks — best when "
             "BOTH ends of the path sit in the band, and along it (paths that run down the "
             "terminator). The window moves fast; plan on ~30-60 minutes per end.", wchars=118)

    y = heading(fig, 0.045, 0.332, "swx dashboard + bands — the situation board")
    y = body(fig, 0.045, y - 0.006,
             "The dashboard stacks the drivers: NOAA R/S/G status chips, GOES X-ray flux "
             "(flare class), planetary Kp with the 3-day forecast, solar wind speed + IMF Bz, "
             "and >=10 MeV protons. Rules of thumb: R-scale up = check drap now.  Kp >= 5 or "
             "Bz strongly south = storm — polar HF degrades, aurora likely.  Higher solar flux "
             "= fatter F2 layer = high bands open.  The bands panel condenses it into a "
             "day/night go/no-go grid (plus E-skip and aurora rows for VHF):", wchars=118)

    # live rating colors + Kp ladder
    bx = 0.075
    for lab in ("good", "fair", "poor"):
        chip(fig, bx, 0.128, 0.085, 0.036, _RATING_COLOR[lab], lab)
        bx += 0.100
    fig.text(bx + 0.005, 0.146, "band-cell ratings", color=MUTED, fontsize=9,
             va="center")
    bx = 0.520
    for kp, lab in ((2, "Kp 2"), (4, "Kp 4"), (5, "G1"), (6, "G2"), (7, "G3"), (8, "G4+")):
        chip(fig, bx, 0.128, 0.058, 0.036, _kp_color(kp), lab, fs=9)
        bx += 0.068
    fig.text(0.520, 0.110, "the Kp chip's storm ladder (quiet -> G4+)",
             color=MUTED, fontsize=9, va="top")
    fig.text(0.075, 0.110, "green cells: band open for that half of the day",
             color=MUTED, fontsize=9, va="top")

    save_png(fig, 3)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 4 — aurora disc, tropo ducting, operator workflow
# ---------------------------------------------------------------------------
def page4(pdf, save_png):
    fig = new_page()
    header(fig, "Aurora, Tropo Ducting & Workflow", 4,
           subtitle="space_wx aurora (OVATION Prime) — weather_maps tropo "
                    "(refractivity lapse off model profiles).")

    y = heading(fig, 0.045, 0.822, "aurora — the OVATION disc")
    y = body(fig, 0.045, y - 0.006,
             "Probability of visible aurora ~30-90 minutes ahead on a polar disc, with the "
             "night side shaded in twilight bands — aurora is only visible where it is dark, "
             "so look where high probability overlaps the shading. For radio: a hot oval means "
             "auroral-E scatter on VHF (beam NORTH regardless of the other station; CW/SSB "
             "arrives raspy and Doppler-smeared) and flutter/absorption on HF paths crossing "
             "the polar cap. The corner chip carries the estimated Kp driving it.", wchars=118)

    y = heading(fig, 0.045, 0.655, "tropo — VHF/UHF ducting index")
    y = body(fig, 0.045, y - 0.006,
             "The fill is the steepest refractivity lapse (-dN/dz) in the lowest ~2 km — how "
             "hard the boundary layer bends VHF/UHF back toward Earth. It sharpens under warm, "
             "dry air atop cool, moist air: marine layers, nocturnal inversions, and subsidence "
             "under summer highs (evenings and overnight are prime).", wchars=118)

    cmap_strip(fig, 0.075, 0.448, 0.80, 0.036, get_tropo_cmap(),
               TROPO_SPEC["levels"],
               ticks=[55, 79, 100, 120, 140, 157, 200, 260, 330, 420],
               unit="N/km", edges=[79, TROPO_SPEC["duct"]],
               edge_labels=["superrefraction", "TRAPPING (duct)"])
    body(fig, 0.075, 0.405,
         "below 79: modestly enhanced range · 79-157: superrefraction, strong "
         "beyond-horizon signals · past the magenta dash (157): a duct — signals guided "
         "hundreds of km", size=9, color=MUTED, wchars=124)
    body(fig, 0.045, 0.352,
         "Work ALONG the shaded corridors: you, the far station, and the path between need "
         "the enhancement. Coastal/over-water shapes are the classic long hauls. A forecast "
         "variant and regional sectors exist for planning ahead.", size=9.8, wchars=124)

    # --- operator workflow ----------------------------------------------------
    panel(fig, 0.045, 0.050, 0.910, 0.245)
    heading(fig, 0.062, 0.278, "The operator's loop", size=12.5)
    body(fig, 0.062, 0.248,
         "1  swx dashboard — any R/S/G scales lit? Kp trend? Bz south?\n"
         "2  bands — the quick go/no-go grid for your band, day vs night.\n"
         "3  muf (DX) or fof2 (NVIS) — pick the working band at the path midpoint.\n"
         "4  Flare on the X-ray panel? Open drap before blaming your antenna.\n"
         "5  grayline — schedule the low-band windows at dawn/dusk.\n"
         "6  Kp at 5 or more? aurora disc: sky-watching and VHF aurora scatter; expect "
         "polar-path HF flutter.\n"
         "7  VHF/UHF: tropo for ducting corridors, plus the E-skip row on bands.",
         size=9.8, wchars=120)

    save_png(fig, 4)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
def main():
    os.makedirs(GUIDE_DIR, exist_ok=True)
    png_tmpl = os.path.join(GUIDE_DIR, "radiowx_guide_p{n}.png")
    pdf_path = os.path.join(GUIDE_DIR, "radiowx_guide.pdf")

    def save_png(fig, n):
        fig.savefig(png_tmpl.format(n=n), dpi=150, facecolor=BG)

    with PdfPages(pdf_path) as pdf:
        page1(pdf, save_png)
        page2(pdf, save_png)
        page3(pdf, save_png)
        page4(pdf, save_png)
    print(f"✅ {pdf_path}")
    for n in range(1, 5):
        print(f"✅ {png_tmpl.format(n=n)}")


if __name__ == "__main__":
    main()
