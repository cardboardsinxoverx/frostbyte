"""Run an engine script in-process and time each cartopy feature's draw, and
every full-figure draw.

    PYTHONPATH=. FROSTBYTE_OUTPUT=/tmp/x FB_LITE=1 FB_PANE=1 \\
      .venv-1/bin/python3 scripts/chart_speed/feat_time.py \\
      weather_maps.py wind500 --sector se --no-roads

MEASURE THE BASE MAP INSIDE A REAL CHART. A standalone benchmark of the
features blamed the land and ocean fills (4 s each to project); inside the
chart they were 2.4 s together and MetPy's county lines were 6.7 s, because
the cost was cartopy's path cache missing on every draw (2026-09-20).
"""
import collections
import runpy
import sys
import time

import matplotlib
matplotlib.use("Agg")
import cartopy.mpl.feature_artist as fa          # noqa: E402
import matplotlib.figure as mf                   # noqa: E402

feat = collections.defaultdict(lambda: [0, 0.0])
figs = []
_fa_draw, _fig_draw = fa.FeatureArtist.draw, mf.Figure.draw


def fa_draw(self, renderer, *a, **k):
    f = self._feature
    name = (getattr(f, "name", None) or getattr(f, "_name", None)
            or type(f).__name__)
    t = time.perf_counter()
    try:
        return _fa_draw(self, renderer, *a, **k)
    finally:
        rec = feat[f"{name}/{getattr(f, 'scale', '')}"]
        rec[0] += 1
        rec[1] += time.perf_counter() - t


def fig_draw(self, renderer, *a, **k):
    t = time.perf_counter()
    try:
        return _fig_draw(self, renderer, *a, **k)
    finally:
        figs.append(time.perf_counter() - t)


fa.FeatureArtist.draw = fa_draw
mf.Figure.draw = fig_draw
sys.argv = sys.argv[1:]
t0 = time.perf_counter()
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit:
    pass
print(f"TOTAL {time.perf_counter() - t0:.1f}s; figure draws: "
      + ", ".join(f"{d:.2f}s" for d in figs), file=sys.stderr)
for k, (n, s) in sorted(feat.items(), key=lambda kv: -kv[1][1]):
    print(f"  {k:36s} draws={n:3d}  {s:6.2f}s", file=sys.stderr)
