"""Run an engine command the way a background lane runs it (nice 10, BLAS
pinned to one thread) and stamp every output line with elapsed seconds.

    FROSTBYTE_OUTPUT=/tmp/x FB_LITE=1 FB_PANE=1 \\
      .venv-1/bin/python3 scripts/chart_speed/timed.py \\
      .venv-1/bin/python3 weather_maps.py mslp --sector se --no-roads

The last line is `== wall Ns  cpu Ns  exit N`. WALL AGAINST CPU IS THE FIRST
THING TO LOOK AT: a chart that is 139 s of wall and 29 s of CPU is asleep on a
socket, and a profiler would have sent you optimizing matplotlib.
"""
import os
import resource
import subprocess
import sys
import time

env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
           MKL_NUM_THREADS="1", PYTHONUNBUFFERED="1")
t0 = time.time()
p = subprocess.Popen(["nice", "-n", "10"] + sys.argv[1:],
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                     env=env, text=True, errors="replace")
for line in p.stdout:
    line = line.rstrip()
    if line:
        print(f"{time.time() - t0:6.1f}  {line[:200]}", flush=True)
p.wait()
ru = resource.getrusage(resource.RUSAGE_CHILDREN)
print(f"== wall {time.time() - t0:.1f}s  cpu {ru.ru_utime + ru.ru_stime:.1f}s"
      f"  exit {p.returncode}")
