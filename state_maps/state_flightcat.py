#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared state-level FLIGHT CATEGORY maps -- visibility (fog) and ceiling.

The state siblings of the CONUS `vis` and `ceil` charts in weather_maps.py:
the same blends, the same METAR assimilation, and the SAME category ladders and
palettes, reframed on one state over the FrostByte state base map (terrain,
counties, roads, interstate shields, glossy header). The per-state entry points
are the thin ga_vis.py / ga_ceil.py / ... wrappers, via the state_vis.py and
state_ceil.py product modules.

ONE MODULE FOR BOTH because the two charts differ only in which ladder they
draw. state_md.py and state_ero.py each carry their own copy of the 24-state
table; a third and fourth copy of it -- kept in sync by hand across two files
that are otherwise identical -- is the thing this avoids. Everything about how
each field is built and colored still comes from weather_maps, so a palette or
threshold change lands on the analysis, forecast and state charts at once.

What is local here is the framing: the fill is drawn UNDER the state base map's
non-state veil, so out-of-state weather reads dimly while the state's own reads
bright, the way the ERO risk areas do.

WHY THESE ARE WORTH THEIR OWN STATE CHARTS: fog and low stratus are the most
local hazards the suite draws. A CONUS frame resolves a fog bank as a few
pixels; the state frame is where a river-valley bank and the ridge above it are
separate features, and where the interstate net underneath tells you which road
is in it.

Run (usually via a product wrapper):
    .venv-1/bin/python state_flightcat.py ga vis
    .venv-1/bin/python state_flightcat.py ga ceil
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
import importlib
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                        # sibling state base modules
sys.path.insert(0, os.path.dirname(HERE))       # project root -> weather_maps

import numpy as np
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs

import weather_maps as wm
import fb_statekey                    # the key band under the map

# state code -> (base module, base-map builder, state-polygon getter, full name).
# Kept in step with state_md._STATES / state_ero._STATES -- the same ported states.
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

# Under the base map's non-state veil (6.5) and under counties (2) / roads (3) /
# state lines (4) / shields (3.5), so the whole reference net reads THROUGH the
# fill -- which is the point of drawing this at state scale. Same slot the base
# map's own temperature fill uses.
_FILL_Z = 1.7
# The blend mesh for a single state's frame. blend_grid_res() bottoms out at
# 0.05 deg, scaled for --sector zooms four times this wide; at state scale that
# renders a fog bank as visible rectangles. 0.02 deg (~2 km) is a touch finer
# than RTMA's own 2.5 km, so the analysis is resolution-limited by the feed
# rather than by this mesh.
_STATE_RES = 0.02

# Per-product wiring: everything that differs between the two charts. The
# ladder (bounds, colors, ticks, key entries) is weather_maps' own, so the
# state chart cannot drift from the CONUS one it is the zoom of.
_KINDS = {
    "vis": dict(
        ladder=lambda: wm.VIS_LADDER,
        title="Surface Visibility", subtitle="Flight Category",
        badge="FOG", banner="SURFACE VISIBILITY / FOG",
        clear_msg="No Restricted Visibility\nin the Frame",
        unit="sm",
    ),
    "ceil": dict(
        ladder=lambda: wm.CEIL_LADDER,
        title="Cloud Ceiling", subtitle="Flight Category",
        badge="CIG", banner="CLOUD CEILING / FLIGHT CATEGORY",
        clear_msg="No Ceilings Below 4000 ft\nin the Frame",
        unit="hundreds of ft",
    ),
}


def _fetch_vis(extent):
    """(tier names, grid_y, grid_x, field) for the visibility chart."""
    rtma = wm.fetch_rtma_vis(extent)
    hrrr = wm.fetch_hrrr_vis(extent) if rtma is None else None
    rap = wm.fetch_rap_vis(extent) if (rtma is None and hrrr is None) else None
    tiers = [n for n, d in (("RTMA", rtma), ("HRRR", hrrr), ("RAP", rap))
             if d is not None]
    gy, gx, f = wm.blend_vis_tiered(rtma, hrrr, rap, extent, res=_STATE_RES)
    return tiers, gy, gx, f


def _fetch_ceil(extent):
    """(tier names, grid_y, grid_x, field) for the ceiling chart. RTMA's
    ANALYZED ceiling leads, exactly as it does on the visibility chart -- it
    comes off the NOMADS grib filter rather than the relay, and is already
    AGL (see the ceiling section in weather_maps.py). The model tiers fill in
    behind it only where it does not reach."""
    rtma = wm.fetch_rtma_ceil(extent)
    hrrr = wm.fetch_hrrr_ceil(extent) if rtma is None else None
    gfs = wm.fetch_gfs_ceil(extent) if (rtma is None and hrrr is None) else None
    tiers = [n for n, d in (("RTMA", rtma), ("HRRR", hrrr), ("GFS", gfs))
             if d is not None]
    gy, gx, f = wm.blend_ceil_tiered(rtma, hrrr, gfs, extent, res=_STATE_RES)
    return tiers, gy, gx, f


_KINDS["vis"]["fetch"] = _fetch_vis
_KINDS["vis"]["ingest"] = lambda gy, gx, f, extent: wm.ingest_vis_obs(gy, gx, f, extent=extent)
_KINDS["ceil"]["fetch"] = _fetch_ceil
_KINDS["ceil"]["ingest"] = lambda gy, gx, f, extent: wm.ingest_ceil_obs(gy, gx, f, extent=extent)


def _add_ladder_colorbar(fig, ax, mappable, ladder, base, accent="#00BFFF"):
    """The visibility scale down the LEFT MARGIN, where every state map parks
    its colorbars -- same x/width geometry as the radar stack, so a state that
    ever carried both would line them up. Vertical and the map's own height,
    with the fractional-mile ticks the ladder is actually read on; a horizontal
    bar under the map would land in the key band's lap.

    `base` is the state module, for its own glassify_colorbar (the cyan rim
    every state colorbar wears) -- the state modules have their own, with a
    different signature to weather_maps'."""
    text_outline = [pe.withStroke(linewidth=2.5, foreground="black"), pe.Normal()]
    pos = ax.get_position()
    cax = fig.add_axes([0.02, pos.y0, 0.015, pos.height])
    cb = fig.colorbar(mappable, cax=cax, orientation="vertical", extend="neither")
    cb.set_label(ladder.cb_label, fontsize=8, color=accent,
                 fontweight="bold", path_effects=text_outline)
    cb.set_ticks(ladder.ticks)
    cb.ax.set_yticklabels(ladder.ticklabels)
    cax.yaxis.set_tick_params(color="white", labelcolor="white", labelsize=7)
    for l in cax.yaxis.get_ticklabels():
        l.set_path_effects(text_outline)
    glassify = getattr(base, "glassify_colorbar", None)
    if callable(glassify):
        try:
            glassify(cb, accent)
        except Exception:
            pass
    return cb


def generate_state_flightcat(state, kind="vis"):
    """Render the <state> flight-category map for `kind` ('vis' | 'ceil')."""
    state = (state or "").lower()
    if state not in _STATES:
        raise SystemExit(f"unknown state {state!r}; choose from {sorted(_STATES)}")
    kind = (kind or "vis").lower()
    if kind not in _KINDS:
        raise SystemExit(f"unknown kind {kind!r}; choose from {sorted(_KINDS)}")
    spec = _KINDS[kind]
    ladder = spec["ladder"]()

    mod_name, builder_name, poly_getter, full_name = _STATES[state]
    base = importlib.import_module(mod_name)
    build_base = getattr(base, builder_name)
    save_fig = getattr(base, "save_frostbyte_figure")
    outline_legend = getattr(base, "outline_legend", None)
    accent = getattr(base, "HEADER_ACCENT", "#00BFFF")

    now = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    print("\n" + "=" * 48)
    print(f"  {full_name.upper()} {spec['banner']} ")
    print("=" * 48)

    print("• Building base map...", flush=True)
    fig, ax, clip_patch = build_base(f"{full_name} · {spec['title']}",
                                     f"{spec['subtitle']} · Generated: {now}",
                                     right_badge=spec["badge"],
                                     key_rows=fb_statekey.MD_ROWS)
    extent = ax.get_extent(crs=ccrs.PlateCarree())   # (lonmin, lonmax, latmin, latmax)

    # The weather_maps fetchers read the module-global EXTENT for their request
    # boxes and their obs filtering, so the state frame is installed for the
    # duration and put back afterwards -- these state scripts share a process
    # with nothing, but a leaked CONUS-wide EXTENT would silently widen any
    # later call in the same run.
    saved_extent = wm.EXTENT
    try:
        wm.EXTENT = list(extent)
        print(f"• Fetching {ladder.what}...", flush=True)
        tiers, grid_y, grid_x, field = spec["fetch"](wm.EXTENT)
        if field is None:
            print(f"  no {ladder.what} source available. ❌")
            raise SystemExit(f"{state}: no {ladder.what} field could be built.")
        print(f"  {' > '.join(tiers)} on a {_STATE_RES:g}° mesh.")

        print("• Assimilating METAR obs...", flush=True)
        obs = spec["ingest"](grid_y, grid_x, field, wm.EXTENT)
        print(f"  {len(obs)} station(s) in frame.")
    finally:
        wm.EXTENT = saved_extent

    # --- The fill: the CONUS chart's ladder and palette, verbatim ---
    cmap = mcolors.ListedColormap(ladder.colors)
    cmap.set_over((0, 0, 0, 0))        # past the ladder: unrestricted, unpainted
    cmap.set_bad((0, 0, 0, 0))
    norm = mcolors.BoundaryNorm(ladder.bounds, cmap.N)
    pm = ax.pcolormesh(grid_x, grid_y, np.ma.masked_invalid(field),
                       cmap=cmap, norm=norm, transform=ccrs.PlateCarree(),
                       zorder=_FILL_Z, shading="auto")
    if clip_patch:
        pm.set_clip_path(clip_patch)

    top = ladder.bounds[-1]
    restricted = int(np.sum(np.isfinite(field) & (field < top)))
    print(f"  {restricted} of {field.size} grid cells below "
          f"{top:g} {spec['unit']}.")

    _add_ladder_colorbar(fig, ax, pm, ladder, base, accent=accent)

    # --- All-clear banner (the message, not a key -- it stays on the map) ---
    if restricted == 0:
        ax.text(0.5, 0.5, spec["clear_msg"],
                transform=ax.transAxes, ha="center", va="center", fontsize=20,
                fontweight="bold", color="white", zorder=100,
                bbox=dict(boxstyle="round,pad=0.6", facecolor="#006400",
                          edgecolor="white", linewidth=2, alpha=0.92))

    # --- Key band under the map ---
    # The four flight categories, not the thirteen fill bands: the ladder's
    # fine structure is what the colorbar is for, and a thirteen-entry band
    # would shrink to unreadable type. Same four labels the CONUS chart lists.
    key_handles = [mpatches.Patch(facecolor=color, edgecolor="black",
                                  label=f"{name}  ({rng})")
                   for name, rng, color in ladder.cats]
    # The swatch only when the base map drew an urban footprint to name.
    _urban = fb_statekey.urban_area_handle(ax)
    if _urban is not None:
        key_handles.append(_urban)
    fb_statekey.draw_key_bands(fig, ax, [
        fb_statekey.KeySpec(key_handles, title=ladder.key_title,
                            rows=fb_statekey.MD_ROWS[0], fontsize=11,
                            labelcolor="black", title_color=accent, stroke=None),
    ], accent=accent, outline=outline_legend)

    print("• Saving...", flush=True)
    save_fig(fig, f"{state}_{kind}")
    print(f"✅ State {ladder.what} map complete.\n")


def generate_state_vis(state):
    """The state visibility (fog) chart."""
    return generate_state_flightcat(state, "vis")


def generate_state_ceil(state):
    """The state cloud-ceiling chart."""
    return generate_state_flightcat(state, "ceil")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    st = args[0] if args else "ga"
    kd = args[1] if len(args) > 1 else "vis"
    try:
        generate_state_flightcat(st, kd)
    except KeyboardInterrupt:
        logging.info("Flight-category map canceled by user.")
    except SystemExit:
        raise
    except Exception as e:
        logging.error(f"Flight-category map failed: {e}", exc_info=True)
        print(f"--- FLIGHT CATEGORY MAP ERROR: {e} ---")
