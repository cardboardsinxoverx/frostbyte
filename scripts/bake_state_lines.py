#!/usr/bin/env python3
"""Bake the state / province borders the pickers draw inland.

Source: Natural Earth 10m `admin_1_states_provinces` (public domain), read
out of the SAME cartopy cache the charts draw their borders from -- the
POLYGONS, and from them only the edges two admin-1 units SHARE. A segment
that belongs to exactly one polygon is a shore (or a national border, which
the coastline and FIR layers already carry); a segment two polygons both
trace is the line between them, and that is the whole definition of an
inland border. Nothing coastal survives it, so the layer can be drawn in a
hand that is deliberately not the coastline's without a dashed copy of
every shoreline appearing beside it.

WHY NOT THE LINES LAYER. The first bake read `admin_1_states_provinces_lines`
and kept FEATURECLA "Admin-1 boundary", on the reasoning that the rest of
that layer is statistical units, meta bounds and indicators. Natural Earth
files twenty-four US state lines under "Admin-1 statistical boundary" --
Alabama-Georgia, Washington-Idaho, Oregon-Idaho, Nevada-Oregon,
Arizona-California among them -- and leaves river borders like MN/WI out
entirely, so Georgia drew with no western line and the TN/GA line stopped
short of Chattanooga (Evan, 2026-10-02: "see how georgia's doesn't show up
right"). Shared polygon edges have no classes to get wrong: a state's
outline closes because its neighbours' do.

Output: gis_data/ne_10m_admin_1_lines.npz, the coastline bake's layout --
int32 hundredths of a degree plus an offset index:

    lon, lat   int32, concatenated vertices, in 0.01 deg
    off        int32, len n_lines+1; line i is [off[i]:off[i+1])

CHAINED at bake time. The shared edges come out as a bag of two-vertex
segments, and the drawer pays a projection call and a path move per
polyline on every repaint. Segments that share an endpoint are welded here
into long runs, which is free at bake time and is the difference between
one numpy call and a few hundred for the same border.

Usage:
    python scripts/bake_state_lines.py
"""
import os

import numpy as np

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   os.pardir, "gis_data", "ne_10m_admin_1_lines.npz")


def read_parts():
    """[[(lon100, lat100), (lon100, lat100)], ...] -- every segment two
    admin-1 polygons share, rounded to hundredths.

    Counted per RECORD, not per vertex pair seen: a sliver in one polygon's
    own ring that retraces a segment must not pass for a border with a
    neighbour that is not there."""
    import cartopy.io.shapereader as shpreader
    path = shpreader.natural_earth(resolution="10m", category="cultural",
                                   name="admin_1_states_provinces")
    count, records = {}, 0
    for rec in shpreader.Reader(path).records():
        geom = rec.geometry
        if geom is None:
            continue
        records += 1
        mine = set()
        for poly in getattr(geom, "geoms", [geom]):
            for ring in (poly.exterior, *poly.interiors):
                last = None
                for lon, lat in ring.coords:
                    q = (int(round(lon * 100)), int(round(lat * 100)))
                    if last is not None and q != last:
                        mine.add((last, q) if last < q else (q, last))
                    last = q
        for seg in mine:
            count[seg] = count.get(seg, 0) + 1
    out = [[a, b] for (a, b), n in count.items() if n >= 2]
    print("%d admin-1 polygons, %d distinct segments, %d shared"
          % (records, len(count), len(out)))
    return out


def chain(parts):
    """Weld runs that share an endpoint into long polylines.

    Greedy and endpoint-exact, which is all this source needs: the split
    points are shared vertices, not near-misses. A junction where three
    borders meet welds two of them and leaves the third to start its own
    run -- which is correct, since one polyline cannot be a fork."""
    ends = {}
    for i, pts in enumerate(parts):
        ends.setdefault(pts[0], []).append((i, False))
        ends.setdefault(pts[-1], []).append((i, True))
    used = [False] * len(parts)
    out = []
    for i, pts in enumerate(parts):
        if used[i]:
            continue
        used[i] = True
        run = list(pts)
        for tail in (True, False):        # grow the end, then the start
            if not tail:
                run.reverse()
            while True:
                nxt = None
                for j, at_end in ends.get(run[-1], ()):
                    if not used[j]:
                        nxt = (j, at_end)
                        break
                if nxt is None:
                    break
                j, at_end = nxt
                used[j] = True
                add = list(parts[j])
                if at_end:                # it ends here, so it runs backwards
                    add.reverse()
                run.extend(add[1:])       # the shared vertex is already down
            if not tail:
                run.reverse()
        out.append(run)
    return out


def pack(lines):
    lons, lats, off = [], [], [0]
    for pts in lines:
        lons.extend(p[0] for p in pts)
        lats.extend(p[1] for p in pts)
        off.append(len(lons))
    return (np.asarray(lons, np.int32), np.asarray(lats, np.int32),
            np.asarray(off, np.int32))


def main():
    parts = read_parts()
    lines = chain(parts)
    lon, lat, off = pack(lines)
    out = os.path.normpath(OUT)
    np.savez_compressed(out, lon=lon, lat=lat, off=off)
    print("%d parts -> %d chained lines, %d vertices" %
          (len(parts), len(lines), len(lon)))
    print("%s (%.0f KB)" % (out, os.path.getsize(out) / 1024))


if __name__ == "__main__":
    main()
