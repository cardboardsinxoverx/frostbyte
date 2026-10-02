"""The surface plate's key names every layer on the map: the isobars, the
H/L stamps, the hued isotherms and the 10 m barbs (Evan, 2026-09-29, at a
GFS F267 frame whose key read "MSLP (mb)" and nothing else: "figured we
could add more to the legend")."""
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
import ast

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt                               # noqa: E402
import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402
from matplotlib.collections import LineCollection             # noqa: E402
from matplotlib.quiver import Barbs                           # noqa: E402
from matplotlib.text import Text                              # noqa: E402

import weather_maps as wm                                     # noqa: E402

HERE = _os.path.dirname(_os.path.abspath(__file__))

# Every surface MSLP plate's run function: the forecast, the CONUS analysis,
# and the ten regional adapters.
SITES = {
    "forecast_maps.py": "run_mslp",
    "weather_maps.py": "generate_mslp_temp_map",
    "us_weather_maps.py": "run_mslp",
    "atl_weather_maps.py": "run_mslp",
    "epac_weather_maps.py": "run_mslp",
    "cpac_weather_maps.py": "run_mslp",
    "eu_weather_maps.py": "run_mslp",
    "weather_maps_wpac.py": "run_mslp",
    "mideast_weather_maps.py": "run_mslp",
    "au_weather_maps.py": "run_mslp",
    "arctic_weather_maps.py": "run_mslp",
    "antarctica_weather_maps.py": "run_mslp",
}
SOUTHERN = {"au_weather_maps.py", "antarctica_weather_maps.py"}


@pytest.fixture
def plate():
    fig = plt.figure(figsize=(12.6, 8.4))
    ax = fig.add_axes((0.085, 0.3, 0.855, 0.6))
    cf = ax.contourf(np.linspace(-90, 70, 100).reshape(10, 10),
                     levels=np.arange(-90, 71, 2.0), cmap=wm.get_ga_temp_cmap(),
                     norm=plt.Normalize(-90, 70))
    yield fig, ax, cf
    plt.close(fig)


def _drawn(fig, leg):
    """The artists each entry's swatch was drawn with, by label."""
    fig.canvas.draw()
    out = {}
    for column in leg._legend_handle_box.get_children():
        for entry in column.get_children():       # [DrawingArea, TextArea]
            area, text = entry.get_children()
            out[text.get_text()] = area.get_children()
    return out


def test_the_key_names_every_layer_in_map_order(plate):
    fig, ax, cf = plate
    keys = [wm.isobar_key(4)] + wm.surface_layer_keys(cf)
    assert [k.get_label() for k in keys] == [
        "MSLP Isobars (4 mb)", "H / L Centers (mb)", "Isotherms (5 °F)",
        "10 m Wind (kt)"]
    assert wm.isobar_key().get_label() == "MSLP (mb)"
    assert wm.isobar_key(2.0).get_label() == "MSLP Isobars (2 mb)"


def test_each_swatch_is_drawn_the_way_the_map_draws_its_layer(plate):
    """No handler_map from the caller: the glyphs' handler rides matplotlib's
    default map by class, so a plate passing its own (the front icons) keeps
    them."""
    fig, ax, cf = plate
    leg = wm.draw_key_band(fig, ax, [wm.isobar_key(4)] + wm.surface_layer_keys(cf),
                           "Surface Forecast", handler_map={})
    art = _drawn(fig, leg)
    hl = [a for a in art["H / L Centers (mb)"] if isinstance(a, Text)]
    assert [t.get_text() for t in hl] == ["H", "L"]
    assert [t.get_color() for t in hl] == [wm._fb_hl.HL_COLORS["H"],
                                          wm._fb_hl.HL_COLORS["L"]]
    ramp = [a for a in art["Isotherms (5 °F)"] if isinstance(a, LineCollection)]
    assert len(ramp) == 1
    # the ramp is the FILL's: the polar plates run -90..70, not -40..120
    first = ramp[0].get_colors()[0]
    assert np.allclose(first, cf.cmap(cf.norm(-90 + 0.12 * 160)))
    barb = [a for a in art["10 m Wind (kt)"] if isinstance(a, Barbs)]
    assert len(barb) == 1 and float(barb[0].u[0]) == wm.KEY_BARB_KT


def test_a_layer_the_chart_did_not_draw_has_no_entry():
    keys = wm.surface_layer_keys(None, centers=False, barbs=False)
    assert [k.get_label() for k in keys] == ["Isotherms (5 °F)"]


def _run_fn(script, name):
    with open(_os.path.join(HERE, script), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    return next(n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == name)


@pytest.mark.parametrize("script", sorted(SITES))
def test_every_surface_plate_keys_its_layers(script):
    """Twelve plates draw the same four layers; one of them keying only its
    isobars is the gap this closed. A Southern Hemisphere plate flips its key
    barb the way it flips the map's."""
    fn = _run_fn(script, SITES[script])
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", getattr(n.func, "id", None))
             == "surface_layer_keys"]
    assert len(calls) == 1, script
    flip = {k.arg: k.value for k in calls[0].keywords}.get("flip_barb")
    flipped = isinstance(flip, ast.Constant) and flip.value is True
    assert flipped == (script in SOUTHERN), script
