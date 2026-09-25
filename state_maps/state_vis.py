#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""State surface visibility / flight category map -- the fog chart.

The state sibling of the CONUS `vis` chart in weather_maps.py: the same
RTMA > HRRR > RAP visibility blend, the same METAR visibility assimilation, and
the same flight-category ladder and palette, reframed on one state.

The implementation is shared with the ceiling chart in state_flightcat.py --
the two differ only in which ladder they draw, and splitting them would mean a
third hand-synced copy of the 24-state table. This module is the visibility
product's name and entry point; the per-state entry points are the thin
ga_vis.py / al_vis.py / ... wrappers.

Run (usually via a wrapper):
    .venv-1/bin/python state_vis.py ga
"""
import os
import sys
import logging

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from state_flightcat import _STATES, generate_state_vis   # noqa: F401

__all__ = ["generate_state_vis", "_STATES"]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    try:
        generate_state_vis(args[0] if args else "ga")
    except KeyboardInterrupt:
        logging.info("Visibility map canceled by user.")
    except SystemExit:
        raise
    except Exception as e:
        logging.error(f"Visibility map failed: {e}", exc_info=True)
        print(f"--- VISIBILITY MAP ERROR: {e} ---")
