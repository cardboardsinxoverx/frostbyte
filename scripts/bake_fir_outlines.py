#!/usr/bin/env python3
"""Bake the FIR boundary outlines the Aviation picker draws.

Source: the AWC site's own FIR polygons — https://aviationweather.gov/gis/
firpoly.topojson, the file the aviationweather.gov global chart itself loads
(NWS product, public domain). 262 FIRs sharing 973 TopoJSON arcs; the arcs
ARE the outlines, each shared boundary stored once, which is exactly what a
line drawer wants — no border ever drawn twice.

Output: gis_data/awc_firpoly.npz in the coastline bake's layout — int32
hundredths of a degree (the same round-trip-clean encoding, see
fb_pickmap_geo._load_coast_npz) plus an offset index:

    lon, lat   int32, concatenated arc vertices, in 0.01 deg
    off        int32, len n_arcs+1; arc i is [off[i]:off[i+1])

Longitudes in the source run past 180 (to 240) where a FIR crosses the
antimeridian — kept as-is, so every arc is continuous; the drawer paints a
±360° copy for whatever pokes out of the frame.

Usage:
    python scripts/bake_fir_outlines.py [firpoly.topojson]

With no argument the current file is fetched from AWC. Rounding to 0.01 deg
drops only consecutive duplicates (12,462 → ~12,400 vertices); FIR legs are
long great-circle-ish segments, not wiggly coastline, so there is nothing
coarser rounding would buy.
"""
import json
import os
import sys

import numpy as np

URL = "https://aviationweather.gov/gis/firpoly.topojson"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   os.pardir, "gis_data", "awc_firpoly.npz")


def load_topology(path=None):
    if path:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    import requests
    r = requests.get(URL, timeout=60)
    r.raise_for_status()
    return r.json()


def bake(topo):
    """(lon, lat, off) int32 arrays from the topology's arcs."""
    if topo.get("transform") is not None:
        raise SystemExit("source grew a transform (delta-encoded arcs); "
                         "teach this script to decode it before baking")
    lons, lats, off = [], [], [0]
    kept = dropped = 0
    for arc in topo["arcs"]:
        pts, seen = [], None
        for lon, lat in arc:
            q = (int(round(lon * 100)), int(round(lat * 100)))
            if q != seen:
                pts.append(q)
                seen = q
        if len(pts) < 2:
            dropped += 1
            continue
        kept += 1
        lons.extend(p[0] for p in pts)
        lats.extend(p[1] for p in pts)
        off.append(len(lons))
    print(f"{kept} arcs kept, {dropped} degenerate dropped, "
          f"{len(lons)} vertices")
    return (np.asarray(lons, np.int32), np.asarray(lats, np.int32),
            np.asarray(off, np.int32))


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else None
    topo = load_topology(src)
    n_firs = len(topo["objects"]["firpoly"]["geometries"])
    lon, lat, off = bake(topo)
    out = os.path.normpath(OUT)
    np.savez_compressed(out, lon=lon, lat=lat, off=off)
    print(f"{n_firs} FIRs -> {out} "
          f"({os.path.getsize(out) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
