"""The recon close-in picks the RIGHT half hour.

tc_recon.plot_recon_closeup draws the aircraft's last CLOSEUP_MINUTES of obs.
Which obs those are is the whole product: a live flight ends at the newest ob,
a flight that has left station ends at its last on-station ob (the final pass,
not the descent into base), and a ground check has nothing to close in on.
Synthetic missions, no network, no rendering."""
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
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for d in (_ROOT, _HERE):
    if d not in sys.path:
        sys.path.insert(0, d)

import tc_recon  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 9, 22, 18, 0, tzinfo=UTC)


def _ob(t, lat, lon, p_sfc=990.0, pos_q=False, p_stat=700.0):
    return {"t": t, "lat": lat, "lon": lon, "p_stat": p_stat, "ght": 3000.0,
            "p_sfc": p_sfc, "d_val": np.nan, "temp": 10.0, "dewp": 5.0,
            "wdir": 90.0, "wspd": 80.0, "peak": 85.0, "sfmr": np.nan,
            "rain": np.nan, "pos_q": pos_q}


def _mission(obs, vdms=(), drops=()):
    mi = tc_recon.Mission("epac", "NOAA3", "WA17E", "POLO")
    mi._by_time = {ob["t"]: ob for ob in obs}
    mi.finalize()
    mi.vdms = list(vdms)
    mi.drops = list(drops)
    return mi


def _leg(t_start, n, lat0, lon0, dlat, dlon, **kw):
    """n obs at 30 s spacing along a straight leg."""
    return [_ob(t_start + timedelta(seconds=30 * i), lat0 + dlat * i,
                lon0 + dlon * i, **kw) for i in range(n)]


def test_a_live_flight_closes_in_on_its_newest_half_hour():
    obs = _leg(T0, 240, 14.0, -101.0, 0.01, 0.0)        # 2 h northbound
    mi = _mission(obs)
    win = tc_recon._closeup_window(mi, minutes=30)
    assert "idx" in win and not win["left_station"]
    times = [obs[i]["t"] for i in win["idx"]]
    assert times[-1] == obs[-1]["t"]
    assert times[0] >= obs[-1]["t"] - timedelta(minutes=30)
    assert len(win["idx"]) == 61                      # 30 min of 30-s obs, inclusive


def test_a_flight_that_left_station_ends_at_its_last_pass():
    # Pattern: 90 min working a box around 14.5N 101.5W (sondes + a fix mark
    # the work), then a 90-min transit north-east to base.
    work = _leg(T0, 180, 14.0, -102.0, 0.006, 0.006)
    transit = _leg(work[-1]["t"] + timedelta(seconds=30), 180,
                   work[-1]["lat"], work[-1]["lon"], 0.03, 0.03)
    drops = [{"lat": 14.2, "lon": -101.8, "time": T0 + timedelta(minutes=20),
              "ob": 1, "callsign": "NOAA3", "mission": "WA17E"},
             {"lat": 14.9, "lon": -101.1, "time": T0 + timedelta(minutes=70),
              "ob": 2, "callsign": "NOAA3", "mission": "WA17E"}]
    vdms = [{"lat": 14.5, "lon": -101.5, "t": T0 + timedelta(minutes=45),
             "mslp": 950, "callsign": "NOAA3", "mission": "WA17E"}]
    mi = _mission(work + transit, vdms=vdms, drops=drops)
    win = tc_recon._closeup_window(mi, minutes=30)
    assert "idx" in win and win["left_station"]
    t_end = mi.obs[int(win["idx"][-1])]["t"]
    # The window ends where the pattern ended, not at the last transit ob.
    assert t_end < transit[-1]["t"] - timedelta(minutes=60)
    assert t_end >= work[-1]["t"] - timedelta(minutes=15)


def test_a_ground_check_has_nothing_to_close_in_on():
    obs = [_ob(T0 + timedelta(seconds=30 * i), 19.72, -156.04, p_sfc=1012.0,
               p_stat=1010.0) for i in range(80)]
    win = tc_recon._closeup_window(_mission(obs), minutes=30)
    assert "why" in win and "ground check" in win["why"]


def test_position_flagged_obs_are_left_out():
    obs = _leg(T0, 100, 14.0, -101.0, 0.01, 0.0)
    for ob in obs[-5:]:
        ob["pos_q"] = True
    mi = _mission(obs)
    win = tc_recon._closeup_window(mi, minutes=30)
    assert int(win["idx"][-1]) == len(obs) - 6


def test_the_frame_hugs_the_window_and_stays_near_square():
    lats = np.linspace(14.0, 15.2, 61)                  # a north-south leg
    lons = np.full(61, -101.5)
    ext, lon_u, ref = tc_recon._closeup_extent(lats, lons)
    x0, x1, y0, y1 = ext
    assert y0 < 14.0 and y1 > 15.2                      # padded past the obs
    asp = (x1 - x0) / (y1 - y0)
    assert 0.75 - 1e-9 <= asp <= 1.25 + 1e-9
    # A plane that barely moved still gets a readable window.
    ext2, _, _ = tc_recon._closeup_extent(np.full(5, 14.0), np.full(5, -101.0))
    assert (ext2[1] - ext2[0]) >= tc_recon.CLOSEUP_FLOOR_DEG - 1e-9
    assert (ext2[3] - ext2[2]) >= tc_recon.CLOSEUP_FLOOR_DEG - 1e-9


def test_the_frame_unwraps_across_the_antimeridian():
    lats = np.linspace(14.0, 14.5, 21)
    lons = np.concatenate([np.linspace(179.8, 180.0, 11),
                           np.linspace(-180.0, -179.8, 10)])
    ext, lon_u, ref = tc_recon._closeup_extent(lats, lons)
    assert (ext[1] - ext[0]) < 1.0, "a 0.4-degree hop must not become a 360-degree frame"
    assert float(np.ptp(lon_u)) < 1.0


def test_bearing_and_range_helpers():
    assert tc_recon._bearing_deg(14.0, -101.0, 15.0, -101.0) == pytest.approx(0.0, abs=0.01)
    assert tc_recon._bearing_deg(14.0, -101.0, 14.0, -100.0) == pytest.approx(90.0, abs=0.5)
    assert tc_recon._gc_nmi(14.0, -101.0, 15.0, -101.0) == pytest.approx(60.0, abs=0.2)


def test_the_close_in_is_a_product_and_the_rota_builds_it():
    """'closeup' stands alone, 'live' bundles it with the map and series for
    the auto-build, and 'all' still means everything."""
    import fb_trop_auto
    src = open(fb_trop_auto.__file__, encoding="utf-8").read()
    assert '"--product", "live"' in src
    ap_src = open(tc_recon.__file__, encoding="utf-8").read()
    assert '"closeup", "live"' in ap_src
    made = []

    class _Args:
        product = "live"; outdir = "/nonexistent"; max_drops = 0
        full_track = False; closeup_minutes = 30

    import types
    mi = types.SimpleNamespace(stats=lambda: {"n": 0})
    saved = (tc_recon.plot_recon_map, tc_recon.plot_recon_timeseries,
             tc_recon.plot_recon_closeup, tc_recon.plot_recon_drops,
             tc_recon.plot_recon_dropsheet)
    try:
        tc_recon.plot_recon_map = lambda *a, **k: made.append("map") or "map.png"
        tc_recon.plot_recon_timeseries = lambda *a, **k: made.append("ts") or "ts.png"
        tc_recon.plot_recon_closeup = lambda *a, **k: made.append("closeup") or "cu.png"
        tc_recon.plot_recon_drops = lambda *a, **k: made.append("drops") or []
        tc_recon.plot_recon_dropsheet = lambda *a, **k: made.append("sheet") or None
        paths, why = tc_recon._render_mission(mi, _Args())
        assert made == ["map", "ts", "closeup"] and why is None
        made.clear()
        _Args.product = "closeup"
        tc_recon._render_mission(mi, _Args())
        assert made == ["closeup"]
        made.clear()
        _Args.product = "both"
        tc_recon._render_mission(mi, _Args())
        assert made == ["map", "ts"], "'both' keeps meaning map + series"
    finally:
        (tc_recon.plot_recon_map, tc_recon.plot_recon_timeseries,
         tc_recon.plot_recon_closeup, tc_recon.plot_recon_drops,
         tc_recon.plot_recon_dropsheet) = saved
