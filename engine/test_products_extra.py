"""The COD-menu products added 2026-09-19: the tables that must agree, and the
arithmetic behind the new fields. No network, no display."""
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
import datetime as dt
import inspect
import re
from unittest import mock

import numpy as np
import pytest

import fb_products_extra as px


def _no_psl(*_a, **_k):
    raise AssertionError("the shipped normals were skipped and NOAA PSL "
                         "asked for a level the app carries")


def test_every_shared_row_matches_the_conus_wrappers():
    """fb_products_extra serves the ten regional engines; weather_maps and
    forecast_maps keep literal wrappers. Three copies of a (level, variable,
    cmap) triple are three things to drift, so this pins them."""
    import weather_maps as wm
    import forecast_maps as fm
    wsrc, fsrc = inspect.getsource(wm), inspect.getsource(fm)
    for sub, (level, variable, cmap, *_r) in px.UA_EXTRA.items():
        assert (f"run_upper_air_pipeline({level}, '{variable}', '{cmap}'"
                in wsrc), sub
        if variable == "vertical_velocity":    # one body, the level passed in
            assert "_pipe(level, 'vertical_velocity', 'RdBu'" in fsrc
        else:
            assert re.search(rf"_pipe\({level}, '{variable}', '{cmap}'",
                             fsrc), sub
        assert callable(getattr(wm, f"run_{sub}")), sub
        assert sub in fm.COMMANDS, sub


def test_register_leaves_an_engines_own_wrapper_alone():
    calls = []
    own = lambda: None                                          # noqa: E731
    cmds = px.register({"wind700": own},
                       lambda *a: calls.append(a), "GFS Analysis — X: ")
    assert cmds["wind700"] is own
    cmds["temp925"]()
    level, variable, cmap, title = calls[0][:4]
    assert (level, variable, cmap) == (92500, "temperature", "RdYlBu_r")
    assert title.startswith("GFS Analysis — X: 925-hPa")
    assert ("wind700", px.UA_EXTRA["wind700"][6]) not in \
        px.parser_entries(have=("wind700",))


def test_the_globe_and_the_menus_carry_every_new_row():
    import fb_meso_global as g
    for sub in list(px.UA_EXTRA) + ["apptemp", "sbcin", "sblcl", "sbli",
                                    "shear500", "ehi1", "ehi3", "colmaxt",
                                    "kratio"]:
        assert g.supports(sub), sub
    for sub, (level, variable, cmap, *_r) in px.UA_EXTRA.items():
        assert g.UA_PRODUCTS[sub][:3] == (level, variable, cmap), sub
        assert sub in g.UA_TICK_STEPS, sub


def test_apparent_temperature_is_the_nws_pair():
    import weather_maps as wm
    f = wm.apparent_temperature_f
    # NWS wind chill chart: 0 °F at 15 mph is -19 °F
    kt15 = 15.0 / 1.15078
    assert f([0.0], [-10.0], [kt15], [0.0])[0] == pytest.approx(-19.4, abs=0.6)
    # NWS heat index chart: 90 °F at 70 % RH is 105-106 °F
    td = 79.0                                  # ~70 % RH at 90 °F
    assert f([90.0], [td], [5.0], [0.0])[0] == pytest.approx(105.5, abs=2.5)
    # between the regimes it is the air temperature, and calm cold is too
    assert f([65.0], [50.0], [10.0], [0.0])[0] == 65.0
    assert f([20.0], [10.0], [1.0], [0.0])[0] == 20.0
    assert np.isnan(f([np.nan], [1.0], [1.0], [1.0])[0])


def test_kuchera_ratio_pivots_at_minus_two():
    import weather_maps as wm
    r = wm.kuchera_ratio([271.16, 261.16, 273.16, 290.0, 200.0, np.nan])
    assert r[0] == pytest.approx(12.0)
    assert r[1] == pytest.approx(22.0)         # a point per degree colder
    assert r[2] == pytest.approx(8.0)          # two per degree warmer
    assert r[3] == 0.0 and np.isnan(r[5])
    # uncapped, and the same arithmetic as the module that came first
    import snow_maps
    assert r[4] == pytest.approx(12.0 + 71.16)
    np.testing.assert_allclose(r[:5], snow_maps.kuchera_slr(
        [271.16, 261.16, 273.16, 290.0, 200.0]))


def test_column_max_ignores_below_ground_and_above_500():
    import weather_maps as wm
    p = np.array([100000.0, 85000.0, 70000.0, 50000.0, 30000.0])
    T = np.array([300.0, 270.0, 272.0, 250.0, 310.0]).reshape(5, 1, 1)
    # ground at 900 hPa: the 1000 hPa level is fiction, 300 hPa is too high
    out = wm.compute_column_max_temp(p, T, np.array([[90000.0]]))
    assert out[0, 0] == 272.0


def _stack():
    p = np.array([1000, 925, 850, 700, 500, 400, 300, 250, 200],
                 dtype="float64") * 100.0
    T = np.array([299, 294, 289, 279, 258, 245, 229, 220, 214],
                 dtype="float64").reshape(-1, 1, 1)
    RH = np.array([80, 80, 70, 50, 40, 30, 30, 20, 10],
                  dtype="float64").reshape(-1, 1, 1)
    Z = np.array([100, 780, 1500, 3100, 5750, 7400, 9500, 10800, 12200],
                 dtype="float64").reshape(-1, 1, 1)
    U = np.array([2, 6, 10, 15, 22, 27, 33, 36, 38],
                 dtype="float64").reshape(-1, 1, 1)
    V = np.array([6, 8, 8, 5, 3, 2, 0, 0, 0],
                 dtype="float64").reshape(-1, 1, 1)
    return p, T, RH, Z, U, V, np.array([[101000.0]])


def test_the_surface_parcel_rows_are_one_parcel():
    import weather_maps as wm
    p, T, RH, Z, U, V, ps = _stack()
    out = wm.compute_parcel_fields(p, T, RH, Z, ps)
    assert out["sbcape"][0, 0] > 500.0
    assert out["sbli"][0, 0] < 0.0             # buoyant at 500 mb
    assert 200.0 < out["sblcl_agl"][0, 0] < 1500.0
    assert out["sbcin"][0, 0] <= 0.0
    # the surface parcel here IS the most unstable one, so the two LIs agree
    assert out["sbli"][0, 0] == pytest.approx(
        wm.compute_mu_li(p, T, RH, ps)[0, 0], abs=1e-6)


def test_ehi_and_the_500_mb_shear_come_off_the_same_stack():
    import weather_maps as wm
    p, T, RH, Z, U, V, ps = _stack()
    prof = dict(p=p, T=T, RH=RH, Z=Z, U=U, V=V, psfc=ps,
                lat=np.array([[35.0]]), lon=np.array([[-97.0]]))
    kin = wm.compute_kinematics(p, U, V, Z, ps, lat=prof["lat"])
    assert kin["shr500"][0, 0] == pytest.approx(
        np.hypot(22 - 2, 3 - 6) * wm.MS_TO_KT)
    fld, _du, _dv, _src = wm._param_fields("ehi3", wm.param_spec("ehi3"),
                                           prof, "GFS 0.25")
    par = wm.compute_parcel_fields(p, T, RH, Z, ps)
    assert fld[0, 0] == pytest.approx(
        par["sbcape"][0, 0] * max(kin["srh3"][0, 0], 0.0) / 160000.0)
    assert wm.param_needs("ehi") == (True, True)
    assert wm.param_needs("kine") == (False, True)
    assert wm.param_needs("column") == (True, False)


def test_the_2pvu_surface_is_where_the_stratification_says():
    """At rest, PV = -g f dtheta/dp. A troposphere at 5 K per 100 hPa under a
    stratosphere at 60 K per 100 hPa, at 45 N, crosses 2 PVU in the layer under the kink at 250 mb
    -- and nowhere inside 10 degrees of the equator."""
    import weather_maps as wm
    p = np.arange(1000, 49, -50, dtype="float64") * 100.0       # 1000..50 hPa
    trop = 25000.0
    theta = np.where(p >= trop, 300.0 + (100000.0 - p) / 10000.0 * 5.0,
                     300.0 + 37.5 + (trop - p) / 10000.0 * 60.0)
    T = theta * (p / 100000.0) ** 0.2854
    ny, nx = 9, 11
    T3 = np.repeat(T[:, None, None], ny, 1).repeat(nx, 2)
    lat = np.linspace(41.0, 49.0, ny)[:, None] * np.ones((1, nx))
    lon = np.linspace(-105.0, -95.0, nx)[None, :] * np.ones((ny, 1))
    Z = np.zeros_like(T3)
    out = wm.compute_dynamic_tropopause(p, T3, Z, Z, lat, lon)
    mid = out["pv2_pres"][ny // 2, nx // 2]
    # centered differences put the 250 mb level's gradient half in each
    # regime, so the crossing falls in the layer just under the kink
    assert 250.0 <= mid <= 300.0, mid
    assert np.isnan(out["pv2_pres"][0, 0])                      # the rolled ring
    eq = wm.compute_dynamic_tropopause(p, T3, Z, Z, lat * 0.1, lon)
    assert np.isnan(eq["pv2_pres"]).all()
    # the southern hemisphere reads the same surface, not a negative one
    so = wm.compute_dynamic_tropopause(p, T3, Z, Z, -lat, lon)
    assert so["pv2_pres"][ny // 2, nx // 2] == pytest.approx(mid, rel=1e-6)


def test_the_normal_for_the_date_is_read_off_the_cache_not_the_network(tmp_path,
                                                                     monkeypatch):
    """fb_climo serves a cached level with no network at all, reads 29 Feb as
    the 28th, wraps the dateline, and anomaly_display blanks the near-normal
    band."""
    import datetime as dt
    import fb_climo
    import weather_maps as wm
    monkeypatch.setattr(fb_climo, "_CACHE", str(tmp_path))
    monkeypatch.setattr(fb_climo, "_mem", {})
    lat = np.arange(90.0, -90.1, -2.5)
    lon = np.arange(0.0, 360.0, 2.5)
    ltm = (np.arange(365)[:, None, None] + 5000.0
           + 0.0 * lat[None, :, None] + lon[None, None, :]).astype("float32")
    np.savez_compressed(fb_climo._path("hgt", 500), lat=lat, lon=lon, ltm=ltm)
    gx, gy = np.meshgrid([-1.25, 0.0, 10.0], [40.0, 45.0])
    n = fb_climo.normal_on_grid("hgt", 500, dt.datetime(2026, 1, 1), gx, gy)
    assert n[0, 1] == pytest.approx(5000.0) and n[0, 2] == pytest.approx(5010.0)
    # -1.25 E sits between 357.5 and 360 (= 0): interpolated across the seam
    assert n[0, 0] == pytest.approx((5357.5 + 5000.0) / 2.0)
    assert fb_climo.day_index(dt.datetime(2028, 2, 29)) == \
        fb_climo.day_index(dt.datetime(2028, 2, 28))
    assert fb_climo.day_index(dt.datetime(2028, 12, 31)) == 364
    a = wm.anomaly_display(np.array([5020.0, 5100.0]), None,
                           np.array([5000.0, 5000.0]), "height_anomaly")
    assert np.isnan(a[0]) and a[1] == pytest.approx(10.0)


def test_the_levels_the_products_draw_ship_with_the_app():
    """500 mb heights and 850 mb temperatures are baked into catalogs/ by
    scripts/bake_climo_normals.py, so a fresh install can draw an anomaly on
    a day NOAA PSL is having a bad one — 2026-09-20, when every
    psl.noaa.gov/thredds path answered 503 for hours and took both anomaly
    products with it. Cache pointed at nothing, the fetch fused shut: the
    normals still arrive, and what arrives is the atmosphere."""
    import os
    import fb_climo
    for var, lev in (("hgt", 500), ("air", 850)):
        if not os.path.exists(os.path.join(fb_climo._SHIPPED,
                                           fb_climo._stem(var, lev))):
            pytest.skip(f"catalogs/{fb_climo._stem(var, lev)} not baked")

    with mock.patch.object(fb_climo, "_CACHE", os.devnull), \
            mock.patch.object(fb_climo, "_mem", {}), \
            mock.patch.object(fb_climo, "_fetch", _no_psl):
        hgt = fb_climo._load("hgt", 500)
        air = fb_climo._load("air", 850)
        assert fb_climo.available("hgt", 500)

    for c in (hgt, air):
        assert c["ltm"].shape == (365, 73, 144)
        assert c["lat"][0] == 90.0 and c["lon"][0] == 0.0
        assert np.isfinite(c["ltm"]).all()
    # 500 mb heights in meters, 850 mb temperatures in kelvin -- a bake that
    # quietly shipped dam or Celsius would pass every shape check above
    assert 4500.0 < float(hgt["ltm"].min()) and \
        float(hgt["ltm"].max()) < 6100.0
    assert 200.0 < float(air["ltm"].min()) and float(air["ltm"].max()) < 320.0
    # ...and the year is the right way round: July is warmer than January
    # north of the equator, which no transposed or rolled axis survives.
    nh = slice(0, 36)                      # 90N .. 2.5N, the file's own order
    jan = float(air["ltm"][fb_climo.day_index(dt.datetime(2026, 1, 15)),
                           nh].mean())
    jul = float(air["ltm"][fb_climo.day_index(dt.datetime(2026, 7, 15)),
                           nh].mean())
    assert jul - jan > 5.0, (jan, jul)


def test_aifs_is_the_ifs_path_with_its_own_folder_cadence_and_units():
    """ECMWF AIFS rides the IFS reader. What differs is pinned here: the
    product folder (and so the cache keys), a 6-hourly ladder, four cycles,
    and precipitation that is ALREADY millimetres."""
    import datetime as dt
    import fb_ecmwf_open as eo
    import forecast_maps as fm
    md = fm.MODELS["aifs"]
    assert md["kind"] == "ecmwf" and md["product"] == "aifs-single"
    assert md["cycles"] == (0, 6, 12, 18) and md["tp_to_mm"] == 1.0
    assert "tp_to_mm" not in fm.MODELS["ecmwf"]            # metres -> x1000
    run = dt.datetime(2026, 9, 19, 6, tzinfo=dt.timezone.utc)
    was, model = eo.PRODUCT, fm.MODEL
    try:
        eo.set_product("aifs-single")
        assert "/06z/aifs-single/0p25/oper/" in eo.step_url("B", run, 24)
        eo.set_product("ifs")
        assert "/06z/ifs/0p25/oper/" in eo.step_url("B", run, 24)
        fm.MODEL = "aifs"
        assert [fm._snap_ecmwf(h) for h in (0, 4, 9, 148, 400)] == \
            [0, 6, 12, 150, 360]
        fm.MODEL = "ecmwf"
        assert [fm._snap_ecmwf(h) for h in (4, 146, 148)] == [3, 144, 150]
    finally:
        eo.set_product(was)
        fm.MODEL = model


def test_the_idx_road_turns_filter_switches_into_byte_ranges(monkeypatch):
    """The RRFS has no grib-filter CGI. The same 'lev_*/var_*' request is
    answered from the .idx sidecar: pressure levels out of one file, the rest
    out of the other, neighbors in one range, MSLP by whichever name the model
    posts, and APCP's run total told from its bucket by the time column."""
    import datetime as dt
    import forecast_maps as fm
    prs = ("1:0:d=2026091912:HGT:500 mb:6 hour fcst:\n"
           "2:1000:d=2026091912:TMP:500 mb:6 hour fcst:\n"
           "3:2000:d=2026091912:HGT:700 mb:6 hour fcst:\n"
           "4:9000000:d=2026091912:UGRD:500 mb:6 hour fcst:\n"
           "5:9001000:d=2026091912:VGRD:500 mb:6 hour fcst:\n")
    sfc = ("1:0:d=2026091912:MSLET:mean sea level:6 hour fcst:\n"
           "2:500:d=2026091912:APCP:surface:5-6 hour acc fcst:\n"
           "3:900:d=2026091912:APCP:surface:0-6 hour acc fcst:\n"
           "4:1500:d=2026091912:REFC:entire atmosphere (considered as a "
           "single layer):6 hour fcst:\n")
    asked = []

    class R:
        def __init__(self, text=None, content=b""):
            self.text, self.content = text, content

        def raise_for_status(self):
            pass

    def get(url, timeout=0, headers=None, stream=False):
        if url.endswith(".idx"):
            return R(text=prs if "prslev" in url else sfc)
        asked.append(("prs" if "prslev" in url else "sfc", headers["Range"]))
        spans = [s.strip() for s in headers["Range"][len("bytes="):].split(",")]
        if len(spans) == 1:
            return R(content=b"GRIB" + headers["Range"].encode())
        # several ranges in one ask: NOMADS answers multipart/byteranges
        body = b""
        for s in spans:
            a, b = s.split("-")
            a = int(a)
            b = int(b) if b else a + 99          # open-ended: to the file's end
            body += (b"\r\n--XY\r\nContent-Range: bytes %d-%d/%d\r\n\r\n"
                     % (a, b, 9000100)) + (b"GRIB" + s.encode()).ljust(b - a + 1, b".")
        r = R(content=body + b"\r\n--XY--\r\n")
        r.status_code = 206
        r.headers = {"Content-Type": "multipart/byteranges; boundary=XY"}
        r.close = lambda: None
        return r

    monkeypatch.setattr(fm.requests, "get", get)
    monkeypatch.setattr(fm, "_IDX_TEXT", {})
    monkeypatch.setattr(fm, "_IDX_MULTI_OK", True)
    model, run = fm.MODEL, fm.RUN_DT
    try:
        fm.MODEL = "rrfs"
        fm.RUN_DT = dt.datetime(2026, 9, 19, 12, tzinfo=dt.timezone.utc)
        fm._nomads_idx_blob({"lev_500_mb": "on", "var_HGT": "on",
                             "var_TMP": "on", "var_UGRD": "on",
                             "var_VGRD": "on"}, 6)
        # HGT+TMP ride one range (700 mb HGT is not asked for and not
        # bridged: the next wanted message is 9 MB away); U+V ride another,
        # open-ended because V is the file's last message -- and the two
        # ranges go down in ONE request (the gate meters requests)
        assert asked == [("prs", "bytes=0-1999, 9000000-")]
        del asked[:]
        fm._nomads_idx_blob({"lev_mean_sea_level": "on", "var_PRMSL": "on"}, 6)
        assert asked == [("sfc", "bytes=0-499")]            # MSLET answers PRMSL
        del asked[:]
        fm._nomads_idx_blob({"lev_surface": "on", "var_APCP": "on",
                             "_time_re": r"^0-\d+ (hour|day) acc"}, 6)
        assert asked == [("sfc", "bytes=900-1499")]         # the total, not the bucket
        del asked[:]
        fm._nomads_idx_blob({"lev_entire_atmosphere": "on",
                             "var_REFC": "on"}, 6)
        assert asked == [("sfc", "bytes=1500-")]            # the short level name
        with pytest.raises(RuntimeError):
            fm._nomads_idx_blob({"lev_surface": "on", "var_NOPE": "on"}, 6)
    finally:
        fm.MODEL, fm.RUN_DT = model, run


def test_aigfs_rides_the_idx_road_on_its_own_grid_and_cadence():
    """The AIGFS is the second model down the index road. What it changes is
    in its table row, and each has bitten once: a quarter-degree grid must
    not be strided like a 3 km one (its surface chart was a lattice of
    diamonds), it steps by six hours, and it has q where others have RH."""
    import forecast_maps as fm
    md = fm.MODELS["aigfs"]
    assert md["kind"] == "nomads_filter" and set(md["idx"]) == {"prs", "sfc"}
    assert md["ua_stride"] == 1 and md["step_h"] == 6 and md["q_not_rh"]
    assert 50000 in md["plevels"] and 95000 not in md["plevels"]
    assert "cam" not in md and fm.MODELS["rrfs"]["cam"] is True
    model = fm.MODEL
    try:
        fm.MODEL = "aigfs"
        assert fm._feed_step(30) == 6 and fm._accum_cadence() == 6
        fm.MODEL = "rrfs"
        assert fm._feed_step(30) == 1 and fm._accum_cadence() == 1
    finally:
        fm.MODEL = model


def test_the_nbm_is_surface_only_and_its_siblings_stay_out(monkeypatch):
    """The NBM posts every field with probability and percentile siblings
    under the same name; the index road leaves them out unless asked. It has
    no F000 and no pressure levels, and its windows are sums of 6-h buckets."""
    import datetime as dt
    import forecast_maps as fm
    md = fm.MODELS["nbm"]
    assert md["surface_only"] and md["first_fhr"] == 1 and md["wind_sd"]
    assert set(md["idx"]) == {"sfc"}
    idx = ("1:0:d=2026091912:TMP:2 m above ground:12 hour fcst:\n"
           "2:100:d=2026091912:TMP:2 m above ground:12 hour fcst:ens std dev\n"
           "3:200:d=2026091912:APCP:surface:6-12 hour acc fcst:\n"
           "4:300:d=2026091912:APCP:surface:6-12 hour acc fcst:prob >0.254:"
           "prob fcst 255/255\n"
           "5:400:d=2026091912:APCP:surface:11-12 hour acc fcst:\n")
    asked = []

    class R:
        def __init__(self, text=None, content=b""):
            self.text, self.content = text, content

        def raise_for_status(self):
            pass

    def get(url, timeout=0, headers=None):
        if url.endswith(".idx"):
            return R(text=idx)
        asked.append(headers["Range"])
        return R(content=b"GRIB")

    monkeypatch.setattr(fm.requests, "get", get)
    monkeypatch.setattr(fm, "_IDX_TEXT", {})
    model, run = fm.MODEL, fm.RUN_DT
    try:
        fm.MODEL = "nbm"
        fm.RUN_DT = dt.datetime(2026, 9, 19, 12, tzinfo=dt.timezone.utc)
        fm._nomads_idx_blob({"lev_2_m_above_ground": "on", "var_TMP": "on"}, 12)
        assert asked == ["bytes=0-99"]                  # not the std dev
        del asked[:]
        fm._nomads_idx_blob({"lev_surface": "on", "var_APCP": "on",
                             "_time_re": r"^6-12 hour acc fcst$"}, 12)
        assert asked == ["bytes=200-299"]               # not the probability,
        del asked[:]                                    # not the 1-h bucket
        fm._nomads_idx_blob({"lev_2_m_above_ground": "on", "var_TMP": "on",
                             "_extra_re": "std dev"}, 12)
        assert asked == ["bytes=100-199"]               # ...unless asked
        assert [fm._feed_step(h) for h in (12, 36, 40, 192, 200)] == \
            [1, 1, 3, 3, 6]
        assert fm._nbm_accum("APCP", ("tp",), 6, 15, "rain") is None  # off-ladder
        assert fm._level_ok(50000) is False
    finally:
        fm.MODEL, fm.RUN_DT = model, run


def test_icon_on_the_model_row_names_its_run_and_skips_the_blend_gates():
    """As a tier, ICON is gated (blend switch, analysis-only); as a MODEL it
    names its run and neither gate applies. Its scattered points are gridded
    before anything contours them, and its windows difference the run total."""
    import datetime as dt
    import forecast_maps as fm
    import weather_maps as wm
    md = fm.MODELS["icon"]
    assert md["kind"] == "icon" and md["cycles"] == (0, 12) and md["max_fhr"] == 180
    run = dt.datetime(2026, 9, 19, 0, tzinfo=dt.timezone.utc)
    seen = []
    keep = (wm._icon_download, wm._icon_global_coords, wm._ICON_BLEND,
            wm.FORECAST_HOUR, fm.MODEL, fm.RUN_DT, fm.FHR)
    try:
        wm._icon_download = lambda url: (seen.append(url), None)[1]
        wm._icon_global_coords = lambda: (np.zeros(3), np.zeros(3))
        wm._ICON_BLEND, wm.FORECAST_HOUR = False, 48        # both gates shut
        assert wm.fetch_icon_upper(50000, [-130, -60, 20, 55]) is None
        assert seen == []                                   # the tier stayed out
        wm.fetch_icon_upper(50000, [-130, -60, 20, 55], run=(run, 48))
        assert seen and "2026091900_048_500_FI" in seen[0]  # the model did not
        fm.MODEL, fm.RUN_DT, fm.FHR = "icon", run, 48
        assert [fm._feed_step(h) for h in (6, 78, 81)] == [1, 1, 3]
        fm._ICON_MESH.clear()
        gy, gx = np.mgrid[20:22:0.5, -100:-98:0.5]
        fm._ICON_MESH[("TOT_PREC", 48)] = (np.full(gx.shape, 30.0), gy, gx)
        fm._ICON_MESH[("TOT_PREC", 24)] = (np.full(gx.shape, 12.0), gy, gx)
        amt, _la, _lo = fm.fetch_accum_precip("total", 24, 48)
        assert float(amt.max()) == 18.0 and float(amt.min()) == 18.0
        assert fm.fetch_accum_precip("conv", 24, 48) is None
    finally:
        (wm._icon_download, wm._icon_global_coords, wm._ICON_BLEND,
         wm.FORECAST_HOUR, fm.MODEL, fm.RUN_DT, fm.FHR) = keep
        fm._ICON_MESH.clear()


def test_an_anomaly_is_taken_at_the_normals_scale():
    """anomaly_maps' Matching Rule 2, on the Charts-page anomalies too: a
    one-cell spike in a 0.25 degree field is terrain or noise against a 2.5
    degree normal, and must not come out as a 20-degree anomaly."""
    import weather_maps as wm
    temp = np.full((81, 81), 280.0)
    temp[40, 40] = 300.0
    raw = wm.anomaly_display(None, temp, 280.0, "temp_anomaly")
    assert raw[40, 40] == pytest.approx(20.0)
    matched = wm.anomaly_display(None, temp, 280.0, "temp_anomaly",
                                 grid_res=0.25)
    assert np.isnan(matched[40, 40]) or matched[40, 40] < 2.5
    # a synoptic-scale departure survives the low-pass intact
    broad = np.full((81, 81), 280.0) + 10.0
    out = wm.anomaly_display(None, broad, 280.0, "temp_anomaly", grid_res=0.25)
    assert out[40, 40] == pytest.approx(10.0, abs=0.01)


def test_the_gefs_mean_and_its_spread_files_ride_one_road(monkeypatch):
    """Every record in the GEFS mean files is marked 'ens mean', which the
    index road would otherwise drop as a statistical sibling; the spread
    charts ask the SAME request of the gespr files; one file holds pressure
    and surface levels, so it is asked once; and "latest" is judged by the
    hour being drawn, because the mean posts for two hours."""
    import datetime as dt
    import forecast_maps as fm
    md = fm.MODELS["gefs"]
    assert md["kind"] == "nomads_filter" and md["ens"] and md["bucket6"]
    avg = ("1:0:d=2026091906:HGT:500 mb:24 hour fcst:ens mean\n"
           "2:500:d=2026091906:PRMSL:mean sea level:24 hour fcst:ens mean\n")
    spr = ("1:0:d=2026091906:HGT:500 mb:24 hour fcst:ens std dev\n"
           "2:700:d=2026091906:PRMSL:mean sea level:24 hour fcst:ens std dev\n")
    asked, heads = [], []

    class R:
        status_code = 200

        def __init__(self, text=None, content=b""):
            self.text, self.content = text, content

        def raise_for_status(self):
            pass

    def get(url, timeout=0, headers=None):
        if url.endswith(".idx"):
            return R(text=spr if "gespr" in url else avg)
        asked.append(("spr" if "gespr" in url else "avg", headers["Range"]))
        return R(content=b"GRIB")

    def head(url, timeout=0, allow_redirects=True):
        heads.append(url)
        r = R()
        r.status_code = 404 if "t12z" in url else 200      # 12Z still posting
        return r

    monkeypatch.setattr(fm.requests, "get", get)
    monkeypatch.setattr(fm.requests, "head", head)
    monkeypatch.setattr(fm, "_IDX_TEXT", {})
    model, run = fm.MODEL, fm.RUN_DT
    try:
        fm.MODEL = "gefs"
        fm.RUN_DT = dt.datetime(2026, 9, 19, 6, tzinfo=dt.timezone.utc)
        fm._nomads_idx_blob({"lev_500_mb": "on", "lev_mean_sea_level": "on",
                             "var_HGT": "on", "var_PRMSL": "on"}, 24)
        assert asked == [("avg", "bytes=0-")]        # one file, one request
        del asked[:]
        fm._nomads_idx_blob({"lev_500_mb": "on", "var_HGT": "on",
                             "_file": "spr"}, 24)
        assert asked == [("spr", "bytes=0-699")]
        assert [fm._feed_step(h) for h in (120, 240, 246)] == [3, 3, 6]
        fm.RUN_DT = None
        fm._nomads_resolve_run(need_fhr=168)
        assert heads and all("f168" in u for u in heads)   # the far hour asked
        assert fm.RUN_DT is not None and fm.RUN_DT.hour != 12
    finally:
        fm.MODEL, fm.RUN_DT = model, run


def test_the_rrfs_ensemble_is_read_member_by_member_and_serves_only_ensembles(
        monkeypatch):
    """Five storm-scale runs are drawn together or not at all: the model is
    ens_only, each member lives in its own folder (and its own cache key),
    and its records are marked ENS=+n."""
    import datetime as dt
    import forecast_maps as fm
    md = fm.MODELS["rrfsens"]
    assert md["ens_only"] and md["members"] == (1, 2, 3, 4, 5) and md["cam"]
    assert {"ensrefc", "ensuh", "ensqpf", "ensgust"} == fm._ENS_ONLY_CMDS
    assert fm._ENS_ONLY_CMDS <= set(fm.COMMANDS)
    urls = []

    class R:
        def __init__(self, text=None, content=b""):
            self.text, self.content = text, content

        def raise_for_status(self):
            pass

    def get(url, timeout=0, headers=None):
        urls.append(url)
        if url.endswith(".idx"):
            return R(text="1:0:d=2026091912:REFC:entire atmosphere (considered "
                          "as a single layer):9 hour fcst:ENS=+3\n")
        return R(content=b"GRIB")

    monkeypatch.setattr(fm.requests, "get", get)
    monkeypatch.setattr(fm, "_IDX_TEXT", {})
    model, run, mem = fm.MODEL, fm.RUN_DT, fm._IDX_MEMBER
    try:
        fm.MODEL = "rrfsens"
        fm.RUN_DT = dt.datetime(2026, 9, 19, 12, tzinfo=dt.timezone.utc)
        fm._IDX_MEMBER = 3
        fm._nomads_idx_blob({"lev_entire_atmosphere": "on", "var_REFC": "on"}, 9)
        assert all("/m003/rrfs.t12z.m003.2dfldnomads.3km.f009" in u for u in urls)
        # a single-run model on the same road is untouched by the member slot
        fm.MODEL = "rrfs"
        del urls[:]
        monkeypatch.setattr(fm, "_IDX_TEXT", {})
        try:
            fm._nomads_idx_blob({"lev_entire_atmosphere": "on",
                                 "var_REFC": "on"}, 9)
        except RuntimeError:
            pass                       # ENS-marked record: not a plain field
        assert urls and "/m00" not in urls[0]
    finally:
        fm.MODEL, fm.RUN_DT, fm._IDX_MEMBER = model, run, mem


def test_aigefs_is_a_table_row_made_of_two_others():
    """The AI ensemble is the AIGFS's files posted the GEFS's way, and needed
    no code: if either parent's keys change, this says so."""
    import forecast_maps as fm
    a, g, e = (fm.MODELS[k] for k in ("aigfs", "gefs", "aigefs"))
    for k in ("ua_stride", "step_h", "q_not_rh", "omega", "plevels"):
        assert e[k] == a[k], k                       # the AIGFS's grid and fields
    for k in ("ens", "bucket6", "idx_extra"):
        assert e[k] == g[k], k                       # the GEFS's way of posting
    assert e["idx_alt"]["spr"]["extra"] == g["idx_alt"]["spr"]["extra"]
    assert e["idx"]["prs"] != e["idx"]["sfc"]        # two files here, not one
    assert ".spr." in e["idx_alt"]["spr"]["sfc"] and "ens_only" not in e


def test_the_rrfs_tier_reaches_alaska_hawaii_and_puerto_rico(monkeypatch):
    """us_weather_maps' three outlying sectors are no longer "GFS and nothing
    finer": the RRFS posts a grid over each. The tier picks the domain the
    frame overlaps, finds the newest hourly run landing on the chart's hour,
    asks for one level's five fields as a byte range, and says nothing at all
    for a frame it does not reach."""
    import datetime as dt
    import us_weather_maps as us
    import weather_maps as wm
    assert wm._rrfs_domain_for(list(us.US_SECTORS["alaska"][1])) == "ak"
    assert wm._rrfs_domain_for(list(us.US_SECTORS["hawaii"][1])) == "hi"
    assert wm._rrfs_domain_for(list(us.US_SECTORS["prcarib"][1])) == "pr"
    assert wm._rrfs_domain_for([0.0, 40.0, 35.0, 70.0]) is None       # Europe
    assert wm.fetch_rrfs_upper(50000, [0.0, 40.0, 35.0, 70.0]) is None
    heads = []

    class R:
        status_code = 200

    def head(url, timeout=0, allow_redirects=True):
        heads.append(url)
        r = R()
        r.status_code = 200 if ".t13z." in url else 404    # 14Z, 15Z not up yet
        return r

    monkeypatch.setattr(wm.requests, "head", head)
    monkeypatch.setattr(wm, "_rrfs_run_cache", {})
    real = wm.datetime

    class Clock(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 9, 19, 16, 20, tzinfo=dt.timezone.utc)

    monkeypatch.setattr(wm, "datetime", Clock)
    run = wm._rrfs_resolve("hi", real(2026, 9, 19, 16, tzinfo=dt.timezone.utc))
    assert run == (real(2026, 9, 19, 13, tzinfo=dt.timezone.utc), 3)
    assert "prslev.2p5km.f003.hi.grib2.idx" in heads[-1]
    assert "prslev.3km." in wm._RRFS_FILE.format(hh=13, res="3km", fhr=3,
                                                  dom="ak")


def test_wpc_qpf_takes_the_newest_issuance_of_each_kind(monkeypatch):
    """WPC's directory holds several days of issuances; the newest file of a
    kind is the forecast in force. The five charts are current-only (there is
    no archive to scroll) and every one has a parser and a runner."""
    import weather_maps as wm
    listing = ('<a href="p24m_2026091900f024.grb">x</a>'
               '<a href="p24m_2026091912f024.grb">x</a>'
               '<a href="p24m_2026092000f096.grb">x</a>'      # no f024 of its own
               '<a href="p120m_2026091912f120.grb">x</a>')

    class R:
        text = listing

        def raise_for_status(self):
            pass

    monkeypatch.setattr(wm.requests, "get", lambda *a, **k: R())
    issued, url = wm._wpc_qpf_newest("p24m", 24)
    assert url.endswith("p24m_2026091912f024.grb") and issued.hour == 12
    assert wm._wpc_qpf_newest("p168m", 168) is None
    for sub in wm.WPC_QPF:
        assert sub in wm._CURRENT_ONLY and callable(getattr(wm, f"run_{sub}"))


def test_wpc_winter_probabilities_are_wired_and_read_percent_either_way(
        monkeypatch):
    """Six current-only charts off WPC's 'latest' PWPF names. The grids were
    all zero when this was written (September), so the one thing a picture
    could not check is pinned here: a field posted as a FRACTION is drawn as
    a percent, and a blank field still gets its chart and says why."""
    import weather_maps as wm
    for sub, (stem, end_h, _what, _day) in wm.WPC_WINTER.items():
        assert sub in wm._CURRENT_ONLY and callable(getattr(wm, f"run_{sub}"))
        assert end_h in (24, 48, 72) and stem.startswith(("psnow24", "picez24"))
    seen = {}
    lat, lon = np.mgrid[30:40:1.0, -100:-90:1.0]

    def chart(lon_, lat_, field, bounds, colors, over, title, src, *rest):
        seen.update(max=float(np.nanmax(field)), src=src, title=title)
        return "x.png"

    monkeypatch.setattr(wm, "_wpc_chart", chart)
    monkeypatch.setattr(wm, "_wpc_grid",
                        lambda url: (np.full(lat.shape, 0.6), lat, lon))
    wm.generate_wpc_winter_map("wpcsnow2")
    assert seen["max"] == pytest.approx(60.0) and "max 60%" in seen["src"]
    monkeypatch.setattr(wm, "_wpc_grid",
                        lambda url: (np.zeros(lat.shape), lat, lon))
    wm.generate_wpc_winter_map("wpcice1")
    assert "no chance of it" in seen["src"] and "Ice" in seen["title"]


def test_the_canadian_models_are_named_files_on_a_dated_path(monkeypatch):
    """MSC's Datamart posts one GRIB per variable per level per hour under a
    dated path. The URL is the whole contract, so it is pinned; "latest" asks
    about the hour being drawn; and precipitation windows difference the run
    total."""
    import datetime as dt
    import forecast_maps as fm
    run = dt.datetime(2026, 9, 19, 12, tzinfo=dt.timezone.utc)
    keep = (fm.MODEL, fm.RUN_DT, fm.FHR)
    heads = []
    try:
        fm.MODEL, fm.RUN_DT, fm.FHR = "gdps", run, 48
        assert fm._msc_url("GeopotentialHeight", "IsbL-0500", 48) == (
            "https://dd.weather.gc.ca/20260919/WXO-DD/model_gdps/15km/12/048/"
            "20260919T12Z_MSC_GDPS_GeopotentialHeight_IsbL-0500_LatLon0.15_"
            "PT048H.grib2")
        fm.MODEL = "rdps"
        assert "model_rdps/10km/12/006/" in fm._msc_url("AirTemp", "AGL-2m", 6)
        assert fm._msc_url("AirTemp", "AGL-2m", 6).endswith(
            "_MSC_RDPS_AirTemp_AGL-2m_RLatLon0.09_PT006H.grib2")
        assert fm.MODELS["rdps"]["kind"] == fm.MODELS["gdps"]["kind"] == "msc"

        class R:
            status_code = 200

        def head(url, timeout=0, allow_redirects=True):
            heads.append(url)
            return R()

        monkeypatch.setattr(fm.requests, "head", head)
        fm.RUN_DT = None
        fm._msc_resolve_run(need_fhr=50)
        assert "PT048H" in heads[0]                # snapped to the 3-h ladder
        fm.MODEL, fm.RUN_DT = "gdps", run
        gy, gx = np.mgrid[30:32:0.5, -100:-98:0.5]
        fm._MSC_FIELDS.clear()
        fm._MSC_FIELDS[("Precip-Accum", "Sfc", 48)] = (np.full(gx.shape, 40.0), gy, gx)
        fm._MSC_FIELDS[("Precip-Accum", "Sfc", 24)] = (np.full(gx.shape, 15.0), gy, gx)
        amt, _a, _b = fm.fetch_accum_precip("total", 24, 48)
        assert float(amt.min()) == float(amt.max()) == 25.0
    finally:
        fm.MODEL, fm.RUN_DT, fm.FHR = keep
        fm._MSC_FIELDS.clear()


def test_a_pinned_run_is_checked_on_the_models_own_feed(monkeypatch):
    """--run on ICON asks DWD, on the Canadian models the Datamart (at the
    hour being drawn, snapped to the model's step), never ECMWF's mirrors: a
    cycle ECMWF skipped is not ICON's problem, and one ECMWF has is no sign
    the Datamart has posted."""
    import datetime as dt
    import forecast_maps as fm
    run = dt.datetime(2026, 9, 19, 12, tzinfo=dt.timezone.utc)
    keep = (fm.MODEL, fm.RUN_DT, fm.RUN_PIN)
    heads, status = [], {"code": 200}

    class R:
        @property
        def status_code(self):
            return status["code"]

    def head(url, timeout=0, allow_redirects=True):
        heads.append(url)
        return R()

    def ecmwf(_run):
        raise AssertionError("pin probed ECMWF's mirrors")

    monkeypatch.setattr(fm.requests, "head", head)
    monkeypatch.setattr(fm, "_ecmwf_posted", ecmwf)
    try:
        fm.RUN_PIN = run
        for model, host, want in (("icon", "opendata.dwd.de", "_2026091912_000_"),
                                  ("gdps", "dd.weather.gc.ca", "PT048H"),
                                  ("rdps", "dd.weather.gc.ca", "PT048H"),
                                  ("geps", "dd.weather.gc.ca", "P048_")):
            fm.MODEL, fm.RUN_DT = model, None
            heads.clear()
            status["code"] = 200
            fm._apply_run_pin(need_fhr=50)
            assert fm.RUN_DT == run
            assert heads and host in heads[0] and want in heads[0], (model, heads)
            status["code"] = 404                   # not posted yet
            fm.RUN_DT = None
            with pytest.raises(RuntimeError, match="isn't reachable"):
                fm._apply_run_pin(need_fhr=50)
            assert fm.RUN_DT is None
    finally:
        fm.MODEL, fm.RUN_DT, fm.RUN_PIN = keep


def test_the_met_office_model_is_a_file_per_field_per_hour(monkeypatch):
    """The UKMET's bucket names every file by its run, its VALID time and its
    lead; the URL is the whole contract, so it is pinned. Its precipitation is
    only ever the bucket ending at a step, so a window sums them -- and one
    that does not start and end on a posted step is refused, not guessed."""
    import datetime as dt
    import forecast_maps as fm
    run = dt.datetime(2026, 9, 24, 12, tzinfo=dt.timezone.utc)
    keep = (fm.MODEL, fm.RUN_DT, fm.FHR)
    heads = []
    try:
        fm.MODEL, fm.RUN_DT, fm.FHR = "ukmo", run, 24
        assert fm._ukmo_url("pressure_at_mean_sea_level", 24) == (
            "https://met-office-atmospheric-model-data.s3.eu-west-2."
            "amazonaws.com/global-deterministic-10km/20260924T1200Z/"
            "20260925T1200Z-PT0024H00M-pressure_at_mean_sea_level.nc")
        ladder = fm._ukmo_ladder()
        assert ladder[:3] == [0, 1, 2] and 54 in ladder and 55 not in ladder
        assert 57 in ladder and 144 in ladder and 147 not in ladder
        assert ladder[-1] == fm.MODELS["ukmo"]["max_fhr"] == 168
        assert [fm._ukmo_bucket(h) for h in (1, 54, 57, 144, 150)] == \
            [1, 1, 3, 3, 6]
        # the hour snap lands on the ladder at every cadence change
        assert [fm._preflight_hours([h], "mslp")[0] for h in (55, 56, 145,
                                                              148)] == \
            [54, 57, 144, 150]

        class R:
            status_code = 200

        class S:
            def head(self, url, timeout=0):
                heads.append(url)
                return R()

        monkeypatch.setattr(fm, "_ukmo_session", lambda: S())
        fm.RUN_DT = None
        fm._ukmo_resolve_run(need_fhr=56)
        assert "PT0057H00M" in heads[0]            # the next posted step
        fm.RUN_DT = run

        gy, gx = np.mgrid[30:32:0.5, -100:-98:0.5]
        fm._UKMO_FIELDS.clear()
        for s in (55, 57, 60, 63):
            fm._UKMO_FIELDS[(f"precipitation_accumulation-PT"
                             f"{fm._ukmo_bucket(s):02d}H", None, s)] = (
                np.full(gx.shape, 0.002, np.float32), gy, gx)  # metres
        amt, _a, _b = fm.fetch_accum_precip("total", 54, 60)
        assert amt.dtype == np.float32
        assert float(amt.max()) == pytest.approx(4.0)  # two 3 h buckets, mm
        assert fm.fetch_accum_precip("total", 55, 60) is None   # not a step
        assert fm.fetch_accum_precip("conv", 54, 60) is None    # rates only
    finally:
        fm.MODEL, fm.RUN_DT, fm.FHR = keep
        fm._UKMO_FIELDS.clear()


def test_the_met_office_files_are_read_a_level_and_a_box_at_a_time(tmp_path):
    """No UKMET file is downloaded whole: h5py reads them through HTTP ranges,
    so a pressure-level file's one level and the fetch box inside it are all
    that cross the wire. Checked against a file of the bucket's own shape
    (south-to-north rows, -180..180 columns, a 'pressure' axis in Pa, float32
    data with a fill value)."""
    h5py = pytest.importorskip("h5py")
    import forecast_maps as fm
    lat = np.arange(-89.5, 90.0, 1.0, dtype=np.float32)
    lon = np.arange(-179.5, 180.0, 1.0, dtype=np.float32)
    p = np.array([100000.0, 85000.0, 50000.0], dtype=np.float32)
    data = np.zeros((3, lat.size, lon.size), np.float32)
    data[2] = lat[:, None] + 1000.0 * (lon[None, :] > 0)
    data[2, 120, 190] = -32768.0
    path = tmp_path / "gh.nc"
    with h5py.File(path, "w") as h:
        h["latitude"], h["longitude"], h["pressure"] = lat, lon, p
        v = h.create_dataset("geopotential_height", data=data,
                             chunks=(1, 30, 30), compression="gzip")
        v.attrs["_FillValue"] = np.float32(-32768.0)
    blob = path.read_bytes()
    asked = []

    class Resp:
        def __init__(self, a, b):
            self.content = blob[a:b + 1]
            self.headers = {"Content-Range": f"bytes {a}-{b}/{len(blob)}"}
            self.status_code = 206

        def raise_for_status(self):
            pass

    class Sess:
        def get(self, url, headers=None, timeout=0):
            a, b = map(int, headers["Range"][6:].split("-"))
            asked.append((a, b))
            return Resp(a, b)

    orig = fm._ukmo_session
    fm._ukmo_session = lambda: Sess()
    try:
        a, la, lo = fm._ukmo_read("x", 50000.0, [10.0, 20.0, 25.0, 35.0])
        assert fm._ukmo_read("x", 70000.0, [10.0, 20.0, 25.0, 35.0]) is None
    finally:
        fm._ukmo_session = orig
    assert a.dtype == np.float32 and a.shape == (la.size, lo.size)
    assert la[0] <= 25.0 and la[-1] >= 35.0 and la[-1] - la[0] < 14
    assert lo[0] <= 10.0 and lo[-1] >= 20.0 and lo[-1] - lo[0] < 14
    assert np.allclose(a[:, 0], la + 1000.0)   # the level asked for, not 1000
    assert np.isnan(a[np.searchsorted(la, 30.5), np.searchsorted(lo, 10.5)])
    assert all(b - a0 < (1 << 20) for a0, b in asked)


def test_the_met_office_winds_and_credit():
    """Winds come as a speed and the direction they blow FROM; a westerly is
    positive u. The licence (CC BY-SA 4.0, Crown copyright) rides in the model
    table, and weather_maps draws whatever CREDIT_HOOK names on the map."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import forecast_maps as fm
    import weather_maps as wm
    u, v = fm._ukmo_uv(np.float32([10.0, 10.0]), np.float32([270.0, 180.0]))
    assert u[0] == pytest.approx(10.0) and v[0] == pytest.approx(0.0, abs=1e-5)
    assert u[1] == pytest.approx(0.0, abs=1e-5) and v[1] == pytest.approx(10.0)
    credit = fm.MODELS["ukmo"]["credit"]
    assert "Crown copyright" in credit and "CC BY-SA 4.0" in credit
    keep = wm.CREDIT_HOOK
    fig, ax = plt.subplots()
    try:
        wm.CREDIT_HOOK = lambda: credit
        wm._draw_data_credit(fig, ax)
        assert credit in [t.get_text() for t in ax.texts]
        wm.CREDIT_HOOK = lambda: None
        wm._draw_data_credit(fig, ax)
        assert len(ax.texts) == 1
    finally:
        wm.CREDIT_HOOK = keep
        plt.close(fig)


def test_the_display_smoother_never_reads_its_fill_value():
    """scipy's zoom samples past the last input row for some shapes and, with
    its default constant mode, reads 0 there. On the coordinate arrays that
    was latitude 0.0 along the top of a UKMET Europe box, and contourf drew
    the precipitation as stripes across the whole map."""
    import forecast_maps as fm
    la1 = np.float32(34.0) + np.arange(429, dtype=np.float32) * np.float32(
        0.09375)
    lo1 = np.float32(-27.0) + np.arange(528, dtype=np.float32) * np.float32(
        0.140625)
    lo2, la2 = np.meshgrid(lo1, la1)
    _f, la, lo = fm._smooth_for_display(np.zeros(la2.shape), la2, lo2)
    assert (np.diff(la[:, 0]) > 0).all() and (np.diff(lo[0]) > 0).all()
    assert la.max() == pytest.approx(float(la1[-1]), abs=1e-4)


def test_flash_density_means_the_same_thing_at_every_latitude():
    """Flashes per 100 km2 per hour, on the cell's TRUE area: the same ten
    flashes in one 0.1 degree cell are a denser storm in Minnesota (a smaller
    cell) than in Florida, and half an hour of them is twice the hourly rate."""
    import weather_maps as wm
    ext = [-100.0, -80.0, 24.0, 50.0]
    lon = np.r_[np.full(10, -90.05), np.full(10, -90.05)]
    lat = np.r_[np.full(10, 27.05), np.full(10, 47.05)]
    d, lon2d, lat2d = wm.glm_flash_density(lon, lat, ext, minutes=30)
    j = int(np.argmin(np.abs(lon2d[0] - -90.05)))
    fl = d[int(np.argmin(np.abs(lat2d[:, 0] - 27.05))), j]
    mn = d[int(np.argmin(np.abs(lat2d[:, 0] - 47.05))), j]
    assert fl > 0 and mn > fl
    assert mn / fl == pytest.approx(np.cos(np.radians(27.05))
                                    / np.cos(np.radians(47.05)), rel=1e-3)
    hour, _a, _b = wm.glm_flash_density(lon, lat, ext, minutes=60)
    assert d.max() == pytest.approx(2.0 * hour.max())
    area = (0.1 * 111.195) ** 2 * np.cos(np.radians(27.05))
    assert fl == pytest.approx(10.0 / area * 100.0 / 0.5, rel=1e-6)
    empty, _a, _b = wm.glm_flash_density(np.array([]), np.array([]), ext, 30)
    assert float(empty.max()) == 0.0 and "glmdens" in wm._CURRENT_ONLY


def test_the_ims_window_takes_the_boxs_edge_not_its_corners():
    """On a polar grid the corners of a lat/lon box are not its extremes: the
    southern edge bulges outward between them. ims_window projects the whole
    edge, so the mid-longitude point of the southern edge is inside the piece
    it cuts, and a box south of the equator is refused."""
    import snow_maps as sm
    import cartopy.crs as ccrs
    x = np.arange(-12286000.0, 12286001.0, 4000.0)
    y = x.copy()
    cat = np.zeros((y.size, x.size), dtype="int8")
    ext = [-125.0, -66.5, 24.5, 53.0]
    sub, imx = sm.ims_window(cat, x, y, ext)
    # the grid's own meridian (80 W) is where a southern edge reaches lowest
    mid = sm.IMS_CRS.transform_point(-80.0, 24.5, ccrs.PlateCarree())
    assert imx[0] <= mid[0] <= imx[1] and imx[2] <= mid[1] <= imx[3]
    corners = [sm.IMS_CRS.transform_point(lo, 24.5, ccrs.PlateCarree())
               for lo in (-125.0, -66.5)]
    # ...and the corners alone would have cut it off: a parallel is a circle
    # on this projection, so between two corners it dips BELOW both of them
    assert mid[1] < min(c[1] for c in corners) - 100000.0
    assert sub.shape[0] < y.size and sub.shape[1] < x.size
    assert "ims" in sm._PRODUCTS and sm.IMS_SNOW == 4 and sm.IMS_ICE == 3
    with pytest.raises(SystemExit):
        sm.render_ims("australia")


def test_mur_asks_for_what_a_plate_can_show():
    """A basin at 1 km is fifty million cells. The plate asks ERDDAP for every
    Nth point, N from the frame's width, and the chart quotes it."""
    import sst_anomaly as sa
    import fb_tropchart as ft
    assert sa.mur_stride((-100.0, 5.0, 5.0, 50.0)) == 6          # the Atlantic plate
    assert sa.mur_stride((-98.0, -80.0, 18.0, 31.0)) == 1        # a Gulf-sized box
    url = sa.mur_url((-100.0, 5.0, 5.0, 50.0), 6)
    assert url.endswith("analysed_sst[(last)][(5.00):6:(50.00)]"
                        "[(-100.00):6:(5.00)]")
    assert sa.MODES["mur"]["stem"] == "sst_mur_1km"
    for slug in ft.basin_choices():                 # every plate fits the cap
        ext = ft.BASINS[ft.basin_slug(slug)]["extent"]
        cols = (ext[1] - ext[0]) / 0.01 / sa.mur_stride(ext)
        assert cols <= sa.MUR_MAX_COLS + 1


def test_the_snowfall_analysis_takes_the_newest_file_and_last_months_on_the_first(
        monkeypatch):
    """NOHRSC files by month. The newest analysis of a kind is the one that
    ENDS latest -- and on the first of a month the new folder is empty, so the
    previous month's is read instead of reporting that nothing was posted."""
    import snow_maps as sm
    asked = []
    this_month = sm.datetime.now(sm.timezone.utc).strftime("%Y%m")

    class R:
        def __init__(self, status, text="", content=b""):
            self.status_code, self.text, self.content = status, text, content

        def raise_for_status(self):
            pass

    def get(url, timeout=0):
        asked.append(url)
        if url.endswith("/"):
            if f"/{this_month}/" in url:
                return R(200, "<html>nothing yet</html>")
            return R(200, '<a href="sfav2_CONUS_72h_2026083100.nc">'
                          '<a href="sfav2_CONUS_72h_2026083112.nc">'
                          '<a href="sfav2_CONUS_72h_2026083112_grid184.nc">')
        raise RuntimeError("stop at the data request")

    monkeypatch.setattr(sm.requests, "get", get)
    with pytest.raises(RuntimeError, match="stop at the data request"):
        sm.fetch_nsa("obsnow72")
    assert asked[-1].endswith("sfav2_CONUS_72h_2026083112.nc")   # not the 00Z,
    assert f"/{this_month}/" not in asked[-1]                     # not grid184
    assert set(sm.NSA_KINDS) <= set(sm._PRODUCTS)
    assert len(sm.SEASON_LEVELS) == len(sm.SNOWFALL_LEVELS)       # one ramp
    with pytest.raises(SystemExit):
        sm.render_obsnow24("europe")


def test_a_surface_tier_is_named_only_if_it_blended(monkeypatch):
    """The surface title says what is on screen: 'GFS/RRFS Blend' when ICON
    did not blend and the RRFS did, 'GFS/ICON/RRFS Blend' when both did, and
    plain 'GFS' when a tier was asked for and had nothing for the frame."""
    import weather_maps as wm
    gy, gx = np.mgrid[18.0:23.0:0.1, -160.0:-154.0:0.1]
    base = lambda v: np.full(gx.shape, float(v))                # noqa: E731
    ty, tx = np.mgrid[19.0:22.0:0.05, -159.0:-155.0:0.05]
    tier = {"lat": ty, "lon": tx, "temp_f": np.full(tx.shape, 50.0),
            "dp_f": None, "u_kt": None, "v_kt": None,
            "mslp_hpa": np.full(tx.shape, 1000.0)}
    monkeypatch.setattr(wm, "blend_grid_res", lambda: 0.1)
    monkeypatch.setattr(wm, "fetch_icon_surface", lambda ext: None)
    monkeypatch.setattr(wm, "SFC_EXTRA_TIERS", ((lambda ext: tier, "RRFS"),))
    out = wm.blend_icon_surface(gy, gx, base(80), base(70), base(5), base(5),
                                base(1015), [-160, -154, 18, 23])
    assert wm._SFC_SOURCE_TAG == "GFS/RRFS Blend"
    t = out[2]
    assert t[25, 30] == pytest.approx(50.0, abs=0.5)     # inside the tier
    assert t[2, 2] == pytest.approx(80.0, abs=0.01)      # outside: the base
    assert out[3][25, 30] == 70.0                        # a field it lacks stays
    monkeypatch.setattr(wm, "fetch_icon_surface", lambda ext: tier)
    monkeypatch.setattr(wm, "_ICON_BLEND", True)
    wm.blend_icon_surface(gy, gx, base(80), base(70), base(5), base(5),
                          base(1015), [-160, -154, 18, 23])
    assert wm._SFC_SOURCE_TAG == "GFS/ICON/RRFS Blend"
    monkeypatch.setattr(wm, "fetch_icon_surface", lambda ext: None)
    monkeypatch.setattr(wm, "SFC_EXTRA_TIERS", ((lambda ext: None, "RRFS"),))
    wm.blend_icon_surface(gy, gx, base(80), base(70), base(5), base(5),
                          base(1015), [-160, -154, 18, 23])
    assert wm._SFC_SOURCE_TAG == "GFS"
    wm._SFC_SOURCE_TAG = "GFS"


# ---- NOAA's air-quality model (fb_aqm) -----------------------------------
def test_the_aqm_is_walked_by_its_own_message_lengths():
    """The AQM posts no .idx, so the index is read off each GRIB2 message's
    section 0 -- and a file whose lengths do not add up to its size (still
    being written) is refused rather than half-read."""
    import struct
    import fb_aqm

    def msg(n):
        return b"GRIB" + b"\x00\x00\x00\x02" + struct.pack(">Q", n) \
            + b"\x00" * (n - 16)
    blob = msg(40) + msg(100) + msg(64)
    get = lambda u, a, b: blob[a:b + 1]
    assert fb_aqm.walk("u", get=get, head=lambda u: len(blob)) == [
        (0, 40), (40, 100), (140, 64)]
    assert fb_aqm.walk("u", get=get, head=lambda u: len(blob) - 10) is None
    assert fb_aqm.walk("u", get=get, head=lambda u: None) is None


def test_the_aqm_run_picked_is_one_that_reaches_the_hour(monkeypatch):
    import fb_aqm
    from datetime import datetime, timezone
    now = datetime(2026, 9, 19, 19, 0, tzinfo=timezone.utc)
    runs = fb_aqm.candidate_runs(now)
    assert [r.hour for r in runs[:3]] == [12, 6, 12] and runs[0].day == 19
    monkeypatch.setattr(fb_aqm, "message_index", lambda k, r, g=227: [(0, 1)])
    # the run's own hour is not in it (hour 1 ENDS an hour after the run)
    run, _ = fb_aqm.resolve_run("pm25", need=runs[0], now=now)
    assert run == runs[1]
    far = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
    assert fb_aqm.resolve_run("pm25", need=far, now=now) == (None, None)


def test_the_air_quality_ladder_is_the_epa_index():
    """Category tops are the AQI's own breakpoints, every category's top is a
    bound, and Good is a wash so the map survives a clean day."""
    import fb_aqm
    import weather_maps as wm
    for pol in ("pm25", "ozone"):
        bounds, colors, over = wm._aq_ladder(pol)
        assert set(fb_aqm.AQI_BREAKS[pol]) <= set(bounds)
        assert len(colors) == len(bounds) - 1 == 9
        assert colors[0][3] < 0.5 and over == fb_aqm.AQI_COLORS[5]
    assert set(wm.AQ_CHARTS) <= wm._CURRENT_ONLY
    import forecast_maps as fm
    assert {"pm25", "ozone"} <= set(fm.COMMANDS)


# ---- NASA GEOS dust (fb_geos) --------------------------------------------
def test_the_geos_run_that_answers_is_the_newest_that_reaches_the_hour():
    """06Z and 18Z stop at 30 hours, 12Z at 120, 00Z at 240: day 3 is never
    the newest run's to give, and no run answers for an hour before itself."""
    import fb_geos
    from datetime import datetime, timezone
    names = ["20260919_06", "20260919_00", "20260918_18", "20260918_12"]
    at = lambda d, h: datetime(2026, 9, d, h, tzinfo=timezone.utc)
    assert fb_geos.pick_runs(at(19, 19), names)[0] == "20260919_06"
    assert fb_geos.pick_runs(at(22, 12), names) == ["20260919_00",
                                                    "20260918_12"]
    assert fb_geos.pick_runs(at(27, 0), names) == ["20260919_00"]
    assert fb_geos.pick_runs(at(30, 0), names) == []
    assert fb_geos.parse_grads_time('"22z18sep2026"') == at(18, 22)
    assert fb_geos.parse_grads_time("00:30z1jan2027").year == 2027


def test_a_geos_box_across_the_antimeridian_is_two_slices_one_mesh():
    import fb_geos
    (one,), (j0, j1) = fb_geos.box_index([25, 65, 10, 45])
    assert one[2] == 0.0 and -180 + fb_geos.DLON * one[0] == pytest.approx(25, abs=0.2)
    assert -90 + fb_geos.DLAT * j0 == 10 and -90 + fb_geos.DLAT * j1 == 45
    a, b = fb_geos.box_index([100, 200, 0, 60])[0]
    assert a[1] == fb_geos.NLON - 1 and b[0] == 0 and b[2] - a[2] == 360.0
    east_end = -180 + fb_geos.DLON * b[1] + b[2]
    assert east_end == pytest.approx(200, abs=0.2)
    txt = "dusmass, [1][2][3]\n[0][0], 1, 2, 3\n[0][1], 4, 1.0E15, 6\n\ntime, [1]\n7\n"
    got = fb_geos.parse_ascii(txt, 2, 3)
    assert got.shape == (2, 3) and np.isnan(got[1, 1]) and got[1, 2] == 6
    assert fb_geos.parse_ascii(txt, 3, 3) is None


def test_every_regional_engine_answers_for_geos_dust():
    """One table (fb_products_extra.GEOS_EXTRA), so the ten adapters cannot
    drift; the title drops the GFS run's F-number, which is not this chart's."""
    import mideast_weather_maps as me
    import weather_maps as wm
    import forecast_maps as fm
    assert {"geosdust", "geosaod"} <= set(me.COMMANDS)
    assert {"geosdust", "geosaod"} <= set(fm.COMMANDS)
    assert set(wm.GEOS_DUST) == set(px.GEOS_EXTRA) <= wm._CURRENT_ONLY
    assert {s for s, _ in px.parser_entries()} >= set(px.GEOS_EXTRA)
    fx = lambda t: t.replace("GFS Analysis", "GFS F024 Forecast")
    assert px.geos_title(fx, "GFS Analysis — Mideast: ", "Dust") == \
        "NASA GEOS Forecast — Mideast: Dust"
    assert px.geos_title(lambda t: t, "GFS Analysis — Europe: ", "Dust") \
        == "NASA GEOS — Europe: Dust"
    for sub, (_v, bounds, _l) in wm.GEOS_DUST.items():
        assert len(wm._GEOS_DUST_COLORS) >= len(bounds) - 1


# ---- HRRR sub-hourly (wrfsubh) -------------------------------------------
def test_an_hours_four_quarter_hours_are_read_off_the_subhourly_index():
    """The wrfsubh index lists each variable once per 15-minute state, mixed
    with averaged and accumulated records that say 'min ave fcst' / 'min acc
    fcst'; only the instantaneous states are panels, in time order, each with
    the byte range up to the next record."""
    import forecast_maps as fm
    idx = "\n".join([
        "1:0:d=2026091918:REFC:entire atmosphere:75 min fcst:",
        "2:100:d=2026091918:GUST:surface:75 min fcst:",
        "3:250:d=2026091918:WIND:10 m above ground:70-75 min ave fcst:",
        "4:300:d=2026091918:REFC:entire atmosphere:90 min fcst:",
        "5:420:d=2026091918:GUST:surface:90 min fcst:",
    ])
    assert fm.subh_records(idx, ":REFC:entire atmosphere:") == [
        (75, 0, 99), (90, 300, 419)]
    assert fm.subh_records(idx, ":GUST:surface:") == [(75, 100, 249),
                                                      (90, 420, None)]
    assert set(fm._SUBH) == {"refc15", "gust15"} <= set(fm.COMMANDS)


# ---- Canada's ensemble (GEPS) ---------------------------------------------
def test_the_geps_wears_the_datamarts_old_names_and_is_averaged_here():
    """The GEPS folder still spells its files the old way, all members in
    one file -- so the URL is translated and the mean is ours to take."""
    import forecast_maps as fm
    from datetime import datetime, timezone
    md = fm.MODELS["geps"]
    assert md["kind"] == "msc" and md["ens"] and md["n_members"] == 21
    assert fm._msc_geps_level("IsbL-0500") == "ISBL_0500"
    assert fm._msc_geps_level("AGL-2m") == "TGL_2m"
    assert fm._msc_geps_level("Sfc") == "SFC_0"
    assert fm._msc_geps_level("MSL") == "MSL_0"
    keep = fm.MODEL
    try:
        fm.MODEL = "geps"
        url = fm._msc_url("GeopotentialHeight", "IsbL-0500", 24,
                          run=datetime(2026, 9, 19, 12, tzinfo=timezone.utc))
    finally:
        fm.MODEL = keep
    assert url.endswith("/ensemble/geps/grib2/raw/12/024/CMC_geps-raw_HGT_"
                        "ISBL_0500_latlon0p5x0p5_2026091912_P024_allmbrs.grib2")
    assert all("msc" in sp for sp in fm._SPREAD.values())


# ---- CPC gauge analysis (fb_cpcprecip) -----------------------------------
def test_a_cpc_day_is_tenths_of_a_millimetre_and_a_total_has_no_holes():
    import fb_cpcprecip as cp
    from datetime import datetime, timezone
    rec = np.full((cp.NLAT, cp.NLON), -999.0, dtype="<f4")
    rec[10, 20] = 254.0                       # 25.4 mm: an inch
    raw = rec.tobytes() + np.zeros(rec.size, dtype="<f4").tobytes()
    day = cp.decode_day(raw)
    assert day.shape == (120, 300) and day[10, 20] == pytest.approx(25.4)
    assert np.isnan(day[0, 0]) and cp.decode_day(raw[:100]) is None
    lon2d, lat2d = cp.grid()
    assert lat2d[0, 0] == 20.125 and lat2d[-1, 0] == 49.875
    assert lon2d[0, 0] == -129.875 and lon2d[0, -1] == pytest.approx(-55.125)
    # 29 February reads 28 February's normal; 31 December is the last row
    at = lambda y, m, d: datetime(y, m, d, tzinfo=timezone.utc)
    assert cp.ltm_index(at(2028, 2, 29)) == cp.ltm_index(at(2028, 2, 28)) == 58
    assert cp.ltm_index(at(2028, 12, 31)) == cp.ltm_index(at(2027, 12, 31)) == 364


def test_percent_of_normal_is_blank_where_the_normal_is_nothing():
    import fb_cpcprecip as cp
    import weather_maps as wm
    obs = np.array([[0.0, 18.0, 50.0, np.nan]])
    norm = np.array([[40.0, 2.0, 25.0, 30.0]])
    pct = cp.percent_of_normal(obs, norm)
    assert pct[0, 0] == 0.0 and np.isnan(pct[0, 1]) and pct[0, 2] == 200.0
    assert np.isnan(pct[0, 3])
    assert len(wm._PCT_NORMAL_COLORS) == len(wm._PCT_NORMAL_BOUNDS) - 1
    assert set(wm.GAUGE_CHARTS) <= wm._CURRENT_ONLY
    for days, b in wm._GAUGE_TOTAL_BOUNDS.items():
        assert len(b) - 1 == len(wm._WPC_QPF_COLORS), days


# ---- WPC Winter Storm Severity Index --------------------------------------
def test_wssi_impacts_are_ranked_least_first_so_the_worst_draws_on_top():
    import weather_maps as wm
    assert wm.wssi_class("WINTER WEATHER AREA") == 0
    assert wm.wssi_class("Minor Impacts") == 1
    assert wm.wssi_class("MODERATE") == 2 and wm.wssi_class("MAJOR") == 3
    assert wm.wssi_class("EXTREME") == 4
    assert wm.wssi_class("") is None and wm.wssi_class(None) is None
    assert set(wm.WSSI_CHARTS) == {"wssi1", "wssi2", "wssi3", "wssi13"}
    assert set(wm.WSSI_CHARTS) <= wm._CURRENT_ONLY


# ---- COD's two glyph charts: crossover and the hodograph map ---------------
def test_the_crossover_angle_is_veering_positive_and_blind_to_calm():
    import weather_maps as wm
    # south wind below (v > 0), west wind above (u > 0): veered 90 degrees
    assert wm.crossover_angle(0.0, 10.0, 10.0, 0.0) == pytest.approx(90.0)
    # ...and an east wind above is BACKED 90
    assert wm.crossover_angle(0.0, 10.0, -10.0, 0.0) == pytest.approx(-90.0)
    assert wm.crossover_angle(5.0, 5.0, 10.0, 10.0) == pytest.approx(0.0)
    assert np.isnan(wm.crossover_angle(0.0, 0.2, 10.0, 0.0))
    assert wm.param_needs("xover") == (True, True)
    assert wm.param_needs("hodo") == (False, True)
    for kind in ("crossover", "hodomap"):
        assert kind in wm.PARAM_KINDS and kind in wm._PARAM_TITLES
        assert callable(getattr(wm, f"run_{kind}"))


def test_the_hodograph_lattice_is_square_and_inside_the_frame():
    import weather_maps as wm
    xs = np.arange(-126.0, -66.0, 0.5)
    ys = np.arange(20.0, 51.0, 0.5)
    gx, gy = np.meshgrid(xs, ys)
    ri, ci, step = wm.lattice_indices(gx, gy, [-125, -67, 21, 50], across=12)
    assert step == pytest.approx(58 / 12.0) and len(ci) == 12
    assert xs[ci[0]] - (-125) == pytest.approx(step / 2, abs=0.5)
    assert all(21 < ys[r] < 50 for r in ri) and all(-125 < xs[c] < -67 for c in ci)
    dx = np.diff(xs[ci]).mean(); dy = np.diff(ys[ri]).mean()
    assert dx == pytest.approx(dy, abs=0.6)
    assert wm.HODO_HEIGHTS_M[0] == 0 and 6000 in wm.HODO_HEIGHTS_M


# ---- dust and air quality on the globe -----------------------------------
def test_the_globes_dust_and_air_quality_ramps_are_the_charts_words():
    import fb_meso_global as g
    import fb_aqm
    for sub in g.DUST_PRODUCTS + g.AQ_PRODUCTS:
        assert g.supports(sub), sub
    ramp = g.dust_ramp(48)
    assert len(ramp) == 48 and ramp[0] != ramp[-1]
    # square-root spacing: the first quarter of the range has spent about
    # half of the color scale
    from matplotlib.colors import LinearSegmentedColormap
    cm = LinearSegmentedColormap.from_list("d", list(g._DUST_RAMP), N=256)
    at = lambda t: [int(round(c * 255)) for c in cm(t)[:3]]
    far = lambda a, b: sum(abs(x - y) for x, y in zip(a, b))
    assert far(ramp[12], at(0.5)) < far(ramp[12], at(0.25))
    # each AQ stop wears the color of the category its VALUE falls in
    from matplotlib.colors import to_rgb
    rgb = lambda c: [int(round(v * 255)) for v in to_rgb(c)]
    top = g._AQ_SPEC["aqpm"][1]
    r = g.aq_ramp("pm25", top, 151)            # a stop per ug/m3
    assert r[5] == rgb(fb_aqm.AQI_COLORS[0]) and r[20] == rgb(fb_aqm.AQI_COLORS[1])
    assert r[50] == rgb(fb_aqm.AQI_COLORS[2]) and r[100] == rgb(fb_aqm.AQI_COLORS[3])
    assert r[150] == rgb(fb_aqm.AQI_COLORS[4])


def test_a_lambert_field_lands_on_a_mesh_with_its_corners_clear():
    import fb_meso_global as g
    # a rotated patch: a rectangle in (x, y) that is a diamond in lon/lat
    a, b = np.meshgrid(np.linspace(-3, 3, 61), np.linspace(-3, 3, 61))
    lon, lat = -100 + (a - b) * 0.7, 40 + (a + b) * 0.7
    gx, gy, out = g.lambert_to_mesh(lon, lat, lat, 0.25)
    mid = out[out.shape[0] // 2, out.shape[1] // 2]
    assert mid == pytest.approx(40.0, abs=0.2)
    assert np.isnan(out[0, 0]) and np.isnan(out[-1, -1])
    assert gx.shape == gy.shape == out.shape


# ---- forecast snowfall on the regional engines ----------------------------
def test_a_snowfall_window_sits_on_the_gfs_ladder_and_needs_a_posted_end():
    import snow_maps as sm
    from datetime import datetime, timezone
    at = lambda d, h: datetime(2026, 9, d, h, tzinfo=timezone.utc)
    run = at(19, 12)
    assert sm.snow_window(at(23, 12), run) == (0, 96)
    assert sm.snow_window(at(23, 12), run, 24) == (72, 96)
    assert sm.snow_window(at(23, 15), run, 24) == (72, 96)     # snaps back
    assert sm.snow_window(at(20, 6), run, 24) == (0, 18)       # clipped at 0
    assert sm.snow_window(at(19, 15), run) is None             # nothing yet
    # the 18Z run is up to F078 only: a day-five total must come off the 12Z
    posted = lambda url: not ("t18z" in url and int(url[-7:-4]) > 78)
    got = sm.resolve_cycle_reaching(at(24, 12), now=at(19, 22), head=posted)
    assert got == at(19, 12)
    assert sm.resolve_cycle_reaching(at(22, 0), now=at(19, 22),
                                     head=posted) == at(19, 18)


def test_every_regional_engine_sums_snow_under_the_conus_names():
    import mideast_weather_maps as me
    import forecast_maps as fm
    assert set(px.SNOW_EXTRA) == {"sn24", "sntot", "snk24", "snktot"}
    assert set(px.SNOW_EXTRA) <= set(me.COMMANDS) and \
        set(px.SNOW_EXTRA) <= set(fm.COMMANDS)
    assert {s for s, _ in px.parser_entries()} >= set(px.SNOW_EXTRA)
    assert {r for r, *_ in px.SNOW_EXTRA.values()} == {"ten", "kuchera"}


def test_every_engine_draws_deep_layer_shear_under_one_name():
    """dlshear is forecast_maps' own wrapper and every regional engine's
    through DLS_EXTRA, so one GUI row serves the world regions for every
    model (GFS/Blend on the adapter, the rest on forecast_maps --sector)."""
    import atl_weather_maps as atl
    import weather_maps_wpac as wpac
    import forecast_maps as fm
    import weather_maps as wm
    assert set(px.DLS_EXTRA) == {"dlshear"}
    for eng in (atl, wpac, fm):
        assert "dlshear" in eng.COMMANDS, eng.__name__
    assert "dlshear" in {s for s, _ in px.parser_entries()}
    # tc_diagnostics' favorability bins, low to high: the map, the basin shear
    # map and the storm charts must color alike
    import tc_diagnostics as tcd
    bins = sorted(tcd._SHEAR_BINS, key=lambda b: b[0])
    assert list(wm.DL_SHEAR_COLORS) == [b[2] for b in bins]
    assert list(wm.DL_SHEAR_LEVELS[1:-1]) == [b[1] for b in bins[:-1]]


# ---- HRRR 15-minute steps: a fan whose numbers are minutes -----------------
def test_the_minute_ladder_is_the_quarter_hours_the_files_hold():
    import forecast_maps as fm
    assert fm.subh_minutes([0, 15, 20, 44, 1080, 1095]) == [15, 45, 1080]
    assert fm.subh_minutes(range(15, 61, 15)) == [15, 30, 45, 60]
    # f03 holds +2:15 .. +3:00
    assert [fm.subh_file_hour(m) for m in (15, 60, 75, 135, 180, 1080)] == \
        [1, 1, 2, 3, 3, 18]
    assert fm.FHR_UNIT == "h" and fm.SUB_MIN is None, "hourly is the default"


def test_a_frame_is_called_by_its_unit():
    import fb_model_web
    assert fb_model_web.frame_label(24) == "F024"
    assert fb_model_web.frame_label(135, "min") == "+2:15"
    assert fb_model_web.frame_label(60, "min") == "+1:00"
