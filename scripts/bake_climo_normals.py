#!/usr/bin/env python3
"""The 1991-2020 normals the anomaly charts subtract, baked to ship.

fb_climo fetches one level of the NCEP/NCAR Reanalysis daily long-term means
from NOAA PSL once and keeps it in the cache. That is a fine road for a level
nobody asked for in advance, and a poor one for the two the app draws every
day: it makes a number that was settled in 2021 depend on a server's
afternoon. On 2026-09-20 every psl.noaa.gov/thredds path answered 503 for
hours and both anomaly products -- the globe, the chart and the forecast fan
-- went down with it.

So the levels the products name are baked here and carried in catalogs/, the
way the naked-eye star catalog is (scripts/bake_star_catalog.py): git
archive sweeps them into the .deb and the .exe, so a fresh install has its
normals before it has a network. Any other level still comes down the wire,
once, exactly as before.

Output: catalogs/ncep_ltm9120_<var>_<level>.npz

    lat     float64 (73,)           north first, 90 .. -90
    lon     float64 (144,)          0 .. 357.5
    q       int16   (365, 73, 144)  the daily long-term mean, quantized
    scale   float64                 ltm = q * scale + offset
    offset  float64

QUANTIZED, because the float32 PSL sends is 15 MB a level for a precision
that is imaginary: a 30-year mean of a 2.5 degree reanalysis is not known to
a hundredth of a meter. A tenth of a meter -- a hundredth of a degree for
temperature -- is finer than the number means and costs half the bytes.
fb_climo._read undoes it on the way in, and reads either layout, so a cache
written by the old fetch still loads.

Usage:
    python scripts/bake_climo_normals.py             # cache first, then PSL
    python scripts/bake_climo_normals.py --refetch   # past both, to PSL
"""

import argparse
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _HERE)

import fb_climo                                                # noqa: E402

OUT = os.path.join(_HERE, "catalogs")

# What the products ask for, and the quantum each is baked to. This is the
# whole list: hgtanom500 and tanom850 are the only anomalies FrostByte draws
# (weather_maps, forecast_maps and fb_meso_global all name those two), and a
# level that is not here is not worth 6 MB in the installer.
LEVELS = [("hgt", 500, 0.1),          # meters
          ("air", 850, 0.01)]         # kelvin


def bake(var, level_hpa, step, refetch=False):
    """One level packed into catalogs/. True when it landed."""
    got = (fb_climo._fetch(var, level_hpa) if refetch
           else fb_climo._load(var, level_hpa))
    if got is None:
        print(f"  {var} {level_hpa} mb: nothing to bake — NOAA PSL is "
              f"unreachable and the cache is empty")
        return False

    ltm = np.asarray(got["ltm"], dtype="float64")
    offset = float(ltm.mean())
    q = np.round((ltm - offset) / step)
    if q.min() < -32768 or q.max() > 32767:
        # A level whose annual swing is wider than int16 at this quantum
        # (none of the two are, but a hand-baked level might be): widen the
        # step rather than wrap the counts silently.
        step = float(np.abs(ltm - offset).max()) / 32000.0
        q = np.round((ltm - offset) / step)
    q = q.astype("int16")
    err = float(np.abs(q.astype("float64") * step + offset - ltm).max())

    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, fb_climo._stem(var, level_hpa))
    tmp = path + ".part.npz"
    np.savez_compressed(tmp, lat=got["lat"], lon=got["lon"], q=q,
                        scale=np.float64(step), offset=np.float64(offset))
    os.replace(tmp, path)
    print(f"  {os.path.relpath(path, _HERE)}  "
          f"{os.path.getsize(path) / 1e6:.1f} MB  "
          f"(worst round trip {err:.3g} {'m' if var == 'hgt' else 'K'})")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--refetch", action="store_true",
                    help="go straight to NOAA PSL, past the cache and past "
                         "any copy already baked")
    args = ap.parse_args()

    print(f"Baking the 1991-2020 normals into {os.path.relpath(OUT, _HERE)}/")
    ok = [bake(var, lev, step, refetch=args.refetch)
          for var, lev, step in LEVELS]
    if not all(ok):
        return 1
    print("Done. Commit them: they are what ships.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
