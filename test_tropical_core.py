"""The shared tropical module keeps the state its basins used to own.

THE BUG THIS PINS. When the Atlantic and East Pacific programs were folded
into tropical_core.py, _get_us_road_geoms moved and its `global _US_ROAD_GEOMS`
came with it, but the `_US_ROAD_GEOMS = None` binding stayed behind in the
basin files. The first zoomed cone then raised NameError inside
draw_zoom_detail, the caller's handler logged it at DEBUG, and every landfall
close-up lost its interstates while the run exited 0.
"""
import ast
import os
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
MODULES = ["tropical_core.py", "tropical_atl.py", "tropical_epac.py", "tropical_wpac.py"]


def _module_names(tree):
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        else:
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets = [node.target]
            for t in targets:
                names.update(x.id for x in ast.walk(t) if isinstance(x, ast.Name))
    return names


@pytest.mark.parametrize("fname", MODULES)
def test_every_global_statement_names_a_module_level_binding(fname):
    # `global X` followed by `if X is None` raises NameError when X was never
    # bound at module level -- the exact shape of the dedup slip above.
    tree = ast.parse(open(os.path.join(HERE, fname), encoding="utf-8").read())
    bound = _module_names(tree)
    missing = sorted({n for node in ast.walk(tree) if isinstance(node, ast.Global)
                      for n in node.names if n not in bound})
    assert not missing, f"{fname}: global without a module-level binding: {missing}"


def test_a_storm_zoomed_map_draws_interstates(monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import tropical_core as tc

    if not os.path.exists(os.path.join(HERE, "shapefiles", "tl_2023_us_primaryroads.shp")):
        pytest.skip("roads shapefile not present")
    # County lines come from MetPy, which may download on first use; this
    # test is about the roads, so take the counties' own ImportError path.
    monkeypatch.setitem(sys.modules, "metpy.plots", types.ModuleType("metpy.plots"))

    fig = plt.figure(figsize=(4, 4))
    try:
        ax = fig.add_subplot(projection=ccrs.PlateCarree())
        ax.set_extent([-84.0, -79.0, 25.0, 30.0], crs=ccrs.PlateCarree())   # Florida
        before = len(ax.collections)
        tc.draw_zoom_detail(ax)                  # raised NameError before the fix
        edge = matplotlib.colors.to_rgba(tc.ROAD_COLOR, 0.6)
        drawn = [c for c in ax.collections[before:]
                 if any(tuple(round(v, 3) for v in e) == tuple(round(v, 3) for v in edge)
                        for e in c.get_edgecolor())]
        assert drawn, "no interstate layer was added to a Florida-scale view"
    finally:
        plt.close(fig)


# --- what a chart says it is -----------------------------------------------------------
#
# The three basins' create_plot, rendered offline with a stand-in track: the title plate's
# words and the advisory panel's are captured as drawn.

@pytest.mark.parametrize("sid, name, want", [
    ("AL982026", "INVEST", "INVEST 98L"), ("EP902026", "INVEST", "INVEST 90E"),
    ("CP912026", "", "INVEST 91C"), ("WP972026", "INVEST", "INVEST 97W"),
    ("IO942026", "INVEST", "INVEST"), ("SH932026", "INVEST", "INVEST"),
    # a new depression whose deck still says INVEST is warned on, not an invest
    ("AL052026", "INVEST", None), ("EP152026", "FIFTEEN", None)])
def test_an_invest_is_labeled_an_invest(sid, name, want):
    import tropical_core as tc
    assert tc.invest_label(sid, name) == want


@pytest.mark.parametrize("fname", ["tropical_atl.py", "tropical_epac.py", "tropical_wpac.py"])
def test_no_chart_titles_a_storm_off_its_winds_alone(fname):
    """"Tropical Depression INVEST" came from f"{storm_type} {storm_name} ..." on every
    guidance, ensemble, ocean and intensity chart; the label goes through invest_label."""
    src = open(os.path.join(HERE, fname), encoding="utf-8").read()
    assert 'f"{storm_type} {storm_name}' not in src.replace(
        'storm_label = _invest or f"{storm_type} {storm_name}"', "")


@pytest.fixture
def offline_chart(monkeypatch, tmp_path):
    """Render one create_plot offline; returns (title plate lines, every text drawn,
    fb_softfail entries, output dir)."""
    import asyncio
    import socket
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import fb_softfail

    def _no_net(self, *a, **k):
        raise OSError("no network in tests")
    monkeypatch.setattr(socket.socket, "connect", _no_net)
    monkeypatch.setitem(sys.modules, "metpy.plots", types.ModuleType("metpy.plots"))

    def _render(modname, sid, suffix, *, cone=False, official=None, name="INVEST",
                vmax=25):
        mod = __import__(modname)
        monkeypatch.setattr(mod, "USE_SATELLITE", False)
        plates, texts = [], []
        real_plate = mod.draw_title_plate

        def _plate(fig, x, y, h, main, accent, **k):
            plates.append((main, accent))
            return real_plate(fig, x, y, h, main, accent, **k)
        monkeypatch.setattr(mod, "draw_title_plate", _plate)
        real_close = plt.close

        def _close(*a):
            fig = plt.gcf()
            texts.extend(t.get_text() for t in fig.findobj(matplotlib.text.Text))
            return real_close(*a)
        monkeypatch.setattr(plt, "close", _close)
        lat, lon = ((25.0, -60.0) if sid[:2] == "AL" else
                    (15.0, -145.0) if sid[:2] in ("EP", "CP") else (15.0, 140.0))
        track = {"lat": [lat, lat + 1, lat + 2], "lon": [lon, lon - 1, lon - 2],
                 "fhr": [0, 12, 24], "vmax": [25, 30, 35], "mslp": [1008, 1005, 1000],
                 "init": 2026091612}
        kw = {"output_dir": str(tmp_path)}
        if cone:
            kw.update(show_cone_and_forecast=True, consensus_forecast={
                k: np.asarray(v, dtype=float) for k, v in track.items() if k != "init"})
        before = len(fb_softfail.entries())
        asyncio.run(mod.create_plot({} if cone else {"GFS": track}, suffix, None, name,
                                    sid, vmax, 1008, [lat - 1, lat], [lon + 1, lon],
                                    lat, lon, official, {}, {}, "NW", 10, **kw))
        return plates, texts, fb_softfail.entries()[before:], tmp_path
    return _render


@pytest.mark.parametrize("modname, sid", [("tropical_atl", "AL052026"),
                                          ("tropical_epac", "EP052026"),
                                          ("tropical_wpac", "WP242026")])
def test_a_chart_that_draws_no_sst_loses_no_sst_layer(offline_chart, modname, sid):
    """SST lives on the ocean product only. The other charts reached that decision by
    raising inside the SST try -- a handler the soft-failure sweep records as a lost
    layer -- so every tracker run reported 'filled contours (create plot)' lost on nine
    charts, burying real losses, and would exit 1 under FB_STRICT_LAYERS."""
    _plates, _texts, lost, _out = offline_chart(modname, sid, "Tropical Storm TEST Model "
                                                "Track Guidance", name="TEST", vmax=45)
    assert lost == [], lost


BASINS = [("tropical_atl", "AL982026", "NHC"), ("tropical_epac", "EP902026", "NHC"),
          ("tropical_wpac", "WP972026", "JTWC")]


@pytest.mark.parametrize("modname, sid, office", BASINS)
def test_a_guidance_chart_leads_with_its_cycle_and_says_when_it_was_made(
        offline_chart, modname, sid, office):
    """'VALID: 0417 UTC' on a 120-h spaghetti plot read as the valid time of its fields.
    It is when the chart was drawn, so it says so, after the model cycle. And a chart
    that draws no SST books no lost SST layer."""
    plates, _texts, lost, _out = offline_chart(
        modname, sid, "INVEST Model Track Guidance")
    main, accent = plates[-1]
    assert main.startswith("INVEST Model Track Guidance (")
    assert accent.startswith("Initialized: 12z Sep 16 2026 | Generated: "), accent
    assert "Valid" not in accent
    assert lost == [], lost


@pytest.mark.parametrize("modname, sid, office", BASINS)
def test_an_invest_cone_waits_for_no_office(offline_chart, modname, sid, office):
    """No office advises on an invest, so its consensus cone does not say one's forecast
    is coming, and its panel does not call a 25-kt disturbance a depression or print an
    advisory time that is really the render's."""
    plates, texts, lost, _out = offline_chart(
        modname, sid, "Multi-Model Consensus Cone", cone=True)
    main, accent = plates[-1]
    assert "Awaiting" not in main
    assert (f"Invest (no {office} advisories)" in main
            or f"Invest (no {office} warnings)" in main), main
    assert accent.startswith("Generated: "), accent
    panel = next(t for t in texts if "INVEST  (" + sid + ")" in t)
    assert panel.startswith("DISTURBANCE") and "GENERATED" in panel, panel
    assert "TROPICAL DEPRESSION" not in panel and "ADVISORY VALID" not in panel
    assert any("an invest: " + office + " issues no forecast" in t for t in texts)
    assert lost == [], lost


@pytest.mark.parametrize("modname, sid", [("tropical_atl", "AL052026"),
                                          ("tropical_epac", "EP122026")])
def test_a_consensus_stand_in_stamps_itself_as_one(offline_chart, modname, sid):
    """Stamped with the advisory number alone, a stand-in cone held off the official cone
    for that same advisory for the tracker's whole refresh window."""
    import json
    import glob as _glob
    # the advisory is out (its bulletin parsed) but its forecast track is not to be had
    official = {"lat": [], "lon": [], "fhr": [], "vmax": [],
                "pub_adv": {"adv_nr": "12", "office": "NHC", "tz": "EDT"}}
    _p, _t, _l, out = offline_chart(modname, sid, "Multi-Model Consensus Cone",
                                    cone=True, official=official, name="TEST", vmax=45)
    stamp = json.load(open(_glob.glob(os.path.join(str(out), "*_built_advisory.json"))[0]))
    assert stamp["advisory"] == "12" and stamp["consensus"] is True


def _lowell_track():
    import numpy as np
    return {"lat": np.array([15.0, 15.5, 16.0]), "lon": np.array([-145.0, -146.0, -147.0]),
            "fhr": np.array([0.0, 12.0, 24.0]), "vmax": np.array([90.0, 85.0, 80.0]),
            "mslp": np.array([975.0, 980.0, 985.0])}


def test_a_cphc_cone_is_titled_cphcs():
    """"NHC Cone Forecast" over a Central Pacific Hurricane Center byline: the title read
    no bulletin at all."""
    import tropical_epac as E
    import test_tc_advisory_slots as S
    official = _lowell_track()
    assert E.cone_product_title("EP122026", official,
                                E.parse_nhc_tcp(S.LOWELL_NOW)) == "CPHC Cone Forecast"
    assert E.cone_product_title("CP012026", official) == "CPHC Cone Forecast"
    assert E.cone_product_title("EP122026", official) == "NHC Cone Forecast"
    assert E.cone_product_title("EP122026", None) == "Multi-Model Consensus Cone"


def test_a_cphc_cone_bylines_cphc_in_hawaii_time(offline_chart, monkeypatch):
    """Lowell (EP122026) under CPHC, its track off the TCM, which carries no 'pub_adv'.
    The bulletin fetched for the header was thrown away before the byline read it, so the
    official cone said National Hurricane Center Miami, in PDT."""
    import tropical_epac as E
    import test_tc_advisory_slots as S
    monkeypatch.setattr(E, "fetch_nhc_tcp", lambda sid, *a, **k: S.LOWELL_NOW)
    plates, _t, _l, _o = offline_chart("tropical_epac", "EP122026", "CPHC Cone Forecast",
                                       cone=True, official=_lowell_track(), name="LOWELL",
                                       vmax=90)
    main, accent = plates[-1]
    assert "Central Pacific Hurricane Center" in main, main
    assert "HST" in accent and accent.startswith("Valid: "), accent


# --- the shared RTOFS cache ---------------------------------------------------------------

class _RtofsSession:
    """requests.Session for the RTOFS fetch: HEAD says `total` bytes, GET streams
    `sent` of them."""

    def __init__(self, total, sent):
        self.total, self.sent = total, sent
        self.headers = {}

    def head(self, url, timeout=None):
        return types.SimpleNamespace(status_code=200,
                                     headers={"Content-Length": str(self.total)})

    def get(self, url, stream=False, timeout=None):
        body = b"x" * self.sent
        return types.SimpleNamespace(
            status_code=200,
            iter_content=lambda chunk_size=8192: iter(
                [body[i:i + chunk_size] for i in range(0, len(body), chunk_size)]))


@pytest.fixture
def rtofs_cache(monkeypatch, tmp_path):
    import tropical_core as tc
    monkeypatch.setattr(tc.fb_paths, "CACHE_DIR", str(tmp_path))
    return tc, os.path.join(str(tmp_path), "rtofs_today.nc")


def test_a_short_rtofs_download_never_lands_in_the_shared_cache(rtofs_cache, monkeypatch):
    """Every basin's tracker trusts rtofs_today.nc when it is over 10 MB and under 12 h
    old. Streamed straight into that path, a download in progress -- or one cut short --
    was that file."""
    tc, path = rtofs_cache
    monkeypatch.setattr(tc.requests, "Session", lambda: _RtofsSession(20_000_000, 12_000_000))
    assert tc.fetch_ocean_currents([-80, -60, 20, 30]) == (None,) * 6
    assert not os.path.exists(path), "a truncated download was left as the cache"
    assert not [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".part")]


def test_a_cached_rtofs_file_that_will_not_open_is_thrown_away(rtofs_cache):
    """A corrupt file over 10 MB was trusted, failed, and stayed -- losing SST and currents
    for every basin for 12 hours."""
    tc, path = rtofs_cache
    with open(path, "wb") as fh:
        fh.truncate(11_000_000)                    # fresh, big enough, and not netCDF
    assert tc.fetch_ocean_currents([-80, -60, 20, 30]) == (None,) * 6
    assert not os.path.exists(path)


def test_the_west_pacific_shares_the_careful_rtofs_fetch():
    import tropical_core as tc
    import tropical_wpac as W
    assert W.fetch_ocean_currents is tc.fetch_ocean_currents
