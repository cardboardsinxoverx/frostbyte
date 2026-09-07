"""The Radar rail, two radars deep: the NEXRAD dual-pol browser (primary)
and the old mosaics (one mode button away).

WHAT THIS PINS. Evan: "change the radar tab to model the College of DuPage
NEXRAD" and "what the radar is now — globally — should be a different option
within the radar tab, and this [NEXRAD] should be the primary option." So the
rail opens on the site browser wearing COD's exact product menu, the mosaic
cascade lives behind the Mosaics mode button with every old widget intact,
and one Generate serves whichever mode fronts.
"""
import os

from PyQt6.QtCore import QTimer, QEventLoop
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _win.resize(1920, 1080)
        _settle(1500)
    return _win


def test_the_gui_menu_is_the_renderers_menu():
    """The rail hardcodes its copy of the product table (it never imports the
    render stack); the two must name the same codes in the same bands or the
    buttons launch products the renderer does not know."""
    import radar_nexrad as rn
    gui = frostbyte_gui.WeatherLauncherApp.NEXRAD_PRODUCT_MENU
    assert len(gui) == len(rn.PRODUCT_MENU)
    for (glabel, gentries), (rlabel, rentries) in zip(gui, rn.PRODUCT_MENU):
        # The GUI band carries COD's literal ": Select Tilt" suffix.
        assert glabel == rlabel or glabel == rlabel + ": Select Tilt"
        assert gentries == rentries
    assert frostbyte_gui.WeatherLauncherApp.NEXRAD_IMAGE_COUNTS \
        == rn.IMAGE_COUNTS


def test_nexrad_fronts_the_rail_and_mosaics_hide_behind_it():
    win = window()
    assert win._radar_mode == "nexrad"
    assert not win.radar_nexrad_box.isHidden()
    assert win.radar_mosaic_box.isHidden()
    # Every old mosaic widget is still alive in its box, values intact.
    for attr in ("radar_continent", "radar_region", "radar_product",
                 "radar_wwa", "radar_animate", "radar_frames", "radar_fps"):
        w = getattr(win, attr)
        assert win.radar_mosaic_box.isAncestorOf(w), attr

    win._set_radar_mode("mosaic", save=False)
    try:
        assert win.radar_nexrad_box.isHidden()
        assert not win.radar_mosaic_box.isHidden()
        assert win._radar_mode_btns["mosaic"].isChecked()
        assert not win._radar_mode_btns["nexrad"].isChecked()
    finally:
        win._set_radar_mode("nexrad", save=False)


def test_one_selection_across_every_band():
    """NEXLAB's table: picking a tilt IS picking the product, so checking one
    button unchecks whatever held the selection — even across bands."""
    win = window()
    prior = win._radar_nexrad_prod
    try:
        win._pick_nexrad_product("N0C", save=False)
        assert win._radar_nexrad_prod == "N0C"
        checked = [c for c, b in win._nexrad_prod_btns.items() if b.isChecked()]
        assert checked == ["N0C"]
        win._pick_nexrad_product("EET", save=False)
        checked = [c for c, b in win._nexrad_prod_btns.items() if b.isChecked()]
        assert checked == ["EET"]
        # An unknown code (a stale saved config) falls back to N0B.
        win._pick_nexrad_product("ZZZ", save=False)
        assert win._radar_nexrad_prod == "N0B"
    finally:
        win._pick_nexrad_product(prior, save=False)


def test_nexrad_is_a_view_not_a_file():
    """Evan: "a product like College of DuPage has it on their site, not
    something that makes a file." So NEXRAD mode has NO Generate, a run
    request loads the pane instead of spawning a job, and picking a product
    IS the request — while the Mosaics mode keeps its Generate-and-file
    path exactly as it was."""
    win = window()
    launched, loads = [], []
    real_spawn = win._spawn_job
    real_reload = win._nexrad_panel_reload
    win._spawn_job = lambda cmd, *a, **k: launched.append(
        [str(c) for c in cmd])
    win._nexrad_panel_reload = lambda force=False: loads.append(force)
    prior_prod = win._radar_nexrad_prod
    try:
        # No Generate button lives in the NEXRAD box.
        from PyQt6.QtWidgets import QPushButton
        assert not [b for b in win.radar_nexrad_box.findChildren(QPushButton)
                    if b.objectName() == "NexGo"]

        # A run request (recents, shortcuts) loads the pane, files nothing.
        win.on_run_radar()
        assert loads and not launched

        # Clicking a product button is the COD click: it loads.
        loads.clear()
        win._nexrad_prod_btns["N0C"].click()
        assert loads
        assert win._radar_nexrad_prod == "N0C"

        # Mosaics keep the old engine and its file products.
        win._set_radar_mode("mosaic", save=False)
        loads.clear()
        win.on_run_radar()
        assert launched and launched[-1][1].endswith("radar_mrms.py")
        assert not loads
    finally:
        win._spawn_job = real_spawn
        win._nexrad_panel_reload = real_reload
        win._pick_nexrad_product(prior_prod, save=False)
        win._set_radar_mode("nexrad", save=False)


def test_the_nexrad_pane_owns_the_radar_page():
    """While the site browser is the mode, the Radar page IS COD's product
    view: the pane fronts it whatever the globe/sectors choice says, and
    flipping to Mosaics hands the page back to the picker pair. A hidden
    pane never spawns a render — the reload waits for its first show."""
    win = window()
    try:
        win._set_radar_mode("nexrad", save=False)
        assert not win.nexrad_viewer.isHidden()
        assert win.radar_map_panel.isHidden()
        win._set_radar_mode("mosaic", save=False)
        assert win.nexrad_viewer.isHidden()
        # The window is offscreen and never shown, so the mode flip above
        # must NOT have started a --panel process.
        assert win._nexrad_proc is None
    finally:
        win._set_radar_mode("nexrad", save=False)


def test_a_map_pick_flips_the_rail_to_mosaics():
    """The sector map is the mosaic navigation — someone clicking Japan wants
    that radar drawn, not KFFC's ZDR."""
    win = window()
    try:
        win._set_radar_mode("nexrad", save=False)
        win._on_radar_panel_pick({"key": "conus"})
        assert win._radar_mode == "mosaic"
    finally:
        win._set_radar_mode("nexrad", save=False)


def test_nothing_new_is_wider_than_the_rail():
    """Same rule the satrad rail pins: a fixed width past the rail's usable
    span drags the scroll area out of its frame."""
    win = window()
    usable = win._RAIL_W - 28
    from PyQt6.QtWidgets import QWidget
    for w in [win.radar_card] + win.radar_card.findChildren(QWidget):
        assert w.minimumWidth() <= usable, (w, w.minimumWidth())
