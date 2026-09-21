#!/usr/bin/env python3
"""Bake the towns the NEXRAD pane names as the reader zooms in.

Source: GeoNames `cities1000` (every populated place of 1,000 people or
more, worldwide), https://download.geonames.org/export/dump/cities1000.zip,
licensed CC BY 4.0 -- credit: GeoNames (geonames.org).

WHY A GAZETTEER OF ITS OWN
--------------------------
The radar frame names cities out of sat.cities (about 370 places worldwide,
eleven in the Huntsville window) and Natural Earth's populated places adds a
few dozen more. Zoomed onto one county, neither names the towns a warning is
written for -- Decatur, Madison, Athens, Scottsboro, Cullman, Guntersville.
GeoNames does, with a population to rank them by, so the pane can bring in
smaller places as the view closes in (fb_nexrad_view's town declutter).

WHAT IS KEPT
------------
Places within REACH_KM of any radar in nexrad_sites (the Level III products
reach 460 km; the pane's widest window is 300 km by up to 2.5 wide), with
their name, position and population. Nothing else. Fetched ONCE, here, and
the result (catalogs/nexrad_towns.npz) is committed, like bsc5.npz: a
gazetteer has no valid time, and the pane must work with no route out.

    .venv-1/bin/python scripts/bake_nexrad_towns.py [cities1000.zip]
"""
import io
import math
import os
import sys
import urllib.request
import zipfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from nexrad_sites import SITES                            # noqa: E402

URL = "https://download.geonames.org/export/dump/cities1000.zip"
OUT = os.path.join(ROOT, "catalogs", "nexrad_towns.npz")
REACH_KM = 800.0
# P (populated place) only; PPLX is a section of a city, PPLH historical,
# PPLQ abandoned, PPLW destroyed -- none of them a town to label.
DROP_CODES = {"PPLX", "PPLH", "PPLQ", "PPLW", "PPLCH"}


def _near_a_radar(lat, lon, sites):
    for slat, slon, coslat in sites:
        dlat = (lat - slat) * 111.2
        if abs(dlat) > REACH_KM:
            continue
        dlon = (lon - slon) * 111.2 * coslat
        if dlat * dlat + dlon * dlon <= REACH_KM * REACH_KM:
            return True
    return False


def main(argv):
    if len(argv) > 1:
        with open(argv[1], "rb") as f:
            blob = f.read()
    else:
        with urllib.request.urlopen(URL, timeout=120) as r:
            blob = r.read()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        text = z.read("cities1000.txt").decode("utf-8")
    sites = [(lat, lon, math.cos(math.radians(lat)))
             for _n, _s, lat, lon in SITES.values()]
    names, lats, lons, pops = [], [], [], []
    for line in text.splitlines():
        c = line.split("\t")
        if len(c) < 15 or c[6] != "P" or c[7] in DROP_CODES:
            continue
        try:
            lat, lon, pop = float(c[4]), float(c[5]), int(c[14] or 0)
        except ValueError:
            continue
        if pop < 1000 or not _near_a_radar(lat, lon, sites):
            continue
        names.append(c[1])
        lats.append(lat)
        lons.append(lon)
        pops.append(pop)
    order = np.argsort(-np.asarray(pops), kind="stable")
    np.savez_compressed(
        OUT, name=np.asarray(names)[order],
        lat=np.asarray(lats, np.float32)[order],
        lon=np.asarray(lons, np.float32)[order],
        pop=np.asarray(pops, np.int32)[order],
        credit=np.asarray("GeoNames cities1000 (geonames.org), CC BY 4.0"))
    print(f"{len(names)} towns -> {OUT} ({os.path.getsize(OUT) // 1024} KB)")


if __name__ == "__main__":
    main(sys.argv)
