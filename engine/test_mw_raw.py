"""FrostByte's own microwave imagery (mw_raw.py), offline.

No network: the swaths are synthetic, laid out like an ATMS pass (96
footprints a scan, spacing growing toward the scan edge), and the pass
finder / granule reader are stubbed where a test needs them.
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
import json
import math
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import mw_raw as M

UTC = timezone.utc

_DECK = """\
EP, 17, 2026092300,   , BEST,   0, 150N, 1010W, 120,  940, HU,  64, NEQ,   30,   35,   35,   30, 1008,  180,  10,   0,   0,   E,   0,    ,   0,   0,       POLO,
EP, 17, 2026092300,   , BEST,   0, 150N, 1010W, 120,  940, HU,  50, NEQ,   60,   60,   60,   60, 1008,  180,  10,   0,   0,   E,   0,    ,   0,   0,       POLO,
EP, 17, 2026092306,   , BEST,   0, 155N, 1016W, 130,  930, HU,  64, NEQ,   30,   35,   35,   30, 1008,  180,  10,   0,   0,   E,   0,    ,   0,   0,       POLO,
EP, 17, 2026092312,   , BEST,   0, 160N, 1022W, 140,  923, HU,  64, NEQ,   30,   35,   35,   30, 1008,  180,  10,   0,   0,   E,   0,    ,   0,   0,       POLO,
"""


def _swath(lat0=16.0, lon0=-102.0, scans=160, cold=None, t=None):
    """An ATMS-like pass centered on (lat0, lon0): scans along a north-south
    track, 96 footprints across, spaced ~16 km at nadir and ~65 km at the
    edge. Tb = 270 K ocean with a cold ring (an eyewall) 60 km out."""
    # Cross-track spacing grows from 16 km at nadir to 65 km at the edge
    # (ATMS: ~1150 km half-swath across 48 footprints).
    half = np.arange(48)
    step = 16.0 + 49.0 * (half / 47.0) ** 3
    right = np.cumsum(step) - step[0] / 2
    xkm = np.concatenate([-right[::-1], right])
    ykm = (np.arange(scans) - scans / 2) * 16.0
    X, Y = np.meshgrid(xkm, ykm)
    lat = lat0 + Y / 111.195
    lon = lon0 + X / (111.195 * math.cos(math.radians(lat0)))
    r = np.hypot(X, Y)
    ring = np.exp(-((r - 60.0) / 18.0) ** 2)
    tb = np.full(X.shape + (22,), 270.0, np.float32)
    tb[..., 15] = 272.0 - (cold if cold is not None else 70.0) * ring
    tb[..., 16] = 268.0 - 120.0 * ring
    tb[..., 1] = 190.0 + 80.0 * ring
    return dict(lat=lat.ravel(), lon=lon.ravel(), tb=tb.reshape(-1, 22),
                platform="noaa-20", sensor="ATMS",
                time=t or datetime(2026, 9, 23, 8, 40, tzinfo=UTC))


# --- the track ------------------------------------------------------------
def test_the_deck_gives_one_fix_per_time_and_the_name():
    tr = M.parse_bdeck_track(_DECK, "ep172026")
    assert [round(p[1], 1) for p in tr] == [15.0, 15.5, 16.0]
    assert [round(p[2], 1) for p in tr] == [-101.0, -101.6, -102.2]
    assert M._NAMES["ep172026"] == "POLO"


def test_the_center_is_interpolated_and_then_carried_forward():
    tr = M.parse_bdeck_track(_DECK)
    lat, lon = M.center_at(tr, datetime(2026, 9, 23, 3, tzinfo=UTC))
    assert (round(lat, 2), round(lon, 2)) == (15.25, -101.3)
    # Past the last fix: extrapolated along the last leg...
    lat, lon = M.center_at(tr, datetime(2026, 9, 23, 18, tzinfo=UTC))
    assert (round(lat, 2), round(lon, 2)) == (16.5, -102.8)
    # ...but never more than 18 h of it.
    far = M.center_at(tr, datetime(2026, 9, 25, 0, tzinfo=UTC))
    assert round(far[0], 2) == round(16.0 + 0.5 * 3, 2)


# --- gridding -------------------------------------------------------------
def test_a_pass_grids_into_a_storm_centered_picture():
    sw = _swath()
    lats, lons = M.grid_box(16.0, -102.0, half_deg=6.0, px=360)
    g = M.regrid(sw, M.atms_field(sw, "89"), lats, lons, M.max_gap_km(sw, "89"))
    assert g.shape[0] == 360
    assert np.isfinite(g).mean() > 0.9, "a full pass fills the box"
    # The ring is where the data put it: coldest ~60 km from the center.
    ny, nx = g.shape
    iy, ix = np.unravel_index(np.nanargmin(g), g.shape)
    km = math.hypot((iy - ny / 2) * 12 * 111.195 / ny,
                    (ix - nx / 2) * (lons[-1] - lons[0]) * 111.195
                    * math.cos(math.radians(16)) / nx)
    assert 40 < km < 80
    # Cubic overshoot is clamped to what was observed.
    v = M.atms_field(sw, "89")
    assert np.nanmin(g) >= v.min() - 1e-3 and np.nanmax(g) <= v.max() + 1e-3


def test_the_edge_of_the_scan_has_no_seam():
    """Footprints ~65 km apart across the scan at the swath edge used to
    leave a one-pixel line of nothing down every edge-of-swath pass."""
    sw = _swath(lon0=-102.0)
    # Put the storm on the swath's east edge.
    lats, lons = M.grid_box(16.0, -95.0, half_deg=6.0, px=360)
    g = M.regrid(sw, M.atms_field(sw, "165"), lats, lons, 32.0)
    n = np.isnan(g)
    assert n.any() and (~n).any(), "the edge must be in the box"
    seams = (n[:, 1:-1] & ~n[:, :-2] & ~n[:, 2:]).sum()
    assert seams == 0


def test_a_dropped_scan_stays_a_hole():
    """Interpolation must not paper over missing data wider than the
    footprints' own spacing."""
    sw = _swath()
    lat = sw["lat"].reshape(160, 96)
    keep = np.ones(lat.shape, bool)
    keep[70:80, :] = False                      # ten scans (160 km) missing
    for k in ("lat", "lon"):
        sw[k] = sw[k].reshape(160, 96)[keep]
    sw["tb"] = sw["tb"].reshape(160, 96, 22)[keep]
    lats, lons = M.grid_box(16.0, -102.0, half_deg=6.0, px=360)
    g = M.regrid(sw, M.atms_field(sw, "89"), lats, lons, 32.0)
    gap_lat = 16.0 + (75 - 80) * 16.0 / 111.195
    row = int(np.argmin(np.abs(lats - gap_lat)))
    assert np.isnan(g[row, g.shape[1] // 2])


def test_coverage_is_how_much_of_the_core_was_seen():
    g = np.full((120, 120), 250.0)
    assert M.coverage(g) == 1.0
    g[:, 60:] = np.nan
    assert 0.45 < M.coverage(g) < 0.55


def test_products_without_an_atms_channel_say_so():
    sw = _swath()
    assert M.atms_field(sw, "89pct") is None
    assert M.atms_field(sw, "color37") is None
    assert set(M.atms_products()) >= {"89", "165", "37", "183-7"}


# --- rendering ------------------------------------------------------------
def _look(monkeypatch, look):
    """Set the look the way the CLI does, and put it back afterwards."""
    import fb_banner
    monkeypatch.setattr(fb_banner, "LITE", fb_banner.LITE)
    monkeypatch.setenv("FB_LITE", os.environ.get("FB_LITE", ""))
    M.set_look(look)


@pytest.mark.parametrize("look", ["minimal", "broadcast"])
def test_a_pass_renders_in_both_looks(tmp_path, monkeypatch, look):
    _look(monkeypatch, look)
    sw = _swath()
    out = str(tmp_path / f"p_{look}.png")
    info = M.render_pass(sw, "165", out, "ep172026", "POLO", 16.0, -102.0,
                         half_deg=6.0, dpi=40, underlay=False)
    assert info is not None and os.path.getsize(out) > 5000
    assert info["look"] == look
    assert info["coverage"] > 0.9 and info["coldest"] < 160
    assert not [n for n in os.listdir(tmp_path) if ".part" in n]


def test_a_jpeg_output_is_a_jpeg(tmp_path, monkeypatch):
    _look(monkeypatch, "minimal")
    out = str(tmp_path / "gen.jpg")
    M.render_pass(_swath(), "89", out, "ep172026", "POLO", 16.0, -102.0,
                  dpi=30, underlay=False)
    with open(out, "rb") as fh:
        assert fh.read(3) == b"\xff\xd8\xff"


def test_the_title_says_what_when_and_whose_data():
    top, bottom = M.pass_title("POLO", "ep172026", "NOAA-20", "ATMS", "89",
                               datetime(2026, 9, 23, 8, 40, tzinfo=UTC))
    assert top == "POLO (EP172026) — NOAA-20 ATMS · 89 GHz"
    assert bottom.startswith("2026-09-23 08:40 UTC pass")
    assert "NOAA" in bottom


# --- building a storm's page ------------------------------------------------
def _stub_passes(monkeypatch, passes, loader):
    monkeypatch.setattr(M, "find_passes", lambda *a, **k: passes)
    monkeypatch.setattr(M, "ir_underlay", lambda *a, **k: (None, ""))
    monkeypatch.setattr(M, "storm_name", lambda sid: "POLO")
    monkeypatch.setattr(M, "load_atms_pass", loader)


def test_build_renders_once_and_serves_from_disk_after(tmp_path, monkeypatch,
                                                        capsys):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    _look(monkeypatch, "minimal")
    t = datetime(2026, 9, 23, 8, 40, 10, tzinfo=UTC)
    passes = [dict(platform="noaa-20", closest=t, lat=16.0, lon=-102.0,
                   min_dist_km=100.0, label="NOAA-20")]
    loads = []

    def _load(*a, **k):
        loads.append(a)
        return _swath(t=t)
    _stub_passes(monkeypatch, passes, _load)
    first = M.build("ep172026", ["89", "165"], max_passes=4)
    assert len(first) == 2 and len(loads) == 1
    # A refreshed TLE moves the predicted instant by a step: still a hit.
    passes[0] = dict(passes[0], closest=t + timedelta(seconds=30))
    again = M.build("ep172026", ["89", "165"], max_passes=4)
    assert len(again) == 2 and len(loads) == 1, "re-rendered a cached pass"
    lines = [ln for ln in capsys.readouterr().out.splitlines()
             if ln.startswith("MWPASS")]
    plan_times = {json.loads(ln.split(" ", 1)[1])["plan_time"] for ln in lines}
    assert len(plan_times) == 2          # each run names its OWN plan instant


def test_a_pass_not_on_the_bucket_yet_is_not_written_off(tmp_path,
                                                          monkeypatch, capsys):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    t = datetime.now(UTC) - timedelta(minutes=20)

    def _late(*a, **k):
        raise M.NotYet("late")
    _stub_passes(monkeypatch, [dict(platform="npp", closest=t, lat=16.0,
                                    lon=-102.0, min_dist_km=100.0,
                                    label="Suomi-NPP")], _late)
    assert M.build("ep172026", ["89"]) == []
    out = capsys.readouterr().out
    assert '"later": true' in out
    assert not [n for n in _walk(tmp_path) if n.endswith(".miss")]


def test_an_old_miss_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    t = datetime.now(UTC) - timedelta(hours=10)
    loads = []

    def _none(*a, **k):
        loads.append(a)
        return None
    _stub_passes(monkeypatch, [dict(platform="npp", closest=t, lat=16.0,
                                    lon=-102.0, min_dist_km=900.0,
                                    label="Suomi-NPP")], _none)
    M.build("ep172026", ["89"])
    M.build("ep172026", ["89"])
    assert len(loads) == 1, "fetched a known miss again"


def _walk(root):
    for d, _s, fs in os.walk(root):
        for f in fs:
            yield os.path.join(d, f)


def test_an_atcf_id_needs_no_lookup():
    assert M.resolve_sid("EP172026") == "ep172026"
    assert M.resolve_sid(" wp092026 ") == "wp092026"


def test_the_ir_underlay_fills_where_the_swath_did_not(tmp_path, monkeypatch):
    """Outside the swath the pass sits on the geostationary IR of the same
    minute, and the blue row names that scan."""
    _look(monkeypatch, "minimal")
    sw = _swath(lon0=-102.0)
    lats, lons = M.grid_box(16.0, -95.0, half_deg=6.0, px=200)
    ir = np.full((len(lats), len(lons)), 250.0, np.float32)
    out = str(tmp_path / "u.png")
    info = M.render_pass(sw, "89", out, "ep172026", "POLO", 16.0, -95.0,
                         half_deg=6.0, dpi=30,
                         grid=(lats, lons, M.regrid(sw, M.atms_field(sw, "89"),
                                                    lats, lons, 32.0)),
                         underlay=(ir, "GOES-19 IR 08:40Z"))
    assert info["underlay"] == "GOES-19 IR 08:40Z"
    top, bottom = M.pass_title("POLO", "ep172026", "NOAA-20", "ATMS", "89",
                               sw["time"], underlay=info["underlay"])
    assert bottom.endswith("under it: GOES-19 IR 08:40Z")


# --- the IR underlay's navigation (mw_ir) ------------------------------------
def test_goes_navigation_matches_the_pug_worked_example():
    """GOES-R PUG vol. 4, 5.1.2.8.1: 33.846162 N, 84.690932 W seen from
    75.0 W is scan angle x = -0.024052, y = 0.095340 rad."""
    import mw_ir
    proj = dict(perspective_point_height=35786023.0,
                semi_major_axis=6378137.0, semi_minor_axis=6356752.31414,
                longitude_of_projection_origin=-75.0)
    x, y = mw_ir.lonlat_to_scan(np.array([33.846162]), np.array([-84.690932]),
                                proj)
    assert abs(x[0] - (-0.024052)) < 2e-6 and abs(y[0] - 0.095340) < 2e-6
    # Far side of the planet: off the disk.
    x, y = mw_ir.lonlat_to_scan(np.array([0.0]), np.array([105.0]), proj)
    assert np.isnan(x[0]) and np.isnan(y[0])


def test_the_underlay_bird_is_the_one_that_sees_the_storm():
    import mw_ir
    assert mw_ir.pick_bird(-103.0) == "GOES-19"
    assert mw_ir.pick_bird(-150.0) == "GOES-18"
    assert mw_ir.pick_bird(140.0) == "Himawari-9"
    assert mw_ir.pick_bird(60.0) is None             # Meteosat's, not wired


def test_the_cache_prunes_itself(tmp_path, monkeypatch):
    """Granules go after two days, renders after six -- and the walk runs at
    most once an hour."""
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    now = 1_800_000_000.0
    old_g = tmp_path / "atms" / "SATMS_old.h5"
    new_g = tmp_path / "atms" / "SATMS_new.h5"
    old_r = tmp_path / "renders" / "ep172026" / "minimal" / "89" / "a.png"
    for p, age_d in ((old_g, 3), (new_g, 1), (old_r, 7)):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        os.utime(p, (now - age_d * 86400, now - age_d * 86400))
    assert M.prune_cache(now=now) == 2
    assert new_g.exists() and not old_g.exists() and not old_r.exists()
    assert not (tmp_path / "renders" / "ep172026").exists(), "empty dirs stay"
    old_g.write_bytes(b"x")
    os.utime(old_g, (now - 5 * 86400, now - 5 * 86400))
    assert M.prune_cache(now=now + 60) == 0, "ran twice inside the hour"


# --- the NRL page steps aside for what FrostByte makes (sat_tcweb) ---------
def test_the_nrl_page_drops_what_frostbyte_draws(monkeypatch):
    """ATMS passes (FrostByte Microwave draws those) and the geostationary
    passthroughs the storm floaters make are left off the NRL page -- but
    only when it asks: the AI discussion still reads everything."""
    import sat_tcweb as T
    summary = {"platforms": [
        {"platform": "noaa-20", "sensors": [{"sensor": "atms", "products": [
            {"product": "165H", "count": 3, "latest_datetime": "2026-09-24T08:21"}]}]},
        {"platform": "wsfm", "sensors": [{"sensor": "mwi", "products": [
            {"product": "89V", "count": 5, "latest_datetime": "2026-09-24T00:44"}]}]},
        {"platform": "goes-18", "sensors": [{"sensor": "abi", "products": [
            {"product": "GeoColor", "count": 9, "latest_datetime": "2026-09-24T08:30"},
            {"product": "WV-Upper", "count": 9, "latest_datetime": "2026-09-24T08:30"}]}]},
    ]}
    monkeypatch.setattr(T, "product_summary", lambda *a, **k: summary)
    kept = {r["product"] for r in T.available_products("ep172026",
                                                       skip_frostbyte=True)}
    assert kept == {"89V", "WV-Upper"}
    assert len(T.available_products("ep172026")) == 4
    recs = [{"product": "89V", "sensor": s, "platform": p, "product_url": u,
             "product_date": d}
            for s, p, u, d in (("atms", "npp", "a", "2026-09-24T08:02"),
                               ("mwi", "wsfm", "b", "2026-09-24T00:44"),
                               ("gmi", "GPM", "c", "2026-09-23T16:42"))]
    monkeypatch.setattr(T, "_get_json", lambda *a, **k: {"products": list(recs)})
    got = T.recent_products("ep172026", "89V", limit=2, skip_frostbyte=True)
    assert [r["platform"] for r in got] == ["wsfm", "GPM"]
    assert T.latest_product("ep172026", "89V", skip_frostbyte=True)["platform"] == "wsfm"
    assert T.latest_product("ep172026", "89V", offset=1,
                            skip_frostbyte=True)["platform"] == "GPM"
