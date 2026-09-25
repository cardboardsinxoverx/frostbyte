"""⧉ Pop out: the Satellite & Radar map panel as a window of its own.

There used to be a ⛶ Full pane toggle beside it that hid the product card and
folded the Jobs dock away. It is gone — it could only ever hand back height the
tab already had, and it took Bird/Sector/Generate with it — so the window is now
the only way the map gets bigger. What both of them could do, and must not, is
make the map SMALLER than they found it by refitting a view the user had
deliberately zoomed; that rule is pinned here and in the SectorMapView tests.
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
import pytest
from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QVBoxLayout,
                             QWidget)

import sector_map

# Named, for the same reason the other GUI test modules give: an unnamed
# QApplication makes the offscreen platform harder to trace when it aborts.
app = QApplication.instance() or QApplication(["frostbyte-tests"])

_SATS = {"Test bird": {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "CONUS": "composite_conus",
    "SPC: Southeast": "composite_se",
    "Full Disk": "goes_east_fd",
}}}

# Module-level, so a panel outlives the test that built it: construction starts
# a daemon thread rendering the basemap, and collecting the panel out from under
# it lands the emit on a freed _BasemapSignals. Same guard test_sat_preview uses.
_kept = []


@pytest.fixture
def tab():
    """A stand-in for the Satellite sub-tab: the card above, the panel below,
    wired the way setup_sat_radar_tab wires the real one — and SHOWN, because
    what the fit rules turn on is whether a view has been on screen before.

    Every live fetch is stubbed out first. The panel defers them to its first
    showEvent precisely so a hidden panel costs no network, and showing one in
    a test must not start reaching for GOES.
    """
    panel = sector_map.SatSectorMapPanel(None, _SATS, "Test bird")
    _kept.append(panel)
    panel._live = True                 # the deferred-fetch gate is already open
    panel._pend.clear()                # ...and nothing queued behind it runs
    panel._start_imagery = lambda *a, **k: None
    panel._show_selected = lambda *a, **k: None

    host = QWidget()
    _kept.append(host)
    lay = QVBoxLayout(host)
    card = QLabel("product card")
    lay.addWidget(card)
    lay.addWidget(panel, 1)

    moved = []
    panel.enable_popout("Satellite sector map", moved.append)
    host.show()
    app.processEvents()
    return host, lay, card, panel, moved


# --- the fit rule ----------------------------------------------------------
def test_a_bigger_pane_does_not_zoom_a_zoomed_map_back_out(tab):
    """The bug the old ⛶ Full pane had: drill into a sector, give the map more
    room to look at it, and the map zoomed all the way back out to the whole
    disk — a bigger pane showing a smaller storm. A resize keeps the transform
    and simply reveals more at the same scale."""
    _host, _lay, _card, panel, _moved = tab
    panel.view.zoom_to_rect(QRectF(10, 10, 40, 30))
    assert not panel.view._fitted
    zoomed = panel.view.transform()

    panel.view.resize(panel.view.width(), panel.view.height() + 300)
    app.processEvents()

    assert not panel.view._fitted
    assert panel.view.transform() == zoomed


def test_a_bigger_pane_still_refits_a_map_the_user_had_not_zoomed(tab):
    """The other half of the same rule: a FITTED scene was fitted to the old,
    shorter pane, so new room has to go to the imagery rather than to the
    margins around it."""
    _host, _lay, _card, panel, _moved = tab
    panel.view.fit_all()
    assert panel.view._fitted

    calls = []
    panel.view.fit_all = lambda *a, **k: calls.append(1)
    panel.view.resize(panel.view.width(), panel.view.height() + 300)
    app.processEvents()
    assert calls, "a fitted view must be refitted to the taller pane"


def test_being_shown_again_is_not_a_request_to_zoom_out(tab):
    """showEvent used to refit unconditionally, which would have undone the
    rule above the moment a tab switch or a pop-out re-showed the view."""
    _host, _lay, _card, panel, _moved = tab
    panel.view.zoom_to_rect(QRectF(10, 10, 40, 30))
    zoomed = panel.view.transform()

    panel.hide()
    panel.show()
    app.processEvents()
    assert panel.view.transform() == zoomed


# --- ⧉ Pop out -------------------------------------------------------------
def test_pop_out_gives_the_panel_its_own_window_and_leaves_a_way_back(tab):
    _host, lay, _card, panel, moved = tab
    at = lay.indexOf(panel)

    panel.set_popped_out(True)
    assert panel.popped_out
    assert panel.isWindow()                       # a real top-level window
    assert panel.windowTitle() == "Satellite sector map"
    # ...with the full button set, not a bare transient dialog.
    flags = panel.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint
    assert flags & Qt.WindowType.WindowMaximizeButtonHint
    assert moved == [True]                        # the owner was told

    # The tab keeps a stub in the panel's slot: a blank gap reads as a crash.
    assert lay.indexOf(panel) == -1
    stub = lay.itemAt(at).widget()
    assert stub is not None and stub is not panel


def test_the_card_stays_on_the_tab_and_reachable(tab):
    """The point of a window over the old full-pane toggle. Full pane hid the
    card to free height, which took Bird, Sector and Generate with it."""
    _host, _lay, card, panel, _moved = tab
    panel.set_popped_out(True)
    assert card.isVisible() and not card.isHidden()


def test_put_back_restores_the_panel_where_it_was(tab):
    _host, lay, _card, panel, moved = tab
    at, stretch = lay.indexOf(panel), lay.stretch(lay.indexOf(panel))

    panel.set_popped_out(True)
    panel.set_popped_out(False)

    assert not panel.popped_out
    assert not panel.isWindow()
    assert lay.indexOf(panel) == at
    assert lay.stretch(at) == stretch
    assert panel.isVisible()
    assert moved == [True, False]


def test_closing_the_popped_out_window_puts_the_map_back_and_keeps_it_alive(tab):
    """Deliberately NOT the inherited close. The picker dialogs treat a close as
    the end of their life (it drops _alive and invalidates in-flight imagery),
    and this panel is the one the whole tab is built around — killing it would
    leave a dead map until the app was restarted.

    isVisible, not just the layout slot. The first cut of this test checked the
    index alone and passed while the tab showed an empty gap: close() hides the
    widget after an ACCEPTED close event, so the map was put back and then
    immediately hidden again. Being in the layout is not being on screen."""
    _host, lay, _card, panel, _moved = tab
    at = lay.indexOf(panel)

    panel.set_popped_out(True)
    panel.close()

    assert not panel.popped_out
    assert lay.indexOf(panel) == at
    assert panel.isVisible(), "the map has to be back ON the tab, not just in it"
    assert panel._alive, "closing the window must not retire the panel"


def test_esc_on_the_popped_out_window_puts_it_back_and_is_inert_on_the_tab(tab):
    """reject() is Esc. Embedded there is nothing to dismiss — the old no-op is
    still right — but in a window it is the only close the panel has."""
    _host, _lay, _card, panel, _moved = tab
    panel.reject()
    assert not panel.popped_out                   # inert, as before

    panel.set_popped_out(True)
    panel.reject()
    assert not panel.popped_out
    assert panel.isVisible()


def test_a_zoom_survives_the_round_trip(tab):
    """A window that opens or closes is not a request to throw away the frame
    you were working."""
    _host, _lay, _card, panel, _moved = tab
    panel.view.zoom_to_rect(QRectF(10, 10, 40, 30))
    zoomed = panel.view.transform()

    panel.set_popped_out(True)
    app.processEvents()
    assert panel.view.transform() == zoomed

    panel.set_popped_out(False)
    app.processEvents()
    assert panel.view.transform() == zoomed


def test_a_panel_with_no_popout_wired_is_untouched(tab):
    """The standalone pickers share this mixin. popped_out has to answer for a
    panel that never called enable_popout, and close() has to stay the ordinary
    dialog close."""
    panel = sector_map.SatSectorMapPanel(None, _SATS, "Test bird")
    _kept.append(panel)
    assert not panel.popped_out
    assert panel.popout_state() is None
    panel.set_popped_out(True)                    # no button: a no-op
    assert not panel.popped_out


# --- surviving a relaunch --------------------------------------------------
def test_the_window_comes_back_where_it_was_left(tab):
    """Popping out is something you do repeatedly through a shift. Dragging the
    map back onto the second monitor every time is the kind of small tax that
    stops a control being used at all."""
    _host, _lay, _card, panel, _moved = tab
    panel.set_popped_out(True)
    panel.setGeometry(120, 90, 1000, 700)
    moved_to = panel.geometry()
    panel.set_popped_out(False)

    panel.set_popped_out(True)
    assert panel.geometry() == moved_to


def test_popout_state_round_trips_through_the_config(tab):
    """What the GUI writes to its config file and hands back next launch."""
    _host, _lay, _card, panel, _moved = tab
    panel.set_popped_out(True)
    panel.setGeometry(200, 150, 1100, 720)

    saved = panel.popout_state()
    assert saved == {"open": True, "geo": [200, 150, 1100, 720]}

    fresh = sector_map.SatSectorMapPanel(None, _SATS, "Test bird")
    _kept.append(fresh)
    fresh._live = True
    fresh._pend.clear()
    fresh._start_imagery = lambda *a, **k: None
    fresh._show_selected = lambda *a, **k: None
    host = QWidget(); _kept.append(host)
    lay = QVBoxLayout(host)
    lay.addWidget(fresh, 1)
    fresh.enable_popout("Satellite sector map")
    host.show()

    fresh.restore_popout(saved)
    assert fresh.popped_out
    assert fresh.geometry() == QRect(200, 150, 1100, 720)


def test_a_map_left_on_its_tab_still_remembers_the_window_size(tab):
    """The geometry is where the window WOULD open, not only where it is. A
    session that sized the window and then put the map away must not lose it."""
    _host, _lay, _card, panel, _moved = tab
    panel.set_popped_out(True)
    panel.setGeometry(80, 60, 900, 640)
    panel.set_popped_out(False)

    saved = panel.popout_state()
    assert saved == {"open": False, "geo": [80, 60, 900, 640]}


@pytest.mark.parametrize("junk", [None, {}, "nope", {"geo": "bad"},
                                  {"geo": [1, 2, 0, 0], "open": True},
                                  {"geo": [1, 2, 3], "open": False}])
def test_a_damaged_saved_state_is_ignored_rather_than_fatal(tab, junk):
    """The config is a file on disk that a user can edit, and a launch that
    raises here is a launch with no GUI at all."""
    _host, _lay, _card, panel, _moved = tab
    panel.restore_popout(junk)
    assert isinstance(panel.popped_out, bool)


# --- the GUI's side of the same setting ------------------------------------
def test_quitting_records_the_map_as_popped_out_and_not_as_parked():
    """closeEvent puts every popped-out map back on its tab before it lets the
    app go, or the window outlives the app that owns it. That put-back comes
    through the same callback that saves the setting, so it used to overwrite
    the state closeEvent had just captured — every session ended by recording
    the maps as parked no matter what the user had done.

    _update_config and _save_ui_state are stubbed: this test must not write to
    the real settings file, which is the user's own saved pickers.
    """
    import frostbyte_gui

    win = frostbyte_gui.WeatherLauncherApp()
    try:
        for attr in ("sat_map_panel", "radar_map_panel"):
            p = getattr(win, attr)
            p._start_imagery = lambda *a, **k: None
            p._show_selected = lambda *a, **k: None
        written = []
        win._update_config = lambda **kv: written.append(kv)
        win._save_ui_state = lambda: None
        win.show()
        app.processEvents()

        win.sat_map_panel.set_popped_out(True)
        win.sat_map_panel.setGeometry(140, 110, 1024, 700)
        app.processEvents()

        win.close()
        app.processEvents()

        assert win._map_popout["sat"]["open"] is True
        assert win._map_popout["sat"]["geo"] == [140, 110, 1024, 700]
        assert win._map_popout["radar"]["open"] is False
        # ...and the map is genuinely back on its tab, so nothing outlives the
        # app: a visible top-level window keeps quitOnLastWindowClosed from
        # firing, which left the map on screen with nothing behind it.
        assert not win.sat_map_panel.popped_out
        assert not win.sat_map_panel.isWindow()
        saved = [kv for kv in written if "map_popout" in kv]
        assert saved and saved[-1]["map_popout"]["sat"]["open"] is True
    finally:
        win.deleteLater()
        app.processEvents()


# --- the sector column, once it has moved into the rail ---------------------
# The list of sectors lives in the tab's left rail, not in a second column
# beside the map (rehome_side_list). Only the ROWS move; side_scroll stays
# behind as the container a popped-out window puts them back into -- and a
# container that has been taken out of the layout has no geometry of its own
# any more. Show it again and Qt hands it its default 230x480 in the panel's
# top-left corner: transparent, empty, invisible -- and directly on top of the
# breadcrumb row. It ate every click on ← Regions, so a drilled-in map could
# not be backed out of at all.
#
# A rebuild is what re-showed it, and the panel rebuilds on every bird switch,
# region and drill-in, which is why the button was dead by the time there was
# anything to go back FROM.
@pytest.fixture
def railed():
    """The tab as the GUI actually assembles it, IN THE ORDER IT DOES IT: the
    panel is built, the rows are moved into the rail, and only then is any of it
    shown. That order is the bug's other half -- a scroller rehomed before its
    first layout has never had a geometry, so showing it again lands it on the
    panel's top-left corner rather than wherever it used to sit.
    """
    panel = sector_map.SatSectorMapPanel(None, _SATS, "Test bird")
    _kept.append(panel)
    panel._live = True
    panel._pend.clear()
    panel._start_imagery = lambda *a, **k: None
    panel._show_selected = lambda *a, **k: None

    host = QWidget()
    _kept.append(host)
    lay = QHBoxLayout(host)
    rail = QWidget()
    rail_box = QVBoxLayout(rail)
    lay.addWidget(rail)
    lay.addWidget(panel, 1)
    rail_box.addStretch(1)
    panel.rehome_side_list(rail_box, rail_box.count() - 1, 202)
    panel.enable_popout("Satellite sector map")
    host.resize(1200, 760)
    host.show()
    app.processEvents()
    return panel


def _back_btn_center(panel):
    b = panel.back_btn
    return b.mapTo(panel, b.rect().center())


def test_a_rebuild_does_not_put_the_empty_column_back_over_the_map(railed):
    """side_scroll is only ever shown while the panel still owns it."""
    railed._rebuild()
    app.processEvents()
    assert not railed.side_scroll.isVisible()


def test_the_back_button_is_the_widget_under_its_own_pixels(railed):
    """childAt is what Qt routes a click by. If it answers anything but the
    button, the button cannot be pressed however solid it looks."""
    railed.enter_region(None)
    railed.enter_zoom("composite_se")
    app.processEvents()
    assert railed.back_btn.isVisible()
    assert railed.childAt(_back_btn_center(railed)) is railed.back_btn


def test_back_out_of_a_drilled_in_frame_after_a_rebuild(railed):
    """The whole point of the button, end to end: the map is drilled in (which
    rebuilt it) and a click landing on ← has to take it back out.

    Clicked through childAt on purpose, not by calling back_btn.click(). The
    button's own click() bypasses hit-testing entirely, so it went on passing
    the whole time the button was buried -- the press has to be delivered to
    whatever is actually under those pixels."""
    railed.enter_region(None)
    railed.enter_zoom("composite_se")
    app.processEvents()
    assert railed._zoom is not None

    at = _back_btn_center(railed)
    hit = railed.childAt(at)
    QTest.mouseClick(hit, Qt.MouseButton.LeftButton, pos=hit.mapFrom(railed, at))
    app.processEvents()
    assert railed._zoom is None


def test_a_popped_out_window_gets_its_column_back(railed):
    """A window has no rail to borrow the list from, so side_scroll is a real
    column again there -- and must be shown."""
    railed.set_popped_out(True)
    app.processEvents()
    assert railed.side_scroll.isVisible()

    railed._rebuild()
    app.processEvents()
    assert railed.side_scroll.isVisible()

    railed.set_popped_out(False)
    app.processEvents()
    assert not railed.side_scroll.isVisible()
