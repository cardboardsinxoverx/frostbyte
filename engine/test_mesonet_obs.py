"""The IEM mesonets in the surface analysis (fb_mesonet + the engine's third
obs pass) and the CoCoRaHS gauge chart. No network: every fetch is stubbed,
the grids are synthetic."""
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
from datetime import date

import numpy as np
import pytest

import fb_mesonet as M


def _row(net, sid, lat, lon, t=70.0, d=55.0, **kw):
    r = dict(network=net, station=sid, name=sid, lat=lat, lon=lon,
             utc_valid="2026-09-24T15:00:00Z", tmpf=t, dwpf=d)
    r.update(kw)
    return r


# ---- fb_mesonet ------------------------------------------------------------
def test_networks_kept_and_left_out():
    assert M.network_of("TX_DCP") == "HADS"
    assert M.network_of("GA_RWIS") == "RWIS"
    assert M.network_of("WMO_BUFR_SRF") == "SYNOP"
    assert M.network_of("USCRN") == "USCRN"
    # the METARs again, once-a-day readings, rooftop school networks
    for n in ("TX_ASOS", "TX_COOP", "KCCI", "IA_COCORAHS", None):
        assert M.network_of(n) is None


def test_compact_keeps_the_better_network_at_one_spot():
    recs = M.compact([
        _row("TX_DCP", "HADS1", 30.001, -97.001, t=80.0),
        _row("WMO_BUFR_SRF", "SYN1", 30.002, -97.002, t=81.0,
             mslp=1012.0, pres=990.0, sknt=10.0, drct=180.0),
        _row("TX_ASOS", "KAUS", 30.2, -97.7),
        _row("TX_COOP", "COOP1", 31.0, -98.0),
        _row("TX_DCP", "NOTEMP", 32.0, -99.0, t=None, d=None),
    ])
    assert [r["id"] for r in recs] == ["SYN1"]
    r = recs[0]
    assert r["p"] == 1012.0 and r["ws"] == 10.0 and r["wd"] == 180.0


def test_only_synop_carries_pressure_and_not_from_high_ground():
    recs = {r["id"]: r for r in M.compact([
        _row("WMO_BUFR_SRF", "LOW", 48.0, 11.0, mslp=1015.0, pres=960.0),
        _row("WMO_BUFR_SRF", "HIGH", 47.0, 10.0, mslp=1030.0, pres=780.0),
        _row("TX_DCP", "HADS", 30.0, -97.0, mslp=1015.0),
    ])}
    assert recs["LOW"]["p"] == 1015.0
    assert "p" not in recs["HIGH"] and "p" not in recs["HADS"]
    # HADS wind is left out on purpose; RWIS and SYNOP carry theirs
    assert "ws" not in recs["HADS"]


def test_fetch_obs_filters_extent_and_age(monkeypatch):
    now = 1_790_000_000.0
    monkeypatch.setattr(M.time, "time", lambda: now)
    monkeypatch.setattr(M, "currents", lambda force=False: [
        dict(id="A", net="HADS", lat=35.0, lon=-97.0, ts=now - 1800, t=70.0,
             d=50.0),
        dict(id="OLD", net="HADS", lat=35.0, lon=-97.1, ts=now - 4 * 3600,
             t=70.0, d=50.0),
        dict(id="OUT", net="HADS", lat=55.0, lon=-97.0, ts=now, t=70.0,
             d=50.0),
    ])
    obs = M.fetch_obs((-100.0, -90.0, 30.0, 40.0))
    assert [o["id"] for o in obs] == ["A"]
    o = obs[0]
    assert o["atmp_f"] == 70.0 and o["pres"] is None and o["age_h"] == 0.5


def test_drop_near_removes_the_airfield_twin():
    metars = [dict(lat=35.0, lon=-97.0)]
    obs = [dict(id="twin", lat=35.01, lon=-97.0),      # ~1 km
           dict(id="apart", lat=35.2, lon=-97.0)]      # ~22 km
    assert [o["id"] for o in M.drop_near(obs, metars)] == ["apart"]
    assert M.drop_near(obs, []) == obs


# ---- the engine's mesonet pass --------------------------------------------
@pytest.fixture
def wm(monkeypatch):
    import weather_maps as wm
    monkeypatch.setattr(wm, "_MESO_OBS", True)
    monkeypatch.setattr(wm, "ANALYSIS_DT", None)
    monkeypatch.setattr(wm, "_meso_rough_mask", lambda *a, **k: None)
    return wm


def _grid(t=70.0, d=55.0, p=1012.0):
    ys = np.arange(30.0, 40.01, 0.1)
    xs = np.arange(-100.0, -89.99, 0.1)
    gx, gy = np.meshgrid(xs, ys)
    return (gy, gx, np.full(gx.shape, t), np.full(gx.shape, d),
            np.full(gx.shape, p), np.zeros(gx.shape, dtype=np.float32))


def _ob(sid, lat, lon, t=None, d=None, p=None, net="HADS"):
    return dict(id=sid, net=net, name=sid, lat=lat, lon=lon, age_h=0.3,
                atmp_f=t, dewp_f=d, pres=p, wdir=None, wspd_kt=None,
                gust_kt=None)


def test_a_cluster_of_warm_stations_moves_the_field_and_a_lone_one_less(
        wm, monkeypatch):
    gy, gx, gt, gd, gp, water = _grid()
    cluster = [_ob(f"C{i}", 35.0 + 0.05 * i, -95.0, t=75.0) for i in range(4)]
    lone = [_ob("L", 32.0, -92.0, t=75.0)]
    monkeypatch.setattr(M, "fetch_obs", lambda *a, **k: cluster + lone)
    wm.ingest_meso_obs(gy, gx, gt, gd, gp, w_water=water,
                       extent=(-100, -90, 30, 40))
    at = lambda la, lo: gt[int(round((la - 30) / 0.1)), int(round((lo + 100) / 0.1))]
    c, l = at(35.05, -95.0) - 70.0, at(32.0, -92.0) - 70.0
    # damp 1.0: a lone station moves its point by about half its residual
    assert 2.0 < l < 3.0
    assert c > l and c < 5.0
    # far from any station the field is untouched
    assert at(39.5, -99.5) == pytest.approx(70.0)


def test_a_station_far_off_the_analysis_is_dropped_whatever_its_neighbors(
        wm, monkeypatch):
    """The Brazil case: a whole cluster reading 30 F under the field agrees
    with itself, so the local-median gate passes it; the cap does not."""
    gy, gx, gt, gd, gp, water = _grid()
    cold = [_ob(f"B{i}", 35.0 + 0.05 * i, -95.0, t=40.0) for i in range(5)]
    monkeypatch.setattr(M, "fetch_obs", lambda *a, **k: cold)
    out = wm.ingest_meso_obs(gy, gx, gt, gd, gp, w_water=water,
                             extent=(-100, -90, 30, 40))
    assert np.allclose(gt, 70.0)
    assert all(o["atmp_f"] is None for o in cold)
    # nothing left to plot at all: each had only a temperature
    assert out == []


def test_a_pressure_miss_condemns_the_whole_station(wm, monkeypatch):
    gy, gx, gt, gd, gp, water = _grid()
    s = _ob("S", 35.0, -95.0, t=71.0, d=56.0, p=1020.0, net="SYNOP")
    monkeypatch.setattr(M, "fetch_obs", lambda *a, **k: [s])
    wm.ingest_meso_obs(gy, gx, gt, gd, gp, w_water=water,
                       extent=(-100, -90, 30, 40))
    assert s["atmp_f"] is None and s["dewp_f"] is None and s["pres"] is None
    assert np.allclose(gt, 70.0) and np.allclose(gp, 1012.0)


def test_rough_terrain_stations_are_plotted_not_folded_in(wm, monkeypatch):
    gy, gx, gt, gd, gp, water = _grid()
    ridge = _ob("R", 35.0, -95.0, t=64.0)
    monkeypatch.setattr(M, "fetch_obs", lambda *a, **k: [ridge])
    monkeypatch.setattr(wm, "_meso_rough_mask", lambda g1, g2, obs, h:
                        [True] * len(obs))
    out = wm.ingest_meso_obs(gy, gx, gt, gd, gp, w_water=water,
                             extent=(-100, -90, 30, 40))
    assert np.allclose(gt, 70.0)
    assert out and out[0]["atmp_f"] == 64.0


def test_mesonets_stay_out_of_past_hours_and_off_switch(wm, monkeypatch):
    gy, gx, gt, gd, gp, water = _grid()
    monkeypatch.setattr(M, "fetch_obs", lambda *a, **k:
                        [_ob("X", 35.0, -95.0, t=75.0)])
    monkeypatch.setattr(wm, "_MESO_OBS", False)
    assert wm.ingest_meso_obs(gy, gx, gt, gd, gp, w_water=water) == []
    monkeypatch.setattr(wm, "_MESO_OBS", True)
    monkeypatch.setattr(wm, "ANALYSIS_DT", object())
    assert wm.ingest_meso_obs(gy, gx, gt, gd, gp, w_water=water) == []
    assert np.allclose(gt, 70.0)


def test_ingest_surface_obs_still_returns_a_pair(wm, monkeypatch):
    """A dozen engines unpack it as (buoys, metars); the mesonets ride out
    through `mesonet_out` instead."""
    gy, gx, gt, gd, gp, water = _grid()
    monkeypatch.setattr(wm, "observed_now", lambda: True)
    monkeypatch.setattr(wm, "_water_weight", lambda *a: water)
    monkeypatch.setattr(wm, "ingest_buoy_obs", lambda *a, **k: ["buoy"])
    monkeypatch.setattr(wm, "ingest_metar_obs", lambda *a, **k: [])
    monkeypatch.setattr(M, "fetch_obs", lambda *a, **k:
                        [_ob("X", 35.0, -95.0, t=72.0)])
    got = []
    assert wm.ingest_surface_obs(gy, gx, gt, gd, gp,
                                 mesonet_out=got) == (["buoy"], [])
    assert [o["id"] for o in got] == ["X"]


def test_no_mesonet_flag_reaches_every_surface_blend_product():
    import weather_maps as wm
    import inspect
    src = inspect.getsource(wm.main)
    assert src.count("'--no-mesonet'") == 2          # mslp/tempgrad + surfrh/...
    assert "_MESO_OBS" in wm._ENGINE_HOOKS


# ---- the CoCoRaHS chart -----------------------------------------------------
def test_cocorahs_chart_is_a_current_only_engine_product():
    import weather_maps as wm
    assert "cocorahs" in wm._CURRENT_ONLY
    assert callable(wm.run_cocorahs)


def test_label_spread_gives_each_storm_one_number():
    import weather_maps as wm
    lon = np.array([-95.0, -95.1, -90.0, -95.05])
    lat = np.array([35.0, 35.0, 35.0, 35.1])
    order = [0, 1, 3, 2]                     # biggest first
    assert wm._label_spread(lon, lat, order, 5, 1.0) == [0, 2]
    assert wm._label_spread(lon, lat, order, 1, 1.0) == [0]


def test_cocorahs_chart_hands_the_frame_every_gauge(monkeypatch):
    import weather_maps as wm
    import fb_cocorahs
    reps = [dict(id="A", name="Wet", lat=35.0, lon=-95.0, pcpn=2.5,
                 trace=False, suspect=False),
            dict(id="B", name="Dry", lat=36.0, lon=-96.0, pcpn=0.0,
                 trace=False, suspect=False),
            dict(id="C", name="Typo", lat=35.1, lon=-95.1, pcpn=9.0,
                 trace=False, suspect=True),
            dict(id="D", name="Missing", lat=36.5, lon=-96.5, pcpn=None,
                 trace=False, suspect=False),
            dict(id="E", name="Abroad", lat=10.0, lon=-60.0, pcpn=1.0,
                 trace=False, suspect=False)]
    monkeypatch.setattr(fb_cocorahs, "latest_day",
                        lambda force=False: (date(2026, 9, 23), reps))
    seen = {}
    monkeypatch.setattr(wm, "_wpc_chart",
                        lambda *a, **k: seen.update(args=a, kw=k) or "out")
    assert wm.generate_cocorahs_map() == "out"
    pts = seen["kw"]["points"]
    # missing is not zero, and out of frame is out
    assert sorted(pts["val"].tolist()) == [0.0, 2.5, 9.0]
    # the max and the labels never come from a doubted report
    src = seen["args"][7]
    assert 'max 2.50" (Wet)' in src and "1 doubted" in src
    assert [pts["val"][i] for i in pts["label"]] == [2.5]


# ---- the airports' 24-hour group (fb_asos24) ---------------------------------
def test_the_7_group_reads_amount_trace_missing_and_absent():
    import fb_asos24 as A
    base = "KDNL 231153Z AUTO 04008KT 10SM OVC017 22/21 A3013 RMK AO2 "
    assert A.read_24h(base + "SLP197 P0000 60000 70100 T02220206") == (1.0, False)
    assert A.read_24h(base + "SLP197 70000 T02220206") == (0.0, True)
    assert A.read_24h(base + "SLP197 7//// T02220206") == (None, False)
    # absent at an AO2 station is a dry day; with PNO, or at an AO1, unknown
    assert A.read_24h(base + "SLP197 T02220206") == (0.0, False)
    assert A.read_24h(base + "SLP197 PNO $") == (None, False)
    assert A.read_24h(base.replace("AO2", "AO1") + "SLP197") == (None, False)
    # PAKF, 23 Sep 2026: a broken gauge that still codes
    assert A.read_24h("PAKF 231156Z AUTO 26004KT 10SM BKN021 04/03 A2999 RMK "
                      "AO2 SLP155 P0107 62186 77371 T00390028") == (None, False)
    # nothing before RMK can be taken for the group
    assert A.read_24h("KXYZ 231153Z 70010KT 10SM CLR 22/21 A3013") == (None, False)


def test_parse_keeps_the_report_nearest_12z_and_skips_specials():
    import fb_asos24 as A
    csv = ("station,valid,lon,lat,metar\n"
           "ABC,2026-09-23 11:53,-84.0,33.0,KABC 231153Z AUTO RMK AO2 70012\n"
           "ABC,2026-09-23 12:10,-84.0,33.0,KABC 231210Z AUTO RMK AO2 70099\n"
           "DEF,2026-09-23 11:58,-85.0,34.0,SPECI KDEF 231158Z RMK AO2 70300\n")
    reps = {r["id"]: r for r in A.parse_csv(csv)}
    assert reps["ABC"]["pcpn"] == 0.12 and "DEF" not in reps


def test_combined_checks_the_two_networks_together(monkeypatch):
    import fb_asos24 as A
    import fb_cocorahs
    vol = [dict(id=f"V{i}", name="v", lat=35.0 + 0.03 * i, lon=-97.0,
                pcpn=0.05, trace=False) for i in range(4)]
    monkeypatch.setattr(fb_cocorahs, "latest_day",
                        lambda force=False: (date(2026, 9, 23), vol))
    monkeypatch.setattr(A, "fetch_day", lambda d, force=False: [
        dict(id="KOKC", lat=35.02, lon=-97.01, pcpn=6.0, trace=False),
        dict(id="KNUL", lat=36.0, lon=-97.0, pcpn=None, trace=False)])
    day, reps = A.combined()
    by = {r["id"]: r for r in reps}
    assert day == date(2026, 9, 23) and "KNUL" not in by
    assert by["KOKC"]["net"] == "asos" and by["V0"]["net"] == "cocorahs"
    # the volunteers around the airport vouch against its 6 inches
    assert by["KOKC"]["suspect"] is True


def test_precip_amounts_chart_is_registered_and_writes_numbers(monkeypatch):
    import weather_maps as wm
    import fb_asos24 as A
    assert "precipobs" in wm._CURRENT_ONLY and callable(wm.run_precipobs)
    reps = [dict(id="V1", name="Wet", lat=35.0, lon=-95.0, pcpn=1.25,
                 trace=False, suspect=False, net="cocorahs"),
            dict(id="KXYZ", name="KXYZ", lat=36.0, lon=-96.0, pcpn=0.4,
                 trace=False, suspect=False, net="asos")]
    monkeypatch.setattr(A, "combined",
                        lambda force=False: (date(2026, 9, 23), reps))
    seen = {}
    monkeypatch.setattr(wm, "_wpc_chart",
                        lambda *a, **k: seen.update(args=a, kw=k) or "out")
    assert wm.generate_precipobs_map() == "out"
    pts = seen["kw"]["points"]
    assert pts["pack"] is True and pts["air"].tolist() == [False, True]
    assert "1 gauges + 1 airports" in seen["args"][7]


def test_station_charts_save_finer_except_in_the_pane(monkeypatch):
    import weather_maps as wm
    monkeypatch.setattr(wm.fb_pane, "ON", False)
    assert wm.station_dpi() == int(round(wm.FIG_DPI * 1.5))
    monkeypatch.setattr(wm.fb_pane, "ON", True)
    assert wm.station_dpi() == wm.FIG_DPI


# ---- the globe's gauge channel ------------------------------------------------
def test_globe_gauges_ride_the_surface_tile_lightest_first(monkeypatch):
    import fb_asos24 as A
    import weather_maps as wm
    sys_path_web = _os.path.join(_fb_root, "web")
    if sys_path_web not in _sys.path:
        _sys.path.insert(0, sys_path_web)
    import fb_meso_global as G
    import fb_meso_web as W
    reps = [dict(id="BIG", lat=35.0, lon=-95.0, pcpn=2.0, trace=False,
                 suspect=False, net="cocorahs"),
            dict(id="KAIR", lat=36.0, lon=-96.0, pcpn=0.0, trace=True,
                 suspect=False, net="asos"),
            dict(id="ODD", lat=37.0, lon=-97.0, pcpn=9.0, trace=False,
                 suspect=True, net="cocorahs"),
            dict(id="GONE", lat=38.0, lon=-98.0, pcpn=None, trace=False,
                 suspect=False, net="cocorahs")]
    monkeypatch.setattr(A, "combined",
                        lambda force=False: (date(2026, 9, 23), reps))
    rows, meta = G._sfc_gauges(wm)
    assert [r[4] for r in rows] == ["KAIR", "BIG", "ODD"]
    assert [r[3] for r in rows] == [1 | 4, 0, 2]
    assert meta["day"] == "23 Sep 2026"
    assert len(meta["colors"]) == len(meta["bounds"]) - 1
    gx, gy = np.meshgrid(np.arange(-100, -90, 1.0), np.arange(30, 40, 1.0))
    t = W.tile(gx, gy, np.zeros(gx.shape), np.zeros(gx.shape),
               gauges=rows, gauges_meta=meta)
    assert t["gauges"] == rows and t["gauges_meta"] is meta
