#!/usr/bin/env python3
"""Bake the naked-eye star field the sky pages draw behind the constellations.

Source: the Yale Bright Star Catalogue, 5th Revised Edition (Hoffleit &
Warren 1991), as distributed by the Harvard-Smithsonian CDS mirror. It is
the classic naked-eye catalogue -- 9,110 entries, essentially complete to
visual magnitude 6.5, which is what a dark-adapted eye sees under a dark
sky. That completeness limit is why it is the right catalogue for THIS job
and not a bigger one: the page is drawing what you would actually see
standing outside, so a catalogue that stops where the eye stops is a
feature, not a compromise.

WHY THIS IS BAKED AND NOT FETCHED
---------------------------------
Same reason bake_state_lines and bake_fir_outlines exist. A star catalogue
is a fixed asset -- it does not have a valid time and it will not have
changed by tomorrow -- so paying a network round trip for it on every build
would be latency bought with a dependency, and an app that has to draw on a
box with no route to the internet cannot have one. It is fetched ONCE,
here, and the result is committed.

WHAT IS KEPT, AND WHAT IS DROPPED
---------------------------------
Position (J2000), visual magnitude, and the B-V colour index. Nothing else:
the page draws a dot whose size and opacity come from the magnitude and
whose colour comes from B-V, and the other forty columns of the BSC --
proper motions, radial velocities, spectral types, double-star notes -- are
forty columns nobody is going to read off a canvas.

Fourteen of the 9,110 entries carry no position at all (they are novae and
deletions the catalogue keeps as placeholders to preserve HR numbering) and
are skipped. Entries with no B-V get NaN, and the loader colours those from
magnitude the way astro.py's _default_star_color does.

THE NAMED STARS ARE NOT DROPPED HERE. De-duplication against
astro.STAR_DATA happens at PAYLOAD time (fb_space_sky), not at bake time,
because which stars are "named" is astro.py's business and it changes when
someone adds a constellation. Baking the answer in would mean re-baking a
catalogue every time a star got a label.

Output: catalogs/bsc5.npz

    ra   float32  right ascension, HOURS, J2000
    dec  float32  declination, DEGREES, J2000
    mag  float32  visual magnitude
    bv   float32  B-V colour index, NaN where the catalogue has none

Stored J2000 rather than precessed: precession is a function of WHEN the
page is built, and ephem does the whole catalogue in a few milliseconds at
payload time. A file precessed to its bake date would silently rot.

Usage:
    python scripts/bake_star_catalog.py [--mag-limit 6.5] [--source PATH]
"""

import argparse
import gzip
import io
import os
import sys
import urllib.request

import numpy as np

BSC_URL = "http://tdc-www.harvard.edu/catalogs/bsc5.dat.gz"

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(_HERE, "catalogs", "bsc5.npz")

# The BSC5 record layout, from the catalogue's own ReadMe. Byte ranges are
# 1-indexed and inclusive there; these are the Python slices.
_RAH = slice(75, 77)      # right ascension, J2000: hours, minutes, seconds
_RAM = slice(77, 79)
_RAS = slice(79, 83)
_DES = 83                 # declination sign
_DED = slice(84, 86)      # degrees, arcminutes, arcseconds
_DEM = slice(86, 88)
_DES2 = slice(88, 90)
_VMAG = slice(102, 107)
_BV = slice(109, 114)


def fetch(source=None):
    """The catalogue text, from `source` or from the CDS mirror."""
    if source:
        opener = gzip.open if source.endswith(".gz") else open
        with opener(source, "rb") as fh:
            return fh.read().decode("latin-1")
    print(f"fetching {BSC_URL}", file=sys.stderr)
    with urllib.request.urlopen(BSC_URL, timeout=120) as r:
        raw = r.read()
    return gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode("latin-1")


def parse(text, mag_limit=6.5):
    """(ra hours, dec degrees, mag, B-V) for every star with a position.

    Fixed-width, and deliberately parsed by SLICE rather than by split():
    the BSC pads missing values with spaces and several fields run together
    without a separator (the J2000 position is one fifteen-character run),
    so whitespace splitting silently shifts every column after the first
    blank field.
    """
    ra, dec, mag, bv = [], [], [], []
    skipped = 0
    for ln in text.splitlines():
        if len(ln) < 107:
            skipped += 1                  # a nova/deletion placeholder
            continue
        try:
            h = float(ln[_RAH]); m = float(ln[_RAM]); s = float(ln[_RAS])
            sgn = -1.0 if ln[_DES] == "-" else 1.0
            dd = float(ln[_DED]); dm = float(ln[_DEM]); ds = float(ln[_DES2])
            v = float(ln[_VMAG])
        except ValueError:
            skipped += 1                  # ...or one with a blank position
            continue
        if v > mag_limit:
            continue
        try:
            c = float(ln[_BV])
        except ValueError:
            c = np.nan
        ra.append(h + m / 60.0 + s / 3600.0)
        dec.append(sgn * (dd + dm / 60.0 + ds / 3600.0))
        mag.append(v)
        bv.append(c)
    return (np.asarray(ra, dtype="float32"),
            np.asarray(dec, dtype="float32"),
            np.asarray(mag, dtype="float32"),
            np.asarray(bv, dtype="float32"), skipped)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mag-limit", type=float, default=6.5,
                    help="faintest visual magnitude to keep (default 6.5, "
                         "the naked-eye limit the catalogue is complete to)")
    ap.add_argument("--source", help="a local bsc5.dat(.gz) instead of the "
                                     "network fetch")
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()

    ra, dec, mag, bv, skipped = parse(fetch(a.source), a.mag_limit)
    if len(ra) < 5000:
        raise SystemExit(f"only {len(ra)} stars parsed — the record layout "
                         f"looks wrong, refusing to bake")
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    np.savez_compressed(a.out, ra=ra, dec=dec, mag=mag, bv=bv)

    # A CHECK WITH A KNOWN ANSWER. A fixed-width parse that has slipped a
    # column still produces plausible-looking numbers, so the bake asserts
    # against a star whose position everyone knows: Sirius, J2000
    # 06h45m08.9s -16d42'58", V = -1.46.
    i = int(np.argmin(mag))
    ok = (abs(ra[i] - 6.75248) < 1e-3 and abs(dec[i] + 16.7161) < 1e-2
          and abs(mag[i] + 1.46) < 0.01)
    print(f"{len(ra)} stars to mag {a.mag_limit} "
          f"({skipped} positionless entries skipped), "
          f"{np.isnan(bv).sum()} without B-V")
    print(f"brightest: RA {ra[i]:.5f} h  Dec {dec[i]:+.4f}  V {mag[i]:.2f}  "
          f"-> Sirius check {'PASS' if ok else 'FAIL'}")
    if not ok:
        raise SystemExit("the Sirius check failed — the column layout moved")
    print(f"wrote {a.out} ({os.path.getsize(a.out) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
