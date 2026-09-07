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


def test_generate_routes_by_mode():
    """One Generate, two engines: NEXRAD mode spawns radar_nexrad.py with
    site/product/count; Mosaics mode spawns radar_mrms.py exactly as it
    always did."""
    win = window()
    launched = []
    real_spawn = win._spawn_job
    win._spawn_job = lambda cmd, *a, **k: launched.append(
        ([str(c) for c in cmd], k))
    prior_prod = win._radar_nexrad_prod
    prior_count = win._radar_nexrad_count
    try:
        win._pick_nexrad_product("N0X", save=False)
        win._pick_nexrad_count(48, save=False)
        win.radar_site.setCurrentText("KLOT — Chicago, IL")

        win.radar_nexrad_loop.setChecked(True)
        win.on_run_radar()
        cmd, kw = launched[-1]
        assert cmd[1].endswith("radar_nexrad.py")
        assert cmd[2] == "KLOT" and cmd[3] == "N0X"
        assert cmd[cmd.index("--frames") + 1] == "48"
        assert "--animate" in cmd and kw.get("want_anim")

        win.radar_nexrad_loop.setChecked(False)
        win.on_run_radar()
        cmd, kw = launched[-1]
        assert "--animate" not in cmd
        assert kw.get("output_image_name", "").endswith(".png")

        # The Warnings switch reaches the argv the same way the mosaics' does.
        win.radar_nexrad_wwa.setChecked(False)
        win.on_run_radar()
        cmd, _kw = launched[-1]
        assert "--no-wwa" in cmd
        win.radar_nexrad_wwa.setChecked(True)

        # Style: Simple is the renderer's default and says nothing; only
        # Broadcast rides the argv (Evan: no header, no output theme —
        # "just keep the bottom bar").
        assert win.radar_nexrad_style.currentText() == "Simple"
        assert "--style" not in cmd
        win.radar_nexrad_style.setCurrentText("Broadcast (TV)")
        win.on_run_radar()
        cmd, _kw = launched[-1]
        assert cmd[cmd.index("--style") + 1] == "tv"
        win.radar_nexrad_style.setCurrentText("Simple")

        win._set_radar_mode("mosaic", save=False)
        win.on_run_radar()
        cmd, _kw = launched[-1]
        assert cmd[1].endswith("radar_mrms.py")
    finally:
        win._spawn_job = real_spawn
        win.radar_nexrad_loop.setChecked(True)
        win._pick_nexrad_product(prior_prod, save=False)
        win._pick_nexrad_count(prior_count, save=False)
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
