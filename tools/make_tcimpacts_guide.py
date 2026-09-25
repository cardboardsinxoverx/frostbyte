#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
make_tcimpacts_guide.py — build the reading guide for the Landfall Wind Impacts
board.

Companion to make_radio_guide.py / make_rgb_guides.py / make_ntmicro_guide.py:
the same four-page, dark-theme, source-faithful guide format, but for the
tropical impacts board —

    tc_impacts.py    the board itself (rows, columns, landfall lines, storm bar)
    fb_impacts.py    the stoplight ramp and the tag threshold it shares with
                     the meteogram band

Everything quantitative is imported THROUGH the live product code (the impact
colormap, the wind->severity ladder, the row-selection thresholds, the gust
factor and the charted horizon), so if a threshold ever moves in the products,
re-running this script keeps the guide honest. Nothing here is a copied
constant.

Writes GUIDES/tcimpacts_guide.pdf plus one PNG per page
(GUIDES/tcimpacts_guide_p1.png ...) so the GUI's Guides-tab dialog can show
them, exactly like the other reading guides.

Run:  .venv-1/bin/python make_tcimpacts_guide.py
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
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

sys.path.insert(0, _fb_sources.ROOT)
# Live product code — the ramp, the ladder and every threshold below are the
# ones the renderer actually evaluates.
from fb_impacts import IMPACT_CMAP, TAG_THRESH
from tc_impacts import (_SEV_KT, _SEV_VAL, HORIZON_H, MAX_ROWS, GUST_FACTOR,
                        ROW_MIN_PEAK_KT, GATE_PEAK_KT, ROW_DEDUP_NM,
                        LANDFALL_LABEL_NM, MAX_DETAIL_PANELS)

# ---------------------------------------------------------------------------
# FrostByte dark theme (identical to the other guide builders so the set matches)
# ---------------------------------------------------------------------------
BG      = "#0d1117"
PANEL   = "#151c24"
ACCENT  = "#37c8dd"
TEXT    = "#e8eef4"
MUTED   = "#9db2c4"
AMBER   = "#ffc233"
OUTLINE = [pe.withStroke(linewidth=2.2, foreground="#000000")]

GUIDE_DIR = os.path.join(_fb_sources.ROOT, "GUIDES")
TOTAL_PAGES = 4


# ---------------------------------------------------------------------------
# Page scaffolding (shared look with the RGB / Radio Wx guides)
# ---------------------------------------------------------------------------
def new_page():
    return plt.figure(figsize=(11.0, 8.5), facecolor=BG)


def header(fig, title, page_no, subtitle=None):
    fig.text(0.045, 0.955, "FROSTBYTE", color=ACCENT, fontsize=11,
             weight="bold", va="top", family="monospace")
    fig.text(0.045, 0.925, title, color=TEXT, fontsize=21, weight="bold", va="top")
    if subtitle:
        fig.text(0.045, 0.878, subtitle, color=MUTED, fontsize=11, va="top")
    fig.text(0.965, 0.955,
             f"Landfall Wind Impacts — reading guide · page {page_no}/{TOTAL_PAGES}",
             color=MUTED, fontsize=9, ha="right", va="top")
    fig.add_artist(plt.Line2D([0.045, 0.955], [0.845, 0.845],
                              color=ACCENT, linewidth=1.2, alpha=0.65,
                              transform=fig.transFigure))


def footer(fig, note=None):
    if note:
        fig.text(0.045, 0.052, note, color=MUTED, fontsize=9, va="top",
                 style="italic")
    fig.text(0.045, 0.022,
             "FrostByte Landfall Wind Impacts reading guide  ·  © 2026 Evan J. Lane",
             color=MUTED, fontsize=8.5, va="top")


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


def severity_strip(fig, x0, y0, w, h):
    """The wind -> severity ladder, drawn THROUGH the product's own ramp.

    x is wind in knots over the ladder's real span; the color at each knot is
    IMPACT_CMAP(interp(kt, _SEV_KT, _SEV_VAL)) -- the identical two-step the
    renderer performs, so this strip cannot disagree with a rendered row."""
    kt = np.linspace(_SEV_KT[0], _SEV_KT[-1], 512)
    sev = np.interp(kt, _SEV_KT, _SEV_VAL)
    ax = fig.add_axes([x0, y0, w, h])
    ax.imshow(sev[None, :], aspect="auto", cmap=IMPACT_CMAP, vmin=0.0, vmax=1.0,
              extent=[kt[0], kt[-1], 0, 1])
    ax.set_yticks([])
    ax.set_xticks(_SEV_KT)
    ax.set_xticklabels([f"{int(k)}" for k in _SEV_KT])
    ax.set_xlim(kt[0], kt[-1])
    ax.tick_params(colors=MUTED, labelsize=8.5, length=3)
    for s in ax.spines.values():
        s.set_color(MUTED); s.set_linewidth(0.8)
    fig.text(x0 + w + 0.008, y0 + h / 2, "kt", color=MUTED, fontsize=9,
             va="center")

    # The tag threshold, marked where it actually falls on the wind axis.
    kt_tag = float(np.interp(TAG_THRESH, _SEV_VAL, _SEV_KT))
    span = kt[-1] - kt[0]
    xf = x0 + w * (kt_tag - kt[0]) / span
    fig.add_artist(plt.Line2D([xf, xf], [y0, y0 + h + 0.012], color="#ffffff",
                              linewidth=1.6, linestyle="--",
                              transform=fig.transFigure))
    fig.text(xf, y0 + h + 0.017,
             f"tags begin  {kt_tag:.0f} kt (sev {TAG_THRESH:g})",
             color="#ffffff", fontsize=8.5, weight="bold", ha="center",
             va="bottom", path_effects=OUTLINE)


# ---------------------------------------------------------------------------
# Page 1 — what the board answers, and the anatomy of a row
# ---------------------------------------------------------------------------
def page1(pdf, save_png):
    fig = new_page()
    header(fig, "Landfall Wind Impacts", 1,
           subtitle="tc_impacts.py — who gets what wind, and when")

    y = 0.800
    y = body(fig, 0.045, y,
             "The cone says where the CENTER is going. It does not say when the wind "
             "arrives at your town, and that is the question a cone gets asked. This "
             "board answers it: one row per populated place in the storm's path, one "
             "cell per hour, colored by how hard that hour hits.", wchars=104)

    y -= 0.020
    y = heading(fig, 0.045, y, "Read a row left to right — it is a timeline")
    y = body(fig, 0.045, y,
             "Rows are ordered by 34-kt ONSET, so the top row is the place that feels "
             "tropical-storm force first. Green is calm, red is destructive; the wind "
             f"speed at each hour is mapped through the ladder below. The board charts "
             f"{HORIZON_H} hours.", wchars=104)

    severity_strip(fig, 0.075, 0.505, 0.76, 0.055)
    fig.text(0.075, 0.478,
             "Sustained wind at the place -> severity -> cell color. Gusts are taken as "
             f"{GUST_FACTOR:g}x sustained.",
             color=MUTED, fontsize=9.2, va="top")

    # --- anatomy panel -----------------------------------------------------
    panel(fig, 0.045, 0.115, 0.912, 0.335)
    yy = heading(fig, 0.068, 0.425, "Anatomy of the board")
    rows = [
        ("Place rows",
         f"Up to {MAX_ROWS}, ordered by 34-kt onset. A place earns one only if it "
         f"reaches {ROW_MIN_PEAK_KT} kt."),
        ("PEAK",
         "The strongest sustained wind that place sees in the charted window."),
        ("34-KT ONSET",
         "When tropical-storm force first arrives — the number to plan against."),
        ("CPA",
         "Closest point of approach: how near the center passes, in nautical miles."),
        ("Landfall lines",
         "Dashed verticals where the center crosses coast — time, place, intensity."),
        ("Storm bar",
         "The cyclone's own intensity through the same window."),
    ]
    yy -= 0.006
    for label, txt in rows:
        fig.text(0.075, yy, label, color=AMBER, fontsize=10.2, weight="bold",
                 va="top")
        body(fig, 0.215, yy, txt, size=10.0, wchars=88)
        yy -= 0.046

    footer(fig, "Wind timing only. This board says nothing about surge, rainfall, "
                "or tornado risk — read it beside the products that do.")
    save_png(fig, 1)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 2 — where the numbers come from
# ---------------------------------------------------------------------------
def page2(pdf, save_png):
    fig = new_page()
    header(fig, "Where the numbers come from", 2,
           subtitle="the same official forecast the cone drew — and nothing else")

    y = 0.800
    y = body(fig, 0.045, y,
             "No extra data is fetched. Every number on the board is derived from the "
             "official forecast already in hand — the advisory track and its quadrant "
             "wind radii — so the board costs nothing beyond the cone you asked for, "
             "and can never disagree with it about where the storm is going.",
             wchars=104)

    # --- the chain ---------------------------------------------------------
    yb = 0.612
    node(fig, 0.045, yb, 0.175, 0.072, "Official forecast",
         "track + R34/50/64", fs=10)
    arrow(fig, 0.222, yb + 0.036, 0.258, yb + 0.036)
    node(fig, 0.260, yb, 0.175, 0.072, "Hourly track", "interpolated", fs=10)
    arrow(fig, 0.437, yb + 0.036, 0.473, yb + 0.036)
    node(fig, 0.475, yb, 0.185, 0.072, "Wind profile", "fitted per hour", fs=10)
    arrow(fig, 0.662, yb + 0.036, 0.698, yb + 0.036)
    node(fig, 0.700, yb, 0.185, 0.072, "Wind at a place", "-> row color", fs=10)

    y = 0.575
    y = heading(fig, 0.045, y, "The four steps")
    steps = [
        ("Interpolate the track",
         "Advisory points every 12–24 h become 1-hour steps. Position, intensity "
         "and the quadrant radii are all carried across, so nothing between "
         "advisory times is invented independently of them."),
        ("Fit a profile",
         "Each hour gets a wind profile anchored on that hour's issued 34, 50 and "
         "64-kt radii, with the maximum at the radius of maximum wind and a decaying "
         "tail beyond the outermost anchor. Collapsed or zero radii are skipped as "
         "anchors, never crossed."),
        ("Beyond the issued radii",
         "Advisories stop quoting radii at 72 h. Past that the profile hands off to "
         "climatology, and the handoff is continuous — no step at the seam."),
        ("Score each place",
         "The wind at each place at each hour goes through the same stoplight ladder "
         "the meteogram band uses, so a red cell here means what a red cell means "
         "there."),
    ]
    y -= 0.004
    for i, (t, d) in enumerate(steps, 1):
        fig.text(0.045, y, f"{i}", color=BG, fontsize=10.5, weight="bold",
                 ha="center", va="center",
                 bbox=dict(boxstyle="circle,pad=0.30", fc=ACCENT, ec="none"))
        fig.text(0.072, y + 0.011, t, color=AMBER, fontsize=10.6, weight="bold",
                 va="top")
        yb2 = body(fig, 0.072, y - 0.012, d, size=9.9, wchars=100)
        y = yb2 - 0.020

    footer(fig, "Deterministic advisory timing: onset can arrive earlier than shown. "
                "Plan to the earliest reasonable arrival, not the printed hour.")
    save_png(fig, 2)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 3 — which places make the board, and the second figure
# ---------------------------------------------------------------------------
def page3(pdf, save_png):
    fig = new_page()
    header(fig, "Which places make the board", 3,
           subtitle="selection, spacing, and the companion locations figure")

    y = 0.800
    y = body(fig, 0.045, y,
             "A board crowded with twenty towns in the same county tells you less than "
             "one that spans the threat. Places are therefore filtered and spaced "
             "before anything is drawn.", wchars=104)

    panel(fig, 0.045, 0.420, 0.442, 0.310)
    yy = heading(fig, 0.068, 0.708, "Selection rules")
    gates = [
        (f"{ROW_MIN_PEAK_KT} kt", "a place must reach this to earn a row"),
        (f"{GATE_PEAK_KT} kt", "and SOME place must reach TS force, or no board"),
        (f"{ROW_DEDUP_NM} nm", "minimum spacing between charted places"),
        (f"{MAX_ROWS} rows", "the hard cap on the board"),
        (f"{LANDFALL_LABEL_NM} nm", "how far a landfall looks to name a place"),
    ]
    yy -= 0.006
    for k, d in gates:
        fig.text(0.075, yy, k, color=AMBER, fontsize=10.4, weight="bold", va="top")
        body(fig, 0.155, yy, d, size=9.8, wchars=52)
        yy -= 0.048

    panel(fig, 0.515, 0.420, 0.442, 0.310)
    yy = heading(fig, 0.538, 0.708, "The locations figure")
    body(fig, 0.538, yy - 0.004,
         "The board is written beside a second figure that maps the charted places "
         "against the track, so a row can be tied to a position on the ground. It "
         f"carries up to {MAX_DETAIL_PANELS} per-place detail panels, breaking each "
         "one into its impact categories the way the meteogram band does — including "
         "the Marine row for a coastal place.", size=9.9, wchars=50)

    y = 0.382
    y = heading(fig, 0.045, y, "When no board is produced")
    y = body(fig, 0.045, y,
             "A storm that stays at sea produces NO board rather than an empty one. "
             "That is deliberate: an empty board reads as 'no impact', while a missing "
             "slide reads as 'not applicable', which is the truth. The same applies "
             "when the forecast carries no usable track — the product is skipped and "
             "the run continues, and the job terminal says so.", wchars=104)

    y -= 0.016
    y = heading(fig, 0.045, y, "Reading the driver tags")
    body(fig, 0.045, y,
         f"A run of hours at or above severity {TAG_THRESH:g} is stamped with the wind "
         "it reached — G58KT, 45KT — so a colored block always explains itself. On the "
         "per-place category panels the tag names the hazard instead (HEAT, TSTM, IFR, "
         "SPRAY), matching the meteogram band exactly.", wchars=104)

    footer(fig, "Places come from a populated-places gazetteer; a small town inside a "
                "big one's spacing radius yields to it.")
    save_png(fig, 3)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
# Page 4 — using it, and what it will not tell you
# ---------------------------------------------------------------------------
def page4(pdf, save_png):
    fig = new_page()
    header(fig, "Using the board", 4,
           subtitle="what it is good for, and where it stops")

    y = 0.800
    y = heading(fig, 0.045, y, "The workflow")
    flow = [
        "Find your place — or the nearest charted one — and read its row left to right.",
        "Take 34-KT ONSET as the deadline. Outdoor work, evacuation and securing gear "
        "all have to finish before it, not at it.",
        "Check PEAK against what you are protecting, and CPA to see whether the number "
        "is a near miss or a direct hit.",
        "Look at the storm bar underneath: a row reddening while the bar is still "
        "intensifying means the printed peak is the optimistic case.",
        "Re-read it every advisory. The board is rebuilt from each new forecast, and "
        "onset times move.",
    ]
    y -= 0.006
    for i, s in enumerate(flow, 1):
        fig.text(0.045, y, f"{i}", color=BG, fontsize=10.5, weight="bold",
                 ha="center", va="center",
                 bbox=dict(boxstyle="circle,pad=0.30", fc=ACCENT, ec="none"))
        y = body(fig, 0.072, y + 0.011, s, size=10.2, wchars=98) - 0.014

    panel(fig, 0.045, 0.200, 0.912, 0.300)
    yy = heading(fig, 0.068, 0.478, "What this board does NOT tell you")
    limits = [
        ("Not surge", "Water kills more people than wind in a landfalling cyclone. "
                      "Surge is its own product."),
        ("Not rainfall", "Inland flooding routinely outlives the wind threat, and is "
                         "not scored here at all."),
        ("Not tornadoes", "The right-front quadrant's tornado risk is its own problem."),
        ("Not terrain", "Wind comes from the storm's profile — local exposure and "
                        "roughness are not applied."),
        ("Not a warning", "NHC and your local office issue the warnings. This is "
                          "decision support, not a substitute."),
    ]
    yy -= 0.008
    for k, d in limits:
        fig.text(0.075, yy, k, color=AMBER, fontsize=10.2, weight="bold", va="top")
        body(fig, 0.205, yy, d, size=9.9, wchars=94)
        yy -= 0.046

    footer(fig, "Built from the official forecast at the advisory time stamped on the "
                "board — always check you are looking at the current one.")
    save_png(fig, 4)
    pdf.savefig(fig, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------------------
def main():
    os.makedirs(GUIDE_DIR, exist_ok=True)
    png_tmpl = os.path.join(GUIDE_DIR, "tcimpacts_guide_p{n}.png")
    pdf_path = os.path.join(GUIDE_DIR, "tcimpacts_guide.pdf")

    def save_png(fig, n):
        fig.savefig(png_tmpl.format(n=n), dpi=150, facecolor=BG)

    with PdfPages(pdf_path) as pdf:
        pdf.infodict()["Title"] = "Landfall Wind Impacts — reading guide"
        pdf.infodict()["Author"] = "Evan J. Lane"
        page1(pdf, save_png)
        page2(pdf, save_png)
        page3(pdf, save_png)
        page4(pdf, save_png)
    print(f"✅ {pdf_path}")
    for n in range(1, TOTAL_PAGES + 1):
        print(f"✅ {png_tmpl.format(n=n)}")


if __name__ == "__main__":
    main()
