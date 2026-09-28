"""The pane look's key down the right side of the map (weather_maps
._pane_key_right, 2026-09-28).

The Charts page fits a frame by HEIGHT into a wide, short pane, so the key
under the map cost map height while the matte beside it sat empty. In the pane
look the one horizontal key under the map is redrawn as a vertical bar beside
it just before the figure is saved. These plates are built with the house
colorbar helper and the same figure-level furniture real frames carry (the
header's two texts pinned to the map's edges, the key band's legend anchored
under it, the stashed georeference), read off real renders the day it was
written.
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
import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt                               # noqa: E402
import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402
from matplotlib.lines import Line2D                           # noqa: E402

import weather_maps as wm                                     # noqa: E402

SE_MAP = (0.176, 0.173, 0.667, 0.750)      # the Southeast sector: room to spare
CONUS_MAP = (0.06, 0.246, 0.88, 0.678)     # CONUS: 0.76 in on the right


@pytest.fixture
def pane(monkeypatch):
    monkeypatch.setattr(wm.fb_pane, "ON", True)
    monkeypatch.setattr(wm, "_PENDING_GEO", None)
    yield
    plt.close("all")


def _plate(rect, size=(12.6, 8.4), keys=1):
    fig = plt.figure(figsize=size)
    ax = fig.add_axes(rect)
    cf = ax.contourf(np.linspace(0, 1, 100).reshape(10, 10),
                     levels=np.arange(0, 101, 10) / 100.0)
    for _ in range(keys):
        wm.add_clean_colorbar(fig, ax, cf, "Wind Speed (knots)")
    x0, x1 = rect[0], rect[0] + rect[2]
    fig.text(x0, 0.97, "title", ha="left")
    fig.text(x1, 0.97, "run · valid", ha="right")
    fig.lines.append(Line2D([x0, x1], [0.95, 0.95], transform=fig.transFigure))
    fig.legend(handles=[Line2D([0], [0])], labels=["MSLP (mb)"], loc="upper left",
               bbox_to_anchor=(x0, 0.15, rect[2], 0.07),
               bbox_transform=fig.transFigure)
    return fig, ax


def _keys(fig):
    return [a._colorbar.orientation for a in fig.axes
            if getattr(a, "_colorbar", None) is not None]


def _inches(fig, x):
    return x * fig.get_size_inches()[0]


def test_the_key_stands_beside_the_map_saying_the_same_thing(pane):
    fig, ax = _plate(SE_MAP)
    old = [a for a in fig.axes if getattr(a, "_colorbar", None)][0]
    ticks = [t.get_text() for t in old.get_xticklabels()]
    assert wm._pane_key_right(fig) is True
    assert _keys(fig) == ["vertical"]
    cax = [a for a in fig.axes if getattr(a, "_colorbar", None)][0]
    mp = ax.get_position()
    assert cax.get_position().x0 > mp.x1, "the key is not beside the map"
    assert mp.y0 <= cax.get_position().y0 < cax.get_position().y1 <= mp.y1
    assert cax.get_ylabel() == "Wind Speed (knots)"
    assert [t.get_text() for t in cax.get_yticklabels()] == ticks
    assert tuple(fig.get_size_inches()) == (12.6, 8.4), \
        "the Southeast had room and was widened anyway"


def test_a_map_that_fills_the_plate_widens_it_and_keeps_every_inch(pane):
    fig, ax = _plate(CONUS_MAP)
    wm._PENDING_GEO = {"frac": [0.06, 0.924, 0.94, 0.246], "extent": [0, 1, 0, 1]}
    before = {"map": (_inches(fig, ax.get_position().x0), _inches(fig, ax.get_position().width)),
              "texts": [_inches(fig, t.get_position()[0]) for t in fig.texts],
              "rule": [_inches(fig, x) for x in fig.lines[0].get_xdata()],
              "geo": [_inches(fig, wm._PENDING_GEO["frac"][0]),
                      _inches(fig, wm._PENDING_GEO["frac"][2])]}
    inv = fig.transFigure.inverted()
    before["legend"] = [_inches(fig, x) for x in
                        inv.transform(fig.legends[0].get_bbox_to_anchor().get_points())[:, 0]]
    wm._pane_key_right(fig)
    w, _h = fig.get_size_inches()
    assert w > 12.6, "the key's words did not fit and the canvas stayed put"
    after_map = (_inches(fig, ax.get_position().x0), _inches(fig, ax.get_position().width))
    assert after_map == pytest.approx(before["map"], abs=1e-6)
    assert [_inches(fig, t.get_position()[0]) for t in fig.texts] == \
        pytest.approx(before["texts"], abs=1e-6), "the header left the map's edges"
    assert [_inches(fig, x) for x in fig.lines[0].get_xdata()] == pytest.approx(before["rule"])
    inv = fig.transFigure.inverted()
    assert [_inches(fig, x) for x in
            inv.transform(fig.legends[0].get_bbox_to_anchor().get_points())[:, 0]] == \
        pytest.approx(before["legend"], abs=1e-6), "the key band left the map's width"
    assert [_inches(fig, wm._PENDING_GEO["frac"][0]), _inches(fig, wm._PENDING_GEO["frac"][2])] == \
        pytest.approx(before["geo"]), "the page's lat/lon readout would be off"
    # ...and the key's outermost words are inside the canvas now.
    cax = [a for a in fig.axes if getattr(a, "_colorbar", None)][0]
    bb = cax.get_tightbbox(fig.canvas.get_renderer())
    assert bb.x1 / fig.dpi <= w


def test_the_product_keeps_its_key_under_the_map(pane, monkeypatch):
    monkeypatch.setattr(wm.fb_pane, "ON", False)
    fig, _ax = _plate(SE_MAP)
    assert wm._pane_key_right(fig) is False
    assert _keys(fig) == ["horizontal"]


def test_two_keys_are_left_as_drawn(pane):
    fig, _ax = _plate(SE_MAP, keys=2)
    assert wm._pane_key_right(fig) is False
    assert _keys(fig) == ["horizontal", "horizontal"]


def test_a_figure_saved_twice_moves_its_key_once(pane, tmp_path):
    fig, _ax = _plate(SE_MAP)
    wm._pane_key_right(fig)
    size = tuple(fig.get_size_inches())
    assert wm._pane_key_right(fig) is False
    assert _keys(fig) == ["vertical"] and tuple(fig.get_size_inches()) == size
