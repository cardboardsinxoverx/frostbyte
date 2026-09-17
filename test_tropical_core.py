"""The shared tropical module keeps the state its basins used to own.

THE BUG THIS PINS. When the Atlantic and East Pacific programs were folded
into tropical_core.py, _get_us_road_geoms moved and its `global _US_ROAD_GEOMS`
came with it, but the `_US_ROAD_GEOMS = None` binding stayed behind in the
basin files. The first zoomed cone then raised NameError inside
draw_zoom_detail, the caller's handler logged it at DEBUG, and every landfall
close-up lost its interstates while the run exited 0.

The interstate test below needs the TIGER shapefile and skips without it, so
the helpers underneath it are also run on their own, on stubs and synthetic
files: the roads loader with the file missing and with a stub reader, the zoom
gate and the view filter in draw_zoom_detail, and the emblem loader. None of
them needs the network.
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


# ---------------------------------------------------------------------------
# The helpers themselves, with no shapefile and no network
# ---------------------------------------------------------------------------
FLORIDA = [-84.0, -79.0, 25.0, 30.0]       # a storm-scale zoom
BASIN = [-100.0, -60.0, 10.0, 40.0]        # wider than COUNTY_ROAD_MAX_SPAN


def _core(monkeypatch):
    """tropical_core on Agg, with a clean roads cache and MetPy's counties
    taking their ImportError path (they download on first use)."""
    import matplotlib
    matplotlib.use("Agg")
    import tropical_core as tc
    monkeypatch.setattr(tc, "_US_ROAD_GEOMS", None)
    monkeypatch.setitem(sys.modules, "metpy.plots", types.ModuleType("metpy.plots"))
    return tc


def _added_by_zoom_detail(tc, extent):
    """How many layers draw_zoom_detail puts on a small GeoAxes at `extent`."""
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    fig = plt.figure(figsize=(4, 4))
    try:
        ax = fig.add_subplot(projection=ccrs.PlateCarree())
        ax.set_extent(extent, crs=ccrs.PlateCarree())
        before = len(ax.collections)
        tc.draw_zoom_detail(ax)
        return len(ax.collections) - before
    finally:
        plt.close(fig)


def test_a_missing_roads_shapefile_turns_interstates_off_quietly(tmp_path, monkeypatch):
    # The shapefile is optional (a trimmed install, a failed download). Without
    # it the loader answers [] instead of raising and REMEMBERS that it tried,
    # or every zoomed map in the run would go back to the disk for it; the
    # close-up still draws, just without roads.
    tc = _core(monkeypatch)
    import fb_paths
    monkeypatch.setattr(fb_paths, "BASE_DIR", str(tmp_path))     # no shapefiles/ here
    assert tc._get_us_road_geoms() == []
    assert tc._US_ROAD_GEOMS == [], "a failed read was not remembered"
    assert _added_by_zoom_detail(tc, FLORIDA) == 0


def test_the_roads_are_read_once_and_only_the_ones_in_view_are_drawn(monkeypatch):
    # One read per process, shared by every basin -- the reason the cache moved
    # into this module. Then the two gates in draw_zoom_detail: a basin-wide map
    # gets no roads at all, and a zoom gets the halo and the amber line only
    # when some road actually crosses the view.
    from shapely.geometry import LineString
    tc = _core(monkeypatch)
    i4 = LineString([(-82.5, 27.9), (-81.4, 28.5)])        # Tampa to Orlando
    i5 = LineString([(-122.3, 47.6), (-122.7, 45.5)])      # Seattle to Portland
    reads = []

    class _Reader:
        def __init__(self, path):
            reads.append(path)

        def geometries(self):
            return iter([i4, i5])

    monkeypatch.setattr(tc, "shpreader", types.SimpleNamespace(Reader=_Reader))
    roads = tc._get_us_road_geoms()
    assert roads == [i4, i5]
    assert tc._get_us_road_geoms() is roads
    assert len(reads) == 1, "the shapefile was read more than once"
    assert os.path.basename(reads[0]) == "tl_2023_us_primaryroads.shp"

    assert _added_by_zoom_detail(tc, FLORIDA) == 2, "no halo and line on a Florida zoom"
    assert _added_by_zoom_detail(tc, BASIN) == 0, "roads on a basin-wide map"
    monkeypatch.setattr(tc, "_US_ROAD_GEOMS", [i5])
    assert _added_by_zoom_detail(tc, FLORIDA) == 0, "roads drawn that are not in view"


def test_the_emblem_loads_once_as_an_rgba_picture(monkeypatch):
    # The badge on every tropical chart. The shipped PNG beside the SVG is the
    # first thing tried and needs no renderer, so on this tree it must come
    # back as a real emblem -- not None, which quietly swaps in the drawn
    # banner -- and a second chart must not decode it again.
    import matplotlib
    matplotlib.use("Agg")
    import tropical_core as tc
    if not os.path.exists(os.path.splitext(tc.FROSTBYTE_ICON)[0] + ".png"):
        pytest.skip("emblem PNG not present")
    monkeypatch.setattr(tc, "_ICON_CACHE", {})
    arr = tc.load_badge_icon()
    assert arr is not None, "the shipped emblem was rejected"
    assert arr.ndim == 3 and arr.shape[2] == 4 and arr.shape[0] > 0
    assert tc._icon_looks_valid(arr)
    assert tc.load_badge_icon() is arr


def test_a_missing_or_garbled_emblem_falls_back_instead_of_raising(tmp_path, monkeypatch):
    # None is the loader's answer for "draw the banner instead". A missing icon
    # must give it without raising, and so must the all-dark disc a weak SVG
    # renderer produces, which would otherwise be stamped on the chart as a
    # black circle. Neither path has an SVG on disk, so no renderer is tried.
    import numpy as np
    from PIL import Image
    import matplotlib
    matplotlib.use("Agg")
    import tropical_core as tc
    monkeypatch.setattr(tc, "_ICON_CACHE", {})
    assert tc.load_badge_icon(str(tmp_path / "nowhere.svg")) is None

    dark = np.zeros((64, 64, 4), dtype=np.uint8)
    dark[..., 3] = 255
    Image.fromarray(dark, "RGBA").save(tmp_path / "disc.png")
    assert tc.load_badge_icon(str(tmp_path / "disc.svg")) is None
