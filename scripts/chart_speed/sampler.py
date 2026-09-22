"""Run an engine script IN-PROCESS under a 5 ms stack sampler and say where
the wall time went, by the deepest function of OURS on the stack and by leaf.

    PYTHONPATH=. FROSTBYTE_OUTPUT=/tmp/x FB_LITE=1 FB_PANE=1 \\
      .venv-1/bin/python3 scripts/chart_speed/sampler.py \\
      weather_maps.py wind500 --sector se --no-roads

SAMPLE_AFTER=8 skips the first 8 s (to see only the WARM frames of a
sequential --animate run; set FROSTBYTE_FRAME_WORKERS=1 for that).

Why not cProfile: it more than doubles a chart's run time, and its
attribution around matplotlib's text metrics came out recursive and wrong
here (2026-09-20). This costs nothing and network waits show up as what they
are (ssl.py:read under the fetcher that is waiting).
"""
import collections
import os
import runpy
import sys
import threading
import time

main_id = threading.main_thread().ident
ours = collections.Counter()
leaf = collections.Counter()
stop = False


def sample():
    time.sleep(float(os.environ.get("SAMPLE_AFTER", "0")))
    while not stop:
        f = sys._current_frames().get(main_id)
        deepest, leafname = None, None
        while f is not None:
            fn = f.f_code.co_filename
            if leafname is None:
                leafname = f"{os.path.basename(fn)}:{f.f_code.co_name}"
            if (deepest is None and "site-packages" not in fn
                    and "/usr/lib" not in fn and "sampler.py" not in fn
                    and not fn.startswith("<")):
                deepest = f"{os.path.basename(fn)}:{f.f_code.co_name}"
            f = f.f_back
        ours[deepest] += 1
        leaf[leafname] += 1
        time.sleep(0.005)


threading.Thread(target=sample, daemon=True).start()
sys.argv = sys.argv[1:]
t0 = time.perf_counter()
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit:
    pass
stop = True
total = time.perf_counter() - t0
n = sum(ours.values()) or 1
print(f"TOTAL {total:.1f}s, {n} samples", file=sys.stderr)
print("-- by deepest function of ours", file=sys.stderr)
for k, v in ours.most_common(22):
    print(f"  {v / n * total:6.2f}s  {k}", file=sys.stderr)
print("-- by leaf", file=sys.stderr)
for k, v in leaf.most_common(18):
    print(f"  {v / n * total:6.2f}s  {k}", file=sys.stderr)
