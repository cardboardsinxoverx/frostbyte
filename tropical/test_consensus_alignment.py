"""The consensus cone averages its members at the same VALID time, from the fix.

EP902026, 2026-09-26: the multi-model consensus cone put its first point, the
06Z fix at 11.3N 97.6W, under the label "26/00Z", and the point 12 h later at
10.8N, south of the fix, so the track stepped backward before it moved on.
Evan: "fix the backward track step too".

Two things did it. Every aid counts fhr from its OWN init, and the members
came from mixed cycles (43 of them 00Z runs, 13 of them 06Z interpolated
aids), so "tau 12" averaged positions 6 h apart. And the 00Z runs had
analyzed the vortex near 10N, 1.5 deg south of the fix, so their mean
started south of it. build_consensus_forecast now re-clocks each member to
the fix time and shifts it onto the fix (align_member_to_fix), the way NHC's
interpolator builds its early aids. The three basins each carry their own
copy, so each is checked.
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
import importlib
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

import tropical_core as tc

BASINS = ["tropical_atl", "tropical_epac", "tropical_wpac"]
FIX_LAT, FIX_LON = 11.3, -97.6
FIX_DT = datetime(2026, 9, 26, 6, tzinfo=timezone.utc)


@pytest.fixture(params=BASINS)
def basin(request):
    return importlib.import_module(request.param)


def _truth(t_h):
    """Where the storm really is t_h hours after the 06Z fix: WNW at ~10 kt."""
    t = np.asarray(t_h, dtype=float)
    return FIX_LAT + 0.03 * t, FIX_LON - 0.15 * t


def _member(init, south_bias=0.0, jitter=0.0):
    fhr = np.arange(0.0, 127.0, 6.0)
    off = 6.0 if init == 2026092600 else 0.0   # a 00Z run's fhr 6 is the fix time
    la, lo = _truth(fhr - off)
    return {"fhr": fhr, "lat": la - south_bias + jitter, "lon": lo + jitter,
            "vmax": np.full(fhr.size, 40.0), "mslp": np.full(fhr.size, 1000.0),
            "init": init}


def _ep90_like_members():
    """Most members 00Z runs that analyzed the vortex 1.5 deg south of the fix,
    the rest 06Z interpolated aids already relocated onto it."""
    m = {f"G{i:02d}": _member(2026092600, south_bias=1.5, jitter=0.05 * (i - 3))
         for i in range(7)}
    m.update({f"I{i}": _member(2026092606, jitter=0.03 * (i - 1)) for i in range(3)})
    return m


def test_the_track_leaves_the_fix_forward(basin):
    """The one that went out: the first forecast point must not sit south of
    or behind the fix the line starts at."""
    cf = basin.build_consensus_forecast(_ep90_like_members(), FIX_LAT, FIX_LON, 25.0, 1008.0)
    assert cf["fhr"][0] == 0 and cf["lat"][0] == FIX_LAT and cf["lon"][0] == FIX_LON
    assert cf["lat"][1] > FIX_LAT, "tau 12 stepped south of the fix"
    assert cf["lon"][1] < FIX_LON, "tau 12 stepped east of the fix (backward)"
    assert np.all(np.diff(cf["lon"]) < 0), "the centerline doubles back somewhere"
    want_la, want_lo = _truth(cf["fhr"])
    np.testing.assert_allclose(cf["lat"], want_la, atol=0.15)
    np.testing.assert_allclose(cf["lon"], want_lo, atol=0.15)


def test_tau_zero_is_stamped_with_the_fix_hour(basin):
    """The 06Z fix was labeled 26/00Z: the consensus snapped wall-clock to
    00Z/12Z. Its init is now the cycle its fhr count from."""
    cf = basin.build_consensus_forecast(_ep90_like_members(), FIX_LAT, FIX_LON, 25.0, 1008.0)
    assert cf["init"] == FIX_DT


def test_a_member_on_another_vortex_is_left_out():
    far = _member(2026092600, south_bias=8.0)
    assert tc.align_member_to_fix(far["fhr"], far["lat"], far["lon"], far["init"],
                                  FIX_DT, FIX_LAT, FIX_LON) is None


def test_a_member_that_misses_the_fix_time_keeps_its_positions():
    """Nothing to measure an offset against, so no shift -- only the clock."""
    fhr = np.array([12.0, 24.0, 36.0])
    la, lo = np.array([12.0, 12.5, 13.0]), np.array([-99.0, -100.0, -101.0])
    fh2, la2, lo2 = tc.align_member_to_fix(fhr, la, lo, 2026092606, FIX_DT, FIX_LAT, FIX_LON)
    np.testing.assert_array_equal(fh2, fhr)
    np.testing.assert_array_equal(la2, la)
    np.testing.assert_array_equal(lo2, lo)


def test_radii_from_an_older_cycle_land_on_the_valid_time():
    """A 00Z COAMPS-TC row at tau 42 is valid at the 06Z cone's tau 36."""
    df = pd.DataFrame([
        dict(model="CTCX", date=2026092600, fhr=42, rad=34, rad1=100, rad2=90, rad3=80, rad4=70),
    ])
    got = tc.build_consensus_radii(df, [0, 12, 24, 36, 48], anchor_dt=FIX_DT)
    assert got == {34: {36: [100.0, 90.0, 80.0, 70.0]}}
    assert tc.build_consensus_radii(df, [0, 12, 24, 36, 48]) == {}, \
        "without an anchor tau 42 is no cone hour -- the old behavior"
