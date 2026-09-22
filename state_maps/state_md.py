#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared state-level Mesoscale Discussions map (SPC MCDs + WPC MPDs).

Frame-on-state: an SPC/WPC mesoscale discussion is usually bigger than one state,
so the WHOLE polygon is drawn (its extent reads), but everything OUTSIDE the
state is DIMMED to a faint outline over the base map's grayed non-state land, and
the IN-STATE slice is redrawn bright (bold dashed + fill + 'MD ###' / 'MPD ###'
tag). One implementation; the per-state entry points are the thin ga_md.py /
al_md.py / ... wrappers that just call generate_state_md('ga').

The discussion polygons + colors come from the shared wwa_overlay module (single
source of truth, same feeds as the CONUS `md` chart). The full multi-paragraph
SUMMARY of each in-view discussion is printed to the terminal.

Run (usually via a wrapper):
    .venv-1/bin/python state_md.py ga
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
sys.path.insert(0, os.path.dirname(HERE))       # project root -> wwa_overlay

import matplotlib.patches as mpatches
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
from shapely.geometry import Polygon as ShpPolygon

import wwa_overlay as _wwa
import fb_statekey                    # the key band under the map

# state code -> (base module, base-map builder, state-polygon getter, full name)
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


def _clip_to_state(poly_coords, state_poly):
    """In-state exterior rings of one polygon, clipped to the state boundary; []
    if it doesn't touch the state (mirrors the state _wwa maps' clip)."""
    if state_poly is None:
        return [poly_coords]
    try:
        p = ShpPolygon(poly_coords)
        if not p.is_valid:
            p = p.buffer(0)
        inter = p.intersection(state_poly)
        if inter.is_empty:
            return []
        if inter.geom_type == "Polygon":
            geoms = [inter]
        elif inter.geom_type in ("MultiPolygon", "GeometryCollection"):
            geoms = list(inter.geoms)
        else:
            geoms = []
        return [list(g.exterior.coords) for g in geoms
                if getattr(g, "geom_type", "") == "Polygon" and not g.is_empty]
    except Exception:
        return [poly_coords]


# The state base maps dim everything OUTSIDE the state with a "spotlight" veil at
# zorder 6.5 (add_non_<st>_veil). To make the out-of-state extent read, the whole
# discussion is drawn ABOVE that veil (else it's washed out and looks clipped to
# the state).
#
# The 'MD ###' STAMP is the exception: it goes above the reference layers too
# (city dots 20, city labels 21), because the number is the product's name and a
# road or town label crossing it makes it unreadable. It stays under the urban
# key (26) and the map legend (101).
_TINT_Z = 6.58          # faint whole-polygon tint (out-of-state reads dimly)
_IN_FILL_Z = 6.72       # opaque in-state fill
_IN_HATCH_Z = 6.73      # in-state hatch
_LINE_Z = 6.75          # the TRUE discussion boundary (dashed)
_TAG_Z = 25.0           # the 'MD ###' stamp -- see below
_HATCH = "///"          # in-state emphasis texture


def _draw_frame_on_state(ax, clip_patch, rings, state_poly, color, tag, extent):
    """Frame-on-state draw of ONE discussion, ABOVE the non-state veil:
      * a faint tint over the WHOLE polygon so its out-of-state extent reads dimly
        over the grayed neighboring states;
      * the IN-STATE slice emphasized with an OPAQUE fill + hatch, drawn with NO
        border (linewidth=0 keeps the hatch but draws nothing along the state
        line);
      * the TRUE discussion boundary as ONE dashed outline tracing the real
        polygon in AND out of state -- so, unlike outlining the clipped slice,
        no extra line is ever drawn along the state border.
    Returns True if any in-state slice drew (for the count/legend)."""
    rings = [r for r in rings if len(r) >= 3 and _wwa._ring_hits_extent(r, extent)]
    if not rings:
        return False
    in_rings = []
    for ring in rings:
        in_rings.extend(r for r in _clip_to_state(ring, state_poly) if len(r) >= 3)
    if not in_rings:
        return False

    # --- Faint tint over the WHOLE polygon (dim out-of-state context) ---
    for ring in rings:
        f = mpatches.Polygon(ring, closed=True, facecolor=color, edgecolor="none",
                             alpha=0.07, zorder=_TINT_Z, transform=ccrs.PlateCarree())
        ax.add_patch(f)
        if clip_patch:
            f.set_clip_path(clip_patch)

    # --- In-state emphasis: OPAQUE fill + hatch, NO outline (lw=0 -> the hatch
    #     renders but nothing is drawn along the state line). ---
    for r in in_rings:
        fill = mpatches.Polygon(r, closed=True, facecolor=color, edgecolor="none",
                                alpha=0.26, zorder=_IN_FILL_Z, transform=ccrs.PlateCarree())
        ax.add_patch(fill)
        hatch = mpatches.Polygon(r, closed=True, facecolor="none", edgecolor=color,
                                 linewidth=0.0, hatch=_HATCH, alpha=0.6,
                                 zorder=_IN_HATCH_Z, transform=ccrs.PlateCarree())
        ax.add_patch(hatch)
        if clip_patch:
            fill.set_clip_path(clip_patch)
            hatch.set_clip_path(clip_patch)

    # --- The TRUE discussion boundary (whole polygon), dashed. Tracing the real
    #     polygon (not the clipped slice) is what keeps a line off the state line. ---
    stroke = [pe.withStroke(linewidth=3.2, foreground="black")]
    for ring in rings:
        out = mpatches.Polygon(ring, closed=True, facecolor="none", edgecolor=color,
                               linewidth=2.3, linestyle="--", alpha=0.9,
                               zorder=_LINE_Z, transform=ccrs.PlateCarree())
        out.set_path_effects(stroke)
        ax.add_patch(out)
        if clip_patch:
            out.set_clip_path(clip_patch)

    # One tag per discussion, at the centroid of its largest in-state slice.
    if tag:
        try:
            cen = ShpPolygon(max(in_rings, key=lambda r: ShpPolygon(r).area)).centroid
            ax.text(cen.x, cen.y, tag, ha="center", va="center", fontsize=8,
                    fontweight="bold", color="white", zorder=_TAG_Z,
                    transform=ccrs.PlateCarree(),
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=color,
                              edgecolor="white", linewidth=0.8, alpha=0.92),
                    path_effects=[pe.withStroke(linewidth=1.5, foreground="black")])
        except Exception:
            pass
    return True


def generate_state_md(state):
    """Render the <state> Mesoscale Discussions map (frame-on-state)."""
    state = (state or "").lower()
    if state not in _STATES:
        raise SystemExit(f"unknown state {state!r}; choose from {sorted(_STATES)}")
    mod_name, builder_name, poly_getter, full_name = _STATES[state]
    base = importlib.import_module(mod_name)
    build_base = getattr(base, builder_name)
    get_state_poly = getattr(base, poly_getter)
    save_fig = getattr(base, "save_frostbyte_figure")
    outline_legend = getattr(base, "outline_legend", None)
    add_radar = getattr(base, "add_radar_stack_with_colorbars", None)

    now = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    print("\n" + "=" * 44)
    print(f"  {full_name.upper()} MESOSCALE DISCUSSIONS MAP ")
    print("=" * 44)

    print("• Building base map...", flush=True)
    fig, ax, clip_patch = build_base(
        f"{full_name} · Mesoscale Discussions",
        f"SPC MCDs · WPC MPDs · Generated: {now}",
        right_badge="MD", key_rows=fb_statekey.MD_ROWS)
    extent = ax.get_extent(crs=ccrs.PlateCarree())   # (lonmin, lonmax, latmin, latmax)

    # Live radar context (same winterized MRMS stack the state _wwa maps carry).
    if add_radar:
        print("• Overlaying MRMS radar + colorbars...", flush=True)
        try:
            rv = add_radar(fig, ax, clip_patch)
            print(f"  radar valid {rv} UTC." if rv else "  radar: none / unavailable.")
        except Exception as e:
            logging.warning(f"radar stack skipped: {e}")

    state_poly = get_state_poly()

    print("• Fetching SPC MCDs + WPC MPDs...", flush=True)
    handles = {}
    n_mcd = n_mpd = 0
    for feat in _wwa.fetch_spc_mcds():
        num = (feat.get("properties", {}) or {}).get("num", "")
        rings = _wwa._geojson_rings(feat.get("geometry"))
        if _draw_frame_on_state(ax, clip_patch, rings, state_poly, _wwa.MD_COLOR,
                                f"MD {num}" if num != "" else "", extent):
            n_mcd += 1
            handles.setdefault("SPC Mesoscale Discussion", mpatches.Patch(
                facecolor=mcolors.to_rgba(_wwa.MD_COLOR, 0.26), edgecolor=_wwa.MD_COLOR,
                linewidth=1.5, linestyle="--", hatch="///",
                label="SPC Mesoscale Discussion"))
    for feat in _wwa.fetch_wpc_mpds():
        num = (feat.get("properties", {}) or {}).get("num", "")
        rings = _wwa._geojson_rings(feat.get("geometry"))
        if _draw_frame_on_state(ax, clip_patch, rings, state_poly, _wwa.MPD_COLOR,
                                f"MPD {num}" if num != "" else "", extent):
            n_mpd += 1
            handles.setdefault("WPC Mesoscale Precip Disc.", mpatches.Patch(
                facecolor=mcolors.to_rgba(_wwa.MPD_COLOR, 0.26), edgecolor=_wwa.MPD_COLOR,
                linewidth=1.5, linestyle="--", hatch="///",
                label="WPC Mesoscale Precip Disc."))
    print(f"  {n_mcd} SPC MCD(s), {n_mpd} WPC MPD(s) touching {state.upper()}.")

    # Discussion narrative: onto the plate BELOW the map (each discussion's
    # number, valid window, 'Concerning' and its full SUMMARY paragraph) and,
    # unabridged, to the terminal. Fetched ONCE and shared -- the narrative
    # costs a GET per discussion.
    print("• Active discussions (summary):", flush=True)
    md_panel = None
    try:
        md_items = _wwa.discussion_summaries(extent, fetch_text=True)
        _wwa.print_discussion_summaries(extent, items=md_items)
        try:
            import state_hazard_panel as _hazard_panel
            md_panel = _hazard_panel.build_md_block(md_items,
                                                    state=state.upper())
        except Exception as _e:
            logging.warning(f"Discussion plate skipped: {_e}")
    except Exception as e:
        logging.warning(f"discussion summary skipped: {e}")

    # --- All-clear banner (the message, not a key -- it stays on the map) ---
    if not handles:
        ax.text(0.5, 0.5, "No Active Mesoscale\nDiscussions", transform=ax.transAxes,
                ha="center", va="center", fontsize=20, fontweight="bold", color="white",
                zorder=100, bbox=dict(boxstyle="round,pad=0.6", facecolor="#006400",
                                      edgecolor="white", linewidth=2, alpha=0.92),
                path_effects=[pe.withStroke(linewidth=3, foreground="black")])

    # --- Key band under the map ---
    # The key used to sit in the map's upper-LEFT corner and the base-layer
    # swatch on its own plate in another one, so a two-entry key cost this chart
    # two corners of the state. Both go under the frame now (bca9b40), in the
    # band the canvas bought at build_base above.
    #
    # The swatch rides in the band whether or not there are discussions above
    # it: on a quiet day the band carries just the one entry, which still beats
    # a plate parked on the state. The title follows suit, because "Mesoscale
    # Discussions" over a lone Urban Area swatch would be naming the wrong thing.
    key_handles = list(handles.values())
    # The swatch only when the base map drew an urban footprint to name.
    _urban = fb_statekey.urban_area_handle(ax)
    if _urban is not None:
        key_handles.append(_urban)
    fb_statekey.draw_key_bands(fig, ax, [
        fb_statekey.KeySpec(key_handles,
                            title="Mesoscale Discussions" if handles else "Map Key",
                            rows=fb_statekey.MD_ROWS[0], fontsize=8.5,
                            labelcolor="black", title_color="#7A00CC",
                            edgecolor="#B026FF", stroke=None),
    ], accent="#B026FF",
        outline=(lambda l: outline_legend(l, accent="#B026FF")) if outline_legend else None)

    print("• Saving...", flush=True)
    save_fig(fig, f"{state}_md", panel=md_panel)
    print("✅ MD map complete.\n")


if __name__ == "__main__":
    st = sys.argv[1] if len(sys.argv) > 1 else "ga"
    try:
        generate_state_md(st)
    except KeyboardInterrupt:
        logging.info("MD map canceled by user.")
    except Exception as e:
        logging.error(f"MD map failed: {e}", exc_info=True)
        print(f"--- MD MAP ERROR: {e} ---")
