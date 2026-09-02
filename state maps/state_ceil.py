#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""State cloud ceiling / flight category map.

The state sibling of the CONUS `ceil` chart in weather_maps.py: the same
RTMA > HRRR > GFS ceiling blend, the same METAR ceilometer assimilation, and
the same flight-category ladder and palette, reframed on one state.

The implementation is shared with the visibility chart in state_flightcat.py.
This module is the ceiling product's name and entry point; the per-state entry
points are the thin ga_ceil.py / al_ceil.py / ... wrappers.

Like its visibility twin it leads with an RTMA analysis rather than a model
diagnostic -- RTMA's ceiling rides the NOMADS grib filter instead of the UCAR
relay, which is the only reason it looks absent at first glance.

Run (usually via a wrapper):
    .venv-1/bin/python state_ceil.py ga
"""
import os
import sys
import logging

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from state_flightcat import _STATES, generate_state_ceil   # noqa: F401

__all__ = ["generate_state_ceil", "_STATES"]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    try:
        generate_state_ceil(args[0] if args else "ga")
    except KeyboardInterrupt:
        logging.info("Ceiling map canceled by user.")
    except SystemExit:
        raise
    except Exception as e:
        logging.error(f"Ceiling map failed: {e}", exc_info=True)
        print(f"--- CEILING MAP ERROR: {e} ---")
