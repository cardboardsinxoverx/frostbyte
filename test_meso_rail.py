"""The Mesoanalysis Browse view is COD's two-column page: one rail, then earth.

WHAT THIS PINS. The panel used to stack its chrome ON TOP of the map — a mode
bar, a sector strip, a five-row wall of parameter buttons, a log toggle, a
status line — about 300px of it. On a 1080p window that left the earth this
panel exists to show less than half the height, and none of the width it was
already wasting either side of a sphere.

So: everything that is not the map goes in a fixed rail on the left, and the
map takes the whole rest of the page. Same shape the Satellite & Radar tab
wears, and the same one weather.cod.edu/satrad has always had.

The status line and the progress bar are the exception, and deliberately: they
belong against the top of the CHART, "which is where your eyes already are
while you wait for one". In the rail they would be a bar in a menu.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                            # noqa: E402
from PyQt6.QtWidgets import (QApplication, QHBoxLayout,  # noqa: E402
                             QScrollArea, QWidget)

import fb_mapwin                                         # noqa: E402
from fb_flow import FlowLayout                           # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_kept = []


@pytest.fixture(scope="module")
def panel():
    p = fb_mapwin.MesoPanel(None, lambda *a, **k: None, lambda *a, **k: None)
    p.resize(1600, 900)
    p.show()
    app.processEvents()
    _kept.append(p)
    return p


def _column_of(w):
    """The layout `w` sits in, walking up to the panel's two-column split."""
    par = w.parentWidget()
    while par is not None:
        lay = par.layout()
        if isinstance(lay, QHBoxLayout) and lay.count() == 2:
            return lay
        par = par.parentWidget()
    return None


# --- the two columns -------------------------------------------------------
def test_the_map_gets_everything_the_rail_does_not(panel):
    lay = panel._content.layout()
    assert isinstance(lay, QHBoxLayout), "not a two-column page"
    assert lay.count() == 2
    assert lay.itemAt(0).widget() is panel._rail, "rail is not on the left"
    assert lay.stretch(0) == 0 and lay.stretch(1) == 1


def test_the_rail_is_a_fixed_width_scroller(panel):
    """It scrolls because the parameter wall is thirty buttons a category once
    it is one per row — taller than a 1080p tab on its own, and the map must
    not be what gives way for it."""
    rail = panel._rail
    assert isinstance(rail, QScrollArea)
    assert rail.minimumWidth() == rail.maximumWidth() == panel.RAIL_W
    assert rail.widgetResizable()


def test_the_map_is_wider_than_the_rail_by_a_mile(panel):
    app.processEvents()
    assert panel.stack.width() > 3 * panel.RAIL_W


def test_the_controls_are_all_in_the_rail(panel):
    inner = panel._rail.widget()
    for name in ("modes", "region", "sector", "tabs", "save_btn",
                 "globe_world_btn", "prefetch"):
        w = getattr(panel, name)
        assert inner.isAncestorOf(w), f"{name} is not in the rail"


def test_the_status_and_progress_stay_with_the_chart(panel):
    """_build_progress is 'the last thing before the chart -- it sits against
    the top of the chart', and that adjacency is the whole point of it."""
    inner = panel._rail.widget()
    for w in (panel.status, panel.bar):
        assert not inner.isAncestorOf(w), "a chart-side row went to the rail"


# --- the strip folds instead of being crushed ------------------------------
def test_the_sector_strip_wraps(panel):
    """Eighteen controls laid side by side in a 300px column would each be
    squeezed to their minimum and the strip becomes unreadable."""
    assert isinstance(panel.region.parentWidget().layout(), FlowLayout)


def test_the_parameter_wall_is_one_button_per_row():
    """At six across in a rail they were 45px wide, with '925 mb Moisture Adv'
    elided down to nothing."""
    assert fb_mapwin.PARAM_COLUMNS == 1


# --- what must still work --------------------------------------------------
def test_hiding_the_controls_still_folds_the_wall_away(panel):
    assert not panel.tabs.isHidden()
    panel.toggle_controls()
    app.processEvents()
    assert panel.tabs.isHidden()
    panel.toggle_controls()
    app.processEvents()
    assert not panel.tabs.isHidden()


def test_the_landing_screen_still_covers_the_whole_panel(panel):
    """pop_out swaps _content for the region picker. The two-column layout
    lives INSIDE _content, so that swap must still take the rail with it."""
    if panel._landing is None:
        pytest.skip("fb_pickmap not importable — no landing screen to swap")
    panel._show_landing()
    app.processEvents()
    assert not panel._content.isVisible() and panel._landing.isVisible()
    panel._hide_landing()
    app.processEvents()
    assert panel._content.isVisible() and not panel._landing.isVisible()
