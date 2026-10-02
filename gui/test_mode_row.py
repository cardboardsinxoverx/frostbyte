"""The Charts page's Analysis | Forecast row on the Mesoanalysis sub-tab strip
(2026-09-28): shown while Products is in front, never over the globe.

A stand-in that BORROWS _sync_mb_mode_row -- no launcher. The full layout
(the row in the strip's corner, the band over the page gone) is pinned by
test_meso_products_layout, which builds the launcher.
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

from PyQt6.QtCore import Qt                                        # noqa: E402
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QPushButton,  # noqa: E402
                             QTabWidget, QWidget)

import frostbyte_gui as G                                          # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Host(QWidget):
    _sync_mb_mode_row = G.WeatherLauncherApp.__dict__["_sync_mb_mode_row"]

    def __init__(self):
        super().__init__()
        self.meso_subtabs = QTabWidget(self)
        self.meso_subtabs.addTab(QWidget(), "Global Analysis")
        self._meso_products_page = QWidget()
        self.meso_subtabs.addTab(self._meso_products_page, "Products")
        corner = QWidget()
        lay = QHBoxLayout(corner)
        self._mb_mode_row = QPushButton("Analysis")
        lay.addWidget(self._mb_mode_row)
        self.meso_subtabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        self.meso_subtabs.currentChanged.connect(lambda _i: self._sync_mb_mode_row())
        self._sync_mb_mode_row()


def test_the_row_is_the_products_tabs_alone(app):
    h = Host()
    sub = h.meso_subtabs
    assert not h._mb_mode_row.isVisibleTo(sub), "the row stood over the globe"
    sub.setCurrentIndex(1)
    assert h._mb_mode_row.isVisibleTo(sub)
    sub.setCurrentIndex(0)
    assert not h._mb_mode_row.isVisibleTo(sub)


def test_a_host_with_no_row_is_left_alone(app):
    h = Host()
    h._mb_mode_row = None
    h._sync_mb_mode_row()                 # nothing to show or hide, no error
