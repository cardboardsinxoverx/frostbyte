"""The Radar rail, two radars deep: the NEXRAD dual-pol browser (primary)
and the old mosaics (one mode button away).

WHAT THIS PINS. Evan: "change the radar tab to model the College of DuPage
NEXRAD" and "what the radar is now — globally — should be a different option
within the radar tab, and this [NEXRAD] should be the primary option." So the
rail opens on the site browser wearing COD's exact product menu, the mosaic
cascade lives behind the Mosaics mode button with every old widget intact,
and one Generate serves whichever mode fronts.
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
                 "radar_wwa", "radar_note"):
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


# ---------------------------------------------------------------------------
# Loading, the sector maps' way. Evan: "make the radar imagery load in the
# radar tab like the satellite imagery does." The satellite page's flat map
# starts its fetch under the boot splash, refetches on its own while it is on
# screen, and catches up when it comes back stale; the mosaic map behind the
# NEXRAD pane always did the same, but the pane that actually fronts the
# Radar page did none of it. Now it does all three.
# ---------------------------------------------------------------------------
from PyQt6.QtCore import QProcess                               # noqa: E402


class _NoSpawn(QProcess):
    """A QProcess that records its start and never runs — the plumbing
    (begin, the signature, the in-flight guard) is what these tests are
    about, not a 30-second Level III render off Unidata."""
    started = []

    def start(self, program=None, args=None, *_rest):
        _NoSpawn.started.append([str(program)] + [str(a) for a in (args or [])])


def _nexrad_reset(win):
    win._nexrad_stop_proc()
    win._nexrad_proc = None
    win._nexrad_panel_sig = None
    win.nexrad_viewer.begin("", depth=0)
    win._set_radar_mode("nexrad", save=False)


def test_the_splash_starts_the_site_pane_like_the_sector_maps():
    """In NEXRAD mode the Radar page opens on the site pane, so that is
    what the boot warms and waits on — the mosaic behind it still warms
    (one flip away) but nobody holds the splash for a map they will not
    see. A warm is the ONE caller allowed to spawn for a hidden pane, and
    the pane's first show must then leave that render alone rather than
    kill and restart it."""
    win = window()
    real = frostbyte_gui.QProcess
    frostbyte_gui.QProcess = _NoSpawn
    _NoSpawn.started.clear()
    try:
        _nexrad_reset(win)
        assert not win.nexrad_viewer.isVisible()     # the window is never shown
        stages = win._radar_boot_stages()
        waited = [s for s in stages if s[0] is not None]
        assert len(waited) == 1 and "NEXRAD" in waited[0][0]
        assert waited[0][1].imagery_landed() is True, \
            "nothing spawned yet, so there is nothing to wait for"
        warmed_not_waited = [s for s in stages if s[0] is None]
        assert warmed_not_waited and warmed_not_waited[0][1] is win.radar_map_panel
        detail = waited[0][4]()
        assert "Unidata" in detail and win._radar_nexrad_prod in detail

        for _text, panel, _cap, _upto, _detail in stages:
            if panel is not None and panel is not win.radar_map_panel:
                panel.warm()
        assert _NoSpawn.started, "the warm did not start the render"
        cmd = _NoSpawn.started[-1]
        assert cmd[1].endswith("radar_nexrad.py") and "--panel" in cmd
        assert win._nexrad_proc is not None
        assert win._nexrad_panel_sig is not None
        assert waited[0][1].imagery_landed() is False, \
            "the splash must hold for the first scan"
        assert win.nexrad_viewer._depth == win._radar_nexrad_count

        # The first show (and a mid-warm rail restore) catch up with a
        # warm in flight and leave it be.
        n = len(_NoSpawn.started)
        win._nexrad_panel_reload(warm=True)
        win._nexrad_panel_reload()
        assert len(_NoSpawn.started) == n, "the warm was restarted"
        assert win._nexrad_panel_sig is not None, \
            "a hidden-pane call forgot the warm that is landing"

        # The first scan landing is what the splash was waiting for.
        win.nexrad_viewer.add_frame("2026-09-09T14:30:00", "/nowhere/a.png")
        assert waited[0][1].imagery_landed() is True
    finally:
        frostbyte_gui.QProcess = real
        _nexrad_reset(win)


def test_in_mosaic_mode_the_splash_waits_on_the_mosaic_as_before():
    win = window()
    try:
        win._set_radar_mode("mosaic", save=False)
        stages = win._radar_boot_stages()
        assert len(stages) == 1
        assert stages[0][1] is win.radar_map_panel and "echoes" in stages[0][0]
    finally:
        win._set_radar_mode("nexrad", save=False)


def test_a_catch_up_adds_new_scans_without_clearing_the_loop():
    """The sector maps' auto-reload, in the pane's terms: the picture stays
    up while the renderer runs, a scan already held is not re-added, the
    newer ones extend the loop, and finish() trims the oldest so the loop is
    still the count the rail asked for."""
    v = frostbyte_gui.NexradSiteViewer()
    v.begin("KFFC · Reflectivity (N0B) · last 3 scans", depth=3)
    for i in range(3):
        v.add_frame(f"2026-09-09T14:0{i}:00", f"/nowhere/{i}.png")
    v.finish()
    assert v.frame_count() == 3 and v._idx == 2 and v.done()
    v.refresh()
    assert v.frame_count() == 3, "a catch-up blanked the pane"
    assert not v.done()
    v.add_frame("2026-09-09T14:01:00", "/nowhere/1.png")     # replayed from cache
    assert v.frame_count() == 3
    v.add_frame("2026-09-09T14:03:00", "/nowhere/3.png")     # the new scan
    assert v.frame_count() == 4
    assert v._frames[v._idx][1] == "/nowhere/3.png", "the display did not follow the newest scan"
    v.finish()
    assert [p for _t, p in v._frames] == ["/nowhere/1.png", "/nowhere/2.png",
                                          "/nowhere/3.png"]
    assert v._idx == 2 and v.done()
    assert "/nowhere/0.png" not in v._pix


def test_a_parked_reader_stays_on_their_scan_through_a_catch_up():
    v = frostbyte_gui.NexradSiteViewer()
    v.begin("t", depth=3)
    for i in range(3):
        v.add_frame(f"2026-09-09T14:0{i}:00", f"/nowhere/{i}.png")
    v._scrubbed(1)                                   # stopped on the middle scan
    assert v._parked and v._idx == 1
    v.refresh()
    v.add_frame("2026-09-09T14:03:00", "/nowhere/3.png")
    assert v._frames[v._idx][1] == "/nowhere/1.png", "a new scan yanked them off it"
    v.finish()                                       # trims /0 away; /1 survives
    assert v._frames[v._idx][1] == "/nowhere/1.png"
    v.refresh()
    v.add_frame("2026-09-09T14:04:00", "/nowhere/4.png")
    v.finish()                                       # now /1 is gone too
    assert v._frames[v._idx][1] == "/nowhere/2.png", \
        "the nearest surviving scan is the oldest, not the newest"
    v._toggle_play()                                 # playing unparks
    assert not v._parked


def test_the_pane_keeps_its_own_clock_only_while_it_is_on_screen():
    """sector_map's _AUTO_REFRESH_S, on the pane: the timer starts on show
    and stops on hide, so a hidden tab costs nothing."""
    v = frostbyte_gui.NexradSiteViewer()
    ticks = []
    v.on_tick = lambda: ticks.append(1)
    assert v._AUTO_REFRESH_S == 120.0 and v._STALE_S == 300.0
    assert not v._auto_timer.isActive()
    v.show()
    try:
        assert v._auto_timer.isActive()
        assert v._auto_timer.interval() == 120_000
        v._tick()
        assert ticks == [1]
        v.hide()
        assert not v._auto_timer.isActive()
        v._tick()
        assert ticks == [1], "a hidden pane asked the feed"
    finally:
        v.hide()
        v.deleteLater()


def test_a_stale_loop_is_caught_up_on_show_and_on_the_tick():
    """The sector maps' showEvent rule: back on screen past the stale mark,
    the loop is refreshed in place — the same selection, no begin(), the
    frames still up. Fresh, nothing happens; and a catch-up never stacks on
    a render that is still running."""
    win = window()
    real = frostbyte_gui.QProcess
    frostbyte_gui.QProcess = _NoSpawn
    _NoSpawn.started.clear()
    v = win.nexrad_viewer
    # The catch-up's feed check, answered "can't tell" at once and offline:
    # a catch-up then renders, which is what this test follows. The check's
    # own answers are test_nexrad_catchup.py's.
    win._nexrad_probe_newest = lambda icao, code, done: done(None)
    try:
        _nexrad_reset(win)
        v.isVisible = lambda: True                   # the pane is on screen
        win._nexrad_panel_reload()                   # the first show's load
        assert len(_NoSpawn.started) == 1
        win._on_nexrad_panel_finished()              # ...lands nothing yet
        v.add_frame("2026-09-09T14:30:00", "/nowhere/a.png")
        v.finish()
        sig = win._nexrad_panel_sig

        win._nexrad_panel_reload()                   # fresh: nothing
        win._nexrad_panel_refresh()                  # fresh, by the tick: still a check
        assert len(_NoSpawn.started) == 2
        assert v.frame_count() == 1, "the tick blanked the loop"
        assert win._nexrad_panel_sig == sig
        win._nexrad_panel_refresh()                  # a render in flight: never stacked
        assert len(_NoSpawn.started) == 2
        win._on_nexrad_panel_finished()

        v._loaded_at = 0.0                           # an hour on another tab
        assert v.stale()
        win._nexrad_panel_reload()                   # the show hook
        assert len(_NoSpawn.started) == 3
        assert v.frame_count() == 1 and v._refreshing
        assert v._title.startswith(sig[0]), "the catch-up renamed the loop"
        win._on_nexrad_panel_finished()              # died without PANEL_DONE
        assert v.done() and not v._refreshing, "what landed was not settled"
    finally:
        frostbyte_gui.QProcess = real
        for owner, name in ((v, "isVisible"), (win, "_nexrad_probe_newest")):
            try:
                delattr(owner, name)
            except AttributeError:
                pass
        _nexrad_reset(win)


def test_the_level_ii_band_rides_under_the_level_iii_menu():
    """The Level II band (nexrad_l2): a moment row and a tilt picker in the
    NEXRAD box, one selection shared with COD's menu -- a Level II pane
    lights its moment and its tilt, a Level III one only its own button."""
    win = window()
    # The moments, then the analysis band (DV .. POSH) under them.
    assert list(win._nexrad_l2_btns) == \
        [m for m, _b in frostbyte_gui.NEXRAD_L2_MOMENTS] + \
        [m for m, _b in frostbyte_gui.NEXRAD_L2_ANALYSIS]
    assert tuple(win._nexrad_tilt_btns) == frostbyte_gui.NEXRAD_L2_TILTS
    for b in (*win._nexrad_l2_btns.values(), *win._nexrad_tilt_btns.values()):
        assert win.radar_nexrad_box.isAncestorOf(b)
    was = win._nexrad_tilt()
    try:
        win._pick_nexrad_tilt(1.3, save=False)
        assert win._nexrad_tilt_btns[1.3].isChecked()
        win._nexrad_check_prod("L2VEL@2.4")
        assert win._nexrad_l2_btns["VEL"].isChecked()
        assert not any(b.isChecked() for b in win._nexrad_prod_btns.values())
        assert win._nexrad_tilt_btns[2.4].isChecked()
        assert not win._nexrad_tilt_btns[1.3].isChecked()
        win._nexrad_check_prod("N0B")
        assert win._nexrad_prod_btns["N0B"].isChecked()
        assert not any(b.isChecked() for b in win._nexrad_l2_btns.values())
        assert win._nexrad_family("L2SW@0.5") in win.NEXRAD_THR_FAMILIES
        assert win._nexrad_product_label("L2RHO@0.5") == \
            "Level II Correlation Coefficient"
    finally:
        win._pick_nexrad_tilt(was, save=False)
        win._nexrad_check_prod(win._radar_nexrad_prod)
