"""The profile stack and CAPE layers ask THREDDS for a run's OWN hour.

At 10:15Z on 2026-09-28 the RAP 09Z file did not hold 09Z yet ("Requested time
... does not intersect actual time range 2026-09-28T10:00:00Z - ..."), and the
supercell and significant-tornado composites stopped on it. The fetch now
takes the first hour the file does hold.

_get_run_hour is lifted out of weather_maps.py by name (with the pattern it
reads) rather than importing the engine: the helper needs re, datetime and
logging, and nothing else.
"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import ast
import logging
import os
import re
from datetime import datetime

import pytest

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weather_maps.py")


def _lift(*names):
    tree = ast.parse(open(_SRC, encoding="utf-8").read())
    keep = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name in names)
            or (isinstance(n, ast.Assign)
                and any(getattr(t, "id", None) in names for t in n.targets))]
    ns = {"re": re, "datetime": datetime, "logging": logging}
    exec(compile(ast.Module(body=keep, type_ignores=[]), _SRC, "exec"), ns)
    return ns


NS = _lift("_NCSS_RANGE", "_get_run_hour")
RAP09 = "RR_CONUS_13km_20260928_0900.grib2"
REFUSAL = ("Error accessing https://thredds.ucar.edu/thredds/ncss/grid/grib/"
           "NCEP/RAP/CONUS_13km/RR_CONUS_13km_20260928_0900.grib2?var=...\n"
           "Server Error ( 400: Requested time 2026-09-28T09:00:00Z does not "
           "intersect actual time range 2026-09-28T10:00:00Z - "
           "2026-09-29T06:00:00Z)")


class _Query:
    def __init__(self):
        self.times = []

    def time(self, t):
        self.times.append(t)


class _Ncss:
    def __init__(self, holds=None, error=REFUSAL):
        self.holds, self.error = holds, error

    def get_data(self, q):
        asked = q.times[-1] if q.times else None
        if self.holds is not None and asked not in self.holds:
            raise RuntimeError(self.error)
        return {"at": asked}


def test_the_runs_own_hour_when_the_file_holds_it():
    q = _Query()
    got = NS["_get_run_hour"](_Ncss(), q, RAP09)
    assert got == {"at": datetime(2026, 9, 28, 9)} and len(q.times) == 1


def test_the_first_hour_the_file_holds_when_its_own_is_not_in_yet():
    q = _Query()
    ncss = _Ncss(holds={datetime(2026, 9, 28, 10)})
    got = NS["_get_run_hour"](ncss, q, RAP09)
    assert got == {"at": datetime(2026, 9, 28, 10)}
    assert q.times == [datetime(2026, 9, 28, 9), datetime(2026, 9, 28, 10)]


def test_any_other_refusal_is_still_raised():
    ncss = _Ncss(holds=set(), error="Server Error ( 500: internal )")
    with pytest.raises(RuntimeError, match="500"):
        NS["_get_run_hour"](ncss, _Query(), RAP09)


def test_a_name_with_no_run_asks_with_no_time():
    q = _Query()
    assert NS["_get_run_hour"](_Ncss(), q, "Best RAP Time Series") == {"at": None}
    assert q.times == []
