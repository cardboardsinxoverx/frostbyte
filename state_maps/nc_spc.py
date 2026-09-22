#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Standalone North Carolina SPC Outlook map (Day 1/2/3 Convective + Fire Weather).

Split out of nc_wx.py so the main NC surface map isn't overloaded. Reuses
the exact FrostByte NC base map (terrain, counties, roads, interstate shields,
glossy header) via nc_wx.build_nc_base_map, and draws ONLY the SPC
convective + fire-weather outlook polygons on top.

Run:
    .venv-1/bin/python nc_spc.py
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
import logging

# Make sibling modules (nc_wx, city_cards) importable no matter the CWD.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nc_wx as base
from nc_wx import (build_nc_base_map, fetch_and_plot_spc_outlooks,
                       save_frostbyte_figure, outline_legend, HEADER_ACCENT)

import matplotlib.patches as mpatches
import matplotlib.colors as mcolors
from datetime import datetime
import fb_statekey                    # the key band under the map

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


def generate_nc_spc_map(day=1):
    day = int(day) if str(day) in ('1','2','3') else 1
    print("\n" + "=" * 40)
    print(f" 🌩  NORTH CAROLINA SPC OUTLOOK MAP -- DAY {day} ")
    print("=" * 40)

    now = datetime.now().strftime('%Y-%m-%d %I:%M %p')
    print("• Building FrostByte NC base map...", flush=True)
    fig, ax, clip_patch = build_nc_base_map(
        "North Carolina · SPC Outlook",
        f"Day {day} Convective & Fire Weather · Generated: {now}",
        right_badge="SPC", key_rows=fb_statekey.SPC_ROWS)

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

    # The base-layer swatch rides in the SAME band rather than on its own plate
    # in a corner (see add_urban_area_legend, which the corner-plate maps still
    # use): once the key is a strip under the map, a second plate on the map is
    # the very thing the strip exists to get rid of. Last entry, after the risk
    # categories, so it reads as base geography and not as another risk tier.
    # ...and only when the base map drew an urban footprint to name.
    _urban = fb_statekey.urban_area_handle(ax)
    if _urban is not None:
        handles.append(_urban)

    fb_statekey.draw_key_bands(fig, ax, [
        fb_statekey.KeySpec(handles, title=f"SPC Risk Categories · Day {day}",
                            rows=fb_statekey.SPC_ROWS[0], fontsize=11,
                            labelcolor='black', title_color=HEADER_ACCENT,
                            stroke=None),
    ], accent=HEADER_ACCENT, outline=outline_legend)
    # ^ upper-right, NOT the helper's lower-right default: this map's own
    #   legend already owns the lower-right corner and the watermark owns the
    #   lower-left. Upper-right is veiled neighbour / open water on this frame;
    #   PA and AL make the same move to upper-LEFT, where their clear corner is.

    print("• Saving...", flush=True)
    save_frostbyte_figure(fig, f"nc_spc_outlook_day{day}")
    print("✅ SPC map complete.\n")


if __name__ == "__main__":
    try:
        generate_nc_spc_map(_day_from_argv(sys.argv[1:]))
    except KeyboardInterrupt:
        logging.info("SPC map canceled by user.")
        raise SystemExit(130)
    except Exception as e:
        logging.error(f"SPC map failed: {e}", exc_info=True)
        print(f"--- SPC MAP ERROR: {e} ---")
        # Exit nonzero: the launcher reads 0 as "Completed successfully", and
        # the batch and rota lanes would log a map that was never drawn as a
        # clean run.
        raise SystemExit(1)
