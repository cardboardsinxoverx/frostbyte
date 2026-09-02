"""The Mesoanalysis Products view: controls in a column, region map beside.

Same idea as the specialty rail, deliberately not the same width. These rows
are 460–776px wide against a specialty row's ~250, so they get a column sized
to the widest of them rather than the 268px one — a rail that wraps the CONUS
row into a stack has not made anything easier to read.
"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtWidgets import QApplication, QPushButton          # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(app):
    w = G.WeatherLauncherApp()
    yield w
    w.close()


def _products(win):
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index("Products"))
    QApplication.processEvents()
    return sub.currentWidget()


def _toggle(page):
    btns = [b for b in page.findChildren(QPushButton)
            if b.text() in ("Hide map", "Show map")]
    assert btns, "no map toggle on the Products view"
    return btns[0]


def test_the_map_sits_beside_the_controls(win):
    _products(win)
    assert win._meso_map_host is not None
    assert win._region_map.parentWidget() is not None
    # The picker is inside the host, not stacked above the rows.
    assert win._meso_map_host.findChildren(type(win._region_map))


def test_the_column_fits_the_widest_row(win):
    """CONUS carries a sector combo, an archive button, both pickers and
    Generate/Find/Save. If the column is narrower than that row, those three
    buttons fall off the edge of a pane whose horizontal scrollbar is off —
    a control you cannot reach and cannot scroll to."""
    _products(win)
    widest = max(cw.sizeHint().width()
                 for cw, _f in win._region_rows.values())
    assert widest <= win._MESO_RAIL_W, (
        f"widest region row is {widest}px, column is {win._MESO_RAIL_W}px")


def test_the_pane_actually_claims_its_width(win):
    """setWidgetResizable(True) sizes the CHILD to the viewport, so the
    scroller's own hint says nothing about how wide the rows are. Left to the
    layout it was handed ~615px and clipped CONUS."""
    _products(win)
    assert win._meso_products_scroll.width() == win._MESO_RAIL_W


def test_the_grid_stacks_into_one_column(win):
    """Two-up is right across a whole tab and wrong in an 860px column,
    where the second column would be off the edge."""
    _products(win)
    assert win._meso_grid_cols == 1


def test_hiding_the_map_restores_the_two_up_grid(win):
    """The whole tab back, laid out the way it was written for."""
    page = _products(win)
    tog = _toggle(page)
    assert not win._meso_map_host.isHidden()
    tog.click()
    QApplication.processEvents()
    assert win._meso_map_host.isHidden()
    assert win._meso_grid_cols == 2, "a full-width page wants both columns"
    assert win._meso_products_scroll.maximumWidth() > win._MESO_RAIL_W
    assert tog.text() == "Show map"
    tog.click()
    QApplication.processEvents()
    assert not win._meso_map_host.isHidden()
    assert win._meso_grid_cols == 1
    assert win._meso_products_scroll.width() == win._MESO_RAIL_W
    assert tog.text() == "Hide map"


def test_the_toggle_survives_repetition(win):
    page = _products(win)
    tog = _toggle(page)
    for _ in range(4):
        tog.click()
        QApplication.processEvents()
        assert win._meso_grid_cols == 2
        tog.click()
        QApplication.processEvents()
        assert win._meso_grid_cols == 1


def test_every_region_row_survives_the_restack(win):
    """The grid is re-laid by reading placements back and replaying them. If
    that dropped a cell, a region would simply vanish from the launcher."""
    _products(win)
    for key, (cw, _focus) in win._region_rows.items():
        assert cw.parentWidget() is not None, key
        assert win._meso_region_grid.indexOf(cw) >= 0, key


def test_the_sections_still_introduce_their_own_regions(win):
    """A divider spans the full width; restacking must not leave one
    stranded mid-row, captioning the wrong half of the catalogue."""
    _products(win)
    grid = win._meso_region_grid
    spans = []
    for i in range(grid.count()):
        w = grid.itemAt(i).widget()
        if w is None:
            continue
        r, c, _rs, cs = grid.getItemPosition(i)
        if cs >= 1 and c == 0:
            spans.append((r, cs, w))
    assert spans, "no cells found"
    # In one-column mode every cell starts at column 0 and rows are unique.
    rows = [r for r, _cs, _w in spans]
    assert len(rows) == len(set(rows)), "two cells share a row in one-up mode"


def test_the_browse_view_is_untouched(win):
    """Browse is already a big map with its own parameter wall — it was
    never the view this was about."""
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    assert names == ["Browse", "Products"]
    assert getattr(win, "_meso", None) is not None


def test_the_regional_maps_alias_still_lands_on_products(win):
    """_goto_tab("Regional Maps") is the alias every reveal closure and polar
    shortcut calls. It does setCurrentWidget(_meso_products_page) — and once
    the split made the page and the scroller different widgets, handing it
    the scroller matched no tab and silently did nothing."""
    win.meso_subtabs.setCurrentIndex(0)                 # park on Browse
    win._goto_tab("Regional Maps")
    QApplication.processEvents()
    assert win.meso_subtabs.currentWidget() is win._meso_products_page
    assert win._sub_tab_name(win.meso_subtabs) == "Products"
