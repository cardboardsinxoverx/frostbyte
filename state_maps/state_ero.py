#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared state-level WPC Excessive Rainfall Outlook map (Day 1 / 2 / 3).

The state sibling of the CONUS `ero` chart in weather_maps.py: the same WPC
risk areas, reframed on one state over the FrostByte state base map (terrain,
counties, roads, interstate shields, glossy header). One implementation; the
per-state entry points are the thin ga_wpc.py / al_wpc.py / ... wrappers, which
take the day as their argument.

Risk polygons and the category table come from weather_maps.fetch_wpc_ero --
single source of truth with the CONUS chart, so a WPC service or color change
lands on both at once.

Categorical outlooks NEST (High sits inside Moderate sits inside Slight), so
each category is unioned and every higher-ranked category is cut out of it
before filling. Without that, alpha fills stack and the colors muddy -- the
same exclusive-band treatment the state SPC outlook map uses.

Run (usually via a wrapper):
    .venv-1/bin/python state_ero.py ga 1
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
import sys
import logging
import importlib
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                        # sibling state base modules
sys.path.insert(0, os.path.dirname(HERE))       # project root -> weather_maps

import matplotlib.patches as mpatches
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
from matplotlib.patches import PathPatch
from cartopy.mpl.path import shapely_to_path
from shapely.ops import unary_union
from shapely.geometry import box as _shp_box

from weather_maps import fetch_wpc_ero, WPC_ERO_CATS
import fb_statekey                    # the key band under the map

# state code -> (base module, base-map builder, state-polygon getter, full name).
# Kept in step with state_md._STATES -- the same ported states.
_STATES = {
    "ga": ("ga_wx_old", "build_ga_base_map", "get_georgia_polygon",        "Georgia"),
    "al": ("al_wx",     "build_al_base_map", "get_alabama_polygon",        "Alabama"),
    "fl": ("fl_wx",     "build_fl_base_map", "get_florida_polygon",        "Florida"),
    "la": ("la_wx",     "build_la_base_map", "get_louisiana_polygon",      "Louisiana"),
    "ms": ("ms_wx",     "build_ms_base_map", "get_mississippi_polygon",    "Mississippi"),
    "pa": ("pa_wx",     "build_pa_base_map", "get_pennsylvania_polygon",   "Pennsylvania"),
    "tn": ("tn_wx",     "build_tn_base_map", "get_tennessee_polygon",      "Tennessee"),
    "sc": ("sc_wx",     "build_sc_base_map", "get_south_carolina_polygon", "South Carolina"),
    "nc": ("nc_wx",     "build_nc_base_map", "get_north_carolina_polygon", "North Carolina"),
    "tx": ("tx_wx",     "build_tx_base_map",   "get_texas_polygon",            "Texas"),
    "ca": ("ca_wx",     "build_ca_base_map",   "get_california_polygon",       "California"),
    "mt": ("mt_wx",     "build_mt_base_map",   "get_montana_polygon",          "Montana"),
    "mn": ("mn_wx",     "build_mn_base_map",   "get_minnesota_polygon",        "Minnesota"),
    "ok": ("ok_wx",     "build_ok_base_map",   "get_oklahoma_polygon",         "Oklahoma"),
    "va": ("va_wx",     "build_va_base_map",   "get_virginia_polygon",         "Virginia"),
    "wv": ("wv_wx",     "build_wv_base_map",   "get_west_virginia_polygon",    "West Virginia"),
    "ks": ("ks_wx",     "build_ks_base_map",   "get_kansas_polygon",           "Kansas"),
    "ne": ("ne_wx",     "build_ne_base_map",   "get_nebraska_polygon",         "Nebraska"),
    "co": ("co_wx",     "build_co_base_map",   "get_colorado_polygon",         "Colorado"),
    "mo": ("mo_wx",     "build_mo_base_map",   "get_missouri_polygon",         "Missouri"),
    "ar": ("ar_wx",     "build_ar_base_map",   "get_arkansas_polygon",         "Arkansas"),
    "ia": ("ia_wx",     "build_ia_base_map",   "get_iowa_polygon",             "Iowa"),
    "il": ("il_wx",     "build_il_base_map",   "get_illinois_polygon",         "Illinois"),
    "oh": ("oh_wx",     "build_oh_base_map",   "get_ohio_polygon",             "Ohio"),
}

VALID_DAYS = (1, 2, 3)

_FILL_ALPHA = 0.45      # matches the state SPC outlook map's risk shading
_BASE_Z = 4.3           # over terrain/roads, under cities + station labels


def _exclusive_bands(by_key):
    """{dn: [polys]} -> [(dn, geoms)] in ascending rank, each band with every
    higher-ranked category cut out so the alpha fills never stack."""
    keys = sorted(by_key)                     # dn 1..4 IS the severity rank
    unions = {}
    for k in keys:
        try:
            unions[k] = unary_union(by_key[k]).buffer(0)
        except Exception as e:
            logging.warning(f"ERO category {k} union failed: {e}")
    out = []
    for i, k in enumerate(keys):
        area = unions.get(k)
        if area is None:
            continue
        for k2 in keys[i + 1:]:
            if k2 in unions:
                try:
                    area = area.difference(unions[k2])
                except Exception:
                    pass
        if area.is_empty:
            continue
        geoms = ([area] if area.geom_type == "Polygon"
                 else [g for g in getattr(area, "geoms", []) if g.geom_type == "Polygon"])
        if geoms:
            out.append((k, geoms))
    return out


def generate_state_ero(state, day=1):
    """Render the <state> WPC Day-<day> Excessive Rainfall Outlook map."""
    state = (state or "").lower()
    if state not in _STATES:
        raise SystemExit(f"unknown state {state!r}; choose from {sorted(_STATES)}")
    try:
        day = int(day)
    except (TypeError, ValueError):
        raise SystemExit(f"day must be an integer 1-3, got {day!r}")
    if day not in VALID_DAYS:
        raise SystemExit(f"day must be one of {VALID_DAYS}, got {day}")

    mod_name, builder_name, poly_getter, full_name = _STATES[state]
    base = importlib.import_module(mod_name)
    build_base = getattr(base, builder_name)
    save_fig = getattr(base, "save_frostbyte_figure")
    outline_legend = getattr(base, "outline_legend", None)
    accent = getattr(base, "HEADER_ACCENT", "#00BFFF")

    now = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    print("\n" + "=" * 48)
    print(f"  {full_name.upper()} WPC EXCESSIVE RAINFALL -- DAY {day} ")
    print("=" * 48)

    # Fetched BEFORE the base map so the WPC issue/valid stamp can ride in the
    # header subtitle rather than being bolted on afterwards.
    print(f"• Fetching WPC Day-{day} ERO...", flush=True)
    try:
        by_key, cats, meta = fetch_wpc_ero(day)
    except Exception as e:
        logging.warning(f"WPC ERO fetch failed: {e}")
        by_key, cats, meta = {}, WPC_ERO_CATS, None
    print(f"  {len(by_key)} risk categor{'y' if len(by_key) == 1 else 'ies'} "
          f"nationally." + (f" {meta}." if meta else ""))

    # draw_broadcast_header draws the subtitle at a FIXED fontsize with no
    # auto-fit, and the right-hand badge occupies x>=0.92 -- so the string has
    # to be kept near the length of the sibling maps' subtitles (~65 chars) or
    # it slides under the badge and gets clipped. The full issue/valid stamp
    # already went to the terminal above, where nothing truncates it; the
    # header keeps just the valid window, year dropped.
    sub = f"Day {day}"
    if meta and "Valid " in meta:
        window = re.sub(r"(\d{2}/\d{2})/\d{2}", r"\1", meta.split("Valid ", 1)[1])
        sub += f" · Valid {window}"
    sub += f" · Generated: {now}"

    print("• Building base map...", flush=True)
    fig, ax, clip_patch = build_base(f"{full_name} · Excessive Rainfall",
                                     sub, right_badge="WPC",
                                     key_rows=fb_statekey.ERO_ROWS)

    # Legend honesty: a High risk over Texas must not put "High" in a Georgia
    # legend, so only bands that actually reach this frame are drawn/listed.
    try:
        fx0, fx1, fy0, fy1 = ax.get_extent(crs=ccrs.PlateCarree())
        frame = _shp_box(fx0, fy0, fx1, fy1)
    except Exception:
        frame = None

    handles, n_drawn = [], 0
    for dn, geoms in _exclusive_bands(by_key):
        label, color, rank = cats.get(dn, (f"dn {dn}", "gray", dn))
        in_frame = [g for g in geoms
                    if frame is None or g.intersects(frame)]
        if not in_frame:
            continue
        lw = 2.2 if rank >= 3 else 1.4
        for g in in_frame:
            patch = PathPatch(shapely_to_path(g), transform=ccrs.PlateCarree(),
                              facecolor=mcolors.to_rgba(color, _FILL_ALPHA),
                              edgecolor=color, linewidth=lw, joinstyle="round",
                              zorder=_BASE_Z + rank * 0.04)
            ax.add_patch(patch)
            if clip_patch:
                patch.set_clip_path(clip_patch)
            n_drawn += 1
        handles.append(mpatches.Patch(facecolor=mcolors.to_rgba(color, _FILL_ALPHA),
                                      edgecolor=color, linewidth=1.6, label=label))
    # "in frame", not "in state": the fills are clipped to the map RECTANGLE
    # (like the state SPC outlook map), so a risk area just across the border
    # still draws and still earns its legend row -- which is the point, an
    # approaching ERO area should be visible before it arrives.
    print(f"  {n_drawn} risk area(s) in the {state.upper()} frame.")

    # --- All-clear banner (the message, not a key -- it stays on the map) ---
    if not handles:
        ax.text(0.5, 0.5, f"No Day-{day} Excessive\nRainfall Risk Areas",
                transform=ax.transAxes, ha="center", va="center", fontsize=20,
                fontweight="bold", color="white", zorder=100,
                bbox=dict(boxstyle="round,pad=0.6", facecolor="#006400",
                          edgecolor="white", linewidth=2, alpha=0.92),
                path_effects=[pe.withStroke(linewidth=3, foreground="black")])

    # --- Key band under the map ---
    # Last of the state charts to come off the map (bca9b40, e56c61c). The risk
    # key held the upper-RIGHT corner and the base-layer swatch a plate in
    # another, so four categories at most cost this chart two corners of the
    # state. Both go under the frame, and the swatch rides in the band whether
    # or not there are risk areas above it -- the all-clear day is the common
    # one here, and a plate parked on the state for it is what the band exists
    # to get rid of. The title names what is actually in the band.
    key_handles = list(handles)
    # The swatch only when the base map drew an urban footprint to name.
    _urban = fb_statekey.urban_area_handle(ax)
    if _urban is not None:
        key_handles.append(_urban)
    fb_statekey.draw_key_bands(fig, ax, [
        fb_statekey.KeySpec(key_handles,
                            title=(f"WPC Excessive Rain · Day {day}" if handles
                                   else "Map Key"),
                            rows=fb_statekey.ERO_ROWS[0], fontsize=11,
                            labelcolor="black", title_color=accent, stroke=None),
    ], accent=accent, outline=outline_legend)

    print("• Saving...", flush=True)
    save_fig(fig, f"{state}_ero_day{day}")
    print(f"✅ Day-{day} excessive rainfall map complete.\n")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    st = args[0] if args else "ga"
    dy = args[1] if len(args) > 1 else 1
    try:
        generate_state_ero(st, dy)
    except KeyboardInterrupt:
        logging.info("ERO map canceled by user.")
    except SystemExit:
        raise
    except Exception as e:
        logging.error(f"ERO map failed: {e}", exc_info=True)
        print(f"--- ERO MAP ERROR: {e} ---")
