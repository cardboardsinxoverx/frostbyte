#!/usr/bin/env python3
"""Validate a state config against ground truth before it is injected.

Checks, in order of how badly each one breaks the finished map:
  1. every ICAO exists in the IEM ASOS network (else the station silently
     never reports and leaves a hole in the interpolation)
  2. the config's lat/lon agrees with IEM's within 0.05 deg
  3. every station sits inside MAP_EXTENT
  4. cities / custom_layouts / glow_cities name sets line up exactly
  5. label anchors sit inside the extent and no two collide

Usage: validate_state.py <config.json> [neighbor_state_codes...]
Exit 0 = clean, 1 = problems (printed one per line).
"""
import json
import sys
import urllib.request

COLLIDE_DEG = 0.45      # anchors closer than this overprint at map scale
COORD_TOL = 0.05


def iem_stations(state_codes):
    have = {}
    for st in state_codes:
        url = f"https://mesonet.agron.iastate.edu/api/1/currents.json?state={st}"
        try:
            data = json.load(urllib.request.urlopen(url, timeout=60))
        except Exception as e:
            print(f"WARN could not reach IEM for {st}: {e}", file=sys.stderr)
            continue
        for f in data.get("data", []):
            sid = f.get("station")
            if sid:
                have[sid] = (st, f.get("lat"), f.get("lon"))
    return have


def main():
    cfg = json.load(open(sys.argv[1]))
    neighbors = sys.argv[2:] or [cfg["state_abbr"]]
    have = iem_stations(sorted(set(neighbors + [cfg["state_abbr"]])))
    if not have:
        print("FAIL no IEM data reachable -- cannot validate")
        sys.exit(1)

    problems = []
    ext = cfg["map_extent"]

    for grp in ("cities", "silent_stations"):
        for c in cfg[grp]:
            code = c["icao"]
            hit = have.get(code) or have.get(code[1:])
            if not hit:
                problems.append(f"{grp}: {c['name']} ICAO {code} not in IEM network")
                continue
            _st, la, lo = hit
            if la is None or lo is None:
                continue
            off = ((la - c["lat"]) ** 2 + (lo - c["lon"]) ** 2) ** 0.5
            if off > COORD_TOL:
                problems.append(
                    f"{grp}: {c['name']} {code} off by {off:.3f} deg "
                    f"(config {c['lat']:.4f},{c['lon']:.4f} vs IEM {la:.4f},{lo:.4f})")
            if not (ext[0] <= c["lon"] <= ext[1] and ext[2] <= c["lat"] <= ext[3]):
                problems.append(f"{grp}: {c['name']} sits outside MAP_EXTENT")

    city_names = [c["name"] for c in cfg["cities"]]
    layout_names = [l["name"] for l in cfg["custom_layouts"]]
    if set(city_names) != set(layout_names):
        for n in set(city_names) ^ set(layout_names):
            problems.append(f"CUSTOM_LAYOUTS/CITIES name mismatch: {n!r}")
    for g in cfg["glow_cities"]:
        if g not in city_names:
            problems.append(f"glow_cities: {g!r} is not in CITIES")

    for i, a in enumerate(cfg["custom_layouts"]):
        if not (ext[0] <= a["pos"][0] <= ext[1] and ext[2] <= a["pos"][1] <= ext[3]):
            problems.append(f"label anchor outside MAP_EXTENT: {a['name']}")
        for b in cfg["custom_layouts"][i + 1:]:
            d = ((a["pos"][0] - b["pos"][0]) ** 2
                 + (a["pos"][1] - b["pos"][1]) ** 2) ** 0.5
            if d < COLLIDE_DEG:
                problems.append(
                    f"label anchors collide ({d:.2f} deg): {a['name']} / {b['name']}")

    dupes = {n for n in city_names if city_names.count(n) > 1}
    for n in dupes:
        problems.append(f"duplicate city name: {n!r}")

    if problems:
        print(f"FAIL {cfg['state_abbr']}: {len(problems)} problem(s)")
        for p in problems:
            print("  " + p)
        sys.exit(1)
    print(f"PASS {cfg['state_abbr']}: {len(cfg['cities'])} cities, "
          f"{len(cfg['silent_stations'])} pins, all ICAOs live in IEM")


if __name__ == "__main__":
    main()
