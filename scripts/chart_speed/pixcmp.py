"""Compare two rendered charts: whole frame, and below the header band.

    .venv-1/bin/python3 scripts/chart_speed/pixcmp.py a.png b.png

Exits 0 when the maps match. This is how a change that is only supposed to
make a chart FASTER is proved not to have changed it -- render the same
product both ways and compare, rather than looking at the two and deciding
they seem the same.

Render both inside the same minute. The header carries the wall clock at
render time (`1618Z · 1218 EDT`), so a pair that straddles a minute boundary
differs by a few hundred pixels up there and nowhere else; that is the reason
for the second number. Some products move for real reasons too -- an analysis
`mslp` ingests live observations -- so control with a back-to-back pair on the
SAME road before reading anything into a difference.
"""
import sys

import numpy as np
from PIL import Image

HEADER_FRAC = 0.10


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    a = np.asarray(Image.open(argv[0]).convert("RGB")).astype(np.int16)
    b = np.asarray(Image.open(argv[1]).convert("RGB")).astype(np.int16)
    if a.shape != b.shape:
        print(f"SHAPE DIFFERS {a.shape} vs {b.shape}")
        return 1
    cut = int(a.shape[0] * HEADER_FRAC)
    worst = 0
    for label, (x, y) in (("whole frame", (a, b)),
                          ("below header", (a[cut:], b[cut:]))):
        d = np.abs(x - y).max(axis=2)
        n = int((d > 0).sum())
        print(f"  {label:14s} {n:>9,} of {d.size:,} px differ"
              f"   max channel delta {int(d.max())}")
        if label == "below header":
            worst = n
    return 0 if worst == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
