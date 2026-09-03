"""The Satellite & Radar tab is COD's two-column page: one rail, then picture.

WHAT THIS PINS. College of DuPage's satrad page is #navigation at a fixed
250px on the left and #display taking the whole remaining ~80%, with the
imagery filling 100% of that. Ours used to be the other shape — a full-width
card stacked ON TOP of the map — so the picture paid ~150px of height for
controls before it started, and a full disk (square, so height-bound) came out
about a quarter of the width of the window it was sitting in.

So: every control in the rail, and the map gets both axes of everything else.
The sector list is part of "every control", which is why it moves out from
beside the map — a map with a rail on each side is the one layout worse than
either. The panel still owns the list; only the widget moves.
"""
import os

from PyQt6.QtCore import QTimer, QEventLoop
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402
from frostbyte_gui import FlowLayout                             # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    """The main window, built once and shared — it costs seconds to build."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _win.resize(1920, 1080)
        _settle(1500)      # the sub-tabs and their cards finish wiring up here
    return _win


# --- the two columns -------------------------------------------------------
def test_the_map_gets_everything_the_rail_does_not():
    win = window()
    for rail, panel in ((win.sat_rail, win.sat_map_panel),
                        (win.radar_rail, win.radar_map_panel)):
        page = rail.parentWidget()
        lay = page.layout()
        assert isinstance(lay, QHBoxLayout), "not a two-column page"
        assert lay.indexOf(rail) < lay.indexOf(panel), "rail is not on the left"
        # The rail is the only fixed thing; the map takes the stretch.
        assert rail.minimumWidth() == rail.maximumWidth() == win._RAIL_W
        assert lay.stretch(lay.indexOf(panel)) == 1
        assert lay.stretch(lay.indexOf(rail)) == 0


def test_nothing_in_the_rail_is_wider_than_the_rail():
    """The cards were built for the full width of a tab — the satellite product
    combo alone is pinned to 260px, wider than COD's whole rail. A fixed width
    that large drags the scroll area out past its own frame."""
    win = window()
    usable = win._RAIL_W - 28
    for card in (win.sat_card, win.radar_card):
        for w in [card] + card.findChildren(QWidget):
            assert w.minimumWidth() <= usable, (card.objectName(), w, w.minimumWidth())


# --- the sector list moved ------------------------------------------------
def test_the_sector_list_lives_in_the_rail():
    win = window()
    for rail, panel in ((win.sat_rail, win.sat_map_panel),
                        (win.radar_rail, win.radar_map_panel)):
        assert panel._side_host is not None, "list is still beside the map"
        assert panel._side_host is rail.widget().layout()
        # ...and the panel still owns it: the rows are the same layout every
        # fill/highlight/teardown path already writes to.
        assert panel._side_wrap.layout() is panel.side_box


def test_popping_out_takes_the_list_and_putting_back_returns_it():
    """A window has no rail to borrow from. And it has to come back to the slot
    it left — appended, it would land under the rail's trailing stretch."""
    win = window()
    p = win.sat_map_panel
    rail_lay = p._side_host
    slot = p._side_index

    p.set_popped_out(True)
    _settle(50)
    assert p._side_host is None, "list stayed in the rail the map left"
    assert p.side_scroll.isVisible()

    p.set_popped_out(False)
    _settle(50)
    assert p._side_host is rail_lay
    assert p._side_index == slot


# --- the wrapping row ------------------------------------------------------
def _flow(width, *widths):
    host = QWidget()
    lay = FlowLayout(host, spacing=4)
    lay.setContentsMargins(0, 0, 0, 0)
    for w in widths:
        lab = QLabel("x", host)
        lab.setFixedSize(w, 20)
        lay.addWidget(lab)
    host.resize(width, lay.heightForWidth(width))
    return host, lay


def test_the_style_picker_reaches_the_render():
    """The rail's Style dropdown is the whole switch: TV renders the plate the
    tab has always written, Simple renders the plain picture as the product.
    It has to arrive at sat.py as --style, on a still AND on an animation —
    a loop of banners flashing past is exactly what picking Simple is meant to
    stop."""
    win = window()
    assert [win.sat_style.itemText(i) for i in range(win.sat_style.count())] \
        == ["Broadcast (TV)", "Simple"]

    launched = []
    real_spawn = win._spawn_job
    win._spawn_job = lambda cmd, *a, **k: launched.append([str(c) for c in cmd])
    try:
        win.sat_style.setCurrentText("Broadcast (TV)")
        win.on_run_sat()
        assert "--style" not in launched[-1]     # the default says nothing

        win.sat_style.setCurrentText("Simple")
        win.on_run_sat()
        cmd = launched[-1]
        assert cmd[cmd.index("--style") + 1] == "simple"

        # ...and on the animation path, which builds its own argv.
        win.sat_animate_switch.setChecked(True)
        try:
            win.on_run_sat()
            cmd = launched[-1]
            assert cmd[cmd.index("--style") + 1] == "simple"
            assert "--frames" in cmd             # this really was the loop path
        finally:
            win.sat_animate_switch.setChecked(False)
    finally:
        win._spawn_job = real_spawn
        win.sat_style.setCurrentText("Broadcast (TV)")


def test_a_row_that_does_not_fit_wraps_instead_of_squeezing():
    _, lay = _flow(100, 60, 60)
    one_line, two_lines = 20, 20 + 4 + 20
    assert lay.heightForWidth(200) == one_line
    assert lay.heightForWidth(100) == two_lines


def test_a_stretch_is_dropped():
    """addStretch in a row that wraps has nothing to stretch against; kept, it
    would leave a phantom gap mid-line."""
    host = QWidget()
    lay = FlowLayout(host)
    lay.addWidget(QLabel("a", host))
    lay.addStretch(1)
    lay.addWidget(QLabel("b", host))
    assert lay.count() == 2


def test_a_caption_starts_its_line():
    """"Sector" labels the combo AFTER it. Flowed purely by width it landed on
    the end of the previous line — "0.0°, 75.2°W geostationary  Sector" read as
    one phrase about the satellite's position."""
    host, lay = _flow(200, 40, 40)
    assert lay.heightForWidth(200) == 20            # both fit on one line
    lay.set_break_before(lay.itemAt(1).widget())
    assert lay.heightForWidth(200) == 20 + lay.spacing() + 20
