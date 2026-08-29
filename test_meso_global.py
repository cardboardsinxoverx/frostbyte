"""The one-blend global view: the field without the chart.

THE RULES THESE PIN.

1. It is the ENGINE'S global sector, not a private one. build_tile re-targets
   through us_weather_maps' own apply_sector/_apply_region_patches, so what
   "global" means — the extent, the GFS base, the tier ladder — is stated in
   exactly one place and this path cannot drift from the drawn world chart.

2. The engine is BORROWED, never kept. weather_maps is process state shared
   with every chart render; build_tile must reset it on the way in and on
   every way out, success or failure.

3. No field is an ERROR, not a placeholder. A fabricated calm world looks
   plausible on screen, which is exactly why it must never exist.
"""
import json
import re

import numpy as np
import pytest

import fb_meso_global
import weather_maps as wm


def _world(nx=41, ny=21, u_ms=15.0):
    """A synthetic blend result over the global box, in the m/s the real
    blend returns (the chart converts to knots later — see
    generate_upper_air_map — and so does fb_meso_web.tile)."""
    lon = np.linspace(-180.0, 180.0, nx)
    lat = np.linspace(-85.0, 85.0, ny)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, u_ms)
    v = np.zeros_like(gx)
    z = np.zeros_like(gx)
    return gx, gy, z, u, v, z, z


def test_build_tile_runs_the_engines_own_global_sector(monkeypatch):
    seen = {"levels": [], "extents": []}

    def fake_blend(level, extent):
        seen["levels"].append(level)
        seen["extents"].append(list(extent))
        return _world()

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    tile = fb_meso_global.build_tile(30000)
    # the level asked for, the 500-hPa temperature the classification
    # wants (the chart's own second fetch), then the two regional INSET
    # blends at the same level — CONUS and Europe, where the local models
    # have finer detail to land
    assert seen["levels"] == [30000, 50000, 30000, 30000]
    assert seen["extents"][2] == [-125.0, -66.5, 20.0, 50.0]
    assert seen["extents"][3] == [-25.0, 45.0, 35.0, 71.0]
    # the extent came through apply_sector(GLOBAL_SECTOR) and then widened
    # to the pole — the chart's ±85 is a PlateCarree frame choice, and the
    # polar discs need the pole the way npolar/spolar draw it
    assert seen["extents"][0] == [-180.0, 180.0, -89.5, 89.5]
    assert tile["name"] == fb_meso_global.GLOBAL_TILE_NAME
    ext = tile["extent"]
    assert ext[0] == -180.0 and ext[1] == 180.0


def test_the_cores_are_the_charts_own_analysis(monkeypatch):
    """Rule 1 extended to the jets: the stars on the world view come out of
    weather_maps.jet_core_analysis — the chart's compute half — translated
    to the viewer's class names, never re-derived here."""
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    monkeypatch.setattr(
        wm, "jet_core_analysis",
        lambda *a, **k: {"cls_grid": None, "streak_base": None,
                         "cores": [
            {"lon": 159.5, "lat": -49.0, "kt": 156.2,
             "cls": wm.JET_PFJ, "superposed": False},
            {"lon": -70.0, "lat": 30.0, "kt": 110.0,
             "cls": wm.JET_STJ, "superposed": True}]})
    t = fb_meso_global.build_tile(30000)
    assert [c["cls"] for c in t["cores"]] == ["PFJ", "STJ"]
    assert t["cores"][1]["sup"] is True
    assert abs(t["cores"][0]["kt"] - 156.2) < 0.11


def test_a_failed_temperature_blend_degrades_to_no_stars(monkeypatch):
    """The stitch's skipped-region rule, applied to a fetch: a world without
    core markers beats no world, and an unclassified core must not be
    guessed into a class."""
    def fake_blend(level, extent):
        if level == 50000:
            raise RuntimeError("THREDDS is having a day")
        return _world()

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    t = fb_meso_global.build_tile(30000)
    assert t["cores"] == []
    assert t["speed"] is not None


def test_the_field_survives_in_knots_within_a_knot(monkeypatch):
    """15 m/s in, ~29 kt out through the quantized wire — the same
    m/s-at-the-blend contract the drawn chart relies on."""
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world(u_ms=15.0))
    t = fb_meso_global.build_tile(30000)
    s = t["speed"]
    assert s is not None
    q = np.frombuffer(__import__("base64").b64decode(s["b64"]),
                      dtype="uint8").astype("float64")
    kt = s["lo"] + (q[q > 0] - 1) / 254.0 * (s["hi"] - s["lo"])
    assert abs(float(np.median(kt)) - 15.0 * 1.943844) < 1.0


def test_the_engine_is_reset_on_success_and_on_failure(monkeypatch):
    """Rule 2: a global build that leaves its tier ladder behind would
    silently re-blend the next regional chart (the leak test_global_blend
    pins for the drawn path)."""
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    fb_meso_global.build_tile(30000)
    assert tuple(wm.UA_EXTRA_TIERS or ()) == ()

    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: (None,) * 7)
    with pytest.raises(RuntimeError, match="no field"):
        fb_meso_global.build_tile(30000)
    assert tuple(wm.UA_EXTRA_TIERS or ()) == ()


def test_the_height_ladder_is_the_charts_own(monkeypatch):
    """The contours on the world view come off weather_maps.
    upper_air_height_levels — the same ladder draw_isobars uses — traced on
    a sloped synthetic field: every line lands on a 4-dam rung inside the
    300-mb ladder, in the dam the charts label."""
    import inspect
    assert "upper_air_height_levels(" in \
        inspect.getsource(wm.generate_upper_air_map), \
        "the chart stopped using the shared ladder"
    lv = wm.upper_air_height_levels(30000)
    assert lv[0] == 800 and lv[1] - lv[0] == 4
    assert wm.upper_air_height_levels(12345) is None

    gx, gy, *_ = _world()
    # 8700 m at the south edge to 9900 m at the north: crosses many rungs
    hgt = 8700.0 + (gy - gy.min()) / (gy.max() - gy.min()) * 1200.0
    lines = fb_meso_global._height_lines(gx, gy, hgt, 30000)
    assert lines, "a sloped field traced no contours"
    dams = {ln["dam"] for ln in lines}
    assert all(870 <= d <= 990 and d % 4 == 0 for d in dams), sorted(dams)
    assert all(len(ln["pts"]) >= 2 for ln in lines)


def test_the_chart_and_the_world_view_share_one_jet_body():
    """The compute half must have exactly one body. The chart drawing what
    jet_core_analysis handed back — rather than keeping its own inline
    copy — is what makes the world view's stars THE chart's stars. Same
    for the tracing: trace_jet_axes is the ONLY streamplot caller, so the
    world view's axes are the chart's axes."""
    import inspect
    src = inspect.getsource(wm.generate_upper_air_map)
    assert "jet_core_analysis(" in src, "the chart stopped using the seam"
    assert "select_jet_cores(" not in src, "the chart grew its own copy back"
    assert "SWEATY" not in src, "the narration forked"
    assert "trace_jet_axes(" in src, "the chart stopped using the tracer"
    assert "ax.streamplot(" not in src, "the chart grew its own tracer back"
    assert '_jca["streak_base"]' in src, "the streak mask forked"


def _jet_world(nx=181, ny=91):
    """A synthetic world with one real PFJ: a 60 m/s gaussian westerly band
    at 45N over cold 500-mb air, strong enough to pass the core gates."""
    lon = np.linspace(-180.0, 180.0, nx)
    lat = np.linspace(-85.0, 85.0, ny)
    gx, gy = np.meshgrid(lon, lat)
    u = 60.0 * np.exp(-(((gy - 45.0) / 6.0) ** 2))
    v = np.zeros_like(gx)
    hgt = 9600.0 - 8.0 * gy                       # smooth poleward slope
    t500 = np.full(gx.shape, 273.15 - 25.0)      # cold: PFJ air
    return gx, gy, hgt, u, v, t500


def test_the_axes_trace_through_the_charts_own_tracer():
    """trace_jet_axes on a throwaway frame yields the geometry: a westerly
    PFJ band traces to at least one multi-point run, classed PFJ, with the
    downstream arrow on the seed's last run."""
    import fb_meso_global as g
    gx, gy, hgt, u, v, t500 = _jet_world()
    jca = wm.jet_core_analysis(gx, gy, hgt, u, v, t500, 30000)
    assert jca["cores"], "the synthetic jet seeded no cores"
    import weather_maps
    old = list(weather_maps.EXTENT)
    weather_maps.EXTENT[:] = [-180.0, 180.0, -85.0, 85.0]
    try:
        axes = g._trace_axes(gx, gy, jca)
    finally:
        weather_maps.EXTENT[:] = old
    assert axes, "the tracer returned no runs"
    assert any(a["cls"] == "PFJ" and len(a["pts"]) > 10 for a in axes)
    assert any(a.get("arrow") for a in axes), "no run carries the arrowhead"


def test_the_streak_ladders_come_off_the_charts_masked_field():
    """Per-class isotach lines at the fill ladder, in the chart's grays —
    every line inside the ladder, classed, with a sane gray."""
    import fb_meso_global as g
    gx, gy, hgt, u, v, t500 = _jet_world()
    jca = wm.jet_core_analysis(gx, gy, hgt, u, v, t500, 30000)
    lines = g._streak_lines(gx, gy, jca, 30000)
    assert lines, "a 115-kt jet drew no streak rings"
    for ln in lines:
        assert ln["cls"] in ("AJ", "PFJ", "STJ")
        assert 20 <= ln["kt"] <= 250
        assert 0.0 <= ln["g"] <= 0.5


def test_every_product_triple_matches_the_engines_own_chart():
    """UA_PRODUCTS deliberately COPIES each chart's (level, variable, cmap)
    triple instead of refactoring the engine's wrappers — this tripwire is
    the price: if a chart is ever retuned, the web table must follow, and
    this test is what says so."""
    import inspect
    src = inspect.getsource(wm)
    for sub, (level, variable, cmap, *_rest) in \
            fb_meso_global.UA_PRODUCTS.items():
        needle = f"run_upper_air_pipeline({level}, '{variable}', '{cmap}'"
        assert needle in src, (
            f"{sub}: the chart no longer draws ({level}, {variable}, "
            f"{cmap}) — retune UA_PRODUCTS to match the engine")
    # and the derivations name real engine functions
    for fn in ("compute_wind_speed", "compute_vorticity", "compute_dewpoint",
               "temperature_advection_khr", "moisture_advection_gkghr",
               "compute_divergence", "frontogenesis_700hPa"):
        assert callable(getattr(wm, fn)), fn


def test_supports_knows_its_families():
    for sub in ("wind300", "vort500", "rh700", "500wv", "mslp",
                "sbcape", "mucape", "cape3", "muli", "tropo",
                "scp", "sigtorf", "sbshear",
                "surfdew", "surfrh", "pwat", "thickness"):
        assert fb_meso_global.supports(sub), sub
    assert not fb_meso_global.supports("eshear")   # RAP-native shear ladder
    assert not fb_meso_global.supports("")



def _no_pointing(monkeypatch):
    """Neutralize the engine re-target for builder tests: _point_global
    applies the adapter patches and reset_engine RESTORES the native
    fetchers — either one silently undoes a monkeypatched fetcher and
    turns a unit test into a live global fetch (found the hard way, twice:
    the composites test was a real full-planet profile-stack download)."""
    monkeypatch.setattr(
        fb_meso_global, "_point_global",
        lambda wm_, us_: wm_.EXTENT.__setitem__(
            slice(None), [-180.0, 180.0, -89.5, 89.5]))
    monkeypatch.setattr(wm, "reset_engine", lambda: None)

def test_thermo_fields_come_off_the_engines_own_specs(monkeypatch):
    """The CAPE family reads wm.CAPE_KINDS at RUNTIME (one body: a retuned
    ladder appears here without a code change), the field arrives masked
    below the chart's own threshold, and a thermo tile is FILL-ONLY —
    no wind rides, so no fake calm in the readout."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    monkeypatch.setattr(
        wm, "fetch_cape_layers",
        lambda ext, catalog=None, valid_dt=None: {
            "lon": gx, "lat": gy,
            "sbcape": np.full(gx.shape, 1500.0),
            "sbcin": np.full(gx.shape, -25.0),
            "layers": {}})
    t = fb_meso_global.build_thermo_tile("sbcape")
    spec = wm.CAPE_KINDS["sbcape"]
    assert t["fmeta"]["label"] == spec["label"]
    assert t["fmeta"]["ticks"] == [float(v) for v in spec["levels"]]
    assert t["u"] is None and t["speed"] is None
    assert t["fld"] is not None

    # sub-threshold masking: a 50 J/kg world fills NOTHING
    monkeypatch.setattr(
        wm, "fetch_cape_layers",
        lambda ext, catalog=None, valid_dt=None: {
            "lon": gx, "lat": gy,
            "sbcape": np.full(gx.shape, 50.0),
            "sbcin": np.zeros(gx.shape), "layers": {}})
    t2 = fb_meso_global.build_thermo_tile("sbcape")
    assert t2["fld"] is None, "a field entirely under the mask still shipped"


def test_composites_ride_compute_composites(monkeypatch):
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    flat = gx.size
    monkeypatch.setattr(
        wm, "fetch_profile_stack",
        lambda ext, catalog=None, valid_dt=None, stride=1,
        want_thermo=False, want_winds=False: {
            "p": np.array([100000.0, 50000.0]),
            "T": np.zeros((2, flat)), "RH": np.zeros((2, flat)),
            "Z": np.zeros((2, flat)), "U": np.zeros((2, flat)),
            "V": np.zeros((2, flat)),
            "psfc": np.full(flat, 101300.0),
            "lon": gx, "lat": gy})
    monkeypatch.setattr(
        wm, "compute_composites",
        lambda *a, **k: {"scp": np.full(gx.size, 4.0)})
    t = fb_meso_global.build_composite_tile("scp")
    assert t["fmeta"]["label"] == wm.CAPE_KINDS["scp"]["label"]
    assert t["fld"] is not None and t["u"] is None

    monkeypatch.setattr(
        wm, "compute_parcel_fields",
        lambda *a, **k: {"sbcape": np.full(gx.size, 900.0)})
    t2 = fb_meso_global.build_composite_tile("sbshear")
    assert "Chart" in t2["source"], \
        "the missing shear barbs are not named honestly"


def test_pwat_is_the_tiered_blend_in_inches(monkeypatch):
    gx, gy, *_ = _world()
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_pwat", lambda e: {})
    monkeypatch.setattr(wm, "blend_pwat_tiered",
                        lambda h, r, g, e: (gy, gx,
                                            np.full(gx.shape, 25.4)))
    monkeypatch.setattr(wm, "fetch_goes_tpw",
                        lambda e: (_ for _ in ()).throw(RuntimeError("no")))
    t = fb_meso_global.build_pwat_tile()
    q = np.frombuffer(__import__("base64").b64decode(t["fld"]["b64"]),
                      dtype="uint8").astype("float64")
    v = t["fld"]["lo"] + (q[q > 0] - 1) / 254.0 * (t["fld"]["hi"]
                                                   - t["fld"]["lo"])
    assert abs(float(np.median(v)) - 1.0) < 0.02, "25.4 mm is one inch"
    assert t["fmeta"]["ticks"][1] == 0.25


def test_thickness_is_the_charts_dual_blend(monkeypatch):
    gx, gy, *_ = _world()
    calls = []

    def fake_blend(level, extent):
        calls.append(level)
        h = np.full(gx.shape, 5640.0 if level == 50000 else 120.0)
        return gx, gy, h, None, None, None, None

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    t = fb_meso_global.build_thickness_tile()
    assert calls[:2] == [50000, 100000]
    assert 85000 in calls, "the chart's 850 mb barbs are no longer fetched"
    q = np.frombuffer(__import__("base64").b64decode(t["fld"]["b64"]),
                      dtype="uint8").astype("float64")
    v = t["fld"]["lo"] + (q[q > 0] - 1) / 254.0 * (t["fld"]["hi"]
                                                   - t["fld"]["lo"])
    assert abs(float(np.median(v)) - 552.0) < 1.5   # (5640-120)/10 dam
    # the hgt channel is the chart's MSLP ISOBARS now (mb); the thickness
    # lines moved to their own styled channel, and the boxology band field
    # rides along for the viewer's FB_BOX switch
    assert t["hgt_unit"] == "mb" and t["fmeta"]["ticks"][0] == 474.0
    assert "tlines" in t and "box" in t and "box_meta" in t


def test_thickness_line_specs_and_boxology_are_the_charts_own():
    """Tripwired copies: the MSLP derivation and the line families'
    colors/accents are literals in BOTH the chart and the globe build — a
    retune on the chart side must break this test, never the map. The
    boxology colors are the opposite mechanism: read LIVE off fb_boxology,
    so they can never drift at all."""
    gsrc = open(fb_meso_global.__file__, encoding="utf-8").read()
    esrc = open(wm.__file__, encoding="utf-8").read()
    assert "1000.0 + np.asarray(hgt1000) / 8.0" in gsrc
    assert "1000.0 + np.asarray(hgt1000) / 8.0" in esrc
    for probe in ("#2E7DFF", "#FF4536", "#B84DFF", "#FF8C1A",
                  "{528, 540, 570}"):
        assert probe in gsrc and probe in esrc, probe
    assert "fb_boxology.WARM_COLOR" in gsrc and "fb_boxology.COLD_COLOR" in gsrc
    # one body: the chart shades via shade_boxes, whose bands come from
    # box_shading — the globe ships box_shading's field directly
    assert "fb_boxology.box_shading" in gsrc
    assert "fb_boxology.shade_boxes" in esrc
    # the precip layer's ladder and its color table, both copies
    for probe in ("[0.2, 0.5, 1, 2, 4, 8, 16, 32]", "'#9BE29B'", "'#C21F1F'",
                  "'#7A0F0F'"):
        assert probe in gsrc and probe in esrc, probe


def test_surface_rh_uses_the_engines_own_conversion(monkeypatch):
    gx, gy, *_ = _world()
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: {})
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_sfc", lambda e, buffer=8.0: {})
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None:
            (gy, gx, np.full(gx.shape, 70.0), np.full(gx.shape, 70.0),
             np.zeros(gx.shape), np.zeros(gx.shape),
             np.full(gx.shape, 1013.0)))
    monkeypatch.setattr(wm, "ingest_surface_obs",
                        lambda *a, **k: ([], []))
    t = fb_meso_global.build_sfc_extra_tile("surfrh")
    q = np.frombuffer(__import__("base64").b64decode(t["fld"]["b64"]),
                      dtype="uint8").astype("float64")
    v = t["fld"]["lo"] + (q[q > 0] - 1) / 254.0 * (t["fld"]["hi"]
                                                   - t["fld"]["lo"])
    # T == Td -> saturation: the engine's own rh_from_temp_dewpoint says 100
    assert abs(float(np.median(v)) - 100.0) < 1.0
    assert t["hgt_unit"] == "mb"


def test_the_simulated_wv_is_the_charts_own_fallback(monkeypatch, tmp_path):
    """500wv on the globe wears the chart's RH-simulation: the same
    RH->brightness-temperature nodes, the same custom WV colormap
    arithmetic (light blue at -109 to red at 0), and plot_vort_max's own
    yellow-X rule for the maxima. All literals tripwired to the engine."""
    import inspect
    src = inspect.getsource(wm)
    for needle in ("rh_points = [0, 15, 30, 50, 70, 85, 100]",
                   "temp_points = [0, -15.5, -30, -47, -75, -100, -109]",
                   "maximum_filter(data, size=15)",
                   "(data > 10)"):
        assert needle in src, (
            f"the engine's WV/vort-max rule changed ({needle!r}) — retune "
            f"fb_meso_global's copies to match")
    ramp = fb_meso_global._wv_ramp()
    assert len(ramp) == 48
    assert ramp[0] == [128, 128, 255], "cold end stopped being light blue"
    assert ramp[-1] == [255, 0, 0], "warm end stopped being red"

    # a lone 15-unit peak in a flat field is exactly one yellow X
    gx, gy = np.meshgrid(np.linspace(-10, 10, 21), np.linspace(0, 10, 11))
    vort = np.zeros_like(gx)
    vort[5, 10] = 15.0
    marks = fb_meso_global._vort_marks(gx, gy, vort)
    assert len(marks) == 1 and marks[0]["v"] == 15.0
    assert marks[0]["lon"] == 0.0 and marks[0]["lat"] == 5.0

    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    t = fb_meso_global.build_wv_tile()
    assert t["fld"] is not None
    assert t["fmeta"]["lo"] == -109.0 and t["fmeta"]["hi"] == 0.0
    assert t["fmeta"]["label"].startswith("WV")
    out = fb_meso_global.emit_for(str(tmp_path), "500wv")
    assert out.endswith("global_500wv.html")


def test_a_product_tile_wears_its_charts_own_ramp(monkeypatch, tmp_path):
    """vort500 as the exemplar: the field rides quantized over the chart's
    ladder span, the ramp is the chart's own seismic (blue end to red end),
    the label names the units, and no jet layers stow away on a product
    that is not the jet chart."""
    def fake(level, extent):
        gx, gy, _z, u, v, t2, r2 = _world()
        return gx, gy, 5000.0 + 12.0 * gy, u, v, t2, r2   # crosses the rungs
    monkeypatch.setattr(wm, "blend_upper_air_models", fake)
    t = fb_meso_global.build_product_tile("vort500")
    assert t["fld"] is not None and t["fmeta"]["label"].startswith("Vort")
    assert t["fmeta"]["lo"] == -20 and t["fmeta"]["hi"] == 20
    ramp = t["fmeta"]["ramp"]
    assert ramp[0][2] > ramp[0][0], "seismic's low end stopped being blue"
    assert ramp[-1][0] > ramp[-1][2], "seismic's high end stopped being red"
    assert t["axes"] == [] and t["cores"] == [] and t["streaks"] == []
    assert t["hgt"], "the 500 mb height ladder went missing"

    out = fb_meso_global.emit_for(str(tmp_path), "vort500")
    assert out.endswith("global_vort500.html")
    data = json.loads(re.search(r'id="fb-data">(.*?)</script>',
                                open(out, encoding="utf-8").read(),
                                re.S).group(1).replace("<\\/", "</"))
    assert data["meta"]["title"] == "Global 500 mb Vorticity"
    assert data["tiles"][0]["fmeta"]["ramp"]


def test_emit_for_routes_the_jets_to_their_own_path(monkeypatch, tmp_path):
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    out = fb_meso_global.emit_for(str(tmp_path), "wind300")
    assert out.endswith("global_300mb.html")
    with pytest.raises(ValueError, match="no globe form"):
        # eshear: the one family with no path at all (RAP-native levels)
        fb_meso_global.emit_for(str(tmp_path), "eshear")


def test_the_surface_globe_is_the_conus_charts_own_build(monkeypatch,
                                                         tmp_path):
    """mslp on the globe mirrors generate_mslp_temp_map's compute half call
    for call: the CONUS trio + GFS fringe through blend_surface_models, obs
    folded in by ingest_surface_obs, the GA temperature fill, 2-mb
    isobars, the chart's own H/L marker harvested as geometry, and the
    buoys/METARs shipped as station points. Tripwired like everything
    else copied today."""
    import inspect
    src = inspect.getsource(wm.generate_mslp_temp_map)
    for needle in ("blend_surface_models(", "ingest_surface_obs(",
                   "np.arange(950, 1050, 2)",
                   "np.arange(-40, 121, 2.0)", "get_ga_temp_cmap()"):
        assert needle in src, (
            f"the surface chart changed ({needle!r}) — retune the globe's "
            f"copies to match")
    assert fb_meso_global.supports("mslp")

    gx, gy, *_ = _world()
    KT = 1.943844
    fakes = {}
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: fakes.setdefault(
        "rap", {"called": True}))
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_sfc",
                        lambda e, buffer=8.0: {})
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None:
            (gy, gx, np.full(gx.shape, 68.0), np.full(gx.shape, 55.0),
             np.full(gx.shape, 10.0 * KT), np.zeros_like(gx),
             np.full(gx.shape, 1013.0) - 30.0 * np.exp(
                 -(((gx - 0.0) / 8.0) ** 2 + ((gy - 45.0) / 6.0) ** 2))))
    monkeypatch.setattr(
        wm, "ingest_surface_obs",
        lambda gy2, gx2, t2, d2, p2: (
            [{"id": "41001", "lat": 34.7, "lon": -72.7, "wdir": 200,
              "wspd_kt": 14.0, "pres": 1016.2, "atmp_f": 78.0,
              "dewp_f": 71.0}],
            [{"station_id": "KMCB", "lat": 31.2, "lon": -90.5, "wdir": 180,
              "wspd_kt": 8.0, "pres": 1014.0, "atmp_f": 88.0,
              "dewp_f": 72.0}]))
    t = fb_meso_global.build_sfc_tile()
    assert t["hgt_unit"] == "mb"
    assert t["hgt"], "no isobars traced through a 30-mb low"
    dams = {ln["dam"] for ln in t["hgt"]}
    assert all(950 <= d <= 1048 and d % 2 == 0 for d in dams)
    assert t["fmeta"]["label"].startswith("2 m Temperature")
    assert t["fmeta"]["lo"] == -40.0 and t["fmeta"]["hi"] == 120.0
    assert len(t["obs"]) == 2
    kinds = {o["k"] for o in t["obs"]}
    assert kinds == {"buoy", "metar"}
    b = [o for o in t["obs"] if o["k"] == "buoy"][0]
    assert b["t"] == 78 and b["p"] == 1016.2 and b["id"] == "41001"
    assert any(c["k"] == "L" for c in t["centers"]), \
        "a 30-mb closed low produced no L"
    # winds went back to m/s for the wire: 10 m/s in, ~19.4 kt hover out
    q = np.frombuffer(__import__("base64").b64decode(t["u"]["b64"]),
                      dtype="uint8").astype("float64")
    ums = t["u"]["lo"] + (q[q > 0] - 1) / 254.0 * (t["u"]["hi"]
                                                   - t["u"]["lo"])
    assert abs(float(np.median(ums)) - 10.0) < 0.5

    out = fb_meso_global.emit_for(str(tmp_path), "mslp")
    assert out.endswith("global_mslp.html")


def test_emit_names_the_file_beside_the_stitch(tmp_path, monkeypatch):
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _world())
    out = fb_meso_global.emit(str(tmp_path), 30000)
    assert out.endswith("global_300mb.html")
    data = json.loads(re.search(r'id="fb-data">(.*?)</script>',
                                open(out, encoding="utf-8").read(),
                                re.S).group(1).replace("<\\/", "</"))
    # base plus the CONUS and Europe insets, one payload
    assert len(data["tiles"]) == 3
    assert data["meta"]["title"] == "Global 300 mb Wind"


def test_precip_bands_ride_the_charts_boundarynorm():
    """The precip layer travels as BAND INDICES, not rates: contourf's
    banding is the chart's reading, and a threshold blurred by
    interpolation is a threshold misread. 0 is dry (the chart masks below
    0.2 mm/hr and lets the thickness fill show), 1..7 are the ladder's
    bands, 8 is the over color. The helper takes a descending-latitude,
    0..360 precip grid — half the model grids arrive that way — onto the
    product's own -180..180 ascending grid."""
    levels = [0.2, 0.5, 1, 2, 4, 8, 16, 32]
    plon, plat = np.meshgrid(np.linspace(0, 359.5, 720),
                             np.linspace(90, -90, 361))
    rate = np.zeros(plon.shape)
    rate[100:120, 400:420] = 5.0          # squarely in the 4-8 band
    rate[200:210, 100:110] = 64.0         # past the ladder: the over color
    gx, gy = np.meshgrid(np.linspace(-180, 179.75, 1440),
                         np.linspace(-90, 90, 721))
    band = fb_meso_global._band_on_grid(gx, gy, plon, plat, rate, levels)
    assert band.dtype == np.dtype("uint8") and band.shape == gx.shape
    assert set(np.unique(band).tolist()) == {0, 5, 8}
    assert (band == 0).mean() > 0.9       # dry almost everywhere
