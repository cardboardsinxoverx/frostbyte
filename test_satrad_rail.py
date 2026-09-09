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
import json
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


# --- the globe loop's third dial ------------------------------------------
def _band(win, text):
    """The rail's COD-style band label with this text, and its index in the
    satellite card's own column."""
    card = win.sat_card
    for lab in card.findChildren(QLabel):
        if lab.text() == text:
            return lab, card.layout().indexOf(lab)
    raise AssertionError("no %r band in the satellite rail" % text)


def test_the_rail_carries_an_animation_speed_row():
    """Evan asked for the globe's loop to be "like the flat loop player,
    with the settings in the rail", so the speed control is that player's
    own -- a minus, the number, a plus -- and it sits under the two dials
    that decide what the loop CONTAINS, because it is the one that decides
    only how fast what is already there goes past.

    QPushButtons and a QLabel on purpose: picker-state round-trips combos,
    checkboxes and line edits by layout path, so this row adds no saved
    paths and settings.json's satrad_loop_fps is its whole persistence. A
    QLineEdit here would enroll itself in that state by accident."""
    win = window()
    _, interval = _band(win, "Choose Frame Interval:")
    speed, at = _band(win, "Choose Animation Speed:")
    assert at > interval, "the speed row landed above the dials it follows"

    row = win._loop_fps_label.parentWidget()
    assert win.sat_card.layout().indexOf(row) == at + 1, \
        "the − / + row is not under its own band"
    kids = [row.layout().itemAt(i).widget()
            for i in range(row.layout().count())]
    assert [k.text() for k in kids] == ["−", win._loop_fps_label.text(), "+"]
    assert kids[1] is win._loop_fps_label
    assert win._loop_fps_label.minimumWidth() >= 52, \
        "the number is free to jump the buttons around as it changes width"
    for k in kids:
        assert "Frames per second" in k.toolTip()


def test_the_speed_buttons_write_the_number_and_reach_the_page():
    """One click, three places: the launcher's own memory, settings.json so
    it survives a relaunch, and the page -- through the panel's real
    set_fps, so this pins the whole road and not just the first step.

    It must NOT wake the globe. Frames and interval change what a bundle
    has to contain and so mark it stale; speed changes only playback, and
    a fetch fired by tapping + would rebuild an hour of satellite to play
    the same frames slightly faster."""
    win = window()

    class _Pane:
        """The globe panel's speed door, and nothing else -- the real
        method, over a recording page."""
        set_fps = frostbyte_gui.SatRadGlobePanel.set_fps

        def __init__(self):
            self.js = []
            self.woke = 0

        def _run_js(self, js, cb=None):
            self.js.append(js)
            return True

        def wake(self):
            self.woke += 1

    was, pane = win._satrad_loop_fps, _Pane()
    had = getattr(win, "satrad_globe", None)
    win.satrad_globe = pane
    try:
        win._satrad_loop_fps = 10
        win._loop_fps_label.setText("10 fps")
        row = win._loop_fps_label.parentWidget()
        minus, plus = (row.layout().itemAt(0).widget(),
                       row.layout().itemAt(2).widget())

        plus.click()
        assert win._satrad_loop_fps == 11
        assert win._loop_fps_label.text() == "11 fps"
        assert pane.js and "FB_LOOP_SPEED(11)" in pane.js[-1], \
            "the new speed never reached the page"
        assert pane.woke == 0, "a speed button bought a satellite fetch"
        with open(win._config_path(), encoding="utf-8") as fh:
            assert json.load(fh)["satrad_loop_fps"] == 11

        minus.click()
        minus.click()
        assert win._satrad_loop_fps == 9 and win._loop_fps_label.text() \
            == "9 fps"

        # The ends hold: the page's range is 1..30, and holding − down at
        # the bottom must not walk it into a stopped clock.
        win._satrad_loop_fps = 1
        minus.click()
        assert win._satrad_loop_fps == 1
        win._satrad_loop_fps = 30
        plus.click()
        assert win._satrad_loop_fps == 30
    finally:
        win.satrad_globe = had
        win._satrad_loop_fps = was
        win._update_config(satrad_loop_fps=was)
        win._loop_fps_label.setText("%d fps" % was)
