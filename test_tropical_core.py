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
