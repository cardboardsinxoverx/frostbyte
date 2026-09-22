#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
make_styled_guides.py — build the SHIPPED Radio Wx + Bathymetry reading
guides in the user-guide style (docs/userguide's palette, fonts and boxes).

The typeset sources are docs/guides/radiowx_guide.tex and bathy_guide.tex,
sharing docs/guides/_frostguide.tex. The first restyle of the radio guide
(v2, 2026-07-27) was an HTML->print one-off whose source did not survive;
when its copy went stale there was nothing to rebuild from (commit c2fbce3,
GUIDES/.restyled-v2-backup). Everything this build needs now lives in the
repo, so the styled guides are exactly as reproducible as the plain ones.

Live-code honesty, same contract as make_radio_guide.py: the ramps, band
edges, chip colors and the duct threshold are rendered/emitted HERE from the
running product code (radio_hf / weather_maps / space_wx) into docs/guides/
img/ before every compile — a ramp or threshold change in the products
reaches the styled guide by re-running this script. The bathymetry figures
come from the bathy project's make_figures.py (live data); the copies in
img/ are refreshed whenever that drive is mounted.

Steps:
    1. render fig-radio-{muf,fof2,drap,tropo}.pdf + _radio_live.tex
    2. refresh img/fig-{profile,area,ramp}.png from /media/evan/Main/bathy
    3. tectonic both .tex files
    4. install PDFs into GUIDES/ and cut radiowx_guide_p1..p4.png /
       bathy_guide_p1..p4.png at 150 dpi for the GUI's Guides tab
    5. verify: exactly 4 pages each, 1650x1275 (the Guides tab contract)

The plain matplotlib build (make_radio_guide.py) stays the drafting tool for
the radio copy; it writes to GUIDES/drafts/ and never touches the shipped
files.

Run:  .venv-1/bin/python make_styled_guides.py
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
import glob
import os
import shutil
import subprocess
import sys

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, _fb_sources.ROOT)
# Live product code — colors and thresholds come from the real renderers.
from radio_hf import get_hf_cmap, get_drap_cmap, KC2G_SPEC
from weather_maps import get_tropo_cmap, TROPO_SPEC
from space_wx import _RATING_COLOR, _kp_color

ROOT = _fb_sources.ROOT
TEX_DIR = os.path.join(ROOT, "docs", "guides")
IMG_DIR = os.path.join(TEX_DIR, "img")
GUIDE_DIR = os.path.join(ROOT, "GUIDES")
BATHY_DOCS = "/media/evan/Main/bathy/docs"

# The user-guide palette values the figures need (docs/guides/_frostguide.tex).
# These MUST track the \definecolor values there: the ramps are dropped into
# the page as figures, so a stale value here shows up as tick labels and
# hairlines in the old palette sitting inside a retuned page.
INK = "#1E1E1E"      # frostink
SLATE = "#47535F"    # frostslate
RULE = "#8FB6F2"     # frostrule
MAGENTA = "#B3238D"  # the tropo duct marker, readable on white

GUIDES = ["radiowx_guide", "bathy_guide"]
WANT_PAGES, WANT_PX = 4, (1650, 1275)   # the GUI's Guides-tab contract


# ---------------------------------------------------------------------------
# 1) live-code figures
# ---------------------------------------------------------------------------
def ramp_figure(path, cmap, levels, ticks, unit, edges):
    """One product ramp as a light-page vector figure: the live gradient,
    the product's contour span as the axis, dashed band-edge markers with
    labels above. `edges` is a list of (value, label, color)."""
    lo, hi = float(levels[0]), float(levels[-1])
    # 9.56in = the guides' \textwidth, so \rampfig renders the fonts 1:1.
    fig = plt.figure(figsize=(9.56, 0.80))
    ax = fig.add_axes([0.012, 0.34, 0.918, 0.36])
    grad = np.linspace(0.0, 1.0, 1024)[None, :]
    ax.imshow(grad, aspect="auto", cmap=cmap, extent=[lo, hi, 0.0, 1.0])
    ax.set_yticks([])
    ax.set_xticks(ticks)
    ax.set_xlim(lo, hi)
    ax.tick_params(colors=SLATE, labelsize=8.5, length=3, width=0.8)
    for lab in ax.get_xticklabels():
        lab.set_fontfamily("sans-serif")
        lab.set_color(INK)
    for s in ax.spines.values():
        s.set_color(RULE)
        s.set_linewidth(0.9)
    for val, lab, col in edges:
        ax.axvline(val, color=col, linewidth=1.5, linestyle=(0, (4, 2.6)))
        ax.text(val, 1.16, lab, color=col, fontsize=8.5, fontweight="bold",
                fontfamily="sans-serif", ha="center", va="bottom",
                clip_on=False, transform=ax.get_xaxis_transform())
    fig.text(0.945, 0.52, unit, color=SLATE, fontsize=9,
             fontfamily="sans-serif", va="center")
    fig.savefig(path, transparent=True)
    plt.close(fig)
    print(f"✅ {path}")


def build_radio_figures():
    muf, fof2 = KC2G_SPEC["muf"], KC2G_SPEC["fof2"]
    ramp_figure(os.path.join(IMG_DIR, "fig-radio-muf.pdf"),
                get_hf_cmap(), muf["levels"],
                [2, 4, 7, 9, 11, 14, 17, 21, 25, 28, 32, 40], "MHz",
                [(e, lab, SLATE) for e, lab in
                 zip(muf["band_edges"], ["40 m", "20 m", "15 m", "10 m"])])
    ramp_figure(os.path.join(IMG_DIR, "fig-radio-fof2.pdf"),
                get_hf_cmap(), fof2["levels"],
                [1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14], "MHz",
                [(e, lab, SLATE) for e, lab in
                 zip(fof2["band_edges"], ["80 m", "60 m", "40 m", "30 m"])])
    # The D-RAP strip mirrors render_drap()'s literal contour levels, the
    # same way the plain builder does.
    drap_levels = [1, 1.5, 2, 3, 4, 5, 7, 10, 15, 20, 25, 30]
    ramp_figure(os.path.join(IMG_DIR, "fig-radio-drap.pdf"),
                get_drap_cmap(), drap_levels,
                [1, 2, 3, 5, 7, 10, 15, 20, 25, 30], "MHz",
                [(5, "80–40 m gone", SLATE), (15, "into 20 m", SLATE)])
    duct = TROPO_SPEC["duct"]
    ramp_figure(os.path.join(IMG_DIR, "fig-radio-tropo.pdf"),
                get_tropo_cmap(), TROPO_SPEC["levels"],
                [55, 79, 100, 120, 140, 157, 200, 260, 330, 420], "N/km",
                [(79, "superrefraction", SLATE),
                 (duct, "TRAPPING (duct)", MAGENTA)])


def _tex_hex(col):
    r, g, b = (int(round(255 * c)) for c in matplotlib.colors.to_rgb(col))
    return f"{r:02X}{g:02X}{b:02X}"


def _chip_text_color(col):
    """black-on-light / white-on-dark, mirroring make_radio_guide.chip()."""
    r, g, b = matplotlib.colors.to_rgb(col)
    return "black" if (0.299 * r + 0.587 * g + 0.114 * b) > 0.55 else "white"


def build_radio_live_tex():
    """Emit the chip colors and thresholds the .tex pulls from live code."""
    lines = ["% Generated by make_styled_guides.py — DO NOT EDIT.",
             "% Colors and thresholds come from radio_hf / space_wx /",
             "% weather_maps at build time; edit those, then rebuild."]
    chips = []
    for lab in ("good", "fair", "poor"):
        name = f"fbrating{lab}"
        lines.append(f"\\definecolor{{{name}}}{{HTML}}"
                     f"{{{_tex_hex(_RATING_COLOR[lab])}}}")
        chips.append(f"\\livechip{{{name}}}"
                     f"{{{_chip_text_color(_RATING_COLOR[lab])}}}{{{lab}}}")
    lines.append("\\newcommand{\\fbratingchips}{" +
                 "\\hspace{6pt}".join(chips) + "}")
    chips = []
    for kp, lab in ((2, "Kp 2"), (4, "Kp 4"), (5, "G1"), (6, "G2"),
                    (7, "G3"), (8, "G4+")):
        col = _kp_color(kp)
        name = f"fbkp{kp}"
        lines.append(f"\\definecolor{{{name}}}{{HTML}}{{{_tex_hex(col)}}}")
        chips.append(f"\\livechip{{{name}}}{{{_chip_text_color(col)}}}"
                     f"{{{lab}}}")
    lines.append("\\newcommand{\\fbkpladder}{" +
                 "\\hspace{6pt}".join(chips) + "}")
    duct = TROPO_SPEC["duct"]
    duct = int(duct) if float(duct).is_integer() else duct
    lines.append(f"\\newcommand{{\\fbtropoduct}}{{{duct}}}")
    path = os.path.join(IMG_DIR, "_radio_live.tex")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"✅ {path}")


# ---------------------------------------------------------------------------
# 2) bathy figures (live-data builds from the bathy project)
# ---------------------------------------------------------------------------
def refresh_bathy_figures():
    for name in ("fig-profile.png", "fig-area.png", "fig-ramp.png"):
        src = os.path.join(BATHY_DOCS, name)
        dst = os.path.join(IMG_DIR, name)
        if os.path.exists(src):
            shutil.copyfile(src, dst)
            print(f"✅ refreshed {name} from {BATHY_DOCS}")
        elif not os.path.exists(dst):
            raise FileNotFoundError(
                f"{dst} missing and {BATHY_DOCS} not mounted — cannot build "
                "the bathymetry guide without its figures")
        else:
            print(f"ℹ {name}: bathy drive not mounted, using committed copy")


# ---------------------------------------------------------------------------
# 3-5) compile, install, verify
# ---------------------------------------------------------------------------
def compile_guides():
    tectonic = shutil.which("tectonic") or os.path.expanduser(
        "~/.local/bin/tectonic")
    if not os.path.exists(tectonic):
        raise RuntimeError("tectonic not found — it builds the user guide "
                           "too; install it or fix PATH")
    for base in GUIDES:
        r = subprocess.run([tectonic, f"{base}.tex"], cwd=TEX_DIR,
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"tectonic failed on {base}.tex:\n"
                               f"{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
        print(f"✅ compiled {base}.pdf")


def install_and_cut():
    from PIL import Image
    problems = []
    for base in GUIDES:
        src = os.path.join(TEX_DIR, f"{base}.pdf")
        dst = os.path.join(GUIDE_DIR, f"{base}.pdf")
        shutil.copyfile(src, dst)
        print(f"✅ {dst}")
        for old in glob.glob(os.path.join(GUIDE_DIR, f"{base}_page-*.png")):
            os.remove(old)
        prefix = os.path.join(GUIDE_DIR, f"{base}_page")
        subprocess.run(["pdftoppm", "-png", "-r", "150", dst, prefix],
                       check=True, timeout=120)
        cut = sorted(glob.glob(prefix + "-*.png"))
        if len(cut) != WANT_PAGES:
            problems.append(f"{base}: {len(cut)} pages rendered, the Guides "
                            f"tab shows exactly {WANT_PAGES} — a section "
                            "overflowed its page")
        for n, page in enumerate(cut[:WANT_PAGES], start=1):
            out = os.path.join(GUIDE_DIR, f"{base}_p{n}.png")
            os.replace(page, out)
            size = Image.open(out).size
            if size != WANT_PX:
                problems.append(f"{out}: {size[0]}x{size[1]}, GUI expects "
                                f"{WANT_PX[0]}x{WANT_PX[1]}")
            print(f"✅ {out}")
        for stray in glob.glob(prefix + "-*.png"):
            os.remove(stray)
    if problems:
        raise RuntimeError("page verification failed:\n  - " +
                           "\n  - ".join(problems))


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    print("== live-code figures ==")
    build_radio_figures()
    build_radio_live_tex()
    print("== bathymetry figures ==")
    refresh_bathy_figures()
    print("== compile ==")
    compile_guides()
    print("== install into GUIDES/ ==")
    install_and_cut()
    print("== done ==")


if __name__ == "__main__":
    main()
