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


# --------------------------------------------------------------------------
# WHERE A PRODUCT GOES. Evan, 2026-09-09: "we have a products tab for a
# reason. use it." The deck used to dock into Browse, on top of the globe --
# and an emptied one went on sitting there, an inch of dead buttons over
# "Products will appear here." where the earth had been.
# --------------------------------------------------------------------------
def _png(tmp_path, name="chart.png"):
    from PyQt6.QtGui import QImage
    img = QImage(64, 48, QImage.Format.Format_RGB32)
    img.fill(0x203040)
    p = tmp_path / name
    img.save(str(p))
    return str(p)


def test_a_product_takes_the_map_half_not_the_globe(win, tmp_path):
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index("Browse"))          # launched from Browse
    QApplication.processEvents()
    win._route_preview_batch([_png(tmp_path, "meso.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and pw.parentWidget() is win._meso_map_host
    assert win._sub_tab_name(sub) == "Products", "it finished off-screen"
    assert win._meso is not None and not win._meso.isHidden()
    pw.clear_all()                                      # tidy: give it back
    QApplication.processEvents()
    assert not pw.docked
    assert not win._meso_map_host.isHidden()


def test_the_deck_bar_fits_the_half_it_docks_into(win, tmp_path):
    """Eleven buttons at their minimum widths need ~1090px; the half beside
    an 860px rail is nowhere near that, and the layout does not refuse to
    overflow — it just put the jump box UNDER ✨ Explain, arrow and all. So
    the words come off below that width and the glyphs stay."""
    win.resize(1900, 1040)
    win.show()
    _products(win)
    win._route_preview_batch([_png(tmp_path, "fit.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.parentWidget() is win._meso_map_host
    assert pw.width() < pw._bar_wide_w, "the half got wider than the labels"
    assert pw._compact, "the bar kept labels it has no room for"
    # The bug itself: every control ends where the next one begins.
    row = [pw.prev_btn, pw.counter, pw.next_btn, pw.jump, pw.explain_btn,
           pw.gis_btn, pw.save_one_btn, pw.save_btn, pw.folder_btn,
           pw.back_btn, pw.dock_btn, pw.close_btn, pw.clear_btn]
    for a, b in zip(row, row[1:]):
        assert a.x() + a.width() <= b.x(), \
            f"{a.text()!r} runs into {b.text()!r}"
    assert row[-1].x() + row[-1].width() <= pw.width(), "the bar ran off"
    # Compacting is a label change, not a feature change.
    assert pw.explain_btn.toolTip() and pw.dock_btn.toolTip()
    pw.clear_all()
    QApplication.processEvents()
