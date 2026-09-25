"""The Radar page's mosaic Product menu and radar_mrms' product table are two
hand-kept lists of one fact. Every menu entry must hand radar_mrms a --product
it knows, and every product radar_mrms carries must be pickable."""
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
pytest.importorskip("PyQt6")
import frostbyte_gui                                            # noqa: E402
import radar_mrms as rm                                         # noqa: E402

MENU = frostbyte_gui.WeatherLauncherApp.MRMS_PRODUCT_MENU


def test_every_menu_entry_is_a_product_radar_mrms_knows():
    for label, alias in MENU:
        assert rm._resolve_product(alias) in rm.PRODUCT_TITLE, (label, alias)


def test_every_severe_product_is_on_the_menu():
    on_menu = {rm._resolve_product(a) for _l, a in MENU}
    missing = set(rm.SEVERE_PRODUCTS) - on_menu
    assert not missing, sorted(missing)


def test_menu_labels_and_codes_are_unique_and_old_picks_still_land():
    labels = [l for l, _a in MENU]
    codes = [a for _l, a in MENU]
    assert len(set(labels)) == len(labels)
    assert len(set(codes)) == len(codes)
    # The four words the menu always had: a saved pick is restored by label.
    assert labels[:4] == ["Reflectivity", "QPE 1-hr", "QPE 24-hr", "QPE 72-hr"]
