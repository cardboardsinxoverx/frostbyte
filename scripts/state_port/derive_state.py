#!/usr/bin/env python3
"""Derive a new state map module from an already-ported one.

Handles ONLY the mechanical renames (names, identifiers, cache/output
filenames, logo text). The cartographic blocks -- MAP_EXTENT, figsize/slot,
CITIES, SILENT_STATIONS, CUSTOM_LAYOUTS, INTERSTATE_LOCS, GLOW_CITIES -- are
state-specific and are edited by hand afterwards.

Usage: derive_state.py <template.py> <out.py> <SrcName> <SRC> <DstName> <DST>
  e.g. derive_state.py sc_wx.py tx_wx.py "South Carolina" SC Texas TX
"""
import re
import sys


def snake(name):
    return name.lower().replace(" ", "_")


def derive(src_text, src_name, src_ab, dst_name, dst_ab):
    s_snake, d_snake = snake(src_name), snake(dst_name)
    s_lo, d_lo = src_ab.lower(), dst_ab.lower()

    # Ordered: longest / most specific first so no rule eats another's input.
    rules = [
        (s_snake, d_snake),                                # get_south_carolina_polygon, ...
        (src_name.upper(), dst_name.upper()),              # --- SOUTH CAROLINA MAINLINE ---
        (src_name, dst_name),                              # prose + titles
        (f"_{src_ab}_POLYGON_CACHE", f"_{dst_ab}_POLYGON_CACHE"),
        (f"build_{s_lo}_base_map", f"build_{d_lo}_base_map"),
        (f"add_non_{s_lo}_veil", f"add_non_{d_lo}_veil"),
        (f"US-{src_ab}", f"US-{dst_ab}"),
        (f"alerts_{s_lo}_cache", f"alerts_{d_lo}_cache"),
        (f"metar_{s_lo}_cache", f"metar_{d_lo}_cache"),
        (f"{s_lo}_hrrr_weather", f"{d_lo}_hrrr_weather"),
        (f"{s_lo}_detailed_weather", f"{d_lo}_detailed_weather"),
        (f"non-{src_ab}", f"non-{dst_ab}"),
        (f"{src_ab} extent", f"{dst_ab} extent"),
        (f'"{src_ab}\\nWX"', f'"{dst_ab}\\nWX"'),          # the corner logo block
        # NWS zone (UGC) lookup defaults to the home state -- left on the
        # template's state it caches the wrong state's zones and the split
        # SPC/WWA siblings draw alerts for somewhere else entirely.
        (f'load_nws_zone_lookup(state="{src_ab}")',
         f'load_nws_zone_lookup(state="{dst_ab}")'),
        # ...and the alert fetch itself. The WWA sibling asks api.weather.gov
        # for `?area=<state>`; left on the template's code it clips another
        # state's alerts to this one and draws an all-clear over live warnings.
        # Fifteen states shipped that way before this rule existed.
        (f"get_nws_alerts('{src_ab}'", f"get_nws_alerts('{dst_ab}'"),
        (f"{src_ab}-clipped", f"{dst_ab}-clipped"),
        (f"over {src_ab}.", f"over {dst_ab}."),
        # --- sibling modules (spc / wwa / wx_fcst) ---
        # `{s}_wx` also rewrites `{s}_wx_fcst`, which is what we want: the
        # siblings import the base module by name, so getting this wrong makes
        # a state's SPC map draw on top of the template state's base map.
        (f"{s_lo}_wx", f"{d_lo}_wx"),
        (f"{s_lo}_spc", f"{d_lo}_spc"),
        (f"{s_lo}_wwa", f"{d_lo}_wwa"),
        (f"{s_lo}_forecast_", f"{d_lo}_forecast_"),
        (f"{src_ab} base map", f"{dst_ab} base map"),
        (f"{src_ab} surface map", f"{dst_ab} surface map"),
    ]

    out = src_text
    counts = {}
    for old, new in rules:
        n = out.count(old)
        if n:
            out = out.replace(old, new)
        counts[old] = n
    return out, counts


def main():
    tmpl, dest, src_name, src_ab, dst_name, dst_ab = sys.argv[1:7]
    text = open(tmpl).read()
    out, counts = derive(text, src_name, src_ab, dst_name, dst_ab)

    for old, n in counts.items():
        flag = "" if n else "   <-- no match"
        print(f"  {n:3d}  {old}{flag}")

    # Nothing state-specific from the template may survive the rename.
    leftovers = []
    for pat in (snake(src_name), src_name, src_name.upper(),
                f"_{src_ab}_POLYGON_CACHE", f"build_{src_ab.lower()}_base_map",
                f"add_non_{src_ab.lower()}_veil", f"US-{src_ab}"):
        for m in re.finditer(re.escape(pat), out):
            leftovers.append((out[:m.start()].count("\n") + 1, pat))
    if leftovers:
        print("\nLEFTOVERS:")
        for line, pat in leftovers:
            print(f"  line {line}: {pat}")
        sys.exit(1)

    open(dest, "w").write(out)
    print(f"\nwrote {dest} ({out.count(chr(10)) + 1} lines)")


if __name__ == "__main__":
    main()
