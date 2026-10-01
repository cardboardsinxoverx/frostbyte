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
import base64
import json
import re
from unittest import mock

import numpy as np
import pytest

import fb_meso_global
import weather_maps as wm


@pytest.fixture(autouse=True)
def _no_dem_fetch(monkeypatch):
    """Terrain rides EVERY globe tile now (fb_meso_global._tile), so without
    this the suite would reach out to NCEI for a DEM the moment any test
    builds a tile -- once per extent, but still a network call inside a unit
    test. Off by default; the terrain tests below opt back in with a DEM of
    their own. The thickness page's boxology reads its OWN raster (the ice
    surface, for the terrain taper), so that door is shut too."""
    import fb_topo
    monkeypatch.setattr(fb_topo, "get_dem", lambda extent: None)
    monkeypatch.setattr(fb_topo, "get_surface_elevation", lambda extent: None)


@pytest.fixture(autouse=True)
def _no_hourly_gfs_probe(monkeypatch):
    """The live frame's GFS fringe asks NOMADS which hourly file lands on
    the hour before it asks UCAR (fb_meso_global._fetch_gfs_sfc_live): a
    HEAD on the open network inside a unit test. Shut here; the fringe
    tests below put their own answer in."""
    monkeypatch.setattr(fb_meso_global, "_resolve_gfs_hourly", lambda t: None)


@pytest.fixture(autouse=True)
def _no_tropopause_fetch(monkeypatch):
    """The jet tiles' classes read the dynamic tropopause (wm.fetch_dynamic_
    tropopause_theta), a UCAR read the moment a test builds a 300 or 200 mb
    tile. Shut at the network read itself: the hook above it is an engine
    hook, and build_tile's reset_engine puts a stubbed hook back."""
    monkeypatch.setattr(wm, "_theta_dt_ncss", lambda *a, **k: None)
    monkeypatch.setattr(wm, "_THETA_DT_CACHE", {})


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


def _fringe(nx=9, ny=5):
    """A GFS surface fetch that arrived — the outer tier of the surface
    blend, in the shape fetch_gfs_sfc returns it. The blend itself is
    stubbed in these tests, so only its ARRIVAL matters: _sfc_fringe
    refuses to build a blended global frame without one (a world map whose
    every ring outside North America would be blank)."""
    lon = np.linspace(-180.0, 180.0, nx)
    lat = np.linspace(-85.0, 85.0, ny)
    gx, gy = np.meshgrid(lon, lat)
    return {"lon": gx, "lat": gy, "temp": np.full(gx.shape, 60.0),
            "dewpoint": np.full(gx.shape, 50.0),
            "pressure": np.full(gx.shape, 1013.0),
            "u": np.zeros_like(gx), "v": np.zeros_like(gx)}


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



def _oval_jca(cores):
    """A hand-built jet analysis for the oval builder: one 126-kt max over
    a 40-kt background, class-blind field = wind (nothing masked)."""
    lon = np.arange(-130.0, -59.75, 0.25)
    lat = np.arange(25.0, 60.25, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    spd = 40.0 + 86.0 * np.exp(-(((gx - -95.0) / 9.0) ** 2
                                 + ((gy - 45.0) / 3.0) ** 2))
    return gx, gy, {"cls_grid": np.full(gx.shape, wm.JET_PFJ),
                    "streak_base": spd, "wind_kts": spd, "cores": cores}


def test_a_jet_max_wears_the_charts_green_oval():
    """One star, one oval: the builder runs the chart's own jet_max_oval,
    so a 126-kt max is bounded by the fill ladder's 120-kt rung, the ring
    closes, and it encloses its star."""
    import fb_meso_global as g
    gx, gy, jca = _oval_jca([{"lon": -95.0, "lat": 45.0, "kt": 126.0,
                              "cls": wm.JET_PFJ, "seed": True}])
    ovals = g._jet_max_ovals(gx, gy, jca, 30000)
    assert len(ovals) == 1, "a clean 126-kt max drew no oval"
    o = ovals[0]
    assert o["kt"] == 120.0 and o["closed"] and o["seed"]
    pts = np.asarray(o["pts"])
    assert pts[:, 0].min() < -95.0 < pts[:, 0].max()
    assert pts[:, 1].min() < 45.0 < pts[:, 1].max()


def test_no_star_no_oval_and_a_flat_field_earns_none():
    import fb_meso_global as g
    gx, gy, jca = _oval_jca([])
    assert g._jet_max_ovals(gx, gy, jca, 30000) == []
    gx, gy, jca = _oval_jca([{"lon": -95.0, "lat": 45.0, "kt": 60.0,
                              "cls": wm.JET_PFJ, "seed": True}])
    jca["streak_base"] = np.full(gx.shape, 60.0)
    assert g._jet_max_ovals(gx, gy, jca, 30000) == []


def test_a_demoted_max_cannot_zoom_gate_a_seeded_stars_oval():
    """The ledger is walked in core order, so a demoted secondary max can
    claim the region first (found on the first real build: the Ontario
    121-kt max opened a world frame bare). The oval is seeded if ANY
    seeded star sits inside it."""
    import fb_meso_global as g
    gx, gy, jca = _oval_jca([
        {"lon": -93.0, "lat": 45.0, "kt": 123.0, "cls": wm.JET_PFJ,
         "seed": False},
        {"lon": -95.0, "lat": 45.0, "kt": 126.0, "cls": wm.JET_PFJ,
         "seed": True}])
    ovals = g._jet_max_ovals(gx, gy, jca, 30000)
    assert len(ovals) == 1 and ovals[0]["seed"] is True
    # ...and a lone demoted max keeps its gate
    jca["cores"] = jca["cores"][:1]
    ovals = g._jet_max_ovals(gx, gy, jca, 30000)
    assert len(ovals) == 1 and ovals[0]["seed"] is False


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
               "compute_divergence", "frontogenesis_700hPa",
               "compute_theta_e"):
        assert callable(getattr(wm, fn)), fn


def test_supports_knows_its_families():
    for sub in ("wind300", "vort500", "rh700", "500wv", "mslp",
                "sbcape", "mucape", "cape3", "muli", "tropo",
                "scp", "sigtorf", "sbshear",
                "surfdew", "surfrh", "pwat", "thickness",
                # the bulk-shear ladder (2026-09-17: it was never the
                # physics that kept these off the globe, only that no GFS
                # adapter had the CHART wired -- see SHEAR_PRODUCTS)
                "eshear", "shear1", "shear3", "shear6", "shear8",
                # ...and the rest of SPC's two pages
                "esrh", "srh1", "srh3", "bunkers", "critang",
                "srw02", "srw46", "srw911", "mnwind",
                "lr75", "lr85", "lr3", "mixr", "mllcl", "mlcin",
                "thetaesfc"):
        assert fb_meso_global.supports(sub), sub
    assert not fb_meso_global.supports("wwa")      # a fetched PNG, not a field
    assert not fb_meso_global.supports("")


def test_the_globe_lists_every_parameter_the_engine_defines():
    """PARAM_PRODUCTS is written out rather than read off weather_maps, so
    that this module stays importable without cartopy. This is the price:
    a product added to the engine and forgotten here would quietly have no
    globe, and the panel would grey its button on every GFS sector."""
    assert tuple(sorted(fb_meso_global.PARAM_PRODUCTS)) == \
        tuple(sorted(wm.PARAM_KINDS)), \
        "fb_meso_global.PARAM_PRODUCTS has drifted from wm.PARAM_KINDS"
    for sub in fb_meso_global.SHEAR_PRODUCTS:
        assert sub in wm.SHEAR_KINDS, sub


def test_the_panels_parameters_all_have_an_engine():
    """Every button in Browse names a subcommand the engine can actually
    build -- as a chart, a globe, or both. A typo in the table is a button
    that greys out forever with no way to tell that from a data gate."""
    import fb_mapwin
    for _cat, rows in fb_mapwin.CATEGORIES:
        for _label, sub, _engine in rows:
            assert (sub in wm.CAPE_KINDS or sub in wm.SHEAR_KINDS
                    or sub in wm.PARAM_KINDS
                    or fb_meso_global.supports(sub)), sub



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


def _stack_stub(monkeypatch, gx, gy, **fields):
    """A profile-stack fetch that returns a synthetic stack on the world
    grid. Shared by the shear and SPC-parameter builders below, which both
    go through wm.fetch_profile_stack and nothing else."""
    flat = gx.size
    base = {"p": np.array([100000.0, 85000.0, 50000.0, 30000.0]),
            "T": np.zeros((4, flat)), "RH": np.zeros((4, flat)),
            "Z": np.zeros((4, flat)), "U": np.zeros((4, flat)),
            "V": np.zeros((4, flat)),
            "psfc": np.full(flat, 101300.0), "lon": gx, "lat": gy}
    base.update(fields)
    monkeypatch.setattr(
        wm, "fetch_profile_stack",
        lambda ext, catalog=None, valid_dt=None, stride=1,
        want_thermo=False, want_winds=False: base)
    return base


def _lambertish(nx=24, ny=14):
    """A curvilinear lon/lat pair shaped the way RAP's Lambert grid is:
    the rows bow and the columns lean, so neither axis is a straight
    lat/lon ladder and the tile wire format cannot take it as it stands."""
    i = np.linspace(0.0, 1.0, nx)
    j = np.linspace(0.0, 1.0, ny)
    ii, jj = np.meshgrid(i, j)
    lon = -124.0 + ii * 56.0 + 2.0 * np.cos(np.pi * jj)
    lat = 22.0 + jj * 26.0 + 1.5 * np.cos(np.pi * ii)
    return lon, lat


def _conus_cape(gx, gy, rap_grid, asked=None, hrrr_grid=None,
                gfs=1500.0, rap=2500.0, hrrr=4500.0):
    """A fetch_cape_layers stub that answers each CONUS tier differently,
    so a test can tell which model's numbers landed where."""
    def _cape(ext, catalog=None, valid_dt=None):
        if asked is not None:
            asked.append((catalog, tuple(round(v, 1) for v in ext)))
        if catalog == wm.RAP_CATALOG:
            lx, ly = rap_grid
            return {"lon": lx, "lat": ly, "sbcape": np.full(lx.shape, rap),
                    "sbcin": np.zeros(lx.shape), "layers": {}}
        if catalog == fb_meso_global.HRRR_CATALOG:
            if hrrr_grid is None:
                return None
            hx, hy = hrrr_grid
            return {"lon": hx, "lat": hy, "sbcape": np.full(hx.shape, hrrr),
                    "sbcin": np.zeros(hx.shape), "layers": {}}
        return {"lon": gx, "lat": gy, "sbcape": np.full(gx.shape, gfs),
                "sbcin": np.zeros(gx.shape), "layers": {}}
    return _cape


def test_the_severe_globe_carries_a_rap_conus_inset(monkeypatch):
    """Evan, 2026-09-17: the thermodynamic and kinematic data should be
    fueled the way the surface charts are. So every severe product ships
    a CONUS tile off the CONUS models — the ones the CONUS charts draw
    from — under the GFS world tile, the way build_sfc_tile has always
    laid RAP/HRRR/RTMA under the global surface blend."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    lx, ly = _lambertish()
    asked = []
    monkeypatch.setattr(wm, "fetch_cape_layers",
                        _conus_cape(gx, gy, (lx, ly), asked))
    t = fb_meso_global.build_thermo_tile("sbcape")
    rap = [a for a in asked if a[0] == wm.RAP_CATALOG]
    assert rap, "the inset never asked RAP for anything"
    assert rap[0][1] == tuple(fb_meso_global.SEVERE_INSET_EXT), \
        "the inset asked for the wrong box"
    ins = t["_insets"]
    assert len(ins) == 1 and ins[0]["name"] == "CONUS"
    assert "RAP" in ins[0]["source"], ins[0]["source"]
    assert ins[0]["fld"] is not None
    assert ins[0]["area"] < t["area"], \
        "the inset must be the smaller tile, or the viewer paints it under"
    # ...and it landed on a REGULAR mesh inside the box, because the wire
    # format reads an extent off the corners and samples by proportion
    e = ins[0]["extent"]
    assert e[0] == pytest.approx(fb_meso_global.SEVERE_INSET_EXT[0]), e
    assert e[1] <= fb_meso_global.SEVERE_INSET_EXT[1] + 1e-6, e
    assert ins[0]["fmeta"]["ticks"] == t["fmeta"]["ticks"], \
        "the inset wears a different ladder and the seam would show it"


def test_the_world_tile_carries_the_rap_it_is_given(monkeypatch):
    """The inset is not a patch laid over the GFS world: the world tile's
    OWN field takes RAP where RAP covers, feathered inward at the edge,
    the way build_sfc_tile's world tile is the RAP/HRRR/RTMA blend rather
    than GFS with a rectangle on it. Alpha-feathering the tile alone is
    enough for a 2 m temperature and nowhere near enough for CAPE, where
    the two models can differ by a factor of two and the seam reads as a
    bright box over the country."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world(nx=361, ny=181)
    lx, ly = _lambertish()
    hx, hy = _lambertish(nx=40, ny=24)
    monkeypatch.setattr(wm, "fetch_cape_layers",
                        _conus_cape(gx, gy, (lx, ly), hrrr_grid=(hx, hy),
                                    gfs=1000.0, rap=4000.0, hrrr=4000.0))
    t = fb_meso_global.build_thermo_tile("sbcape")
    assert "RAP" in t["source"] and "HRRR" in t["source"], \
        "the world tile took the CONUS models' values without saying so"

    # read the world tile's own field back off the wire
    q = np.frombuffer(base64.b64decode(t["fld"]["b64"]),
                      dtype="uint8").reshape(t["fld"]["h"], t["fld"]["w"])
    lo, hi = t["fld"]["lo"], t["fld"]["hi"]
    val = np.where(q > 0, lo + (q.astype("float64") - 1) / 254.0 * (hi - lo),
                   np.nan)
    e = t["extent"]
    lons = np.linspace(e[0], e[1], t["fld"]["w"])
    lats = np.linspace(e[2], e[3], t["fld"]["h"])

    def at(lon, lat):
        return float(val[int(np.argmin(np.abs(lats - lat))),
                         int(np.argmin(np.abs(lons - lon)))])

    assert at(-98.0, 38.0) > 3000.0, \
        "the middle of CONUS is still the GFS value"
    assert at(20.0, 10.0) == pytest.approx(1000.0, abs=60.0), \
        "a CONUS model reached the other side of the planet"
    # ...and the handoff is a RAMP, not a cliff: around the source's edge
    # there are cells holding neither model's value but a mix of the two.
    mid = np.isfinite(val) & (val > 1200.0) & (val < 3800.0)
    assert mid.any(), "the seam is a step, not a feather"
    assert mid.mean() < 0.05, \
        "the feather smeared RAP across the planet instead of its edge"


def test_a_failed_inset_leaves_the_world_tile_standing(monkeypatch):
    """A late RAP feed, an hour its archive does not carry, a regrid with
    nothing to interpolate: none of those may take the globe down with
    them. The world tile is the product; the inset is a sharpening."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()

    def _cape(ext, catalog=None, valid_dt=None):
        if catalog in (wm.RAP_CATALOG, fb_meso_global.HRRR_CATALOG):
            raise RuntimeError("the CONUS feeds are late")
        return {"lon": gx, "lat": gy,
                "sbcape": np.full(gx.shape, 1500.0),
                "sbcin": np.zeros(gx.shape), "layers": {}}

    monkeypatch.setattr(wm, "fetch_cape_layers", _cape)
    t = fb_meso_global.build_thermo_tile("sbcape")
    assert t["fld"] is not None and t["_insets"] == []
    assert "over CONUS" not in t["source"], \
        "the source line claimed a tier that never landed"


def test_an_anomaly_asks_the_climatology_before_it_asks_the_models(monkeypatch):
    """The normals are the one input to an anomaly that can be missing for
    good, and the derivation asks for them LAST — after the blend has pulled
    GFS, an RRFS nest and ICON-EU down the wire. On 2026-09-20 NOAA PSL
    answered 503 for hours, and every rota tick and every Refresh press paid
    a full model fetch to learn what a cache read knew at the start."""
    _no_pointing(monkeypatch)
    import fb_climo
    monkeypatch.setattr(fb_climo, "available", lambda var, lev: False)
    asked = []
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda *a, **k: asked.append(a))
    with pytest.raises(RuntimeError, match="climatology"):
        fb_meso_global.build_product_tile("hgtanom500")
    assert asked == [], \
        "the models were fetched for a chart that could not be drawn"


def test_an_upper_air_inset_that_can_be_built_is_built(monkeypatch):
    """The mirror of the test above, and the one that was missing. Every
    inset is built inside a `try` that logs and moves on, so a fault in
    _inset_tiles' OWN body reads on screen exactly like a late model: the
    world tile draws, the page looks right, and the two regions are simply
    not on it. Pinned on the anomaly, the one product whose derivation
    reads the blend's HEIGHT field inside the inset — the argument that
    was dropped on the floor from 2026-09-19 until this test, taking both
    insets of every upper-air product with it, anomaly or not."""
    _no_pointing(monkeypatch)
    import fb_climo
    monkeypatch.setattr(fb_climo, "available", lambda var, lev: True)
    monkeypatch.setattr(
        fb_climo, "normal_on_grid",
        lambda var, lev, when, gx, gy: np.full(np.shape(gx), 5500.0))

    def fake_blend(level, extent):
        lon = np.linspace(extent[0], extent[1], 41)
        lat = np.linspace(extent[2], extent[3], 21)
        gx, gy = np.meshgrid(lon, lat)
        z = np.zeros_like(gx)
        # heights that DEPART from the normal above, or anomaly_display
        # empties the field at its first rung and every tile ships blank
        hgt = 5500.0 + 200.0 * np.cos(np.deg2rad(gy))
        return gx, gy, hgt, np.full(gx.shape, 15.0), z, z + 273.15, z + 50.0

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    t = fb_meso_global.build_product_tile("hgtanom500")
    assert [i["name"] for i in t["_insets"]] == ["CONUS", "Europe"], \
        "the planet stopped sharpening where it can"
    for ins in t["_insets"]:
        assert ins["fld"] is not None, \
            f"the {ins['name']} inset shipped without a field"


def test_hrrr_tiers_only_where_it_posts_the_field(monkeypatch):
    """HRRR is a 3 km convection-allowing model and its CAPE has storms in
    it, which is why it is the top tier — but its isobaric stack carries
    four levels and tops at 500 mb, so a parcel integral cannot be run on
    it at all. It may therefore tier ONLY on the fields it posts itself
    (SB/ML/MU CAPE). Everything computed from a profile asks RAP and stops
    there, and never quietly runs the parcel engine on four levels."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    lx, ly = _lambertish()
    asked = []
    monkeypatch.setattr(
        wm, "fetch_profile_stack",
        lambda ext, catalog=None, valid_dt=None, stride=1,
        want_thermo=False, want_winds=False: (
            asked.append(catalog) or {
                "p": np.array([100000.0, 85000.0, 50000.0, 30000.0]),
                "T": np.zeros((4, gx.size)), "RH": np.zeros((4, gx.size)),
                "Z": np.zeros((4, gx.size)), "U": np.zeros((4, gx.size)),
                "V": np.zeros((4, gx.size)),
                "psfc": np.full(gx.size, 101300.0),
                "lon": gx, "lat": gy}))
    monkeypatch.setattr(
        wm, "compute_parcel_fields",
        lambda *a, **k: {"dcape": np.full(gx.shape, 900.0)})
    fb_meso_global.build_thermo_tile("dcape")
    assert wm.RAP_CATALOG in asked, "the CONUS tier never ran"
    assert fb_meso_global.HRRR_CATALOG not in asked, \
        "a computed product asked HRRR for a profile it does not carry"


def test_a_single_model_frame_ships_no_rap_inset(monkeypatch):
    """The same rule the upper-air insets and the surface obs follow: a
    forecast hour or a named-model pick is that model's own solution,
    whole. RAP has no forecast on this road at all."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    monkeypatch.setattr(
        wm, "fetch_cape_layers",
        lambda ext, catalog=None, valid_dt=None: {
            "lon": gx, "lat": gy, "sbcape": np.full(gx.shape, 1500.0),
            "sbcin": np.zeros(gx.shape), "layers": {}})
    monkeypatch.setattr(fb_meso_global, "_single_model", lambda: True)
    t = fb_meso_global.build_thermo_tile("sbcape")
    assert t["_insets"] == []


def test_the_shear_ladder_rides_the_charts_own_compute(monkeypatch):
    """The five bulk-shear products build on the globe off the SAME
    functions generate_shear_map calls, wear wm.SHEAR_KINDS' own ladder,
    and carry the shear VECTOR as their barbs -- named as shear on the
    source line, because it is not a wind."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    _stack_stub(monkeypatch, gx, gy)
    monkeypatch.setattr(
        wm, "compute_bulk_shear",
        lambda p, U, V, Z, ps, depths: {
            d: (np.full(gx.shape, 20.0), np.zeros(gx.shape)) for d in depths})
    t = fb_meso_global.build_shear_tile("shear6")
    spec = wm.SHEAR_KINDS["shear6"]
    assert t["fmeta"]["label"] == spec["label"]
    assert t["fmeta"]["ticks"] == [float(v) for v in spec["levels"]]
    assert t["fld"] is not None
    assert t["u"] is not None and t["speed"] is not None, \
        "the shear product lost its barbs"
    assert "sfc-6 km bulk shear" in t["source"], \
        "the barbs are not named as the shear vector"

    # ...and the effective layer runs the effective-shear body, not this one
    seen = {}
    monkeypatch.setattr(
        wm, "compute_effective_shear",
        lambda *a, **k: (seen.setdefault("ran", True),
                         np.full(gx.shape, 30.0), np.zeros(gx.shape),
                         None)[1:])
    t2 = fb_meso_global.build_shear_tile("eshear")
    assert seen.get("ran") and t2["fld"] is not None
    assert t2["u"] is not None, "the effective shear lost its barbs"


def test_the_spc_parameters_ride_the_engines_own_field_body(monkeypatch):
    """Every PARAM_KINDS product goes through wm._param_fields -- the same
    call generate_param_map makes -- so the globe and the PNG of it cannot
    compute the same parameter two different ways. The ladder, label and
    ramp come off wm.param_spec at runtime."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    _stack_stub(monkeypatch, gx, gy)
    calls = []
    real_fields = wm._param_fields

    def _spy(kind, spec, prof, model_label='RAP Analysis'):
        calls.append((kind, model_label))
        return real_fields(kind, spec, prof, model_label)

    monkeypatch.setattr(wm, "_param_fields", _spy)
    monkeypatch.setattr(
        wm, "compute_kinematics",
        lambda *a, **k: {"srh1": np.full(gx.shape, 250.0),
                         "rm_u": np.full(gx.shape, 10.0),
                         "rm_v": np.zeros(gx.shape),
                         "rm_spd": np.full(gx.shape, 20.0)})
    t = fb_meso_global.build_param_tile("srh1")
    assert calls and calls[0][0] == "srh1"
    spec = wm.PARAM_KINDS["srh1"]
    assert t["fmeta"]["label"] == spec["label"]
    assert t["fmeta"]["ticks"] == [float(v) for v in spec["levels"]]
    assert t["u"] is None, "a helicity tile has no vector to draw"

    # the storm-motion product DOES carry its vector, and says which one
    t2 = fb_meso_global.build_param_tile("bunkers")
    assert t2["u"] is not None and t2["speed"] is not None
    assert "Bunkers" in t2["source"]


def test_an_inhibition_ladder_masks_the_other_way(monkeypatch):
    """ML CIN and the LCL height fill BELOW their mask, not above it: a
    -300 J/kg cap is more inhibition, not less, and wm.param_mask is the
    one body that knows which way each ladder runs."""
    _no_pointing(monkeypatch)
    gx, gy, *_ = _world()
    _stack_stub(monkeypatch, gx, gy)
    monkeypatch.setattr(
        wm, "compute_parcel_fields",
        lambda *a, **k: {"mlcin": np.full(gx.shape, -150.0)})
    t = fb_meso_global.build_param_tile("mlcin")
    assert t["fld"] is not None, "a -150 J/kg cap should fill"

    monkeypatch.setattr(
        wm, "compute_parcel_fields",
        lambda *a, **k: {"mlcin": np.full(gx.shape, -5.0)})
    t2 = fb_meso_global.build_param_tile("mlcin")
    assert t2["fld"] is None, "a -5 J/kg world is uncapped and fills nothing"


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
        lambda *a, **k: {"scp": np.full(gx.size, 4.0),
                         "ebwd_u": np.full(gx.size, 20.0),
                         "ebwd_v": np.zeros(gx.size)})
    t = fb_meso_global.build_composite_tile("scp")
    assert t["fmeta"]["label"] == wm.CAPE_KINDS["scp"]["label"]
    assert t["fld"] is not None and t["u"] is not None, \
        "SCP lost the effective-shear barbs it weighs"
    assert "effective bulk shear" in t["source"]

    # the CAPE+shear pairs: CAPE is the ONE fill, the shear rides as barbs
    monkeypatch.setattr(
        wm, "compute_parcel_fields",
        lambda *a, **k: {"sbcape": np.full(gx.size, 900.0)})
    monkeypatch.setattr(
        wm, "compute_bulk_shear",
        lambda p, U, V, Z, ps, depths: {
            d: (np.full(gx.size, 20.0), np.zeros(gx.size)) for d in depths})
    t2 = fb_meso_global.build_composite_tile("sbshear")
    assert t2["fmeta"]["label"] == wm.CAPE_KINDS["sbshear"]["label"]
    assert t2["u"] is not None, "SBCAPE + shear lost its barbs"
    assert "sfc-6 km bulk shear" in t2["source"]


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
    for probe in ("#2E7DFF", "#FF4536", "#B84DFF", "#FF8C1A", "#D62728",
                  "{528, 540, 570, 600}"):
        assert probe in gsrc and probe in esrc, probe
    assert "fb_boxology.WARM_COLOR" in gsrc and "fb_boxology.COLD_COLOR" in gsrc
    # one body: the chart shades via shade_boxes, whose bands come from
    # box_shading — box_fields' band, which the globe ships directly
    assert "fb_boxology.box_fields" in gsrc
    assert "fb_boxology.shade_boxes" in esrc
    # ...and one terrain taper: both fade over the ground sample_dem reads.
    # The CHART still calls it inline; the globe reads it ONCE into `elev` and
    # hands the same array to the box shading and to the air-mass overlays,
    # which is why this checks the taper reaches the call rather than pinning
    # one expression -- the sibling test below counts the reads.
    assert "elev_m=fb_boxology.sample_dem(grid_x, grid_y)" in esrc
    assert "return bx.sample_dem(grid_x, grid_y)" in gsrc
    assert "elev_m=elev)" in gsrc
    # the precip layer's ladder and its color table, both copies
    for probe in ("[0.2, 0.5, 1, 2, 4, 8, 16, 32]", "'#9BE29B'", "'#C21F1F'",
                  "'#7A0F0F'"):
        assert probe in gsrc and probe in esrc, probe


def test_the_globe_boxology_carries_the_charts_terrain_taper(monkeypatch):
    """The chart has faded boxology over high ground since the 09-07 tapers.
    The globe's call predated them and never got elev_m, so the globe shaded
    every plateau the chart withdraws -- 593 top-rung knots on Antarctica
    on 09-16. The page must hand box_fields the elevation sample_dem reads
    for its own mesh."""
    import fb_boxology
    gx, gy, *_ = _world()

    def fake_blend(level, extent):
        h = np.full(gx.shape, 5640.0 if level == 50000 else 120.0)
        return gx, gy, h, None, None, None, None

    ground = np.full(gx.shape, 2500.0)
    meshes, seen = [], {}

    def fake_sample(lon2d, lat2d):
        meshes.append((np.asarray(lon2d).shape, np.asarray(lat2d).shape))
        return ground

    real = fb_boxology.box_fields

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    monkeypatch.setattr(fb_boxology, "sample_dem", fake_sample)
    monkeypatch.setattr(fb_boxology, "box_fields", spy)
    fb_meso_global.build_thickness_tile()
    assert seen.get("elev_m") is ground
    assert meshes == [(gx.shape, gy.shape)]      # the blend's own mesh


def test_the_thickness_page_ships_each_boxs_time_beside_its_band(monkeypatch):
    """The hover's hours per box ride the wire as their own byte per node,
    decoded by the words and scale in box_meta["time"]: a code exactly where
    a box is shaded, 0 everywhere else, so the readout can never time a box
    the shade does not draw."""
    import base64
    import fb_boxology
    lon = np.arange(-180.0, 180.01, 0.5)
    lat = np.arange(-60.0, 60.01, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    x = np.radians(gx) * fb_boxology.EARTH_R * np.cos(np.radians(gy))
    y = np.radians(gy) * fb_boxology.EARTH_R

    def fake_blend(level, extent):
        # 1000 hPa heights rising east (4 hPa per 300 km), thickness falling
        # poleward (6 dam per 300 km): isobars crossing thickness lines in
        # ~300 km boxes, ~9 K/day at 45N and ~40 cells of this mesh apiece
        z1000 = 32.0 * x / 3e5
        if level == 100000:
            return gx, gy, z1000, None, None, None, None
        if level == 50000:
            return gx, gy, z1000 + 5500.0 - 60.0 * np.abs(y) / 3e5, \
                None, None, None, None
        return gx, gy, z1000, None, None, None, None

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    t = fb_meso_global.build_thickness_tile()
    ny, nx = t["shape"]
    band = np.frombuffer(base64.b64decode(t["box"]), dtype="uint8"
                         ).reshape(ny, nx).astype(int) - 8
    code = np.frombuffer(base64.b64decode(t["boxt"]), dtype="uint8"
                         ).reshape(ny, nx)
    assert (band != 0).any(), "the fixture shades nothing to time"
    assert np.array_equal(code > 0, band != 0)
    meta = t["box_meta"]["time"]
    assert meta == fb_boxology.box_time_meta()
    assert (code[band != 0] <= meta["steps"]).any(), "nothing was timed"


def test_surface_rh_uses_the_engines_own_conversion(monkeypatch):
    gx, gy, *_ = _world()
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: {})
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_sfc", lambda e, buffer=8.0: _fringe())
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None, hires=True:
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
        # The outlook and hazard charts are the products with no path at
        # all, and never will have one: they are fetched PNGs re-framed,
        # so there is no field to put on the wire (see fb_mapwin's note on
        # why they are absent from the panel too). Everything the panel
        # DOES list builds -- the bulk-shear ladder and the rest of SPC's
        # two pages joined on 2026-09-17.
        fb_meso_global.emit_for(str(tmp_path), "wwa")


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
    calls = {"rap": 0, "hrrr": 0, "rtma": 0, "gfs": 0}

    def _count(name, value):
        def f(e, **_k):
            calls[name] += 1
            return value
        return f
    monkeypatch.setattr(wm, "fetch_rap_full", _count("rap", fakes.setdefault(
        "rap", {"called": True})))
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", _count("hrrr", {}))
    monkeypatch.setattr(wm, "fetch_rtma_sfc", _count("rtma", {}))
    monkeypatch.setattr(wm, "fetch_gfs_sfc", _count("gfs", _fringe(73, 37)))
    warmed = []
    monkeypatch.setattr(fb_meso_global, "_warm_mesonet", lambda: warmed.append(1))
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None, hires=True:
            (gy, gx, np.full(gx.shape, 68.0), np.full(gx.shape, 55.0),
             np.full(gx.shape, 10.0 * KT), np.zeros_like(gx),
             np.full(gx.shape, 1013.0) - 30.0 * np.exp(
                 -(((gx - 0.0) / 8.0) ** 2 + ((gy - 45.0) / 6.0) ** 2))))
    monkeypatch.setattr(
        wm, "ingest_surface_obs",
        lambda gy2, gx2, t2, d2, p2, **_k: (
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

    # 2026-10-01, "this page can take forever to load": the globe kept
    # pre-fetching the HRRR -- the whole 2.5 km domain at native mesh, ~40 MB
    # and most of a minute off UCAR -- for a blend whose 3 km rung is the
    # RRFS and which set the HRRR aside. And the CONUS inset fetched RAP and
    # RTMA a second time for the identical arrays. One world ask each, and
    # the blend brings its own rung.
    assert calls["hrrr"] == 0, "the globe pre-fetched the HRRR the blend ignores"
    assert warmed == [1], "IEM's table was not started early (or was started twice)"
    assert calls["rap"] == 1 and calls["rtma"] == 1, calls
    assert calls["gfs"] == 1, "the inset asked UCAR for the GFS again instead of cutting the world reply"

    out = fb_meso_global.emit_for(str(tmp_path), "mslp")
    assert out.endswith("global_mslp.html")


def test_a_blended_surface_frame_without_its_fringe_does_not_build(
        monkeypatch):
    """Rule 3, at the tier that owns five sixths of the planet.

    07 Sep 2026 18Z: the GFS surface fetch came back empty, the blend fell
    to RAP / HRRR / RTMA alone, and the page shipped anyway — isobars and
    barbs stopping dead at the CONUS border while the temperature fill,
    the one field that bypasses interp_group's extrapolation mask, fanned
    Kansas's edge values out over the Pacific in Voronoi wedges. A world
    map made of one continent's air.

    A blended global frame with no fringe is now refused outright, so the
    complete build already on disk keeps the pane."""
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: {"temp": 1})
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_sfc", lambda e, buffer=8.0: None)
    monkeypatch.setattr(wm, "blend_surface_models",
                        lambda *a, **k: pytest.fail(
                            "the blend ran without a fringe to blend"))
    for build in (lambda: fb_meso_global.build_sfc_tile(),
                  lambda: fb_meso_global.build_sfc_extra_tile("surfdew")):
        with pytest.raises(RuntimeError, match="fringe is unavailable"):
            build()


def test_the_surface_source_line_names_the_fringe_that_arrived(monkeypatch):
    """The frame credits the model that actually filled the outer ring.
    An ECMWF frame used to say "GFS beyond" over ECMWF's own field."""
    gx, gy, *_ = _world()
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: {})
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_sfc", lambda e, buffer=8.0: _fringe())
    monkeypatch.setattr(fb_meso_global, "_fetch_ecmwf_sfc_browse",
                        lambda e, buffer=0.0: _fringe())
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None, hires=True:
            (gy, gx, np.full(gx.shape, 68.0), np.full(gx.shape, 55.0),
             np.zeros_like(gx), np.zeros_like(gx),
             np.full(gx.shape, 1013.0)))
    monkeypatch.setattr(wm, "ingest_surface_obs", lambda *a, **k: ([], []))
    assert "GFS beyond" in fb_meso_global.build_sfc_tile()["source"]
    monkeypatch.setattr(fb_meso_global, "_TIME_MODEL", "ecmwf")
    src = fb_meso_global.build_sfc_tile()["source"]
    assert "ECMWF IFS beyond" in src and "GFS beyond" not in src


def test_the_temperature_background_stops_short_of_inventing_a_world():
    """The blend's ONE unmasked field, bounded.

    Temperature skips interp_group's 0.3° extrapolation mask on purpose —
    the chart wants the Gulf and the Atlantic shelf filled out of the
    models that ring them, not a hole around every domain. Unbounded, that
    same line let a CONUS-only cloud answer for the whole planet. The
    background now stops at SFC_BACKGROUND_MAX_DEG, which has to be far
    enough that a bounded chart never notices and near enough that an
    ocean away is blank."""
    lon = np.arange(-125.0, -66.0, 0.5)
    lat = np.arange(25.0, 49.5, 0.5)
    LO, LA = np.meshgrid(lon, lat)
    conus_only = {"lon": LO, "lat": LA,
                  "temp": 70.0 + 0.3 * (LO + 95.0) - 0.8 * (LA - 37.0),
                  "dewpoint": np.full(LO.shape, 55.0),
                  "pressure": np.full(LO.shape, 1013.0),
                  "u": np.full(LO.shape, 10.0), "v": np.zeros_like(LO)}
    ext = [-180.0, 180.0, -89.5, 89.5]
    wm.EXTENT[:] = ext
    gy, gx, g_temp, *_ = wm.blend_surface_models(
        conus_only, None, None, ext, gfs_data=None)

    def at(lon_q, lat_q):
        return g_temp[int(np.argmin(np.abs(gy[:, 0] - lat_q))),
                      int(np.argmin(np.abs(gx[0] - lon_q)))]

    assert np.isfinite(at(-95.0, 39.0)), "the models' own ground went blank"
    assert np.isfinite(at(-70.0, 39.0)), \
        "the shelf just off the coast is the background this fill is for"
    for away in ((120.0, 40.0), (-150.0, -40.0), (60.0, 0.0), (0.0, 70.0)):
        assert not np.isfinite(at(*away)), \
            f"Kansas is still answering for {away}"
    assert np.isfinite(g_temp).mean() < 0.10, \
        "a CONUS cloud is filling more of the planet than CONUS"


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


def _cut_world_grid(step=0.25):
    """The precip feed exactly as the engine's fetch used to hand it over:
    the model's 0..360 longitudes folded into ±180 IN PLACE, which leaves
    the axis CUT — 0..180, then -179.75..-0.25 — and the latitude axis
    north-first. Returns (plon, plat, rate-canvas)."""
    lon = np.arange(0.0, 360.0, step)
    lon = np.where(lon > 180.0, lon - 360.0, lon)
    lat = np.arange(90.0, -90.0 - step / 2, -step)
    plon, plat = np.meshgrid(lon, lat)
    return plon, plat, np.zeros(plon.shape)


def test_a_cut_longitude_axis_does_not_paint_around_the_planet():
    """np.interp's binary search does not FAIL on a non-monotonic xp — it
    answers, wrongly. Fed the cut axis above, it collapsed all 1440 target
    columns onto three source ones, so a single wet cell smeared its band
    straight around the Earth at its own latitude: the thickness page came
    up striped with green latitude circles. Two storms here, one of them
    straddling the dateline (the array's own cut) and one sitting on the
    prime meridian (the seam of the fold — the column the collapse used
    to smear across half the Earth), and all of them have to stay where
    the weather is."""
    levels = [0.2, 0.5, 1, 2, 4, 8, 16, 32]
    plon, plat, rate = _cut_world_grid()
    atlantic = (plat > 30) & (plat < 40) & (plon > -70) & (plon < -60)
    dateline = (plat > -10) & (plat < 10) & (np.abs(plon) > 175)
    meridian = (plat > 45) & (plat < 55) & (np.abs(plon) < 5)
    rate[atlantic] = 5.0                    # squarely in the 4-8 band
    rate[dateline] = 5.0
    rate[meridian] = 5.0
    gx, gy = np.meshgrid(np.arange(-180.0, 180.0, 0.25),
                         np.arange(-89.5, 89.75, 0.25))
    band = fb_meso_global._band_on_grid(gx, gy, plon, plat, rate, levels)

    wet = band > 0
    assert wet.any(), "the layer lost the weather entirely"
    # Nothing wraps: the widest wet row is a storm, not a latitude circle.
    assert wet.sum(axis=1).max() < 0.1 * band.shape[1]
    # And every wet cell sits inside one of the two storms.
    in_atlantic = (gy > 29) & (gy < 41) & (gx > -71) & (gx < -59)
    in_dateline = (gy > -11) & (gy < 11) & (np.abs(gx) > 174)
    in_meridian = (gy > 44) & (gy < 56) & (np.abs(gx) < 6)
    storms = in_atlantic | in_dateline | in_meridian
    assert not (wet & ~storms).any(), "precip landed where there is none"
    for storm in (in_atlantic, in_dateline, in_meridian):
        assert (wet & storm).any(), "the layer lost a storm"
    assert set(np.unique(band[wet]).tolist()) == {5}


def test_a_regional_precip_feed_stays_inside_its_own_domain():
    """np.interp CLAMPS off the end of its axis, which would hand every
    point on Earth the feed's border column. The default source is RAP
    CONUS; a regional feed under the world grid has to read dry off its
    own box, not paint the border cell across the Pacific."""
    levels = [0.2, 0.5, 1, 2, 4, 8, 16, 32]
    plon, plat = np.meshgrid(np.arange(-125.0, -66.5, 0.25),
                             np.arange(20.0, 50.0, 0.25))
    rate = np.full(plon.shape, 3.0)         # wet over every cell it has
    gx, gy = np.meshgrid(np.arange(-180.0, 180.0, 0.5),
                         np.arange(-89.5, 90.0, 0.5))
    band = fb_meso_global._band_on_grid(gx, gy, plon, plat, rate, levels)
    wet = band > 0
    assert wet.any()
    assert gx[wet].min() >= -125.0 and gx[wet].max() <= -66.5
    assert gy[wet].min() >= 20.0 and gy[wet].max() <= 50.0


def test_the_precip_fetch_hands_back_one_ascending_longitude_run():
    """The engine's own fetch is where the cut is made, and the drawn
    global thickness chart reads the same mesh the globe does: a column
    that jumps 180 -> -179.75 mid-array is a contourf quad 360 degrees
    wide, and it fills a wet dateline cell clean across the map. So the
    fold rolls the axis — and the field with it — back into one ascending
    run at the source. Lives with the globe's tests because the globe's
    layer is what the cut was found breaking."""
    step = 0.5
    lon = np.arange(0.0, 360.0, step)
    lat = np.arange(90.0, -90.0 - step / 2, -step)
    field = np.zeros((lat.size, lon.size))
    field[:, int(190.0 / step)] = 1.0 / 3600.0      # kg m-2 s-1 at 190E

    class _Query:
        def lonlat_box(self, **kw): return self
        def accept(self, *a): return self
        def add_lonlat(self, *a): return self
        def variables(self, *a): return self

    class _Dataset:
        variables = ["Precipitation_rate_surface"]

        def query(self): return _Query()

        def get_data(self, q):
            return type("D", (), {"variables": {
                "Precipitation_rate_surface": field, "lon": lon, "lat": lat}})

    with mock.patch.object(wm, "_tds_subset", lambda url: _Dataset()):
        plon, plat, rate = wm._fetch_precip_rate_ncss(
            "cat", [-180.0, 180.0, -89.5, 89.5], fhr_hook=lambda q: None)

    axis = plon[0, :]
    assert np.all(np.diff(axis) > 0), "the longitude axis is still cut"
    assert axis.min() >= -180.0 and axis.max() <= 180.0
    # the wet column travelled with its coordinate: 190E is 170W
    wet_lon = np.unique(plon[rate > 0.5])
    assert wet_lon.size == 1 and abs(float(wet_lon[0]) + 170.0) < 1e-9
    assert abs(float(rate.max()) - 1.0) < 1e-9      # kg m-2 s-1 -> mm/hr


def test_the_feeds_two_edges_are_covered_alike():
    """The wrap fold has to start half a cell BELOW the axis's first node.
    Folded from the node itself, a target sitting just west of the western
    edge is thrown a whole turn east instead of onto the edge cell it
    belongs to — so the feed keeps a half-cell strip down its eastern side
    that its western side loses. Both edges reach exactly half a cell out,
    and neither reaches further."""
    step = 0.25
    axis = np.arange(-125.0, -66.4, step)
    west, east = float(axis[0]), float(axis[-1])
    inside = np.array([west - 0.4 * step, west, east, east + 0.4 * step])
    outside = np.array([west - 0.9 * step, east + 0.9 * step])
    _i, ok_in = fb_meso_global._axis_index(axis, inside, wrap=360.0)
    _j, ok_out = fb_meso_global._axis_index(axis, outside, wrap=360.0)
    assert ok_in.all(), "an edge cell's own half-cell is not covered"
    assert not ok_out.any(), "coverage reaches past half a cell"


def test_a_broken_precip_feed_is_an_error_not_a_calm_world():
    """Rule 3: no field is an ERROR, not a placeholder. Every comparison
    against NaN is False, so a non-finite axis would mark the whole grid
    uncovered and ship a dry planet indistinguishable from a genuinely dry
    one. Same for a field whose shape does not match its own axes. The
    caller drops the layer and logs why; it must never draw calm."""
    levels = [0.2, 0.5, 1, 2, 4, 8, 16, 32]
    plon, plat, rate = _cut_world_grid(step=1.0)
    rate[:] = 5.0                           # a soaking wet planet
    gx, gy = np.meshgrid(np.arange(-180.0, 180.0, 2.0),
                         np.arange(-89.0, 90.0, 2.0))
    assert (fb_meso_global._band_on_grid(gx, gy, plon, plat, rate,
                                         levels) > 0).all()
    nan_lon = plon.copy()
    nan_lon[0, 3] = np.nan
    with pytest.raises(ValueError, match="finite"):
        fb_meso_global._band_on_grid(gx, gy, nan_lon, plat, rate, levels)
    with pytest.raises(ValueError, match="does not match"):
        fb_meso_global._band_on_grid(gx, gy, plon, plat, rate[:, :-2], levels)


def test_a_scrambled_latitude_axis_is_refused():
    """Only longitude has a cut to lift. An axis that is still not
    monotonic after that is the one thing np.interp will not report — its
    binary search has no idea it is lost — so it has to be refused rather
    than silently misread, the same rule the NaN axis follows."""
    scrambled = np.array([0.0, 10.0, 5.0, 30.0, 20.0, 40.0])
    with pytest.raises(ValueError, match="ascending nor descending"):
        fb_meso_global._axis_index(scrambled, np.array([12.0]))
    # ...and a longitude axis is allowed ONE cut, not several: lifting each
    # descent separately would run the axis past a whole turn and leave the
    # appended seam node behind its own end.
    with pytest.raises(ValueError, match="ascending nor descending"):
        fb_meso_global._axis_index(scrambled, np.array([12.0]), wrap=360.0)
    # ...but the longitude cut is a lift, not a scramble, and still works
    cut = np.concatenate([np.arange(0.0, 180.1, 0.5),
                          np.arange(-179.5, 0.0, 0.5)])
    i, ok = fb_meso_global._axis_index(cut, np.array([-100.0]), wrap=360.0)
    assert ok.all() and abs(float(cut[i[0]]) + 100.0) < 1e-9


def test_the_globe_wears_the_STATE_MAPS_terrain():
    """Evan, looking at the ETOPO overlay that went in first: "this is NOT
    the topography i was speaking of. please go get the topo thats used on
    the state maps."

    fb_topo lays a signed-alpha HILLSHADE over the data fill -- it darkens
    and lightens whatever colour is already there and has no picture of its
    own. The state maps draw a BASE MAP: Natural Earth's
    NE1_HR_LC_SR_W_DR raster, flattened to luminance, clipped 50..200
    ("to crush blacks/whites for drama"), and run through
    LightSource(315, 45).shade at vert_exag 1.5, blend_mode 'soft', laid
    down at zorder 0.5 with the data drawn OVER it. The globe wears that
    one, and the pipeline has to stay the state maps' pipeline."""
    src = open(_fb_sources.source("fb_meso_global"), encoding="utf-8").read()
    for probe in ("NE1_HR_LC_SR_W_DR", "0.299", "0.587", "0.114",
                  "np.clip(grey, 50, 200)", "azdeg=315, altdeg=45",
                  "vert_exag=1.5", 'blend_mode="soft"'):
        assert probe in src, probe
    # and it must NOT have gone back to the overlay (the module is still
    # named in the comment that explains why it is the wrong thing here)
    assert "import fb_topo" not in src, "the ETOPO overlay came back"
    assert "draw_terrain_shading" not in src


def test_the_relief_travels_as_a_picture_under_the_fill():
    """A picture, not a per-node array. The relief is 1.85 km ground sample
    and the product grid is 0.25 deg; pinning it to the grid is exactly what
    made the first attempt read as blocky noise the moment Evan zoomed in.
    And it goes UNDER the fill, at the alpha that fill uses on its own
    drawn chart -- 0.60 for thickness, 0.90 for the upper-air wind."""
    js = open("gui_web/meso_globe.html", encoding="utf-8").read()
    assert "function reliefAt(" in js and "D.meta.relief" in js
    assert "col[0] * fa + ga" in js, (
        "the fill no longer composites over the terrain")
    assert "tt.topo" not in js, "the per-node overlay came back"


def test_the_relief_is_sampled_bilinear():
    """Nearest sampling is what made the ground read as plaid the moment the
    flat sector view zoomed in -- one flat tile per relief pixel, whatever
    resolution the picture is. The four taps and the lerp stay."""
    js = open("gui_web/meso_globe.html", encoding="utf-8").read()
    body = js.split("function reliefAt(", 1)[1].split("\n  }", 1)[0]
    assert "Math.round(" not in body, "reliefAt went back to nearest sampling"
    assert "(a + (b - a) * tx) * (1 - ty) + (c + (d - c) * tx) * ty" in body


def test_the_relief_carries_more_ground_than_the_product_grid():
    """The picture has to out-resolve the 0.25 deg field it sits under, or
    the terrain is just a second blocky wash. Six km ground sample, shipped
    as JPEG because it is a photograph blended at ~0.3 weight."""
    assert fb_meso_global.RELIEF_PX[0] >= 4096
    assert 360.0 / fb_meso_global.RELIEF_PX[0] <= 0.1
    assert fb_meso_global.RELIEF_MIME == "image/jpeg"


def test_a_missing_relief_raster_is_skipped_not_faked(monkeypatch, tmp_path):
    """The raster is a 700 MB GeoTIFF the state maps download. Without it
    the globe is a globe with no terrain -- never a wait, never a crash."""
    import fb_paths
    monkeypatch.setattr(fb_paths, "CACHE_DIR", str(tmp_path))
    png, ext = fb_meso_global._relief_image()
    assert png is None and ext is None


def test_every_globe_page_carries_the_terrain():
    """Five emit sites build globe pages. The relief belongs at all of
    them, so none may build its meta by hand."""
    src = open(_fb_sources.source("fb_meso_global"), encoding="utf-8").read()
    assert src.count("fb_meso_web.emit(") == src.count("meta=_relief_meta("), (
        "a globe page is being emitted without its terrain")


def test_every_globe_tile_goes_through_the_terrain_door():
    """Eleven call sites built tiles, and they go through one door -- the
    same reason _draw_geo_features is the single place a drawn chart picks
    up its geography. Anything a tile must carry is added in exactly one
    place or a new product silently ships without it."""
    src = open(_fb_sources.source("fb_meso_global"), encoding="utf-8").read()
    body = src.split("def _tile(", 1)[1]
    outside = src.split("def _tile(", 1)[0] + body.split("\n\n", 1)[1]
    assert "fb_meso_web.tile(" not in outside, (
        "a globe tile is being built around _tile, and will have no terrain")
    assert src.count("fb_meso_web.tile(") == 1


def test_the_isobars_trace_on_the_blends_own_grid_not_the_wire():
    """Higher-resolution isobars, measured against a contour whose true
    shape is known.

    A radial pressure field puts the 1000-mb isobar on an exact circle,
    so the traced polyline can be compared with the answer rather than
    with itself. The old path — thin to the half-degree wire, contour,
    then keep every other vertex — cut that circle into visible facets;
    tracing on the blend's own grid and simplifying by SHAPE instead of by
    count holds it to a fraction of a grid cell."""
    lon = np.arange(-30.0, 30.01, 0.25)
    lat = np.arange(20.0, 70.01, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    # p = 1013 - 30 * exp(-(r/R)^2): the 1000-mb ring is a circle about
    # (0, 45) whose radius solves 30 * exp(-(r/R)^2) = 13, in degrees.
    r2 = (gx - 0.0) ** 2 + (gy - 45.0) ** 2
    R = 10.0
    g_p = 1013.0 - 30.0 * np.exp(-r2 / (R * R))
    want = R * np.sqrt(np.log(30.0 / 13.0))

    lines = fb_meso_global._mslp_lines(gx, gy, g_p)
    ring = [ln for ln in lines if ln["dam"] == 1000.0]
    assert ring, "the 1000-mb ring did not trace"
    pts = np.asarray(max((ln["pts"] for ln in ring), key=len), dtype="float64")
    rad = np.hypot(pts[:, 0], pts[:, 1] - 45.0)
    # Every vertex sits on the true circle to well inside one grid cell.
    assert float(np.max(np.abs(rad - want))) < 0.05, \
        f"traced radius wandered: {float(np.max(np.abs(rad - want))):.3f}°"
    # And the CHORDS do too — a facet cutting the corner is the artifact
    # this change exists to remove, and it shows up between the vertices,
    # not at them. Sagitta of each chord vs the true arc.
    mid = 0.5 * (pts[:-1] + pts[1:])
    sag = np.abs(np.hypot(mid[:, 0], mid[:, 1] - 45.0) - want)
    assert float(np.max(sag)) < fb_meso_global.LINE_TOL_DEG * 3, \
        f"chord sagged {float(np.max(sag)):.3f}° off the arc"


def test_douglas_peucker_keeps_the_bends_and_drops_the_straights():
    """The vertex budget goes where the shape is."""
    simp = fb_meso_global._simplify
    straight = np.stack([np.linspace(0.0, 10.0, 400),
                         np.linspace(0.0, 5.0, 400)], axis=1)
    out = simp(straight, 0.02)
    assert len(out) == 2, "a straight run kept interior vertices"
    assert out[0].tolist() == straight[0].tolist()
    assert out[-1].tolist() == straight[-1].tolist()

    # A sawtooth whose teeth are far larger than the tolerance keeps
    # every one of them.
    x = np.arange(0.0, 20.0, 0.5)
    y = np.where(np.arange(x.size) % 2 == 0, 0.0, 1.0)
    teeth = np.stack([x, y], axis=1)
    assert len(simp(teeth, 0.02)) == len(teeth)
    # ...and a ripple entirely under it does not.
    y2 = np.where(np.arange(x.size) % 2 == 0, 0.0, 0.001)
    assert len(simp(np.stack([x, y2], axis=1), 0.02)) == 2


def test_the_isobar_band_extends_like_the_chart_does():
    """draw_isobars' beyond-the-band rungs, mirrored.

    A fixed 950-1050 ladder leaves a deep tropical cyclone or a Siberian
    high drawing as a blank disc inside its last ring. The chart extends
    the band to cover its own field, doubling the step while the extension
    would run past 8 lines; so does the globe."""
    import inspect
    src = inspect.getsource(wm.draw_isobars)
    sig = inspect.signature(wm.draw_isobars)
    assert sig.parameters['sigma'].default == 3.0, (
        "draw_isobars' house sigma changed — retune _isobar_band")
    for needle in ("gaussian_filter(grid_p, sigma=sigma)", "while gap / s > 8:",
                   "if lo < levels[0]:", "if hi > levels[-1]:"):
        assert needle in src, (
            f"draw_isobars changed ({needle!r}) — retune _isobar_band")

    base = np.arange(*fb_meso_global.SFC_ISOBAR_LADDER)
    # A field inside the band changes nothing.
    inside = np.array([[960.0, 1040.0]])
    assert np.array_equal(fb_meso_global._isobar_band(base, inside), base)
    # A 928-mb core opens rungs below the floor, still on the 2-mb step
    # (22 mb of extension is 11 rungs, inside the 8-line doubling gate at
    # a doubled step of 4).
    deep = np.array([[928.0, 1010.0]])
    lv = fb_meso_global._isobar_band(base, deep)
    assert lv.min() <= 928.0 and lv.max() == base.max()
    assert (lv[1] - lv[0]) in (2.0, 4.0)
    # A 1063-mb high opens them above the ceiling.
    high = np.array([[1000.0, 1063.0]])
    lv2 = fb_meso_global._isobar_band(base, high)
    assert lv2.max() >= 1063.0 and lv2.min() == base.min()
    # An all-NaN field is not an occasion to invent a ladder.
    assert np.array_equal(
        fb_meso_global._isobar_band(base, np.full((2, 2), np.nan)), base)


def test_the_surface_isotherms_wear_the_sign_inks(monkeypatch):
    """The chart's 5 °F ladder in the temperature charts' sign inks: red
    above freezing, blue below, and the 32 °F line — off the ladder,
    drawn anyway — bold purple and key. The DRAWN chart keeps its
    colormap-hued draw_labeled_isotherms family; the tripwires pin that
    the step and span here still mirror it."""
    import inspect
    src = inspect.getsource(wm.generate_mslp_temp_map)
    assert "draw_labeled_isotherms(" in src and "interval=5" in src, \
        "the surface chart's isotherms moved — retune the globe's copy"
    isrc = inspect.getsource(wm.draw_labeled_isotherms)
    assert "np.arange(-40, 121, interval)" in isrc, \
        "draw_labeled_isotherms' ladder changed — retune _sfc_isotherms"
    assert fb_meso_global.SFC_ISOTHERM_STEP == 5.0

    lon = np.arange(-20.0, 20.01, 0.25)
    lat = np.arange(20.0, 60.01, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    # -12 °F at the south edge to 102 °F at the north, so the -10 and 100
    # rungs both lie strictly inside the field and trace — 32 included
    temp = -12.0 + (gy - gy.min()) / (gy.max() - gy.min()) * 114.0
    lines = fb_meso_global._sfc_isotherms(gx, gy, temp)
    assert lines, "a sloped temperature field traced no isotherms"
    vals = sorted({ln["v"] for ln in lines})
    assert all(-40.0 <= v <= 120.0 and (v % 5.0 == 0 or v == 32.0)
               for v in vals), vals
    assert vals[0] == -10.0 and vals[-1] == 100.0
    assert 32.0 in vals, "the freezing line must draw off the 5 °F ladder"
    assert all(len(ln["pts"]) >= 2 for ln in lines)

    for ln in lines:
        if ln["v"] == 32.0:
            assert ln["c"] == fb_meso_global.UA_ISO_ZERO
        elif ln["v"] > 32.0:
            assert ln["c"] == fb_meso_global.UA_ISO_WARM
        else:
            assert ln["c"] == fb_meso_global.UA_ISO_COLD
        # only the freezing line is key — bold, never thinned, always named
        assert bool(ln.get("key")) == (ln["v"] == 32.0)


def test_the_upper_air_isotherms_ink_by_sign_and_bold_the_freezing_line():
    """The temperature charts' 5 °C family: rungs off the field's own
    span, red above freezing, blue below, and 0 °C purple wearing the
    `key` flag the viewer bolds and always labels."""
    assert fb_meso_global.UA_ISOTHERM_STEP == 5.0

    lon = np.arange(-20.0, 20.01, 0.25)
    lat = np.arange(20.0, 60.01, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    # -12 °C at the south edge to +12 °C at the north: the -10..10 rungs
    # all lie strictly inside the field, freezing line included
    temp = -12.0 + (gy - gy.min()) / (gy.max() - gy.min()) * 24.0
    lines = fb_meso_global._ua_isotherms(gx, gy, temp)
    assert lines, "a sloped temperature field traced no isotherms"
    vals = sorted({ln["v"] for ln in lines})
    assert vals == [-10.0, -5.0, 0.0, 5.0, 10.0]
    assert all(len(ln["pts"]) >= 2 for ln in lines)
    for ln in lines:
        if ln["v"] > 0:
            assert ln["c"] == fb_meso_global.UA_ISO_WARM
        elif ln["v"] < 0:
            assert ln["c"] == fb_meso_global.UA_ISO_COLD
        else:
            assert ln["c"] == fb_meso_global.UA_ISO_ZERO
        # only the freezing line is key — it must never thin out of a zoom
        assert bool(ln.get("key")) == (ln["v"] == 0.0)

    # an all-NaN field traces nothing rather than raising
    assert fb_meso_global._ua_isotherms(gx, gy, np.full_like(temp, np.nan)) \
        == []


def test_the_field_contour_families_are_an_analysts_call():
    """Which fills contour their own field, and on whose ladder: wind gets
    isotachs from 40 kt up, RH the 30/50/70/90 saturation rungs with 70 as
    the key, theta-e and dewpoint their ladders — and the signed cellular
    fields stay fill-only on purpose."""
    lon = np.arange(-20.0, 20.01, 0.25)
    lat = np.arange(20.0, 60.01, 0.25)
    gx, gy = np.meshgrid(lon, lat)
    slope = (gy - gy.min()) / (gy.max() - gy.min())

    iso, unit, step = fb_meso_global._field_isolines(
        "wind_speed", gx, gy, 5.0 + slope * 110.0,
        cmap="YlOrBr", lo=20, hi=180)
    assert (unit, step) == (" kt", 20.0)
    vals = sorted({ln["v"] for ln in iso})
    assert vals and vals[0] == 40.0 and all(v % 20 == 0 for v in vals), \
        "isotachs start at 40 kt, every 20"
    # each isotach wears its own rung on the fill's colorbar
    from matplotlib import colormaps
    cm = colormaps["YlOrBr"]
    for ln in iso:
        want = "#%02x%02x%02x" % tuple(
            int(round(c * 255)) for c in cm((ln["v"] - 20) / 160.0)[:3])
        assert ln["c"] == want, f"{ln['v']} kt is not its colorbar rung"
    # without a ramp handed in (the caller has no cmap), plain dashed
    iso, _u, _s = fb_meso_global._field_isolines(
        "wind_speed", gx, gy, 5.0 + slope * 110.0)
    assert iso and not any(ln.get("c") for ln in iso)

    iso, unit, step = fb_meso_global._field_isolines(
        "relative_humidity", gx, gy, slope * 100.0)
    assert (unit, step) == ("%", 20.0)
    vals = sorted({ln["v"] for ln in iso})
    assert vals == [30.0, 50.0, 70.0, 90.0]
    for ln in iso:
        assert bool(ln.get("key")) == (ln["v"] == 70.0), \
            "70% is the key rung, and only 70%"

    iso, unit, step = fb_meso_global._field_isolines(
        "theta_e", gx, gy, 300.0 + slope * 42.0,
        cmap="turbo", lo=240, hi=380)
    assert (unit, step) == ("K", 5.0)
    vals = sorted({ln["v"] for ln in iso})
    assert vals and all(v % 5 == 0 for v in vals)
    assert all(ln.get("c", "").startswith("#") for ln in iso), \
        "theta-e rungs ride the fill's colorbar"

    iso, unit, step = fb_meso_global._field_isolines(
        "dewpoint", gx, gy, -12.0 + slope * 24.0)
    assert (unit, step) == ("°C", 5.0)
    assert iso and not any(ln.get("c") or ln.get("key") for ln in iso), \
        "dewpoint rungs are the plain dashed family"

    # temperature routes to the sign-inked family
    iso, unit, step = fb_meso_global._field_isolines(
        "temperature", gx, gy, -12.0 + slope * 24.0)
    assert iso and all("c" in ln for ln in iso)

    # the signed cellular fields ship no lines
    for var in ("vorticity", "divergence", "temp_advection",
                "moisture_advection", "frontogenesis"):
        assert fb_meso_global._field_isolines(var, gx, gy, slope) \
            == ([], "", None), var


def test_the_shortwave_axes_ride_the_globe(monkeypatch):
    """The 500/700 trough/ridge tracer, harvested as geometry: the
    engine's OWN draw_shortwave_axes on a throwaway axes, its kept axes
    read back through _AXES_DEBUG_SINK as lon/lat runs — and only at the
    levels whose drawn charts run it."""
    lon = np.arange(-140.0, -59.99, 0.5)
    lat = np.arange(20.0, 60.01, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    slope = (gy - gy.min()) / (gy.max() - gy.min())
    # a wave train deep enough to clear the flank gate at 700 (40 m
    # contour interval): 80 m crests riding a poleward height drop
    hgt = 3200.0 - 350.0 * slope + 80.0 * np.sin(np.radians(gx) * 5)
    u = np.full_like(hgt, 10.0)
    v = np.zeros_like(hgt)
    monkeypatch.setattr(wm, "EXTENT", [-140.0, -60.0, 20.0, 60.0])

    axes = fb_meso_global._trace_shortwaves(gx, gy, u, v, hgt, 70000)
    assert axes, "a waved height field traced no shortwave axes"
    for a in axes:
        assert a["kind"] in ("TROUGH", "RIDGE")
        assert len(a["pts"]) >= 2
        for p in a["pts"]:
            assert -140.0 <= p[0] <= -60.0 and 20.0 <= p[1] <= 60.0
    # the sink is restored, not left armed
    assert wm._AXES_DEBUG_SINK is None
    # off the 500/700 pair the tracer stands down
    assert fb_meso_global._trace_shortwaves(gx, gy, u, v, hgt, 85000) == []


def test_the_seam_padded_global_grid_is_trimmed_to_one_wrap(monkeypatch):
    """The real blend's wire grid runs −180.5..180.25 — its own seam
    padding, 360.75° of longitude. The engine pads the seam AGAIN for a
    wrapping domain, and scipy refused the overlapping axis (the first
    real build traced no axes). The tracer must hand it exactly one
    clean wrap, [−180, 180), strictly ascending."""
    lon = np.arange(-180.5, 180.26, 0.25)          # the blend's own padding
    lat = np.arange(-89.5, 89.51, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    hgt = np.full_like(gx, 3000.0)
    u = v = np.zeros_like(gx)
    monkeypatch.setattr(wm, "EXTENT", [-180.0, 180.0, -89.5, 89.5])

    seen = []

    def _spy(ax, grid_x, grid_y, *_a, **_k):
        seen.append(np.asarray(grid_x)[0, :])
        return 0, 0
    monkeypatch.setattr(wm, "draw_shortwave_axes", _spy)
    fb_meso_global._trace_shortwaves(gx, gy, u, v, hgt, 70000)
    assert seen, "the tracer never reached the engine"
    for row in seen:
        assert row[0] >= -180.0 and row[-1] < 180.0
        assert np.all(np.diff(row) > 0), "lon must be strictly ascending"
        assert row[-1] - row[0] < 360.0, "one wrap, no duplicated seam"


def test_theta_e_is_boltons():
    """compute_theta_e against Bolton eq 39 ballparks: a saturated 20 °C
    parcel at 850 hPa carries ~360 K, and drying the air can only lower
    it."""
    t = np.full((4, 4), 293.15)
    wet = wm.compute_theta_e(t, np.full((4, 4), 100.0), 85000)
    assert 350.0 < float(wet[0, 0]) < 370.0
    dry = wm.compute_theta_e(t, np.full((4, 4), 20.0), 85000)
    assert np.all(dry < wet)
    # and the globe's derivation is the engine's function, temp in K
    got = fb_meso_global._derive("theta_e", 85000, None, None, None, None,
                                 t, np.full((4, 4), 100.0))
    assert np.allclose(got, wet)


# ---------------------------------------------------------------------------
# THE TIME AXIS — the same page at another hour.
#
# THE RULES THESE PIN.
#
# 4. Time travel is the ENGINE'S own machinery, aimed: the archive side is
#    weather_maps' --past state (ANALYSIS_DT — Best series, archived obs,
#    tier cycles landing on the hour), the forecast side raises
#    FORECAST_HOUR so the analysis-only tiers gate themselves out. Nothing
#    is re-fetched by private code that could drift from the charts.
#
# 5. A frame must not pass for the live analysis: its basename carries the
#    absolute valid hour, its source line says archive or forecast, and a
#    forecast frame ships no insets, no observations, and no CONUS surface
#    trio — nothing has been measured at a future hour, and RTMA's Best
#    series would answer a future ask with its LAST analysis wearing the
#    asked-for hour.
#
# 6. The engine is borrowed WITH its clock: _release_engine clears
#    ANALYSIS_DT on every exit path, because reset_engine deliberately
#    does not (it is CLI state, not an adapter hook).
from datetime import datetime, timedelta, timezone


@pytest.fixture()
def _clock(monkeypatch):
    """A reference cycle RELATIVE TO NOW — set_valid_time's window checks
    and its archive/forecast boundary read the real clock, so a hardcoded
    date here is a test that rots in three days — plus an offline
    hourly-cycle resolver, and a clean time state either side of the
    test."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0,
                                             microsecond=0)
    run = now - timedelta(hours=4)
    run = run.replace(hour=(run.hour // 6) * 6)

    def _fake_resolve(t):
        """The real resolver's shape, offline: newest 6-hourly cycle at or
        before the target, fhr = the hours between."""
        c = run
        while c > t:
            c -= timedelta(hours=6)
        return c, int(round((t - c).total_seconds() / 3600.0))

    monkeypatch.setattr(fb_meso_global, "_resolve_gfs_hourly", _fake_resolve)
    monkeypatch.setattr(fb_meso_global, "_resolve_ecmwf", _fake_resolve)
    # the forecast consensus is a TRY that reaches ECMWF's open data — a unit
    # test answers it "unavailable" and the blend degrades to GFS alone;
    # the consensus tests below override this with their own fake fields
    monkeypatch.setattr(fb_meso_global, "_fetch_ecmwf_upper",
                        lambda level_pa, run_fhr: None)
    yield run
    fb_meso_global.set_valid_time(None)
    fb_meso_global.set_model("blend")
    wm.ANALYSIS_DT = None


def test_an_hour_behind_the_clock_is_the_archive_road(_clock):
    t = fb_meso_global.set_valid_time(_clock.strftime("%Y%m%d%H"))
    assert not fb_meso_global._forecast_frame()
    suffix = fb_meso_global._apply_time(wm)
    assert wm.ANALYSIS_DT == t, "the archive hour never reached the engine"
    assert wm.FORECAST_HOUR == 0, "an archive frame must keep its tiers"
    assert suffix == " · archive"
    fb_meso_global._release_engine(wm)
    assert wm.ANALYSIS_DT is None, "rule 6: the borrowed clock leaked"


def test_an_hour_ahead_of_the_clock_is_a_single_model_forecast(_clock):
    target = _clock + timedelta(hours=30)
    t = fb_meso_global.set_valid_time(target.strftime("%Y%m%d%H"))
    assert fb_meso_global._forecast_frame()
    suffix = fb_meso_global._apply_time(wm)
    assert wm.ANALYSIS_DT == t
    # the lead is measured from NOW (the archive/forecast boundary), and
    # _clock sits 4-9 h behind now — so +30 h from the cycle is +21..+26 h
    # of real lead, and the exact figure is the clock's to decide
    lead = int(round((target - datetime.now(timezone.utc))
                     .total_seconds() / 3600.0))
    assert wm.FORECAST_HOUR == max(1, lead), \
        "the analysis-only tiers gate on FORECAST_HOUR and it never rose"
    assert suffix == f" · forecast +{max(1, lead)} h"
    fb_meso_global._release_engine(wm)
    assert wm.ANALYSIS_DT is None and wm.FORECAST_HOUR == 0


def test_hours_the_feeds_cannot_serve_are_refused(_clock):
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="archive window"):
        fb_meso_global.set_valid_time(
            (now - timedelta(hours=fb_meso_global.PAST_LIMIT_H + 24))
            .strftime("%Y%m%d%H"))
    with pytest.raises(ValueError, match="horizon"):
        fb_meso_global.set_valid_time(
            (now + timedelta(hours=fb_meso_global.FUTURE_LIMIT_H + 24))
            .strftime("%Y%m%d%H"))
    # a refused ask leaves the state LIVE, not half-aimed
    fb_meso_global.set_valid_time(None)
    assert fb_meso_global._frame_suffix() == ""
    assert fb_meso_global._apply_time(wm) == ""
    assert wm.ANALYSIS_DT is None


def test_frames_file_by_their_absolute_valid_hour(_clock):
    stamp = (_clock - timedelta(hours=18)).strftime("%Y%m%d%H")
    t = fb_meso_global.set_valid_time(stamp)
    assert fb_meso_global._frame_suffix() == f"_v{stamp}"
    # ONE naming door for the builder and the GUI's lookups alike
    assert fb_meso_global.product_stem("wind300") == "global_300mb"
    assert fb_meso_global.product_stem("wind200") == "global_200mb"
    assert fb_meso_global.product_stem("temp850") == "global_temp850"
    assert fb_meso_global.product_stem("mslp") == "global_mslp"
    assert fb_meso_global.frame_stem("wind300", t) == \
        f"global_300mb_v{stamp}"
    assert fb_meso_global.frame_stem("temp850", stamp) == \
        f"global_temp850_v{stamp}"


def test_a_forecast_frame_ships_no_insets_and_names_gfs_alone(
        _clock, monkeypatch):
    fb_meso_global.set_valid_time(
        (_clock + timedelta(hours=30)).strftime("%Y%m%d%H"))
    seen = {"extents": []}

    def fake_blend(level, extent):
        seen["extents"].append(list(extent))
        lon = np.linspace(-180.0, 180.0, 41)
        lat = np.linspace(-85.0, 85.0, 21)
        gx, gy = np.meshgrid(lon, lat)
        z = np.zeros_like(gx)
        return gx, gy, z, np.full(gx.shape, 15.0), z, z + 273.15, z + 50.0

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    tile = fb_meso_global.build_product_tile("temp850")
    assert seen["extents"] == [[-180.0, 180.0, -89.5, 89.5]], \
        "a single-model frame re-blended an inset it must not ship"
    assert tile["_insets"] == []
    assert tile["source"].startswith("GFS 0.25° · forecast +"), \
        tile["source"]


def test_an_archive_frame_keeps_the_full_blend_and_its_insets(
        _clock, monkeypatch):
    fb_meso_global.set_valid_time(_clock.strftime("%Y%m%d%H"))
    seen = {"extents": []}

    def fake_blend(level, extent):
        seen["extents"].append(list(extent))
        lon = np.linspace(-180.0, 180.0, 41)
        lat = np.linspace(-85.0, 85.0, 21)
        gx, gy = np.meshgrid(lon, lat)
        z = np.zeros_like(gx)
        return gx, gy, z, np.full(gx.shape, 15.0), z, z + 273.15, z + 50.0

    monkeypatch.setattr(wm, "blend_upper_air_models", fake_blend)
    tile = fb_meso_global.build_product_tile("temp850")
    # world + the two regional insets, exactly as a live build
    assert len(seen["extents"]) == 3
    assert tile["source"].endswith(" · archive")
    assert "NAM 3 km" in tile["source"], \
        "an archive frame is the full blend and must say so"


def test_a_forecast_surface_frame_has_no_trio_and_no_obs(
        _clock, monkeypatch):
    fb_meso_global.set_valid_time(
        (_clock + timedelta(hours=30)).strftime("%Y%m%d%H"))
    called = {"trio": 0, "obs": 0, "gfs": 0}
    lon = np.arange(-180.0, 180.01, 10.0)
    lat = np.arange(-80.0, 80.01, 10.0)
    gx, gy = np.meshgrid(lon, lat)
    flat = np.full(gx.shape, 60.0)

    for name in ("fetch_rap_full", "fetch_hrrr_sfc", "fetch_rtma_sfc"):
        monkeypatch.setattr(
            wm, name,
            lambda *a, _n=name, **k: called.__setitem__(
                "trio", called["trio"] + 1))
    monkeypatch.setattr(
        wm, "fetch_gfs_sfc",
        lambda *a, **k: called.__setitem__("gfs", called["gfs"] + 1))
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None, hires=True:
        (gy, gx, flat, flat - 10.0, flat * 0.0, flat * 0.0, flat + 953.0))
    monkeypatch.setattr(
        wm, "ingest_surface_obs",
        lambda *a, **k: called.__setitem__("obs", called["obs"] + 1))
    monkeypatch.setattr(fb_meso_global, "_pressure_centers",
                        lambda *a: [])
    tile = fb_meso_global.build_sfc_tile()
    assert called["trio"] == 0, \
        "RTMA has no forecast — the trio must sit a future hour out"
    assert called["obs"] == 0, "nothing has been measured at a future hour"
    assert called["gfs"] == 1
    assert tile["obs"] == []
    assert tile["source"].startswith("GFS 0.25° surface · no observations")


def test_the_gfs_upper_fetch_honors_the_browsed_hour(_clock, monkeypatch):
    """us_weather_maps.fetch_gfs_upper predates --past; the globe's time
    rail taught it wm.ANALYSIS_DT — the Best-series handle AND the hour
    filter, exactly the contract every CONUS fetcher keeps."""
    import us_weather_maps as us
    used = {"best": 0, "latest": 0, "times": []}

    class _Q:
        def lonlat_box(self, **k): pass
        def accept(self, *_a): pass
        def add_lonlat(self, *_a): pass
        def variables(self, *_a): pass
        def vertical_level(self, *_a): pass
        def time(self, t): used["times"].append(t)

    class _DS:
        def query(self):
            return _Q()

    class _Boom(RuntimeError):
        pass

    monkeypatch.setattr(
        wm, "_tds_subset",
        lambda url: used.__setitem__("best", used["best"] + 1) or _DS())
    monkeypatch.setattr(
        wm, "latest_dataset",
        lambda url: (_ for _ in ()).throw(_Boom("latest.xml opened")))
    monkeypatch.setattr(
        us, "_polite_get_data",
        lambda *a, **k: (_ for _ in ()).throw(_Boom("stop before network")))

    t = fb_meso_global.set_valid_time(_clock.strftime("%Y%m%d%H"))
    fb_meso_global._apply_time(wm)
    try:
        assert us.fetch_gfs_upper(50000) is None   # the fetch eats _Boom
        assert used["best"] == 1, "the browse hour rode the newest run"
        assert used["times"] == [t.replace(tzinfo=None)], \
            "no hour filter went on the Best-series query"
    finally:
        fb_meso_global._release_engine(wm)


# ---------------------------------------------------------------------------
# THE HOURLY ROAD — rungs between the Best series' 3-hourly steps.
#
# 7. The Best axis is 3-hourly and NCSS SNAPS a missing hour to its
#    neighbor — so an off-grid hour must never reach it. The GFS base
#    swaps for the NOMADS hourly file (the NAM nest's own filter road),
#    resolved to the cycle that lands on the hour, and the frame's source
#    line names that cycle and lead.
# 8. What cannot follow says so: the parcel/composite families keep the
#    3-hour ladder (hour_served, asked by the GUI before any build), and
#    the thickness precip layer sits hourly frames out.
def test_an_off_grid_hour_rides_the_nomads_hourly_road(_clock, monkeypatch):
    t = fb_meso_global.set_valid_time(
        (_clock - timedelta(hours=5)).strftime("%Y%m%d%H"))
    assert fb_meso_global._off_grid(t)
    cycle, fhr = fb_meso_global._TIME_HOURLY
    assert cycle == _clock - timedelta(hours=6) and fhr == 1, \
        "the hourly rung must resolve to the cycle that LANDS on it"
    import us_weather_maps as us
    suffix = fb_meso_global._apply_time(wm, us)
    try:
        assert wm.fetch_upper_air_model is \
            fb_meso_global._fetch_gfs_upper_hourly, \
            "an off-grid hour must never reach the snapping Best axis"
        assert "archive" in suffix and f"F{fhr:03d}" in suffix, suffix
        # the precip layer is a Best-series read: it sits hourly frames out
        assert wm.fetch_precip_rate([0, 1, 0, 1]) is None
    finally:
        fb_meso_global._release_engine(wm)
    assert wm.fetch_upper_air_model is not \
        fb_meso_global._fetch_gfs_upper_hourly, \
        "rule 2: the borrowed engine hook leaked past the reset"


def test_an_on_grid_hour_keeps_the_best_series_road(_clock):
    fb_meso_global.set_valid_time(_clock.strftime("%Y%m%d%H"))
    assert fb_meso_global._TIME_HOURLY is None
    fb_meso_global._apply_time(wm)
    try:
        assert wm.fetch_upper_air_model is not \
            fb_meso_global._fetch_gfs_upper_hourly
    finally:
        fb_meso_global._release_engine(wm)


def test_an_unreachable_hourly_rung_is_refused(_clock, monkeypatch):
    monkeypatch.setattr(fb_meso_global, "_resolve_gfs_hourly",
                        lambda t: None)
    with pytest.raises(ValueError, match="hourly"):
        fb_meso_global.set_valid_time(
            (_clock - timedelta(hours=5)).strftime("%Y%m%d%H"))


def test_the_parcel_family_keeps_the_three_hour_ladder(_clock, tmp_path):
    off = _clock - timedelta(hours=5)
    on = _clock - timedelta(hours=6)
    assert "3-hourly" in fb_meso_global.hour_served("sbcape", off)
    assert "3-hourly" in fb_meso_global.hour_served("scp", off)
    assert fb_meso_global.hour_served("sbcape", on) == ""
    assert fb_meso_global.hour_served("wind300", off) == ""
    assert fb_meso_global.hour_served("mslp", off) == ""
    fb_meso_global.set_valid_time(off.strftime("%Y%m%d%H"))
    with pytest.raises(ValueError, match="3-hourly"):
        fb_meso_global.emit_for(str(tmp_path), "sbcape")


def _hourly_msgs_360(fields):
    """Synthetic grib decode on GFS's own 0..360 grid: lon runs 0..359
    so the fold-and-roll has a dateline cut to find."""
    lon1 = np.arange(0.0, 360.0, 1.0)
    lat1 = np.arange(-90.0, 91.0, 1.0)
    lo, la = np.meshgrid(lon1, lat1)
    return {name: (make(lo, la), la.copy(), lo.copy())
            for name, make in fields.items()}


def test_the_hourly_fetch_folds_the_dateline(monkeypatch):
    """The grib's 0..360 axis must come back one ascending −180..180 run —
    the mid-array 180 → −179 jump is the exact bug _fetch_precip_rate_ncss
    documents (a single wet cell painting its band around the planet)."""
    monkeypatch.setattr(fb_meso_global, "_TIME_HOURLY",
                        (datetime(2026, 9, 6, 6, tzinfo=timezone.utc), 1))
    monkeypatch.setattr(
        fb_meso_global, "_gfs_hourly_msgs",
        lambda params: _hourly_msgs_360({
            "gh": lambda lo, la: np.full_like(lo, 1500.0),
            "t": lambda lo, la: np.full_like(lo, 288.0),
            "r": lambda lo, la: np.full_like(lo, 50.0),
            # u CARRIES half its original longitude (inside the ±200 kt
            # sanity clamp), so roll alignment is checkable per cell
            "u": lambda lo, la: lo * 0.5,
            "v": lambda lo, la: np.full_like(lo, 999.0),   # clamps to NaN
        }))
    d = fb_meso_global._fetch_gfs_upper_hourly(85000)
    assert d is not None
    row = d["lon"][0]
    assert np.all(np.diff(row) > 0), "the folded axis is not one run"
    assert row[0] == -180.0 and row[-1] == 179.0
    # every field rolled WITH its axis: u still matches its own longitude
    want = np.where(d["lon"] < 0, d["lon"] + 360.0, d["lon"]) * 0.5
    assert np.allclose(d["u"], want), "a field rolled apart from its axis"
    assert np.isnan(d["v"]).all(), "the sanity clamp went missing"


def test_the_hourly_surface_dict_wears_the_blends_units(monkeypatch):
    """fetch_gfs_sfc's own wire: °F, kt, hPa — blend_surface_models must
    not be able to tell which road the fringe came in on."""
    monkeypatch.setattr(fb_meso_global, "_TIME_HOURLY",
                        (datetime(2026, 9, 6, 6, tzinfo=timezone.utc), 1))
    monkeypatch.setattr(
        fb_meso_global, "_gfs_hourly_msgs",
        lambda params: _hourly_msgs_360({
            "2t": lambda lo, la: np.full_like(lo, 283.15),   # 10 °C
            "2d": lambda lo, la: np.full_like(lo, 273.15),   # 0 °C
            "10u": lambda lo, la: np.full_like(lo, 10.0),    # m/s
            "10v": lambda lo, la: np.full_like(lo, 0.0),
            "prmsl": lambda lo, la: np.full_like(lo, 101300.0),
        }))
    d = fb_meso_global._fetch_gfs_sfc_hourly([-180, 180, -90, 90])
    assert d is not None
    assert abs(float(d["temp"][0, 0]) - 50.0) < 1e-6         # °F
    assert abs(float(d["dewpoint"][0, 0]) - 32.0) < 1e-6     # °F
    assert abs(float(d["u"][0, 0]) - 19.4384) < 1e-3         # kt
    assert abs(float(d["pressure"][0, 0]) - 1013.0) < 1e-6   # hPa


# ---------------------------------------------------------------------------
# THE MODEL PICKER — Blend | GFS | ECMWF.
#
# 9. The blend is the mesoanalysis; a model PICK is that model's own
#    solution, whole: the base hook swaps, the tiers stay out at every
#    hour, no insets, no observations — the pages a forecaster lays side
#    by side. Frames file with the model's tag so no pick can overwrite
#    another's work.
# 10. "Blend it if you can": a blend-model FORECAST frame tries the ECMWF
#    consensus — equal-weight mean on the blend's own grid — and the
#    source line names what actually happened, because the consensus is a
#    TRY and the plate must not claim a partner that never arrived.
def test_set_model_validates_and_tags_the_frames(_clock):
    assert fb_meso_global.set_model("ecmwf") == "ecmwf"
    stamp = (_clock - timedelta(hours=6)).strftime("%Y%m%d%H")
    assert fb_meso_global.frame_stem("wind300", stamp, "ecmwf") == \
        f"global_300mb_v{stamp}_ec"
    assert fb_meso_global.frame_stem("wind300", stamp, "gfs") == \
        f"global_300mb_v{stamp}_gfs"
    assert fb_meso_global.frame_stem("wind300", stamp) == \
        f"global_300mb_v{stamp}", "the blend wears no tag (old frames keep)"
    fb_meso_global.set_valid_time(stamp)
    assert fb_meso_global._frame_suffix() == f"_v{stamp}_ec"
    with pytest.raises(ValueError, match="picker offers"):
        fb_meso_global.set_model("ukmet")


def test_an_ecmwf_pick_is_that_models_own_page(_clock):
    fb_meso_global.set_model("ecmwf")
    t = fb_meso_global.set_valid_time(
        (_clock - timedelta(hours=6)).strftime("%Y%m%d%H"))
    assert fb_meso_global._TIME_ECMWF is not None, \
        "the pick's landing cycle must resolve up front"
    assert fb_meso_global._single_model(), \
        "a model pick is single-model at EVERY hour, archive included"
    suffix = fb_meso_global._apply_time(wm)
    try:
        assert wm.fetch_upper_air_model is \
            fb_meso_global._fetch_ecmwf_upper_browse
        assert wm._ICON_BLEND is False and wm.UA_EXTRA_TIERS == (), \
            "rule 9: a pick's page must not be 91% ICON-EU over Europe"
        assert "archive" in suffix and "run F" in suffix, suffix
        assert fb_meso_global._ua_source("").startswith("ECMWF IFS")
    finally:
        fb_meso_global._release_engine(wm)
    assert wm._ICON_BLEND is True, "the tier switch leaked past the reset"
    # ...and the hours/products it cannot serve refuse in words
    off = t + timedelta(hours=1)
    assert "3 hours" in fb_meso_global.hour_served("wind300", off, "ecmwf")
    assert "GFS" in fb_meso_global.hour_served("sbcape", t, "ecmwf")
    with pytest.raises(ValueError, match="ECMWF"):
        fb_meso_global.set_valid_time(off.strftime("%Y%m%d%H"))


def _flat_blend(value):
    lon = np.linspace(-180.0, 180.0, 41)
    lat = np.linspace(-85.0, 85.0, 21)
    gx, gy = np.meshgrid(lon, lat)
    f = np.full(gx.shape, float(value))
    return gx, gy, f, f.copy(), f.copy(), f.copy(), f.copy()


def test_the_forecast_consensus_mixes_equal_weight(_clock, monkeypatch):
    fb_meso_global.set_valid_time(
        (_clock + timedelta(hours=30)).strftime("%Y%m%d%H"))
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _flat_blend(10.0))
    monkeypatch.setattr(fb_meso_global, "_fetch_ecmwf_upper",
                        lambda level_pa, run_fhr: {"marker": run_fhr})
    monkeypatch.setattr(
        wm, "_interp_upper_to_grid",
        lambda d, gx, gy: tuple(np.full(gx.shape, 20.0)
                                for _ in range(6)))
    fb_meso_global._apply_time(wm)
    try:
        out = fb_meso_global._blend_upper(50000)
        assert float(out[2][0, 0]) == 15.0, \
            "the consensus is an EQUAL-weight mean, and this is not it"
        assert all(float(out[k][0, 0]) == 15.0 for k in range(2, 7))
        assert fb_meso_global._EC_USED
        assert fb_meso_global._ua_source("").startswith(
            "GFS 0.25° + ECMWF IFS consensus")
    finally:
        fb_meso_global._release_engine(wm)


def test_the_consensus_never_touches_the_archive(_clock, monkeypatch):
    """Rule 10's other half: observed hours take NO consensus — every
    source there is pinned to the same observations, and ECMWF 0.25° buys
    no resolution over GFS 0.25°."""
    fb_meso_global.set_valid_time(_clock.strftime("%Y%m%d%H"))
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _flat_blend(10.0))
    monkeypatch.setattr(
        fb_meso_global, "_fetch_ecmwf_upper",
        lambda *a: (_ for _ in ()).throw(AssertionError(
            "an archive frame reached for ECMWF")))
    fb_meso_global._apply_time(wm)
    try:
        out = fb_meso_global._blend_upper(50000)
        assert float(out[2][0, 0]) == 10.0
        assert not fb_meso_global._EC_USED
    finally:
        fb_meso_global._release_engine(wm)


def test_a_missing_consensus_partner_degrades_to_gfs_alone(
        _clock, monkeypatch):
    fb_meso_global.set_valid_time(
        (_clock + timedelta(hours=30)).strftime("%Y%m%d%H"))
    monkeypatch.setattr(wm, "blend_upper_air_models",
                        lambda level, extent: _flat_blend(10.0))
    # the fixture already answers _fetch_ecmwf_upper with None
    fb_meso_global._apply_time(wm)
    try:
        out = fb_meso_global._blend_upper(50000)
        assert float(out[2][0, 0]) == 10.0
        assert not fb_meso_global._EC_USED
        assert fb_meso_global._ua_source("") == "GFS 0.25°", \
            "the plate must not claim a partner that never arrived"
    finally:
        fb_meso_global._release_engine(wm)


def test_the_rh_from_q_copy_matches_forecast_maps():
    """_rh_from_q is a DELIBERATE COPY (forecast_maps' URL builders read
    that module's globals, so the physics traveled instead) — pin the
    Bolton constants against the original so a retune breaks the TEST."""
    import inspect
    import forecast_maps
    theirs = inspect.getsource(forecast_maps._rh_from_q)
    ours = inspect.getsource(fb_meso_global._rh_from_q)
    for lit in ("6.112", "17.67", "273.15", "29.65", "0.622", "0.378"):
        assert lit in theirs and lit in ours, \
            f"Bolton constant {lit} drifted between the copies"


def test_the_ecmwf_surface_dict_wears_the_blends_units(_clock, monkeypatch):
    fb_meso_global.set_model("ecmwf")
    fb_meso_global.set_valid_time(
        (_clock - timedelta(hours=6)).strftime("%Y%m%d%H"))
    monkeypatch.setattr(
        fb_meso_global, "_ec_msgs",
        lambda run_fhr, sels: fb_meso_global._fold_hourly(
            _hourly_msgs_360({
                "2t": lambda lo, la: np.full_like(lo, 283.15),
                "2d": lambda lo, la: np.full_like(lo, 273.15),
                "10u": lambda lo, la: np.full_like(lo, 10.0),
                "10v": lambda lo, la: np.full_like(lo, 0.0),
                "msl": lambda lo, la: np.full_like(lo, 101300.0),
            })))
    d = fb_meso_global._fetch_ecmwf_sfc_browse([-180, 180, -90, 90])
    assert d is not None
    assert abs(float(d["temp"][0, 0]) - 50.0) < 1e-6          # °F
    assert abs(float(d["dewpoint"][0, 0]) - 32.0) < 1e-6      # °F
    assert abs(float(d["u"][0, 0]) - 19.4384) < 1e-3          # kt
    assert abs(float(d["pressure"][0, 0]) - 1013.0) < 1e-6    # hPa


# ---------------------------------------------------------------------------
# The open data, fetched through fb_ecmwf_open
#
# _ec_msgs and the cycle probe used to be forecast_maps' OLD idiom restated:
# the .index, then one bare requests.get per message on a fresh connection,
# all of it against data.ecmwf.int, nothing kept. Measured in forecast_maps on
# 2026-09-19 that was 96 s of wall clock for 14 s of work, because the portal
# throttles by address. Both ride fb_ecmwf_open now (the cloud mirrors before
# the portal, one kept-alive session, every message kept on disk), and what
# the globe draws must not have changed for it:
#
#   * _ec_msgs hands the engine's reader the same bytes -- the matching
#     messages, whole, in index order -- and still answers None, with a
#     warning, instead of raising;
#   * the probe still asks about the LANDING STEP. fb_ecmwf_open.posted()
#     asks about step 0, and a cycle that has started is not a cycle that has
#     reached this lead: the resolver has to walk on to the run before it.
#
# No network: a fake session stands in for the three mirrors (the pattern is
# test_ecmwf_open's), and a bare `requests` call is a failure.
# ---------------------------------------------------------------------------
_EC_T = datetime(2026, 9, 18, 6, tzinfo=timezone.utc)   # lands on 00Z F006
_EC_RUN = datetime(2026, 9, 18, 0, tzinfo=timezone.utc)
_EC_RUN_BEFORE = datetime(2026, 9, 17, 12, tzinfo=timezone.utc)

# one step's file: (param, levtype, levelist, offset, length)
_EC_FILE = [("gh", "pl", "500", 0, 300), ("t", "pl", "500", 300, 200),
            ("msl", "sfc", "", 200_000, 180), ("gh", "pl", "850", 400_000, 220)]


def _ec_grib(n, fill):
    """A well-formed GRIB2 message of n bytes (magic, edition, own length)."""
    import struct
    head = b"GRIB" + b"\x00\x00\x00\x02" + struct.pack(">Q", n)
    return head + fill * (n - len(head) - 4) + b"7777"


def _ec_message(i):
    return _ec_grib(_EC_FILE[i][4], bytes([65 + i]))


class _EcResp:
    def __init__(self, status, content=b""):
        self.status_code, self.content, self.headers = status, content, {}

    @property
    def text(self):
        return self.content.decode("utf-8")


class _EcMirrors:
    """The three open-data mirrors. ``has(run_stamp, step)`` says whether a
    step is posted; ``dead`` makes every request raise, as a dead link does."""
    def __init__(self, has=lambda stamp, step: True, dead=False):
        self.has, self.dead = has, dead
        self.calls = []                     # (verb, host, step, range)
        self.headers = {}
        size = max(off + ln for *_x, off, ln in _EC_FILE)
        buf = bytearray(size)
        for i, (*_x, off, ln) in enumerate(_EC_FILE):
            buf[off:off + ln] = _ec_message(i)
        self.file = bytes(buf)

    def _ask(self, verb, url, rng=None):
        m = re.search(r"/(\d{10})0000-(\d+)h-oper-fc\.", url)
        stamp, step = m.group(1), int(m.group(2))
        self.calls.append((verb, url.split("/")[2], step, rng))
        if self.dead:
            raise OSError("the link is down")
        return stamp, step

    def head(self, url, **_kw):
        stamp, step = self._ask("HEAD", url)
        return _EcResp(200 if self.has(stamp, step) else 404)

    def get(self, url, headers=None, **_kw):
        rng = (headers or {}).get("Range")
        stamp, step = self._ask("GET", url, rng)
        if not self.has(stamp, step):
            return _EcResp(404)
        if url.endswith(".index"):
            lines = []
            for p, lt, lev, off, ln in _EC_FILE:
                e = {"param": p, "levtype": lt, "_offset": off, "_length": ln}
                if lev:
                    e["levelist"] = lev
                lines.append(json.dumps(e))
            return _EcResp(200, ("\n".join(lines) + "\n").encode())
        lo, hi = (int(x) for x in rng[len("bytes="):].split("-"))
        return _EcResp(206, self.file[lo:hi + 1])


@pytest.fixture()
def _ec_net(tmp_path, monkeypatch):
    """fb_ecmwf_open with a clean memory, a disk cache of its own and the fake
    mirrors for a session -- and `requests` itself wired to fail, so the old
    portal-only road cannot come back unnoticed."""
    import fb_ecmwf_open as eo
    import fb_fcst_cache
    import requests
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path / "fc"))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(eo, "_INDEX", {})
    monkeypatch.setattr(eo, "_GOOD_BASE", None)
    monkeypatch.setattr(eo, "REQUESTS", [])
    monkeypatch.setattr(eo.time, "sleep", lambda s: None)

    bare = []

    def _bare(*a, **_k):
        bare.append(a)
        raise AssertionError("a bare requests call")
    monkeypatch.setattr(requests, "get", _bare)
    monkeypatch.setattr(requests, "head", _bare)

    def use(**kw):
        s = _EcMirrors(**kw)
        monkeypatch.setattr(eo, "_session", lambda: s)
        return s
    yield use
    # checked HERE, not only raised above: _ec_msgs and the probe fail soft,
    # and would swallow the raise along with everything else
    assert not bare, f"the globe reached past fb_ecmwf_open: {bare}"


def _ec_reader(monkeypatch, seen):
    """The engine's small-GRIB reader, standing in: it records the bytes it
    was handed (and from where) and answers a decode on ECMWF's 0..360 grid."""
    def read(path):
        with open(path, "rb") as fh:
            seen.append((path, fh.read()))
        return _hourly_msgs_360({"gh": lambda lo, la: lo * 1.0,
                                 "t": lambda lo, la: np.full_like(lo, 250.0)})
    monkeypatch.setattr(wm, "_read_grib_msgs_small", read)


_EC_SEL_500 = [dict(param=p, levtype="pl", levelist="500")
               for p in ("gh", "t", "u", "v", "r", "q")]


def test_ec_msgs_rides_the_mirrors_and_keeps_its_shape(_ec_net, monkeypatch):
    import os
    s = _ec_net()
    seen = []
    _ec_reader(monkeypatch, seen)
    msgs = fb_meso_global._ec_msgs((_EC_RUN, 6), _EC_SEL_500)
    # the reader got the matching messages, whole, in index order -- the very
    # bytes the old per-message loop concatenated
    assert [b for _p, b in seen] == [_ec_message(0) + _ec_message(1)]
    assert not os.path.exists(seen[0][0]), "the temp GRIB was left behind"
    # ...off a bucket, never the throttled portal, and the step it was asked
    assert {c[1] for c in s.calls} == {"storage.googleapis.com"}
    assert {c[2] for c in s.calls} == {6}
    # the return shape is unchanged: {shortName: (vals, lats, lons)}, folded
    # onto one ascending -180..180 run with the values rolled along
    assert set(msgs) == {"gh", "t"}
    vals, _lats, lons = msgs["gh"]
    row = lons[0]
    assert row[0] == -180.0 and np.all(np.diff(row) > 0)
    assert np.array_equal(vals[0] % 360.0, row % 360.0), \
        "the fold moved the longitudes without the values"


def test_ec_msgs_pays_for_a_message_once(_ec_net, monkeypatch):
    """The old road kept nothing: the index came down on every call and every
    message on every build. A second ask is answered from disk, and a second
    level off the same step does not read the index again."""
    s = _ec_net()
    _ec_reader(monkeypatch, [])
    assert fb_meso_global._ec_msgs((_EC_RUN, 6), _EC_SEL_500)
    n = len(s.calls)
    assert fb_meso_global._ec_msgs((_EC_RUN, 6), _EC_SEL_500)
    assert len(s.calls) == n, "a message that was already paid for was re-asked"
    assert fb_meso_global._ec_msgs(
        (_EC_RUN, 6), [dict(param="gh", levtype="pl", levelist="850")])
    assert [c[3] for c in s.calls[n:]] == ["bytes=400000-400219"]


def test_ec_msgs_fails_soft(_ec_net, monkeypatch, caplog):
    """None and a warning, never a raise: the consensus degrades to GFS
    alone and the ecmwf pick refuses in words, both on a None."""
    import logging as _logging
    seen = []
    _ec_reader(monkeypatch, seen)
    caplog.set_level(_logging.WARNING)
    _ec_net(has=lambda stamp, step: False)               # not posted anywhere
    assert fb_meso_global._ec_msgs((_EC_RUN, 6), _EC_SEL_500) is None
    _ec_net(dead=True)                                   # no network at all
    assert fb_meso_global._ec_msgs((_EC_RUN, 6), _EC_SEL_500) is None
    _ec_net()                                            # nothing matches
    assert fb_meso_global._ec_msgs(
        (_EC_RUN, 6), [dict(param="zz", levtype="pl", levelist="500")]) is None
    assert seen == [], "a failed fetch must not reach the GRIB reader"
    warned = [r.getMessage() for r in caplog.records
              if r.name == "root" and r.levelno == _logging.WARNING]
    assert len(warned) == 3 and all(
        w.startswith("ECMWF open-data fetch failed") for w in warned), warned

    def torn(_path):                                     # a decode that fails
        raise RuntimeError("no GRIB messages in the file")
    monkeypatch.setattr(wm, "_read_grib_msgs_small", torn)
    assert fb_meso_global._ec_msgs((_EC_RUN, 6), _EC_SEL_500) is None


def test_the_cycle_probe_asks_the_landing_step_off_a_bucket(_ec_net):
    s = _ec_net()
    assert fb_meso_global._resolve_ecmwf(_EC_T) == (_EC_RUN, 6)
    assert [(c[1], c[2]) for c in s.calls] == [("storage.googleapis.com", 6)]
    # the index the probe read is the fetch's index: it is not asked for twice
    assert fb_meso_global._ec_step_posted(_EC_RUN, 6)
    assert len(s.calls) == 1


def test_a_cycle_that_has_started_is_not_one_that_has_this_lead(_ec_net):
    """The 00Z run is posting: F000 is up, F006 is not yet. Step 0 says
    'posted' (fb_ecmwf_open.posted asks exactly that), and a resolver that
    believed it would hand the build a step nobody has -- an ecmwf page that
    fails, a consensus that silently drops out. It walks on to the run
    before, whose F018 lands on the same hour."""
    import fb_ecmwf_open as eo
    posting = _EC_RUN.strftime("%Y%m%d%H")
    s = _ec_net(has=lambda stamp, step: not (stamp == posting and step > 0))
    assert eo.posted(_EC_RUN), "the fixture must tempt a step-0 probe"
    s.calls.clear()
    assert fb_meso_global._resolve_ecmwf(_EC_T) == (_EC_RUN_BEFORE, 18)
    # every mirror was asked about 00Z's OWN F006 before it was given up on
    assert [(c[1], c[2]) for c in s.calls[:3]] == [
        ("storage.googleapis.com", 6),
        ("ecmwf-forecasts.s3.eu-central-1.amazonaws.com", 6),
        ("data.ecmwf.int", 6)]
    assert [c[2] for c in s.calls[3:]] == [18]


def test_the_cycle_probe_fails_soft(_ec_net):
    """Nothing posted, or no network: None, and the callers say so in words
    (set_valid_time raises its ValueError, the consensus logs and rides the
    GFS alone). Never an exception out of the resolver."""
    _ec_net(has=lambda stamp, step: False)
    assert fb_meso_global._resolve_ecmwf(_EC_T) is None
    _ec_net(dead=True)
    assert fb_meso_global._resolve_ecmwf(_EC_T) is None
    fb_meso_global.set_model("ecmwf")
    try:
        t = datetime.now(timezone.utc).replace(minute=0, second=0,
                                               microsecond=0)
        t -= timedelta(hours=24 + t.hour % 3)             # a 3-hourly rung
        with pytest.raises(ValueError, match="no posted ECMWF open-data"):
            fb_meso_global.set_valid_time(t)
    finally:
        fb_meso_global.set_valid_time(None)
        fb_meso_global.set_model("blend")


# ---------------------------------------------------------------------------
# The lag under the ocean
#
# Evan, with the mesoanalysis surface page and the tropical globe side by
# side: "can you line the mesoanalysis sfc MSLP with the source for the
# tropical tab? the mesoanalysis lags behind - i know its a blend but it
# shouldnt lag behind that much".
#
# It was not the blending. Outside the CONUS models every ring of that map is
# the GFS fringe, and the fringe asked for the RUN'S OWN f000. UCAR's relay
# trails NCEP by hours — on 09 Sep 2026 at 0507Z the newest dataset there was
# the PREVIOUS DAY'S 18Z run — so the "analysis" filling the Pacific was
# eleven hours old under a plate stamped 05Z. Lowell's centre sat at 24.5N in
# it and at 26.2N in the tropical tab's fill: 105 nm, both labelled current.
#
# The run is the relay's business. The HOUR asked of it is ours.
# ---------------------------------------------------------------------------
def _ncss_stub(asked, boom, variables=("Temperature_height_above_ground",
                                       "Pressure_reduced_to_MSL_msl")):
    """A THREDDS subset that records the hour asked for and stops there."""
    class _Q:
        def lonlat_box(self, **k): pass
        def accept(self, *_a): pass
        def add_lonlat(self, *_a): pass
        def variables(self, *_a): pass
        def vertical_level(self, *_a): pass
        def time(self, t): asked.append(t)

    class _NCSS:
        def __init__(self):
            self.variables = set(variables)

        def query(self):
            return _Q()

        def get_data(self, _q):
            raise boom("stop before the decode")

    class _DS:
        # the shape the pin used to read its f000 out of
        name = "GFS_Global_0p25deg_20260908_1800.grib2"

        def subset(self):
            return _NCSS()

    return _DS()


def test_the_surface_fringe_asks_for_the_hour_the_chart_is_drawing(monkeypatch):
    """THE LAG, as one number: which hour went on the query."""
    class _Boom(RuntimeError):
        pass

    asked = []
    monkeypatch.setattr(wm, "latest_dataset",
                        lambda url: _ncss_stub(asked, _Boom))
    monkeypatch.setattr(wm, "ANALYSIS_DT", None)
    now = datetime.now(timezone.utc).replace(minute=0, second=0,
                                             microsecond=0)
    assert wm.fetch_gfs_sfc([-10, 10, -10, 10]) is None   # the fetch eats it
    assert asked, "no hour filter went on the query at all"
    got = asked[-1]
    assert got.replace(tzinfo=timezone.utc) == now, (
        f"the fringe asked for {got}, not the hour the chart is drawing")
    assert got.hour != 18 or got.day != 8, (
        "the fringe is back on the run's own f000 — that is the eleven-hour "
        "lag Evan saw over the Pacific")


def test_an_archived_hour_still_asks_for_its_own_hour(monkeypatch):
    """--past was always right; it simply never applied to the live page.
    The archive road must not move."""
    class _Boom(RuntimeError):
        pass

    asked = []
    monkeypatch.setattr(wm, "_tds_subset",
                        lambda url: _ncss_stub(asked, _Boom).subset())
    monkeypatch.setattr(
        wm, "latest_dataset",
        lambda url: pytest.fail("an archive frame opened latest.xml"))
    when = datetime(2026, 9, 7, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(wm, "ANALYSIS_DT", when)
    try:
        assert wm.fetch_gfs_sfc([-10, 10, -10, 10]) is None
    finally:
        monkeypatch.setattr(wm, "ANALYSIS_DT", None)
    assert asked == [when.replace(tzinfo=None)], asked


def test_the_fringe_reports_the_hour_that_actually_answered():
    """NCSS SNAPS to the nearest step it carries, so what was asked for and
    what arrived are two facts. The one that goes on the plate is what
    arrived — and reading it back is what lets the source line say so."""
    class _Var:
        units = "Hour since 2026-09-08T18:00:00Z"

        def __getitem__(self, _k):
            return np.asarray([12.0])

    class _Data:
        variables = {"time1": _Var(),
                     "Pressure_reduced_to_MSL_msl": object()}

    got = wm._ncss_valid_time(_Data())
    assert got == datetime(2026, 9, 9, 6, tzinfo=timezone.utc), got


def test_an_unreadable_time_axis_costs_nothing():
    """It decorates a source line. A field that arrived must never be
    thrown away over the label for it."""
    class _Data:
        variables = {"nothing": object()}

    assert wm._ncss_valid_time(_Data()) is None
    assert wm._ncss_valid_time(None) is None


def test_the_source_line_names_the_hour_that_filled_the_ring(monkeypatch):
    """A reader laying this page beside the tropical globe's fill is
    comparing two GFS hours, and the plate has to say which one it is."""
    gx, gy, *_ = _world()
    fringe = _fringe()
    fringe["valid"] = datetime(2026, 9, 9, 6, tzinfo=timezone.utc)
    monkeypatch.setattr(wm, "fetch_rap_full", lambda e: {})
    monkeypatch.setattr(wm, "fetch_hrrr_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_rtma_sfc", lambda e: {})
    monkeypatch.setattr(wm, "fetch_gfs_sfc", lambda e, buffer=8.0: fringe)
    monkeypatch.setattr(
        wm, "blend_surface_models",
        lambda rap, hrrr, rtma, ext, gfs_data=None, hires=True:
            (gy, gx, np.full(gx.shape, 68.0), np.full(gx.shape, 55.0),
             np.zeros_like(gx), np.zeros_like(gx),
             np.full(gx.shape, 1013.0)))
    monkeypatch.setattr(wm, "ingest_surface_obs", lambda *a, **k: ([], []))
    assert "GFS 09/06Z beyond" in fb_meso_global.build_sfc_tile()["source"]
    # ...and a tier that does not report one is named the way it always was
    fringe.pop("valid")
    assert "GFS beyond" in fb_meso_global.build_sfc_tile()["source"]


def test_mesonets_ship_after_the_metars_with_their_network():
    """The viewer's declutter gives each screen cell to the first station in
    it, so order is priority: buoys, METARs, then mesonets. A synoptic
    station travels under its name, not its WIGOS id."""
    obs = fb_meso_global._sfc_obs(
        [{"id": "41001", "lat": 34.7, "lon": -72.7, "atmp_f": 78.0}],
        [{"station_id": "KMCB", "lat": 31.2, "lon": -90.5, "atmp_f": 88.0}],
        [{"id": "LPIF1", "net": "HADS", "name": "Long Pine Key",
          "lat": 25.4, "lon": -80.7, "atmp_f": 86.0, "dewp_f": 74.0},
         {"id": "0-40-0-325", "net": "SYNOP", "name": "JENBACH",
          "lat": 47.4, "lon": 11.8, "atmp_f": 56.1, "pres": 1023.0}])
    assert [o["k"] for o in obs] == ["buoy", "metar", "meso", "meso"]
    hads, syn = obs[2], obs[3]
    assert hads["n"] == "HADS" and hads["id"] == "LPIF1" and hads["d"] == 74
    assert syn["n"] == "SYNOP" and syn["id"] == "Jenbach" and syn["p"] == 1023.0


# ---------------------------------------------------------------------------
# 2026-10-01 — the live frame's GFS fringe rides the NOMADS hourly road
# (36-40 s off UCAR, a few seconds off the grib filter), UCAR the fallback;
# the CONUS inset is cut out of the world reply rather than fetched again.
# ---------------------------------------------------------------------------
def test_the_live_fringe_reads_the_hourly_file_and_falls_back_to_ucar(monkeypatch):
    from datetime import datetime, timedelta, timezone
    cycle = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(wm, "ANALYSIS_DT", None)
    monkeypatch.setattr(fb_meso_global, "_resolve_gfs_hourly", lambda t: (cycle, 6))
    asked = []
    monkeypatch.setattr(fb_meso_global, "_fetch_gfs_sfc_hourly",
                        lambda ext, buffer=0.0, hourly=None: (
                            asked.append(hourly), dict(_fringe(), valid=cycle + timedelta(hours=6)))[1])
    ucar = []
    monkeypatch.setattr(wm, "fetch_gfs_sfc", lambda e, buffer=8.0: (ucar.append(e), _fringe())[1])
    data, name = fb_meso_global._sfc_fringe(wm, [-180, 180, -89.5, 89.5], False)
    assert asked == [(cycle, 6)] and ucar == []
    assert name == "GFS 01/18Z", name
    # the hourly file does not answer: UCAR, as before
    monkeypatch.setattr(fb_meso_global, "_fetch_gfs_sfc_hourly",
                        lambda ext, buffer=0.0, hourly=None: None)
    data, name = fb_meso_global._sfc_fringe(wm, [-180, 180, -89.5, 89.5], False)
    assert len(ucar) == 1 and data is not None
    # ...and so does a frame NOMADS has no hourly file for
    monkeypatch.setattr(fb_meso_global, "_resolve_gfs_hourly", lambda t: None)
    fb_meso_global._sfc_fringe(wm, [-180, 180, -89.5, 89.5], False)
    assert len(ucar) == 2


def test_the_inset_is_cut_out_of_the_world_fringe():
    d = _fringe(145, 73)                              # a 2.5-degree world mesh
    d["lon"] = np.where(d["lon"] < 0, d["lon"] + 360.0, d["lon"])   # 0..360, as UCAR serves it
    cut = fb_meso_global._crop_sfc_dict(d, [-125.0, -66.5, 20.0, 50.0], pad=8.0)
    assert cut is not None
    lonw = np.where(cut["lon"] > 180, cut["lon"] - 360.0, cut["lon"])
    assert lonw.min() >= -133.0 and lonw.max() <= -58.5
    assert cut["lat"].min() >= 12.0 and cut["lat"].max() <= 58.0
    assert cut["temp"].shape == cut["lat"].shape
    # a mesh that is not regular is left to the fetcher
    d2 = _fringe(145, 73)
    d2["lon"] = d2["lon"] + 0.01 * d2["lat"]
    assert fb_meso_global._crop_sfc_dict(d2, [-125.0, -66.5, 20.0, 50.0]) is None
