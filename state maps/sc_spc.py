#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Standalone South Carolina SPC Outlook map (Day 1/2/3 Convective + Fire Weather).

Split out of sc_wx.py so the main SC surface map isn't overloaded. Reuses
the exact FrostByte SC base map (terrain, counties, roads, interstate shields,
glossy header) via sc_wx.build_sc_base_map, and draws ONLY the SPC
convective + fire-weather outlook polygons on top.

Run:
    .venv-1/bin/python sc_spc.py
"""
import os
import sys
import logging

# Make sibling modules (sc_wx, smart_placement) importable no matter the CWD.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sc_wx as base
from sc_wx import (build_sc_base_map, fetch_and_plot_spc_outlooks,
                       save_frostbyte_figure, outline_legend, HEADER_ACCENT)

import matplotlib.patches as mpatches
import matplotlib.colors as mcolors
from datetime import datetime
from fb_legend import attach_legend   # single-draw legend attach

# SPC category -> (legend label, edge color, line width). Mirrors the SPC_COLORS
# used inside fetch_and_plot_spc_outlooks so the legend swatches match the map.
_SPC_LEGEND = [
    ("TSTM", "Gen. Thunder",        "#C1E9C1", 1.5),
    ("MRGL", "Marginal (1/5)",      "#006400", 1.5),
    ("SLGT", "Slight (2/5)",        "#FFD700", 2.0),
    ("ENH",  "Enhanced (3/5)",      "#FFA500", 2.0),
    ("MDT",  "Moderate (4/5)",      "#FF0000", 2.0),
    ("HIGH", "High (5/5)",          "#FF00FF", 2.0),
    ("ELEV", "Fire: Elevated",      "#FFB90F", 2.0),
    ("CRIT", "Fire: Critical",      "#FF0000", 2.0),
    ("EXT",  "Fire: Extreme",       "#FF00FF", 2.0),
    ("IDRT", "Fire: Iso Dry Thunder","#A0522D", 1.5),
    ("SDRT", "Fire: Sct Dry Thunder","#CD853F", 1.5),
]


def _day_from_argv(argv):
    """--day N | -d N | a bare trailing 1/2/3; defaults to Day 1."""
    for i, a in enumerate(argv):
        if a in ("--day", "-d") and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--day="):
            return a.split("=", 1)[1]
    bare = [a for a in argv if not a.startswith("-")]
    return bare[0] if bare else 1


def generate_sc_spc_map(day=1):
    day = int(day) if str(day) in ('1','2','3') else 1
    print("\n" + "=" * 40)
    print(f" 🌩  SOUTH CAROLINA SPC OUTLOOK MAP -- DAY {day} ")
    print("=" * 40)

    now = datetime.now().strftime('%Y-%m-%d %I:%M %p')
    print("• Building FrostByte SC base map...", flush=True)
    fig, ax, clip_patch = build_sc_base_map(
        "South Carolina · SPC Outlook",
        f"Day {day} Convective & Fire Weather · Generated: {now}",
        right_badge="SPC")

    print("• Fetching + plotting SPC outlooks...", flush=True)
    try:
        active = fetch_and_plot_spc_outlooks(ax, clip_patch, day=day)
    except Exception as e:
        logging.warning(f"SPC fetch failed: {e}")
        active = set()

    # --- Legend: only the categories actually present today. Swatches are the
    #     same translucent shade + solid rim used on the map (no hatching). ---
    handles = []
    for key, label, color, lw in _SPC_LEGEND:
        if key in active:
            handles.append(mpatches.Patch(facecolor=mcolors.to_rgba(color, 0.45),
                                          edgecolor=color, linewidth=1.6, label=label))
    if not handles:
        handles.append(mpatches.Patch(facecolor=mcolors.to_rgba('gray', 0.3),
                                      edgecolor='gray', linewidth=1.5,
                                      label='No active SPC outlooks'))

    leg = ax.legend(handles=handles, loc='lower right', bbox_to_anchor=(1.0, 0.0),
                    title=f"SPC Risk Categories · Day {day}", fontsize=8.5, facecolor='white',
                    framealpha=0.92, edgecolor=HEADER_ACCENT, fancybox=True, ncol=1,
                    handletextpad=0.4, borderpad=0.35, labelspacing=0.4)
    leg.set_zorder(100)
    leg.get_title().set_fontweight('bold')
    leg.get_title().set_color(HEADER_ACCENT)
    leg.get_title().set_fontsize(11)
    for t in leg.get_texts():
        t.set_fontweight('bold')
    outline_legend(leg)
    attach_legend(ax, leg)

    # Base-layer key on its own plate (see add_urban_area_legend).
    base.add_urban_area_legend(ax, loc='upper right', bbox_to_anchor=(0.995, 0.98))
    # ^ upper-right, NOT the helper's lower-right default: this map's own
    #   legend already owns the lower-right corner and the watermark owns the
    #   lower-left. Upper-right is veiled neighbour / open water on this frame;
    #   PA and AL make the same move to upper-LEFT, where their clear corner is.

    print("• Saving...", flush=True)
    save_frostbyte_figure(fig, f"sc_spc_outlook_day{day}")
    print("✅ SPC map complete.\n")


if __name__ == "__main__":
    try:
        generate_sc_spc_map(_day_from_argv(sys.argv[1:]))
    except KeyboardInterrupt:
        logging.info("SPC map cancelled by user.")
    except Exception as e:
        logging.error(f"SPC map failed: {e}", exc_info=True)
        print(f"--- SPC MAP ERROR: {e} ---")
