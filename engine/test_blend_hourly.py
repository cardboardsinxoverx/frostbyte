"""The CONUS Blend steps hourly: its GFS base between UCAR's 3-hour steps
comes off NOMADS's hourly files (forecast_maps.GFS_HOURLY).

Evan, 2026-09-28, at a Blend fan lit only on F000, F003, F006...: "i thought
the RRFS would give it one step instead of three steps until 60 hours out".
The RRFS posts every hour; the GFS underneath it, read off UCAR, did not, and
the engine snapped the whole Blend onto the GFS's ladder. Nothing here
fetches: the rules are module globals and a stubbed reader.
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
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import forecast_maps as fm

RUN = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)


@pytest.fixture
def blend(monkeypatch):
    """The engine as `mslp --model gfs --blend` leaves it before a frame."""
    monkeypatch.setattr(fm, "MODEL", "gfs")
    monkeypatch.setattr(fm, "MODEL_DOMAIN", None)
    monkeypatch.setattr(fm, "BLEND", True)
    monkeypatch.setattr(fm, "COMMAND", "mslp")
    monkeypatch.setattr(fm, "_TIER_DEPTH", 0)
    monkeypatch.setattr(fm, "GFS_HOURLY_ON", False)
    monkeypatch.setattr(fm, "RUN_DT", RUN)
    return fm


def test_the_blend_keeps_the_rrfs_hours_the_gfs_skips(blend):
    assert [h for h in range(0, 8) if fm._gfs_hourly_hour(h)] == [1, 2, 4, 5, 7]
    assert fm._preflight_hours(list(range(0, 7)), "mslp") == list(range(0, 7))
    # ...only as far as the tier goes: past F060 there is nothing to keep
    # step with, and the Blend stops there anyway
    assert not fm._gfs_hourly_hour(61)


def test_a_plain_gfs_and_the_ucar_only_products_keep_ucars_steps(blend,
                                                                 monkeypatch):
    monkeypatch.setattr(fm, "COMMAND", "sn24")
    assert not any(fm._gfs_hourly_hour(h) for h in range(1, 61))
    assert fm._preflight_hours([0, 1, 2, 3], "sn24") == [0, 3]
    monkeypatch.setattr(fm, "COMMAND", "mslp")
    monkeypatch.setattr(fm, "BLEND", False)
    assert not any(fm._gfs_hourly_hour(h) for h in range(1, 61))
    assert fm._preflight_hours([0, 1, 2, 3], "mslp") == [0, 3]


def test_the_hourly_road_is_the_same_gfs_down_another_road(blend,
                                                           monkeypatch):
    """Same model, same cycle, same name on the chart; only the files and
    the cache key change."""
    ucar = fm._md()
    assert ucar["kind"] == "thredds" and fm._model_tag() == "gfs"
    monkeypatch.setattr(fm, "GFS_HOURLY_ON", True)
    hourly = fm._md()
    assert hourly["kind"] == "nomads_filter" and hourly.get("idx")
    assert hourly["label"] == ucar["label"]
    assert fm._model_tag() == "gfs.1h"
    # the tier, swapped in over the same frame, is still the RRFS
    monkeypatch.setattr(fm, "MODEL", "rrfs")
    assert fm._md()["label"] == fm.MODELS["rrfs"]["label"]
    assert fm._model_tag() == "rrfs"


def test_the_base_and_the_tier_never_answer_for_each_other(blend,
                                                          monkeypatch):
    """Both now read the NOMADS road at the same hour of one frame; its
    in-process cache was keyed by the hour alone."""
    monkeypatch.setattr(fm, "_N3K_CACHE", {})
    monkeypatch.setattr(fm, "GFS_HOURLY_ON", True)
    grid = np.zeros((2, 2))

    def read(_params, _names, fhr=None, what=""):
        return (np.full((2, 2), 1.0 if fm.MODEL == "gfs" else 2.0),
                grid, grid)

    monkeypatch.setattr(fm, "_nam3k_field", read)
    base = fm._nam3k_cum("total", 7)
    monkeypatch.setattr(fm, "MODEL", "rrfs")
    tier = fm._nam3k_cum("total", 7)
    assert float(base[0][0, 0]) == 1.0 and float(tier[0][0, 0]) == 2.0


def test_a_convective_window_on_the_hourly_road_reads_acpcp(blend,
                                                           monkeypatch):
    monkeypatch.setattr(fm, "_N3K_CACHE", {})
    monkeypatch.setattr(fm, "GFS_HOURLY_ON", True)
    asked = []
    grid = np.zeros((2, 2))

    def read(params, _names, fhr=None, what=""):
        asked.append(sorted(k for k in params if k.startswith("var_")))
        return np.ones((2, 2)), grid, grid

    monkeypatch.setattr(fm, "_nam3k_field", read)
    fm._nam3k_cum("conv", 7)
    fm._nam3k_cum("total", 7)
    assert asked == [["var_ACPCP"], ["var_APCP"]]


def test_a_blended_frame_names_both_runs(blend, monkeypatch):
    valid = RUN + timedelta(hours=7)
    monkeypatch.setattr(fm, "VALID_DT", valid)
    monkeypatch.setattr(fm, "blend_label", lambda: "RRFS 3 km/GFS 0.25°")
    monkeypatch.setitem(fm._tier_run_cache, ("rrfs", valid), (RUN, 7))
    assert fm._run_stamp_text() == "RRFS/GFS INIT 12Z"
    monkeypatch.setitem(fm._tier_run_cache, ("rrfs", valid),
                        (RUN + timedelta(hours=6), 1))
    assert fm._run_stamp_text() == "RRFS INIT 18Z/GFS INIT 12Z"
    # a frame the tier did not land on is the base, and says so
    monkeypatch.setattr(fm, "blend_label", lambda: None)
    assert fm._run_stamp_text() == "GFS INIT 12Z"


def test_the_index_reader_takes_the_whole_column_by_either_name(blend,
                                                               monkeypatch):
    """The GFS's hourly file posts PWAT at 'entire atmosphere (considered as
    a single layer)' and TCDC at plain 'entire atmosphere'. A request by
    either spelling has to find both, or the Blend's F001 cloud chart asks
    for a record the index never lists."""
    monkeypatch.setattr(fm, "GFS_HOURLY_ON", True)
    rows = [("PWAT", "entire atmosphere (considered as a single layer)",
             0, 10, "1 hour fcst", ""),
            ("TCDC", "entire atmosphere", 10, 10, "1 hour fcst", "")]
    monkeypatch.setattr(fm, "_idx_entries", lambda url: rows)
    ranges = []
    monkeypatch.setattr(fm, "_retry", lambda go, what, **k: (
        ranges.append(go.__defaults__), b"GRIB")[1])
    for lev in ("lev_entire_atmosphere",
                "lev_entire_atmosphere_(considered_as_a_single_layer)"):
        ranges.clear()
        fm._nomads_idx_blob({lev: "on", "var_TCDC": "on", "var_PWAT": "on"},
                            1)
        assert ranges == [(0, 20)], (lev, ranges)
