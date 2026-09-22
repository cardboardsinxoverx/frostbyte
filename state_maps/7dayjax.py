"""Jacksonville, FL 7-day forecast poster.

Thin launcher for the shared city 7-day engine in 7dayrome.py — same renderer
(icons, hourly temp curve, precip bars, moon/UV/AQI extras), pointed at the
Jacksonville preset. The engine module's name starts with a digit, so it is
executed by path rather than imported.
"""
import os
import runpy
import sys

# Forward any extra flags (e.g. --discussion, --card) to the engine —
# replacing argv outright would silently swallow them.
sys.argv = [sys.argv[0], "--city", "jax"] + sys.argv[1:]
runpy.run_path(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "7dayrome.py"),
    run_name="__main__",
)
