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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                            # noqa: E402
from PyQt6.QtWidgets import (QApplication, QHBoxLayout,  # noqa: E402
                             QScrollArea, QWidget)

import fb_mapwin                                         # noqa: E402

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


def test_the_navigation_is_all_in_the_rail(panel):
    """WHERE and WHICH PARAMETER are the rail's. (The live layers and the
    actions were too, until 2026-09-18 — see the bar tests below.)"""
    inner = panel._rail.widget()
    for name in ("region", "sector", "tabs", "prefetch"):
        w = getattr(panel, name)
        assert inner.isAncestorOf(w), f"{name} is not in the rail"


# --- the bar over the globe ------------------------------------------------
BAR_SWITCHES = ("globe_iso", "globe_sat", "globe_radar", "globe_nws",
                "globe_sfc", "boxology", "globe_pcp")
BAR_BUTTONS = ("chart_btn", "globe_last_btn", "fit_btn", "collapse_btn",
               "globe_world_btn", "save_btn", "popout_btn")


def test_the_layers_and_actions_ride_a_bar_over_the_globe(panel):
    """The Satellite & Radar globe keeps its switches and its Now / Save /
    Enlarge on a bar across the top of the map; this panel kept the same
    kinds of control in two cards of the left rail. Evan, 2026-09-18: move
    them "in a row (there can be two if needed) above the globe. that way
    all the buttons are in the same spot for each tab"."""
    inner = panel._rail.widget()
    for name in BAR_SWITCHES + BAR_BUTTONS:
        w = getattr(panel, name)
        assert panel._topbar.isAncestorOf(w), f"{name} is not on the bar"
        assert not inner.isAncestorOf(w), f"{name} is still in the rail"
    app.processEvents()
    assert panel._topbar.geometry().bottom() < panel.stack.geometry().top(), \
        "the bar is not above the globe"


def test_the_bar_ends_in_the_standard_trio(panel):
    """Refresh it, keep it, enlarge it — at the far right and in ProductBar's
    order, which is where and how the Satellite globe has them."""
    app.processEvents()
    xs = [getattr(panel, n).mapTo(panel, getattr(panel, n).rect().topLeft()).x()
          for n in ("globe_world_btn", "save_btn", "popout_btn")]
    assert xs == sorted(xs)
    for name in BAR_SWITCHES + BAR_BUTTONS[:4]:
        w = getattr(panel, name)
        assert w.mapTo(panel, w.rect().topLeft()).x() < xs[0], \
            f"{name} is right of the trio"


def test_the_bar_is_two_lines_and_level(panel):
    """Switches on one line, buttons on the next, wherever the window's
    width would have folded them, with the trio level with the first."""
    app.processEvents()

    def top(name):
        w = getattr(panel, name)
        return w.mapTo(panel, w.rect().topLeft()).y()

    assert len({top(n) for n in BAR_SWITCHES}) == 1
    assert len({top(n) for n in BAR_BUTTONS[:4]}) == 1
    assert top("chart_btn") > top("boxology")
    assert top("globe_world_btn") == top("globe_iso")
    # (That they also share a HEIGHT is the app stylesheet's doing — one
    # 30px control height — and this bare panel wears no sheet.)


def test_the_bar_does_not_set_the_windows_width(panel):
    """This tab is not scroll-wrapped, so the panel's minimum IS the app's.
    The bar's first draft asked for 1234px."""
    assert panel.minimumSizeHint().width() <= 835


def test_the_status_and_progress_stay_with_the_chart(panel):
    """_build_progress is 'the last thing before the chart -- it sits against
    the top of the chart', and that adjacency is the whole point of it."""
    inner = panel._rail.widget()
    for w in (panel.status, panel.bar):
        assert not inner.isAncestorOf(w), "a chart-side row went to the rail"


# --- the strip is grouped cards, not a wrap --------------------------------
def _rail_card_of(w):
    """The RailBlock card that holds `w`, or None."""
    node = w.parentWidget()
    while node is not None and node.objectName() != "RailBlock":
        node = node.parentWidget()
    return node


def test_the_strip_is_a_grouped_card(panel):
    """The strip used to be one FlowLayout of eighteen controls folding
    wherever 300px cut it — "Temps Last Global" on one line. Evan,
    2026-09-06: "reorganize and redone completely... it's very sloppy." It
    became bordered cards (fb_railform's language); Region and Sector still
    share the location card, and the other two are the bar's now."""
    where = _rail_card_of(panel.region)
    assert where is not None, "Region is not inside a rail card"
    assert where.isAncestorOf(panel.sector), "Region and Sector split up"


def test_the_set_once_switches_sit_below_the_wall(panel):
    """Temps/Roads/Prefetch/Auto are set-once render options; every line they
    took ABOVE the parameter wall pushed the wall — the actual navigation —
    further off the top screen. They live under it now."""
    inner = panel._rail.widget()
    lay = inner.layout()
    order = [lay.itemAt(i).widget() for i in range(lay.count())]

    def idx_of(w):
        for i, cand in enumerate(order):
            if cand is not None and (cand is w or cand.isAncestorOf(w)):
                return i
        return -1

    wall = idx_of(panel.tabs)
    assert wall >= 0
    assert idx_of(panel.region) < wall, "the location card sank"
    for w in (panel.roads, panel.prefetch, panel.globe_auto):
        assert idx_of(w) > wall, "a set-once switch is back above the wall"


def test_boxology_is_a_live_layer_beside_isotherms(panel):
    """Boxology spent ten days under the wall with the set-once switches, a
    thirty-button scroll below the thickness globe it paints, and read as
    removed. Evan, 2026-09-16: "please put the boxology option back, that is
    unique to this app". On the globe it is Isotherms' kind of switch — the
    bands ship in the page, FB_BOX draws them live — so it rides with the
    live layers, on the bar over the globe, where it cannot be scrolled
    away at all."""
    assert panel.boxology.parentWidget() is panel.globe_iso.parentWidget(), \
        "Boxology left the live layers"
    extras = panel._extras
    assert not extras.isAncestorOf(panel.boxology), \
        "Boxology sank back under the parameter wall"


def test_the_parameter_wall_is_one_button_per_row():
    """At six across in a rail they were 45px wide, with '925 mb Moisture Advection'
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
