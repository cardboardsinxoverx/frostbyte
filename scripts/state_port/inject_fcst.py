#!/usr/bin/env python3
"""Inject a state's cartography into a derived NDFD forecast module (<ab>_wx_fcst.py).

The forecast module carries its own copies of MAP_EXTENT, CITIES,
INTERSTATE_LOCS and the canvas -- it does NOT read them from the surface map
module, so they have to be injected here too or the forecast map frames the
template's state. It also carries STATE_TZ, the zone its valid times read in.

Note CITIES has a different shape here than in the surface module: it is
{'pos': (lon, lat), 'ha': ...} keyed by city, where 'pos' is the STATION
position (lon first), not a label offset. Feeding it (lat, lon) puts every
city in the wrong hemisphere-ish place, so the order matters.

Usage: inject_fcst.py <target_wx_fcst.py> <config.json>
"""
import json
import re
import sys

from inject_state import canvas_for, fmt_interstates, replace_block


def fmt_fcst_cities(rows):
    out = ["CITIES = {"]
    width = max((len(f'"{r["name"]}":') for r in rows), default=0)
    note = None
    for r in rows:
        if r.get("note") and r["note"] != note:
            note = r["note"]
            out.append(f"    # --- {note} ---")
        key = f'"{r["name"]}":'.ljust(width + 1)
        out.append(f"    {key}{{'pos': ({r['lon']:.4f}, {r['lat']:.4f}), "
                   f"'ha': 'center'}},")
    out.append("}")
    return "\n".join(out)


def main():
    target, cfg_path = sys.argv[1], sys.argv[2]
    cfg = json.load(open(cfg_path))
    text = open(target).read()
    extent = cfg["map_extent"]

    text, n = re.subn(r"^MAP_EXTENT = \[.*$",
                      "MAP_EXTENT = [%.2f, %.2f, %.2f, %.2f]" % tuple(extent),
                      text, count=1, flags=re.M)
    if n != 1:
        raise SystemExit(f"MAP_EXTENT: expected 1 site, found {n}")

    text = replace_block(text, r"^CITIES = \{", fmt_fcst_cities(cfg["cities"]),
                         "CITIES")
    text = replace_block(text, r"^INTERSTATE_LOCS = \{",
                         fmt_interstates(cfg["interstates"], cfg["state_name"]),
                         "INTERSTATE_LOCS")

    # The forecast module keeps its OWN copies of these two as well.
    rivers = cfg.get("rivers")
    if not rivers:
        raise SystemExit("config is missing 'rivers'")
    lit = ", ".join(f'"{r}"' for r in rivers)
    m = re.search(r"^        target_rivers = \[", text, re.M)
    if not m:
        raise SystemExit("could not find target_rivers")
    end = text.index("\n        ]", m.start()) + len("\n        ]")
    text = (text[:m.start()]
            + f"        target_rivers = [\n            {lit}\n        ]"
            + text[end:])

    # The forecast map's clock (STATE_TZ). No default: the template's zone is
    # South Carolina's, and Eastern times on a Mountain state's map is exactly
    # the bug a per-state zone replaced.
    tz = cfg.get("tz")
    if not tz:
        raise SystemExit("config is missing 'tz' (the state's IANA zone; "
                         "state_meta.json carries it)")
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(tz)
    except Exception as e:
        raise SystemExit(f"tz {tz!r} is not a zone this Python knows: {e}")
    text, n = re.subn(r'^STATE_TZ = ".*"$', f'STATE_TZ = "{tz}"', text, flags=re.M)
    if n != 1:
        raise SystemExit(f"STATE_TZ: expected 1 site, found {n}")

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
    if n != 1:
        raise SystemExit(f"figsize: expected 1 site, found {n}")

    open(target, "w").write(text)
    print(f"{target}: canvas {w}x{h}, cities={len(cfg['cities'])}, "
          f"routes={len(cfg['interstates'])}")


if __name__ == "__main__":
    main()
