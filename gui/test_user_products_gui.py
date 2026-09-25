"""My Products on the forecast Charts picker (frostbyte_gui).

A saved formula chart lists under "My Products" on the CONUS catalog, and
picking it builds forecast_maps' 'user' argv -- name AND revision, so the
fan key moves when the recipe does (fb_ana_rota.key / fan_key read the
argv). Kept apart from test_user_products so the parser tests need no Qt.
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
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fb_recipes                                               # noqa: E402
import fb_user_products as up                                   # noqa: E402
import frostbyte_gui as G                                       # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

LABEL = G.USER_PRODUCT_MARK + "Lapse 850-500"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    d = str(tmp_path_factory.mktemp("cfg"))
    real = fb_recipes.config_dir
    fb_recipes.config_dir = lambda: d
    up.save_product({"name": "Lapse 850-500", "formula": "t850 - t500",
                     "cmap": "viridis", "levels": "10:40:2"})
    yield d
    fb_recipes.config_dir = real


@pytest.fixture(scope="module")
def win(store):
    # held for the module: an unreferenced QApplication is collected at
    # once, and the next QWidget aborts the process
    app = QApplication.instance() or QApplication([])
    w = G.WeatherLauncherApp()
    w._ana_build = lambda spec: None       # never spawn a render
    yield w
    w.close()
    del app


def test_the_group_lists_saved_products_on_conus_only(win):
    assert win._fcst_groups("CONUS")["My Products"] == [LABEL]
    others = [r for r in (win.fcst_region.itemText(i)
                          for i in range(win.fcst_region.count()))
              if r != "CONUS"]
    for region in others:
        assert "My Products" not in win._fcst_groups(region)


def test_picking_one_builds_the_user_argv_with_its_revision(win):
    win.fcst_region.setCurrentText("CONUS")
    win._fcst_swap_catalog("CONUS")
    win.fcst_map_group.setCurrentText("My Products")
    win.fcst_map_type.setCurrentText(LABEL)
    script, sub = win._fcst_script_cmd("CONUS")
    assert sub == "user" and script.endswith("forecast_maps.py")
    rec = up.get_product("Lapse 850-500")
    assert G.user_fcst_args(LABEL) == ["--user-product", "Lapse 850-500",
                                       "--user-rev", up.revision(rec)]
    spec, why = win._fcst_anim_spec()
    assert why is None, why
    cmd = spec["command"]
    i = cmd.index("user")
    assert cmd[i + 1:i + 5] == G.user_fcst_args(LABEL)
    assert "--user-rev" in spec["key"]


def test_a_built_in_label_gets_no_user_args(win):
    assert G.user_fcst_args("850 mb Temperature") == []
    assert G.user_fcst_args(G.USER_PRODUCT_MARK + "no such product") == []
