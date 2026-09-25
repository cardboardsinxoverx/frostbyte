"""Cold inputs fetched side by side (weather_maps._prefetch_*).

The first surface chart of an hour asked for the RAP, the RTMA, the GFS
fringe and the RRFS one after another. Threads are out (netCDF and GRIB
parsing are not thread-safe), so each is fetched by a FORKED child that leaves
its reply in the disk cache; the parent joins the child at the top of the same
fetcher and reads it from there.

Real forks, no network: the "fetchers" here write a file.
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
import os
import time

import pytest

import fb_fcst_cache
import fb_ncss_cache as nc
import weather_maps as wm

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"),
                                reason="no fork on this platform")


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", True)
    monkeypatch.setattr(wm, "ANALYSIS_DT", None)
    monkeypatch.setattr(wm, "FORECAST_HOUR", 0)
    monkeypatch.setattr(wm, "_PREFETCH_KIDS", {})
    monkeypatch.delenv("FB_PARALLEL_FETCH", raising=False)
    return tmp_path


def _writer(path, text="done", wait=0.0, result=1):
    def fetch(*_a):
        time.sleep(wait)
        with open(path, "w") as f:
            f.write(f"{text} pid={os.getpid()}")
        return result
    return fetch


def test_a_child_fetches_while_the_parent_carries_on(scratch):
    out = scratch / "rtma.txt"
    t0 = time.time()
    started = wm._prefetch_start(
        [("rtma_sfc", "box", _writer(out, wait=0.4), ())])
    assert started == ["rtma_sfc"]
    assert time.time() - t0 < 0.3, "starting a child waited for it"
    assert not out.exists()                   # the parent is free meanwhile
    wm._prefetch_join("rtma_sfc")
    assert out.exists()
    assert f"pid={os.getpid()}" not in out.read_text()   # another process did it
    assert wm._PREFETCH_KIDS == {}


def test_what_was_fetched_this_hour_is_not_forked_again(scratch):
    """A warm chart must not wait on a child re-reading what it could read
    itself in 50 ms: a child that finishes leaves a hint for the hour."""
    out = scratch / "a.txt"
    assert wm._prefetch_start([("gfs_sfc", "box", _writer(out), ())])
    wm._prefetch_join("gfs_sfc")
    assert wm._prefetch_start([("gfs_sfc", "box", _writer(out), ())]) == []
    # ...another box is another job
    assert wm._prefetch_start(
        [("gfs_sfc", "other box", _writer(out), ())]) == ["gfs_sfc"]
    wm._prefetch_join("gfs_sfc")


def test_a_fetch_that_failed_leaves_no_hint(scratch):
    out = scratch / "b.txt"
    assert wm._prefetch_start([("rrfs_sfc", "conus",
                                _writer(out, result=None), ())])
    wm._prefetch_join("rrfs_sfc")
    assert out.exists()
    assert wm._prefetch_start([("rrfs_sfc", "conus", _writer(out), ())]) \
        == ["rrfs_sfc"], "a failed fetch was remembered as done"
    wm._prefetch_join("rrfs_sfc")


def test_the_child_joins_nobody(scratch):
    """The child runs the REAL fetcher, whose first line is a join on its own
    name. With the parent's registry still in hand it would wait on itself."""
    out = scratch / "c.txt"

    def fetch():
        wm._prefetch_join("rtma_sfc")         # as fetch_rtma_sfc does
        out.write_text("through")
        return 1

    wm._prefetch_start([("rtma_sfc", "box", fetch, ())])
    t0 = time.time()
    wm._prefetch_join("rtma_sfc")
    assert out.read_text() == "through" and time.time() - t0 < 5.0


def test_a_child_that_never_finishes_is_killed_not_awaited(scratch,
                                                           monkeypatch):
    monkeypatch.setattr(wm, "_PREFETCH_JOIN_S", 0.5)
    wm._prefetch_start([("rtma_sfc", "box",
                         _writer(scratch / "never.txt", wait=60.0), ())])
    pid = wm._PREFETCH_KIDS["rtma_sfc"]
    t0 = time.time()
    wm._prefetch_join("rtma_sfc")
    assert time.time() - t0 < 3.0
    with pytest.raises(OSError):
        os.kill(pid, 0)                       # gone, and reaped
    assert not (scratch / "never.txt").exists()


def test_joining_nothing_is_nothing(scratch):
    t0 = time.time()
    wm._prefetch_join("rtma_sfc")
    assert time.time() - t0 < 0.05


@pytest.mark.parametrize("how", ["switch", "archive", "forecast", "no cache"])
def test_where_it_does_not_apply_nothing_is_forked(scratch, monkeypatch, how):
    if how == "switch":
        monkeypatch.setenv("FB_PARALLEL_FETCH", "0")
    elif how == "archive":                    # the Best series is not kept
        from datetime import datetime, timezone
        monkeypatch.setattr(wm, "ANALYSIS_DT",
                            datetime(2026, 9, 19, 12, tzinfo=timezone.utc))
    elif how == "forecast":                   # forecast_maps' frames
        monkeypatch.setattr(wm, "FORECAST_HOUR", 6)
    else:                                     # nothing for a child to leave
        monkeypatch.setattr(nc, "FORCE_IN_TESTS", False)
    out = scratch / "d.txt"
    assert wm._prefetch_start([("rtma_sfc", "box", _writer(out), ())]) == []
    time.sleep(0.2)
    assert not out.exists() and wm._PREFETCH_KIDS == {}


def test_patched_fetchers_are_somebody_elses(scratch, monkeypatch):
    """forecast_maps and the adapters replace these names with their own
    model's fetch; forking the CONUS analysis's inputs for them would fetch
    data the chart is not drawn from."""
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda extent: None)
    assert wm._prefetch_surface_inputs([-97.25, -76.5, 24.25, 38.5]) == []
    assert wm._PREFETCH_KIDS == {}


def test_the_surface_pipeline_asks_for_its_three_inputs(scratch, monkeypatch):
    asked = []
    monkeypatch.setattr(wm, "_prefetch_start",
                        lambda jobs: asked.extend(jobs) or [j[0] for j in jobs])
    monkeypatch.setattr(wm, "_RRFS_BLEND", True)
    ext = [-97.25, -76.5, 24.25, 38.5]
    assert wm._prefetch_surface_inputs(ext) == ["rtma_sfc", "gfs_sfc",
                                                "rrfs_sfc"]
    names = {j[0]: j for j in asked}
    assert names["rtma_sfc"][2] is wm.fetch_rtma_sfc
    assert names["gfs_sfc"][2] is wm.fetch_gfs_sfc
    assert names["rrfs_sfc"][2] is wm.fetch_rrfs_conus_sfc
    # the RTMA and the fringe are cut to the box; the RRFS is the whole domain
    assert names["rtma_sfc"][1] == names["gfs_sfc"][1] != names["rrfs_sfc"][1]
    del asked[:]
    assert wm._prefetch_surface_inputs(ext, gfs=False) == ["rtma_sfc",
                                                           "rrfs_sfc"]
