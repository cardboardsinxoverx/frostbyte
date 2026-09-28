"""What a launch opens on (fb_globe_overlays.PREWARM_BOOT_FRESH_S, 2026-09-28).

The splash holds for the world base -- level 1, eighteen tiles -- and the warm
judged it by the rota's thirty-minute clock, so every relaunch more than half
an hour after the last warm rebuilt most of the base under the splash (119 s
of a 231 s launch). A launch now opens on a base whose every tile STANDS and
is younger than the launch horizon, judged against the newest world on disk
so the answer takes no network, and the warm refreshes it behind the window.
A base past the horizon, a missing tile, or nothing cached still waits.

The synthetic birds are test_satrad_globe's (_FakeSM), borrowed rather than
copied.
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
import glob
import os
import sys
from datetime import datetime, timedelta
from unittest import mock

import pytest

import fb_globe_overlays as GO                                 # noqa: E402
from test_satrad_globe import _FakeSM                          # noqa: E402

T0 = datetime(2026, 9, 28, 12, 0)


@pytest.fixture
def warmed(monkeypatch, tmp_path):
    """A cache holding a whole level-1 base built at T0, and a clock the test
    can move."""
    monkeypatch.setitem(sys.modules, "sector_map", _FakeSM())
    at = [T0]
    monkeypatch.setattr(GO, "_loop_anchor", lambda: at[0])
    GO.prewarm(levels=1, cache_dir=str(tmp_path))
    assert glob.glob(os.path.join(str(tmp_path), "tile_*_1_*.json")), \
        "the first warm built no base to open on"
    return at, tmp_path


def _launch(cache_dir):
    """The splash's warm: what it says, in order, and when it first built."""
    said, built_before = [], []
    real = GO._imagery_mosaic
    calls = []

    def _spy(extent, ppd, **kw):
        calls.append(1)
        return real(extent, ppd, **kw)

    def _level(z, built):
        said.append(("level", z, built))
        built_before.append(len(calls))

    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        GO.prewarm(levels=1, cache_dir=str(cache_dir),
                   boot_fresh=GO.PREWARM_BOOT_FRESH_S,
                   level_done=_level,
                   base_ok=lambda age: said.append(("ok", round(age / 60.0))))
    return said, built_before, len(calls)


def test_a_whole_recent_base_opens_at_once_and_is_refreshed_behind(warmed):
    at, cache = warmed
    at[0] = T0 + timedelta(minutes=60)          # past the rota's 30 min
    said, built_before, calls = _launch(cache)
    assert said[0] == ("ok", 60) and said[1] == ("level", 1, 0), said
    assert built_before[0] == 0, "the splash was held until something built"
    assert calls > 0, "the stale base was not refreshed behind the window"
    assert said[-1][0] == "level" and said[-1][2] > 0


def test_a_base_past_the_launch_horizon_still_waits(warmed):
    at, cache = warmed
    at[0] = T0 + timedelta(seconds=2 * GO.PREWARM_BOOT_FRESH_S + 600)
    said, built_before, _calls = _launch(cache)
    assert ("level", 1, 0) not in said and not [s for s in said if s[0] == "ok"]
    assert built_before and built_before[0] > 0


def test_a_missing_tile_still_waits(warmed):
    at, cache = warmed
    at[0] = T0 + timedelta(minutes=10)
    victim = sorted(glob.glob(os.path.join(str(cache), "tile_*_1_*.json")))[0]
    for f in glob.glob(victim[:-len(".json")] + "*"):
        os.remove(f)
    said, _b, _c = _launch(cache)
    assert not [s for s in said if s[0] == "ok"], "opened on a base with a hole"


def test_a_first_launch_with_nothing_cached_waits(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "sector_map", _FakeSM())
    monkeypatch.setattr(GO, "_loop_anchor", lambda: T0)
    said, built_before, _c = _launch(tmp_path)
    assert not [s for s in said if s[0] == "ok"]
    assert built_before and built_before[0] > 0
