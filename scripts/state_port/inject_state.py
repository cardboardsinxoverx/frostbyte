#!/usr/bin/env python3
"""Inject a state's cartographic blocks into a mechanically-derived map module.

Replaces exactly seven things, all of which are state-specific:
  MAP_EXTENT, INTERSTATE_LOCS, CITIES, SILENT_STATIONS, CUSTOM_LAYOUTS,
  GLOW_CITIES, and the two plt.figure(figsize=...) canvases.

The canvas is COMPUTED, not supplied: the map axes sit in a fixed slot
(0.83 x 0.74 of the figure) and cartopy draws PlateCarree at equal aspect, so
the figure has to carry the extent's own lon/lat aspect or the map letterboxes
inside its slot. See build_*_base_map in any ported state module.

Usage: inject_state.py <target.py> <config.json>
"""
import json
import re
import sys

SLOT_W, SLOT_H = 0.83, 0.74   # map_w, map_h -- identical in every ported module


def canvas_for(extent):
    """Figure (width, height) in inches whose slot matches the extent aspect."""
    lon_span = extent[1] - extent[0]
    lat_span = extent[3] - extent[2]
    aspect = lon_span / lat_span
    width = 18.0 if aspect >= 1.6 else (16.0 if aspect >= 1.2 else 15.0)
    height = width * (SLOT_W / SLOT_H) / aspect
    if height > 18.0:                      # keep tall states from going absurd
        width *= 18.0 / height
        height = 18.0
    return round(width, 2), round(height, 2)


def fmt_extent(extent):
    return ("MAP_EXTENT = [%.2f, %.2f, %.2f, %.2f] "
            "# [lon_min, lon_max, lat_min, lat_max]" % tuple(extent))


def fmt_stations(name, rows, comment):
    out = [f"{name} = {{"]
    if comment:
        out.append(f"    # {comment}")
    width = max((len(f'"{r["name"]}":') for r in rows), default=0)
    for r in rows:
        key = f'"{r["name"]}":'.ljust(width + 1)
        tail = f'  # {r["note"]}' if r.get("note") else ""
        out.append(f'    {key}({r["lat"]:.4f}, {r["lon"]:.4f}, "{r["icao"]}"),{tail}')
    out.append("}")
    return "\n".join(out)


def fmt_layouts(rows):
    out = ["CUSTOM_LAYOUTS = {"]
    width = max((len(f'"{r["name"]}":') for r in rows), default=0)
    for r in rows:
        key = f'"{r["name"]}":'.ljust(width + 1)
        out.append(f'    {key}{{\'pos\': ({r["pos"][0]:.2f}, {r["pos"][1]:.2f}), '
                   f'\'ha\': \'{r["ha"]}\'}},')
    out.append("}")
    return "\n".join(out)


def fmt_interstates(routes, state_name):
    out = ["INTERSTATE_LOCS = {", f"    # --- {state_name.upper()} MAINLINE ---"]
    for r in routes:
        pts = ", ".join(f"({p[0]:.2f}, {p[1]:.2f})" for p in r["points"])
        tail = f"  # {r['note']}" if r.get("note") else ""
        out.append(f'    "{r["id"]}": [{pts}],{tail}')
    out.append("}")
    return "\n".join(out)


def replace_block(text, header_re, new_text, what):
    """Replace `NAME = {` .. matching `}` at column 0."""
    m = re.search(header_re, text, re.M)
    if not m:
        raise SystemExit(f"could not find {what}")
    end = text.index("\n}", m.start()) + len("\n}")
    return text[:m.start()] + new_text + text[end:]


def main():
    target, cfg_path = sys.argv[1], sys.argv[2]
    cfg = json.load(open(cfg_path))
    text = open(target).read()
    extent = cfg["map_extent"]

    text = re.sub(r"^MAP_EXTENT = \[.*$", fmt_extent(extent).replace("\\", "\\\\"),
                  text, count=1, flags=re.M)
    text = replace_block(text, r"^INTERSTATE_LOCS = \{",
                         fmt_interstates(cfg["interstates"], cfg["state_name"]),
                         "INTERSTATE_LOCS")
    text = replace_block(text, r"^CITIES = \{",
                         fmt_stations("CITIES", cfg["cities"], None), "CITIES")
    text = replace_block(text, r"^SILENT_STATIONS = \{",
                         fmt_stations("SILENT_STATIONS", cfg["silent_stations"],
                                      "Border / pinning stations (out-of-state, "
                                      "framing the interpolation)"),
                         "SILENT_STATIONS")
    text = replace_block(text, r"^CUSTOM_LAYOUTS = \{",
                         fmt_layouts(cfg["custom_layouts"]), "CUSTOM_LAYOUTS")

    # Rivers the map bothers to label. Left on the template's list, a Texas map
    # goes looking for the Congaree and the Wateree and labels nothing.
    rivers = cfg.get("rivers")
    if not rivers:
        raise SystemExit("config is missing 'rivers'")
    lit = ", ".join(f'"{r}"' for r in rivers)
    body = f"        target_rivers = [\n            {lit}\n        ]"
    m = re.search(r"^        target_rivers = \[", text, re.M)
    if not m:
        raise SystemExit("could not find target_rivers")
    end = text.index("\n        ]", m.start()) + len("\n        ]")
    text = text[:m.start()] + body + text[end:]

    # The IEM fetch list: home state first, then the neighbours whose METARs
    # frame the interpolation. Leaving the template's list here is silent and
    # fatal -- every CITIES lookup misses, so the map draws zero city cards and
    # the "mesonet" stations all land off-map.
    ds = cfg.get("data_states") or [cfg["state_abbr"]]
    if cfg["state_abbr"] not in ds:
        ds = [cfg["state_abbr"]] + list(ds)
    ds_lit = ", ".join(f"'{s}'" for s in ds)
    text, n = re.subn(r"^    states = \[.*\]$", f"    states = [{ds_lit}]",
                      text, flags=re.M)
    if n != 1:
        raise SystemExit(f"IEM states list: expected 1 site, found {n}")

    glow = ", ".join(f'"{c}"' for c in cfg["glow_cities"])
    text, n = re.subn(r"^    GLOW_CITIES = \[.*$", f"    GLOW_CITIES = [{glow}]",
                      text, flags=re.M)
    if n != 1:
        raise SystemExit(f"GLOW_CITIES: expected 1 site, found {n}")

    w, h = canvas_for(extent)
    text, n = re.subn(r"fig = plt\.figure\(figsize=\(\d+(?:\.\d+)?, \d+(?:\.\d+)?\), "
                      r"facecolor=FIG_BG_COLOR\)",
                      f"fig = plt.figure(figsize=({w}, {h}), facecolor=FIG_BG_COLOR)",
                      text)
    if n != 2:
        raise SystemExit(f"figsize: expected 2 sites, found {n}")

    open(target, "w").write(text)
    lon = extent[1] - extent[0]
    lat = extent[3] - extent[2]
    print(f"{target}: extent aspect {lon / lat:.3f} -> canvas {w}x{h} "
          f"(slot aspect {(w * SLOT_W) / (h * SLOT_H):.3f})")
    print(f"  cities={len(cfg['cities'])} silent={len(cfg['silent_stations'])} "
          f"layouts={len(cfg['custom_layouts'])} routes={len(cfg['interstates'])} "
          f"glow={len(cfg['glow_cities'])}")
    print(f"  IEM fetch states: {ds_lit}")


if __name__ == "__main__":
    main()
