#!/usr/bin/env python3
"""Bake the state / province borders the pickers draw inland.

Source: Natural Earth 10m `admin_1_states_provinces_lines` (public domain),
read out of the SAME cartopy cache the charts draw their borders from -- the
LINES layer, not the polygons. The polygons retrace the coastline around
every seaboard state, which is a second stroke down every shore drawn in a
style that is deliberately not the coastline's; the lines layer carries the
inland boundary and nothing else.

Only FEATURECLA "Admin-1 boundary" is kept. The rest of the layer is
statistical units, meta bounds and boundary indicators -- 2,140 features
that are not what anyone means by a state line, and drawing them in the same
ink would make the map assert things it has no business asserting.

Output: gis_data/ne_10m_admin_1_lines.npz, the coastline bake's layout --
int32 hundredths of a degree plus an offset index:

    lon, lat   int32, concatenated vertices, in 0.01 deg
    off        int32, len n_lines+1; line i is [off[i]:off[i+1])

CHAINED at bake time. Natural Earth splits these at every junction: 36,167
parts worldwide with a median length of SIX vertices, and the drawer pays a
projection call and a path move per part on every repaint. Runs that share
an endpoint are welded here into single polylines, which is free at bake
time and is the difference between one numpy call and forty for the same
border.

Usage:
    python scripts/bake_state_lines.py
"""
import os

import numpy as np

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   os.pardir, "gis_data", "ne_10m_admin_1_lines.npz")
KEEP = "Admin-1 boundary"


def read_parts():
    """[[(lon100, lat100), ...], ...] — every kept boundary run, rounded to
    hundredths with consecutive duplicates dropped."""
    import cartopy.io.shapereader as shpreader
    path = shpreader.natural_earth(resolution="10m", category="cultural",
                                   name="admin_1_states_provinces_lines")
    out = []
    seen_class = {}
    for rec in shpreader.Reader(path).records():
        cls = rec.attributes.get("FEATURECLA")
        seen_class[cls] = seen_class.get(cls, 0) + 1
        if cls != KEEP or rec.geometry is None:
            continue
        for geom in getattr(rec.geometry, "geoms", [rec.geometry]):
            pts, last = [], None
            for lon, lat in geom.coords:
                q = (int(round(lon * 100)), int(round(lat * 100)))
                if q != last:
                    pts.append(q)
                    last = q
            if len(pts) >= 2:
                out.append(pts)
    print("feature classes in the source: "
          + ", ".join("%s x%d" % (k, v) for k, v in sorted(
              seen_class.items(), key=lambda kv: -kv[1])))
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
